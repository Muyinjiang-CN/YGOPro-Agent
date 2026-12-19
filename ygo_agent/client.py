"""BO1 玩家会话。网络层与策略之间只传玩家视角和这一次的合法候选。"""
from __future__ import annotations

from collections import Counter
from concurrent.futures import Future
from dataclasses import asdict, replace
import json
from math import ceil
from pathlib import Path
from queue import SimpleQueue
import random
from socket import socket
from threading import Thread
from time import perf_counter_ns
from typing import Callable, Protocol, TextIO

from .clock import SECOND_CAP_NS, SECOND, BudgetExpired, TurnClock
from .protocol import (PROMPTS, VERSION, Decision, Prompt, ProtocolError, Reader,
                       frame, login, parse_prompt, receive)
from .view import PlayerView


class Policy(Protocol):
    def choose(self, v: PlayerView, p: Prompt) -> Decision: ...


ClockUpdate = Callable[[int, int | None], None]


def _run_policy(policy: Policy, jobs: SimpleQueue) -> None:
    """每局一个工作线程。它拿不到连接，迟到的答案不能写入下个询问。"""
    for view, prompt, future in iter(jobs.get, None):
        try:
            future.set_result(policy.choose(view, prompt))
        except Exception as exc:
            future.set_exception(exc)


def metrics(samples: list[int]) -> dict:
    """单调时钟，输入纳秒，输出毫秒。P95 使用最近秩法。"""
    if not samples:
        return {"count": 0}
    values = sorted(samples)
    return dict(count=len(values), total_ms=sum(values) / 1e6,
                p50_ms=values[(len(values) - 1) // 2] / 1e6,
                p95_ms=values[ceil(len(values) * .95) - 1] / 1e6, max_ms=values[-1] / 1e6)


class Session:
    def __init__(self, deck: bytes, policy: Policy, trace: TextIO,
                 names: dict[int, str], output: Callable[[str], None] = print,
                 now: Callable[[], int] = perf_counter_ns, name: str = "YGOAgent",
                 clock_mode: str = "md", on_clock: ClockUpdate | None = None):
        self.deck, self.policy = deck, policy
        self.trace, self.names, self.output = trace, names, output
        self.view = PlayerView()
        self.name = name
        self.now = now
        self.timer = TurnClock(clock_mode)
        self.on_clock = on_clock
        self.expired = False
        self.jobs = SimpleQueue()
        self.request_id = 0
        self.received_ns = 0
        self.start_ns = self.end_ns = 0
        self.durations: list[int] = []
        self.thinking: list[int] = []
        self.counts: Counter[str] = Counter()
        self.clock_acks = 0
        self.limit: int | None = None
        self.lobby_seat: int | None = None
        self.replay: bytes | None = None
        self.done = False
        self.last_packet: tuple[int, int | None] | None = None

    def log(self, event: str, **fields) -> None:
        record = dict(event=event, elapsed_ms=(self.received_ns - self.start_ns) / 1e6
                      if self.start_ns else None, **fields)
        self.trace.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")
        self.trace.flush()

    def play(self, sock: socket, password: str = "", lobby_timeout: float = 300) -> None:
        sock.settimeout(lobby_timeout)
        sock.sendall(login(self.name, password))
        worker = Thread(target=_run_policy, args=(self.policy, self.jobs), daemon=True)
        worker.start()
        try:
            while not self.done:
                op, data = receive(sock)
                self.received_ns = self.now()
                self.last_packet = (op, data[0] if op == 1 and data else None)
                self.handle(sock, op, data)
        finally:
            self.jobs.put(None)
            if not self.expired:
                worker.join(timeout=0.1)

    def handle(self, sock: socket, op: int, data: bytes) -> None:
        r = Reader(data)
        if op == 0x02:
            category, code = r.read("B3xI")
            raise ProtocolError(f"房间拒绝请求，错误类型 {category}，代码 {code:#x}")
        if op == 0x12:
            _, rule, mode, master, no_check, no_shuffle, lp, hand, draw, limit = r.read("IBBBBB3xiBBH")
            r.finish()
            if mode != 0 or self.limit is not None:
                raise ProtocolError("只支持单局房间")
            self.limit = limit
            self.log("room", rule=rule, master=master, no_check=no_check, no_shuffle=no_shuffle,
                     lp=lp, hand=hand, draw=draw, limit_s=limit)
        elif op == 0x13:
            seat = r.byte() & 15
            if seat not in (0, 1):
                raise ProtocolError("两个玩家席已满。请在开局前将房主切换为观战者")
            if self.lobby_seat is not None or self.limit is None:
                raise ProtocolError("意外的玩家席位变更")
            self.lobby_seat = seat
            sock.sendall(frame(2, self.deck) + frame(0x22))
            self.log("ready_sent", seat=seat)
            self.output(f"已提交牌表与准备请求，玩家席 {seat + 1}，房间时限 {self.limit} 秒（0 表示不限时）")
        elif op == 0x21:
            status = r.byte()
            if status & 15 == 9:
                self.log("ready_confirmed", seat=status >> 4)
                if status >> 4 == self.lobby_seat:
                    self.output("Agent 已准备。双方都准备后，在观战窗口点击开始。")
        elif op == 0x15:
            if self.lobby_seat is None:
                raise ProtocolError("尚未就座")
            self.start_ns = self.received_ns
            sock.settimeout(max(SECOND_CAP_NS / SECOND, self.limit or 0) + 20)
            self.log("duel_start", **self.timer.rules())
        elif op == 3:  # 猜拳，同一局可能平局多次
            sock.sendall(frame(3, bytes([random.randint(1, 3)])))
        elif op == 4:
            sock.sendall(frame(4, b"\0"))  # 赢猜拳时选择后攻
        elif op == 0x18:
            player, left = r.read("BxH")
            if player == self.view.seat:
                sock.sendall(frame(0x15))
                self.clock_acks += 1
                self.view.clock = left
                self.log("clock", left_s=left, confirm_ms=(self.now() - self.received_ns) / 1e6)
        elif op == 1:
            if not data or not self.start_ns:
                raise ProtocolError("意外的游戏消息")
            if data[0] in PROMPTS:
                self.respond(sock, data)
            else:
                event = self.view.observe(data)
                if event == "turn":
                    v = self.view
                    self.timer.new_turn(v.turn, v.seat, v.active)
                    w = self.timer.current
                    self.log("turn", view=v.snapshot(), timer=w.report())
                    if self.on_clock:
                        self.on_clock(w.remaining_ns, None)
                    if self.timer.mode == "md":
                        credit = f"实际加时 {w.added_ns/SECOND:.6f} 秒（上限 {self.timer.cap_ns//SECOND} 秒）"
                    else:
                        credit = "重置" if w.start_turn == v.turn else "沿用"
                    self.output(f"T{v.turn} {'我方' if self.timer.own_turn else '对方'}回合，"
                                f"我方 LP {v.lp[v.seat]}，对方 LP {v.lp[1-v.seat]}，"
                                f"{credit}，我方余 {w.remaining_ns/SECOND:.6f} 秒")
                elif event:
                    self.log(event, view=self.view.snapshot())
        elif op == 0x17:
            if self.view.winner is None or len(data) < 80 or data[:4] != b"yrp2":
                raise ProtocolError("异常的赛后回放")
            self.replay = data  # 不解析，不传给策略
        elif op == 0x16:
            if self.view.winner is None or self.view.seat not in (0, 1):
                raise ProtocolError("房间关闭，未收到完整胜负消息")
            self.end_ns = self.received_ns
            self.done = True
            self.log("duel_end", winner=self.view.winner, reason=self.view.win_reason)
        elif op in (7, 8):
            raise ProtocolError("不支持换备")

    def respond(self, sock: socket, data: bytes) -> None:
        v = self.view
        if v.winner is not None or v.seat < 0:
            raise ProtocolError("非决斗期间收到询问")
        self.request_id += 1
        p = parse_prompt(data, v.seat, self.request_id, v.hint)
        if p.kind in ("cards", "toggle", "place"):
            v.hint = 0
        w = self.timer.current
        md = self.timer.mode == "md"
        automatic = md and p.minimum == p.maximum == len(p.actions) == 1
        # 先生成策略副本。md 只在策略确实需要作选择时启动倒计时。
        copy = replace(v, lp=v.lp.copy(), hand=v.hand.copy(), monsters=v.monsters.copy(),
                       spells=v.spells.copy(), chain=v.chain.copy())
        previous_timeout = sock.gettimeout()
        chosen = sent = None
        ready = self.now()
        deadline = (ready if md else self.received_ns) + w.remaining_ns
        copy.deadline_ns = deadline
        try:
            if automatic:
                choice = Decision(p.request_id, (0,), "唯一合法选项")
                chosen = ready
            else:
                if ready >= deadline:
                    raise BudgetExpired("当前操作预算已耗尽")
                if self.on_clock:
                    self.on_clock(w.remaining_ns, deadline)
                pending = Future()
                self.jobs.put((copy, p, pending))
                try:
                    choice = pending.result(timeout=max(0, deadline - self.now()) / SECOND)
                except TimeoutError as exc:
                    if not pending.done():
                        raise BudgetExpired("等待决策超时") from exc
                    raise
                chosen = self.now()
                if chosen >= deadline:
                    raise BudgetExpired("决策已过期，未发送")
                if md and self.on_clock:
                    self.on_clock(w.remaining_ns - (chosen - ready), None)
            answer = p.encode(choice)
            packet = frame(1, answer)
            if not md:
                left = deadline - self.now()
                if left <= 0:
                    raise BudgetExpired("决策已过期，未发送")
                sock.settimeout(left / SECOND)
            sock.sendall(packet)
            sent = self.now()
            if not md and sent > deadline:
                raise BudgetExpired("发送完成时超出当前预算")
        except Exception as exc:
            end = sent if sent is not None else self.now()
            policy_ns = (chosen if chosen is not None else end) - ready
            billed = policy_ns if md else end - self.received_ns
            self.expired = isinstance(exc, BudgetExpired) or (not automatic and billed >= w.remaining_ns)
            self.timer.charge(billed, automatic=automatic)
            if self.on_clock:
                self.on_clock(w.remaining_ns, None)
            self.log("timeout" if self.expired else "failed_request", view=v.snapshot(),
                     prompt=asdict(p), total_ns=end - self.received_ns,
                     automatic=automatic, policy_ns=policy_ns, billable_ns=billed,
                     send_completed=sent is not None, timer=w.report(), error=type(exc).__name__)
            if self.expired:
                raise BudgetExpired(f"T{v.turn} 第 {p.request_id} 次询问耗尽我方剩余时间") from exc
            raise
        finally:
            sock.settimeout(previous_timeout)
        billed = chosen - ready if md else sent - self.received_ns
        self.timer.charge(billed, automatic=automatic)
        if not md and self.on_clock:
            self.on_clock(w.remaining_ns, None)
        self.durations.append(sent - self.received_ns)
        if not automatic:
            self.thinking.append(chosen - ready)
        selected = [p.actions[i] for i in choice.picks]
        self.counts[p.kind] += 1
        # 写日志和输出画面提示在发送之后，分别计量响应路径与整局耗时。
        self.log("action", view=v.snapshot(), prompt=asdict(p), decision=asdict(choice),
                 automatic=automatic, billable_ns=billed,
                 wire=answer.hex(), decode_ns=ready - self.received_ns, policy_ns=chosen - ready,
                 encode_send_ns=sent - chosen, total_ns=sent - self.received_ns, timer=w.report())
        if selected and selected[0].kind not in ("pass", "place", "position", "no"):
            cards = "、".join(self.names.get(a.card, str(a.card)) for a in selected if a.card)
            self.output(f"  #{self.request_id} 余 {w.remaining_ns/SECOND:.6f} 秒  {choice.reason} {cards}".rstrip())

    def summary(self) -> dict:
        v = self.view
        result = "local_timeout" if self.expired else "incomplete"
        if self.done:
            result = "draw" if v.winner == 2 else ("win" if v.winner == v.seat else "loss")
        return dict(version=hex(VERSION), player=self.name, result=result, reason=v.win_reason, seat=v.seat,
                    turns=v.turn, lp=v.lp, limit_s=self.limit, clock_acks=self.clock_acks,
                    elapsed_s=(self.end_ns - self.start_ns) / 1e9 if self.done else None,
                    response=metrics(self.durations), policy=metrics(self.thinking),
                    timer=self.timer.report(),
                    prompts=dict(self.counts), replay_bytes=len(self.replay or b""),
                    last_packet=self.last_packet)


def save_run(folder: Path, session: Session, deck_hash: str, error: str | None) -> dict:
    report = dict(session.summary(), deck_sha256=deck_hash, error=error)
    if session.replay:
        (folder / "match.yrp").write_bytes(session.replay)
    (folder / "summary.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n",
                                         encoding="utf-8")
    return report

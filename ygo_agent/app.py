"""YGO Agent 本机客户端与可移植命令行。"""
from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import socket
import sqlite3
import time
from collections import Counter
from dataclasses import dataclass
import subprocess
import sys

from .catalog import CardCatalog
from .deckio import parse_ydk
from .bridge import JsonPolicy, BasicPolicy
from .client import ClockUpdate, Session, save_run
from .clock import MODES, SECOND, TurnClock, recount
from .protocol import VERSION, pack_deck, parse_prompt
from .view import PlayerView

RELEASE = "0.1.0"


def default_runs() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent / "runs"
    return Path.cwd() / "runs"


def print_timer(report: dict, output=print) -> None:
    if report["mode"] == "md":
        output("我方决策计时（初始 300 秒，己方回合 +60 秒，对方回合 +30 秒）")
        for row in report["windows"]:
            side = "我方" if row["first_active_is_us"] else "对方"
            output(f"T{row['start_turn']} {side}回合  结转 {row['before_ns']/SECOND:.6f} 秒，"
                   f"实加 {row['added_ns']/SECOND:.6f} 秒，"
                   f"决策 {row['spent_ns']/1e6:.4f} ms / {row['own_requests'] + row['opponent_requests']} 次，"
                   f"余 {row['remaining_ns']/SECOND:.6f} 秒")
        output(f"我方回合决策 {report['own_ns']/1e6:.4f} ms，对方回合响应 {report['opponent_ns']/1e6:.4f} ms，"
               f"自动处理 {report['automatic_requests']} 次")
        return
    output("我方操作计时（我方回合开始重置，两个回合共用 300 秒）")
    for row in report["windows"]:
        label = f"T{row['start_turn']}"
        if row["end_turn"] != row["start_turn"]:
            label += f"–T{row['end_turn']}"
        output(f"{label}  我方回合 {row['own_ns']/1e6:.4f} ms / {row['own_requests']} 次，"
              f"对方回合 {row['opponent_ns']/1e6:.4f} ms / {row['opponent_requests']} 次，"
              f"共 {row['spent_ns']/1e6:.4f} ms，余 {row['remaining_ns']/SECOND:.6f} 秒"
              + ("，已超时" if row["overrun_ns"] else ""))


@dataclass
class Assets:
    packet: bytes
    digest: str
    counts: tuple[int, ...]
    cards: dict[int, dict]
    inventory: dict[str, dict]


def load_assets(root: Path, path: Path) -> Assets:
    if path.suffix.lower() != ".ydk" or path.stat().st_size > 65536:
        raise ValueError("请选择有效的 .ydk 牌表")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    parsed = parse_ydk(path)
    if parsed.issues:
        raise ValueError(f"YDK 格式异常，首个问题在第 {parsed.issues[0].line_number} 行")
    deck = parsed.deck
    packet = pack_deck(deck)
    catalog = CardCatalog(root)
    cards = {}
    for code in sorted(set(deck.main + deck.extra + deck.side)):
        card = catalog.get(code)
        if card is None:
            raise ValueError(f"所选正式卡库缺少卡密 {code}，请检查版本或先行卡")
        cards[code] = dict(name=card.name, text=card.description, atk=card.attack,
                           defense_raw=card.defense_raw, level=card.level, type=card.type_raw)
    zones = {"main": deck.main, "extra": deck.extra, "side": deck.side}
    return Assets(packet, digest, tuple(map(len, zones.values())), cards,
                  {k: dict(sorted(Counter(ids).items())) for k, ids in zones.items()})


def private_port() -> int:
    """只读 Windows 上 YGOPro 自己的回环监听端口，无探测或试连。"""
    if os.name != "nt":
        raise ValueError("请用 --port 指定本机端口")
    shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    query = (
        "Get-Process -Name YGOPro -ErrorAction SilentlyContinue | ForEach-Object {"
        "Get-NetTCPConnection -OwningProcess $_.Id -State Listen -LocalAddress 127.0.0.1 "
        "-ErrorAction SilentlyContinue | Select-Object -ExpandProperty LocalPort }"
    )
    result = subprocess.run([str(shell), "-NoProfile", "-NonInteractive", "-Command", query],
                            capture_output=True, timeout=15, creationflags=subprocess.CREATE_NO_WINDOW)
    ports = [int(s) for s in result.stdout.splitlines() if s.isdigit()]
    if len(ports) != 1:
        raise ValueError("未找到唯一的本机 YGOPro 私有人机房。请先进入人机房并切到观战，或指定 --port")
    return ports[0]


def demo(bridge: JsonPolicy | None, output=print, clock_mode: str = "md") -> None:
    """在内存里测试一次对方回合询问，既不读取本地资料也不连接房间。"""
    prompt = parse_prompt(bytes([13, 1, 30, 0, 0, 0]), 1, 1)
    v = PlayerView(seat=1, turn=1, active=0, lp=[8000, 8000], phase=8)
    timer = TurnClock(clock_mode)
    timer.new_turn(v.turn, v.seat, v.active)
    if bridge:
        bridge.emit("hello", demo=True, version=hex(VERSION), cards={}, inventory={}, **timer.rules())
    v.deadline_ns = time.perf_counter_ns() + timer.current.remaining_ns
    d = (bridge or BasicPolicy({})).choose(v, prompt)
    result = prompt.encode(d)
    if bridge:
        bridge.emit("result", result="demo_ok", picks=d.picks)
    output(f"离线自检通过 · 后攻 T1 可用 {timer.current.remaining_ns//SECOND} 秒 · "
           f"询问 #{prompt.request_id} · 已编码 {len(result)} 字节 · 未连接游戏")


def run(root: Path, path: Path, runs: Path, port: int | None = None,
        *, check=False, bridge: JsonPolicy | None = None,
        output=print, clock_mode: str = "md", on_clock: ClockUpdate | None = None) -> dict:
    assets = load_assets(root, path)
    cards = assets.cards
    output(f"卡组 {path.stem} · {'/'.join(map(str, assets.counts))} · {len(cards)} 种卡 · 协议 {VERSION:#x}")
    if check:
        output(f"校验通过 · SHA-256 {assets.digest}")
        return {"result": "check_ok"}
    policy = bridge or BasicPolicy(cards)
    name = "YGOAgent"
    if port is None:
        port = private_port()
    if not 1 <= port <= 65535:
        raise ValueError("端口超出范围")
    folder = runs.resolve() / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    if folder.is_relative_to(root.resolve()):
        raise ValueError("请将对局记录放在游戏安装目录之外")
    folder.mkdir(parents=True, exist_ok=False)
    output(f"连接 127.0.0.1:{port} · {name}")
    output(f"本局记录 {folder}")
    error = None
    with (folder / "events.jsonl").open("x", encoding="utf-8") as trace:
        session = Session(assets.packet, policy, trace, {i: c["name"] for i, c in cards.items()},
                          output=output, name=name, clock_mode=clock_mode, on_clock=on_clock)
        try:
            if bridge:
                bridge.emit("hello", demo=False, version=hex(VERSION), cards=cards,
                            inventory=assets.inventory, **session.timer.rules())
            with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                session.play(sock)
        except (OSError, ValueError, KeyboardInterrupt) as exc:
            error = f"{type(exc).__name__} {exc}"
        finally:
            report = save_run(folder, session, assets.digest, error)
    print_timer(report["timer"], output)
    output(f"结果 {report['result']} · 已响应 {report['response']['count']} 次")
    if bridge:
        bridge.emit("result", result=report["result"], turns=report["turns"], lp=report["lp"],
                    timer=report["timer"], error=error)
    if error:
        output(error)
    return report


def main() -> int:
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="YGO Agent · BO1 · 仅连接 127.0.0.1")
    parser.add_argument("--version", action="version", version=RELEASE)
    parser.add_argument("--ygopro-root", type=Path, help="含 cards.cdb 的游戏目录")
    parser.add_argument("--deck", type=Path, help="自选 .ydk 牌表")
    parser.add_argument("--port", type=int, help="本机房间端口，省略时查找唯一的私有人机房")
    parser.add_argument("--runs", type=Path, default=default_runs(), help="对局日志和回放目录")
    parser.add_argument("--clock", choices=MODES, help="默认 md 逐回合加时。paired 在每个己方回合重置。复算默认沿用日志模式")
    parser.add_argument("--stdio", action="store_true", help="外部 Agent 使用 UTF-8 JSON Lines 协议")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--demo", action="store_true", help="内存自检，不读游戏目录或联网")
    mode.add_argument("--check", action="store_true", help="只校验牌表和卡库，不联网")
    mode.add_argument("--recount", type=Path, metavar="events.jsonl", help="从日志复算操作计时")
    mode.add_argument("--review", type=Path, nargs="+", metavar="RUN", help="从一个或多个已完赛的 md 记录目录生成复盘")
    parser.add_argument("--out", type=Path, help="复盘页面的输出路径（须为新 .html 文件）")
    args = parser.parse_args()
    if args.review and (not args.out or not args.ygopro_root):
        parser.error("--review 需要 --out 与 --ygopro-root")
    if args.out and not args.review:
        parser.error("--out 只用于 --review")
    if args.stdio and (args.check or args.recount or args.review):
        parser.error("--stdio 只能用于 --demo 或一局对战")
    bridge = JsonPolicy(sys.stdin, sys.stdout) if args.stdio else None

    def output(line):
        print(line, file=sys.stderr if bridge else sys.stdout, flush=True)

    try:
        if args.review:
            from .review import export_review
            export_review(args.ygopro_root, args.review, args.out)
            output("已生成个人复盘页面，内容包含己方手牌")
            return 0
        if args.recount:
            with args.recount.open(encoding="utf-8") as file:
                if args.clock:
                    output("指定规则离线估算，仅使用日志中已记录的决策和响应耗时")
                print_timer(recount((json.loads(line) for line in file if line.strip()), args.clock), output)
            return 0
        if args.demo:
            demo(bridge, output, args.clock or "md")
            return 0
        if args.ygopro_root is None or args.deck is None:
            parser.error("请提供 --ygopro-root 和 --deck，或先使用 --demo")
        report = run(args.ygopro_root, args.deck, args.runs, args.port, check=args.check,
                     bridge=bridge, output=output, clock_mode=args.clock or "md")
        return 1 if report.get("error") else 0
    except (OSError, ValueError, KeyError, sqlite3.Error, subprocess.TimeoutExpired) as exc:
        print(f"错误 {exc}", file=sys.stderr)
        return 1

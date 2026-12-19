"""按玩家计时，独立于 YGOPro 房间时钟。所有计算均用整数纳秒。"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

SECOND = 1_000_000_000
BUDGET_NS = 300 * SECOND
SECOND_CAP_NS = 330 * SECOND
OWN_BONUS_NS = 60 * SECOND
OPPONENT_BONUS_NS = 30 * SECOND
MODES = ("md", "paired")


class BudgetExpired(TimeoutError):
    """我方已耗尽当前可用时间。"""


@dataclass
class Window:
    start_turn: int
    end_turn: int
    before_ns: int
    available_ns: int
    increment_ns: int
    first_active_is_us: bool
    own_ns: int = 0
    opponent_ns: int = 0  # 对方回合里我方处理询问的时间
    own_requests: int = 0
    opponent_requests: int = 0
    automatic_requests: int = 0

    @property
    def added_ns(self) -> int:
        return self.available_ns - self.before_ns

    @property
    def spent_ns(self) -> int:
        return self.own_ns + self.opponent_ns

    @property
    def remaining_ns(self) -> int:
        return max(0, self.available_ns - self.spent_ns)

    def report(self) -> dict:
        return dict(start_turn=self.start_turn, end_turn=self.end_turn,
                    first_active_is_us=self.first_active_is_us, before_ns=self.before_ns,
                    increment_ns=self.increment_ns, added_ns=self.added_ns,
                    available_ns=self.available_ns, automatic_requests=self.automatic_requests,
                    own_requests=self.own_requests, opponent_requests=self.opponent_requests,
                    own_ns=self.own_ns, opponent_ns=self.opponent_ns, spent_ns=self.spent_ns,
                    remaining_ns=self.remaining_ns, overrun_ns=max(0, self.spent_ns - self.available_ns))


class TurnClock:
    """md 每回合结转与加时。paired 在每个我方回合开始时重置。"""

    def __init__(self, mode: str = "md") -> None:
        if mode not in MODES:
            raise ValueError("未知的本地计时模式")
        self.mode = mode
        self.going_first: bool | None = None
        self.cap_ns = BUDGET_NS
        self.windows: list[Window] = []
        self.own_turn: bool | None = None
        self.seat: int | None = None

    @property
    def current(self) -> Window:
        if not self.windows:
            raise ValueError("尚未收到首个回合事件")
        return self.windows[-1]

    def new_turn(self, turn: int, seat: int, active: int) -> None:
        if seat not in (0, 1) or active not in (0, 1) or self.seat not in (None, seat):
            raise ValueError("实际座位或回合玩家无效")
        if turn != (self.current.end_turn + 1 if self.windows else 1):
            raise ValueError("回合编号不连续")
        self.seat = seat
        self.own_turn = seat == active
        before = self.current.remaining_ns if self.windows else BUDGET_NS
        if not self.windows:
            self.going_first = self.own_turn
            if self.mode == "md" and not self.going_first:
                self.cap_ns = SECOND_CAP_NS
        if self.mode == "md":
            # 首个 MSG_NEW_TURN 也按进入回合处理，后攻 T1 可用 300 + 30。
            bonus = OWN_BONUS_NS if self.own_turn else OPPONENT_BONUS_NS
            available = min(self.cap_ns, before + bonus)
            self.windows.append(Window(turn, turn, before, available, bonus, self.own_turn))
        elif self.own_turn or not self.windows:
            self.windows.append(Window(turn, turn, before, BUDGET_NS, 0, self.own_turn))
        else:
            self.current.end_turn = turn

    def charge(self, duration_ns: int, *, automatic: bool = False) -> None:
        if type(duration_ns) is not int or duration_ns < 0:
            raise ValueError("操作时长必须为非负整数纳秒")
        w = self.current
        if automatic:
            if duration_ns:
                raise ValueError("自动处理不能扣时")
            w.automatic_requests += 1
        elif self.own_turn:
            w.own_ns += duration_ns
            w.own_requests += 1
        else:
            w.opponent_ns += duration_ns
            w.opponent_requests += 1

    def rules(self) -> dict:
        return dict(mode=self.mode, budget_ns=BUDGET_NS,
                    reset="own_turn_start" if self.mode == "paired" else "carry",
                    charge="response" if self.mode == "paired" else "decision",
                    own_bonus_ns=OWN_BONUS_NS if self.mode == "md" else 0,
                    opponent_bonus_ns=OPPONENT_BONUS_NS if self.mode == "md" else 0,
                    first_cap_ns=BUDGET_NS, second_cap_ns=SECOND_CAP_NS if self.mode == "md" else BUDGET_NS)

    def report(self) -> dict:
        own = sum(w.own_ns for w in self.windows)
        other = sum(w.opponent_ns for w in self.windows)
        return dict(**self.rules(), going_first=self.going_first,
                    cap_ns=self.cap_ns if self.windows else None,
                    remaining_ns=self.current.remaining_ns if self.windows else BUDGET_NS,
                    automatic_requests=sum(w.automatic_requests for w in self.windows), own_ns=own,
                    opponent_ns=other, spent_ns=own + other,
                    windows=[w.report() for w in self.windows])


def recount(events: Iterable[dict], mode: str | None = None) -> dict:
    """离线复算 events.jsonl。只用逐次耗时和回合标记，绝不以相邻包的时差代替。"""
    # 无模式字段时兼容 paired 格式，显式传入 mode 可按指定规则重新估算。
    timer = TurnClock(mode or "paired")
    last_id = 0
    for event in events:
        if event["event"] == "duel_start":
            if timer.windows:
                raise ValueError("重复开局")
            timer = TurnClock(mode or event.get("mode", "paired"))
        elif event["event"] == "turn":
            v = event["view"]
            timer.new_turn(v["turn"], v["seat"], v["active"])
        elif event["event"] in ("action", "timeout", "failed_request"):
            v = event["view"]
            if (v["turn"] != timer.current.end_turn or v["seat"] != timer.seat
                    or (v["active"] == v["seat"]) != timer.own_turn):
                raise ValueError("询问与回合标记不一致")
            if event["prompt"]["request_id"] != last_id + 1:
                raise ValueError("询问编号不连续或重复")
            last_id += 1
            if timer.mode == "paired":
                timer.charge(event["total_ns"])
            else:
                p = event["prompt"]
                automatic = p["minimum"] == p["maximum"] == len(p["actions"]) == 1
                if not automatic and "policy_ns" not in event:
                    raise ValueError("该日志未记录本次决策耗时，无法按 md 复算")
                timer.charge(0 if automatic else event["policy_ns"], automatic=automatic)
    if not timer.windows:
        raise ValueError("日志不含对局回合")
    return timer.report()

"""可替换的 Agent 接口。JSON Lines 只走标准输入输出，不另起网络监听。"""
from __future__ import annotations

from dataclasses import asdict
import json
from time import perf_counter_ns
from typing import TextIO

from .protocol import Action, Decision, Prompt, ProtocolError
from .view import PlayerView

API = "ygo-agent/1"


class JsonPolicy:
    def __init__(self, source: TextIO, target: TextIO):
        self.source = source
        self.target = target

    def emit(self, kind: str, **fields) -> None:
        packet = {"api": API, "type": kind, **fields}
        self.target.write(json.dumps(packet, ensure_ascii=False, separators=(",", ":")) + "\n")
        self.target.flush()

    def choose(self, v: PlayerView, p: Prompt) -> Decision:
        body = asdict(p)
        for i, action in enumerate(body["actions"]):
            action["id"] = i  # 只公开可选项的本次编号，不要求 Agent 计算线上的分组索引
            del action["index"]
            if action["kind"] == "position":
                action["position"] = p.actions[i].index
        remaining = max(0, v.deadline_ns - perf_counter_ns()) if v.deadline_ns is not None else None
        self.emit("prompt", view=v.snapshot(), prompt=body, remaining_ns=remaining)
        line = self.source.readline(16385)
        if not line or len(line) > 16384 or not line.endswith("\n"):
            raise ProtocolError("Agent 已退出或应答行不完整，最多 16384 个字符")
        result = json.loads(line)
        if not isinstance(result, dict) or type(result.get("request_id")) is not int:
            raise ProtocolError("Agent 需返回含整数 request_id 的 JSON 对象")
        picks = result.get("picks")
        if not isinstance(picks, list) or any(type(i) is not int for i in picks):
            raise ProtocolError("picks 必须是整数数组")
        reason = result.get("reason", "")
        if not isinstance(reason, str) or len(reason) > 256 or not all(ch.isprintable() for ch in reason):
            raise ProtocolError("reason 需为不超过 256 字的单行可显示文本")
        return Decision(result["request_id"], tuple(picks), reason)


class BasicPolicy:
    """用于验收连接的保守示例，只做低星通常召唤、战斗和必选动作。"""

    def __init__(self, cards: dict[int, dict]):
        self.cards = cards

    def choose(self, v: PlayerView, p: Prompt) -> Decision:
        def atk(a: Action) -> int:
            return self.cards.get(a.card, {}).get("atk", 0)

        options = list(enumerate(p.actions))

        def take(i: int, reason: str) -> Decision:
            return Decision(p.request_id, (i,), reason)

        if p.kind == "main":
            summons = [(atk(a), i) for i, a in options if a.kind == "summon"
                       and 1 <= self.cards.get(a.card, {}).get("level", 0) <= 4]
            if summons:
                return take(max(summons)[1], "通常召唤")
        if p.kind == "battle":
            attacks = [(atk(a), i) for i, a in options if a.kind == "attack" and atk(a) > 0]
            if attacks:
                return take(max(attacks)[1], "攻击")
        for kind, reason in (("pass", "不连锁"), ("no", "不发动可选效果"),
                             ("finish", "完成选择"), ("battle_phase", "进入战斗阶段"),
                             ("end", "结束回合"), ("main2", "进入主要阶段二")):
            for i, a in options:
                if a.kind == kind:
                    return take(i, reason)
        if p.kind in ("main", "battle"):
            raise ProtocolError("基础示例没有合适的阶段动作")
        available = [i for i, a in options if a.kind not in ("cancel", "unselect")]
        if len(available) < p.minimum:
            for i, a in options:
                if a.kind == "cancel":
                    return take(i, "取消选择")
            raise ProtocolError("基础示例无法满足本次选择")
        return Decision(p.request_id, tuple(available[:p.minimum]), "处理必选项")

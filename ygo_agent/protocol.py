"""YGOPro 0x1362 单局协议。仅为当前询问构建候选，不执行卡片规则。"""
from __future__ import annotations

from dataclasses import dataclass
from socket import socket
import struct

from .models import DeckList

VERSION = 0x1362
DECK, HAND, MONSTER, SPELL, GRAVE, REMOVED, EXTRA = 1, 2, 4, 8, 16, 32, 64


class ProtocolError(ValueError):
    pass


def frame(op: int, payload: bytes = b"") -> bytes:
    return struct.pack("<HB", len(payload) + 1, op) + payload


def receive(sock: socket) -> tuple[int, bytes]:
    def exact(size: int) -> bytes:
        buf = bytearray()
        while len(buf) < size:
            part = sock.recv(size - len(buf))
            if not part:
                raise ProtocolError("连接在收到完整结束包前关闭")
            buf.extend(part)
        return bytes(buf)

    size, = struct.unpack("<H", exact(2))
    if not size:
        raise ProtocolError("空帧")
    packet = exact(size)
    return packet[0], packet[1:]


def wide(text: str) -> bytes:
    data = text.encode("utf-16-le")
    if "\0" in text or len(data) > 38:
        raise ValueError("昵称和房间密码最多 19 个 UTF-16 码元，不能含空字符")
    return data.ljust(40, b"\0")


def login(name: str, password: str = "") -> bytes:
    return frame(0x10, wide(name)) + frame(0x12, struct.pack("<H2xI40s", VERSION, 0, wide(password)))


def pack_deck(deck: DeckList) -> bytes:
    if not 40 <= len(deck.main) <= 60 or len(deck.extra) > 15 or len(deck.side) > 15:
        raise ValueError("BO1 牌表需 40–60 张主卡，额外和副卡各至多 15 张")
    active = deck.main + deck.extra
    ids = active + deck.side
    if any(not 0 < code < 2**32 for code in ids):
        raise ValueError("无效卡密")
    return struct.pack(f"<{len(ids)+2}I", len(active), len(deck.side), *ids)


class Reader:
    def __init__(self, data: bytes):
        self.data = data
        self.pos = 0

    def read(self, fmt: str) -> tuple[int, ...]:
        spec = struct.Struct("<" + fmt)
        if self.pos + spec.size > len(self.data):
            raise ProtocolError(f"消息被截断，偏移 {self.pos}，需要 {spec.size} 字节")
        values = spec.unpack_from(self.data, self.pos)
        self.pos += spec.size
        return values

    def byte(self) -> int:
        return self.read("B")[0]

    def finish(self) -> None:
        if self.pos != len(self.data):
            raise ProtocolError(f"消息含 {len(self.data) - self.pos} 个未识别字节")


@dataclass(frozen=True)
class Action:
    kind: str
    index: int = 0     # 组内原始索引，不能用排序后的序号代替
    card: int = 0
    player: int = -1
    zone: int = 0
    slot: int = -1
    desc: int = 0
    forced: bool = False
    direct: bool = False
    flag: int = 0


@dataclass(frozen=True)
class Decision:
    request_id: int
    picks: tuple[int, ...]   # 指向本次 Prompt.actions
    reason: str


@dataclass(frozen=True)
class Prompt:
    request_id: int
    kind: str
    actions: tuple[Action, ...]
    minimum: int = 1
    maximum: int = 1
    hint: int = 0

    def encode(self, decision: Decision) -> bytes:
        picks = decision.picks
        if decision.request_id != self.request_id:
            raise ProtocolError("过期回答")
        if (any(type(i) is not int or i < 0 or i >= len(self.actions) for i in picks)
                or len(set(picks)) != len(picks)):
            raise ProtocolError("索引越界或重复")
        chosen = [self.actions[i] for i in picks]
        if any(a.kind in ("pass", "finish", "cancel") for a in chosen):
            if len(chosen) != 1:
                raise ProtocolError("取消、完成或放弃不能与选择并用")
            if self.kind == "place":
                return bytes([chosen[0].player, 0, 0])
            return struct.pack("<i", -1)
        if not self.minimum <= len(chosen) <= self.maximum:
            raise ProtocolError("选择数量不符合限制")
        if self.kind in ("cards", "toggle"):
            if len(chosen) > 63:
                raise ProtocolError("选择超出本版本响应缓冲区")
            return bytes([len(chosen), *(a.index for a in chosen)])
        if self.kind == "place":
            return b"".join(bytes([a.player, a.zone, a.slot]) for a in chosen)
        a, = chosen
        if self.kind == "main":
            value = (a.index << 16) | MAIN.index(a.kind)
        elif self.kind == "battle":
            value = (a.index << 16) | BATTLE.index(a.kind)
        else:
            value = a.index
        return struct.pack("<i", value)


MAIN = ("summon", "special", "change", "set_monster", "set_spell", "activate",
        "battle_phase", "end", "shuffle")
BATTLE = ("activate", "attack", "main2", "end")
PROMPTS = {10: "battle", 11: "main", 12: "effect", 13: "yesno", 14: "option",
           15: "cards", 16: "chain", 18: "place", 19: "position", 26: "toggle"}


def parse_prompt(data: bytes, seat: int, request_id: int, hint: int = 0) -> Prompt:
    r = Reader(data)
    op, player = r.read("BB")
    if op not in PROMPTS or player != seat or seat not in (0, 1):
        raise ProtocolError(f"不支持的询问或询问发给了另一方，消息 {op}，座位 {player}")
    actions: list[Action] = []
    low = high = 1

    def card(kind: str, i: int) -> Action:
        flag, forced = r.read("BB") if op == 16 else (0, 0)
        code, owner, zone, slot = r.read("IBBB")
        if op in (12, 15, 16, 26):
            r.byte()  # position / overlay sequence
        desc = r.read("I")[0] if kind in ("activate", "chain", "yes") else 0
        direct = bool(r.byte()) if kind == "attack" else False
        # 只保留提示中的可见信息，绝不将牌库序号当作观测。
        if zone == DECK:
            slot = -1
        if owner != seat and zone in (DECK, HAND, EXTRA):
            code, slot = 0, -1
        return Action(kind, i, code & 0x7fffffff, owner, zone, slot, desc, bool(forced), direct, flag)

    if op in (10, 11):
        groups, flags = (MAIN[:6], MAIN[6:]) if op == 11 else (BATTLE[:2], BATTLE[2:])
        for kind in groups:
            actions.extend(card(kind, i) for i in range(r.byte()))
        for kind in flags:
            if r.byte():
                actions.append(Action(kind))
    elif op in (12, 13):
        yes = card("yes", 1) if op == 12 else Action("yes", 1, desc=r.read("I")[0])
        actions.extend((yes, Action("no")))
    elif op == 14:
        actions.extend(Action("option", i, desc=r.read("I")[0]) for i in range(r.byte()))
    elif op == 15:
        cancel, low, high, n = r.read("BBBB")
        actions.extend(card("select", i) for i in range(n))
        if cancel:
            actions.append(Action("cancel"))
        if low > high or (low > n and not cancel):
            raise ProtocolError("选择数量不可满足")
    elif op == 16:
        n, _, _, _ = r.read("BBII")
        options = [card("chain", i) for i in range(n)]
        required = [a for a in options if a.forced]
        actions = required or options + [Action("pass")]
    elif op == 18:
        count, blocked = r.read("BI")
        low = high = max(1, count)
        for side in range(2):
            for zone, offset, slots in ((MONSTER, 0, 7), (SPELL, 8, 8)):
                for slot in range(slots):
                    if not blocked & (1 << (16 * side + offset + slot)):
                        actions.append(Action("place", player=seat ^ side, zone=zone, slot=slot))
        if not count:
            actions.append(Action("cancel", player=seat))
        if count > len(actions):
            raise ProtocolError("没有足够的合法区域")
    elif op == 19:
        code, mask = r.read("IB")
        actions.extend(Action("position", pos, code, seat) for pos in (1, 4, 8, 2) if pos & mask)
    elif op == 26:
        finish, cancel, _, _, n = r.read("BBBBB")
        actions.extend(card("select", i) for i in range(n))
        actions.extend(card("unselect", n + i) for i in range(r.byte()))
        if finish or cancel:
            actions.append(Action("finish" if finish else "cancel"))
    r.finish()
    if not actions and low:
        raise ProtocolError(f"消息 {op} 没有可用动作")
    return Prompt(request_id, PROMPTS[op], tuple(actions), low, high, hint)

"""仅从当前玩家收到的事件维护当前支持的局面信息。"""
from __future__ import annotations

from dataclasses import dataclass, field

from .protocol import MONSTER, HAND, SPELL, ProtocolError, Reader


@dataclass
class PlayerView:
    seat: int = -1
    turn: int = 0
    active: int = -1
    phase: int = 0
    lp: list[int] = field(default_factory=lambda: [0, 0])
    hand: list[int] = field(default_factory=list)
    monsters: dict[tuple[int, int], tuple[int, int]] = field(default_factory=dict)
    spells: dict[tuple[int, int], tuple[int, int]] = field(default_factory=dict)
    chain: list[tuple[int, int, int]] = field(default_factory=list)
    hint: int = 0
    last_effect: int = 0
    clock: int | None = None  # 房间报告的秒数。与本地预算分开。
    deadline_ns: int | None = None  # 仅策略副本有值，使用 perf_counter_ns 同一时基。
    winner: int | None = None
    win_reason: int | None = None

    def snapshot(self) -> dict:
        return dict(seat=self.seat, turn=self.turn, active=self.active, phase=self.phase,
                    lp=self.lp.copy(), hand=self.hand.copy(), clock_s=self.clock,
                    chain=[dict(player=p, card=c, desc=d) for p, c, d in self.chain],
                    spells=[dict(player=p, slot=s, card=c, position=pos)
                            for (p, s), (c, pos) in sorted(self.spells.items())],
                    monsters=[dict(player=p, slot=s, card=c, position=pos)
                              for (p, s), (c, pos) in sorted(self.monsters.items())])

    def field(self, player: int) -> list[int]:
        return [code for (owner, _), (code, _) in self.monsters.items() if owner == player]

    def _place(self, player: int, zone: int, slot: int, code: int, pos: int) -> None:
        if player != self.seat and not pos & 5:
            code = 0
        board = self.monsters if zone == MONSTER else self.spells
        board[player, slot] = code & 0x7fffffff, pos

    def observe(self, data: bytes) -> str | None:
        r = Reader(data)
        op = r.byte()
        if op == 1:
            raise ProtocolError("核心拒绝了上条回答 (MSG_RETRY)，停止本局")
        if op == 4:
            player, _, lp0, lp1, *_ = r.read("BBiiHHHH")
            if player not in (0, 1) or self.seat != -1:
                raise ProtocolError("没有玩家席位或重复开局")
            self.seat = player  # 选择先后攻后可能与大厅席位不同
            self.lp = [lp0, lp1]
            return "start"
        if op == 5:
            self.winner, self.win_reason = r.read("BB")
            return "win"
        if op == 2:
            kind, player, value = r.read("BBI")
            if kind == 3 and player == self.seat:
                self.hint = value
        elif op == 40:
            self.turn += 1
            self.active = r.byte()
            self.hint = self.last_effect = self.phase = 0
            self.clock = None
            return "turn"
        elif op == 41:
            self.phase, = r.read("H")
        elif op in (90, 33):  # draw, shuffle hand
            player, count = r.read("BB")
            if player == self.seat:
                codes = [code & 0x7fffffff for code in r.read(f"{count}I")]
                if op == 90:
                    self.hand.extend(codes)
                else:
                    self.hand = codes
                return "hand"
        elif op == 50:  # move
            code, p, loc, slot, _, q, dest, new_slot, pos, _ = r.read("I8BI")
            code &= 0x7fffffff
            if loc == HAND and p == self.seat:
                if slot < len(self.hand):
                    old = self.hand.pop(slot)
                    if not code and q == self.seat:
                        code = old
            elif loc == MONSTER:
                self.monsters.pop((p, slot), None)
            elif loc == SPELL:
                self.spells.pop((p, slot), None)
            if dest == HAND and q == self.seat:
                self.hand.insert(new_slot, code)
            elif dest in (MONSTER, SPELL):
                self._place(q, dest, new_slot, code, pos)
        elif op == 53:  # position change
            code, player, loc, slot, _, pos = r.read("I5B")
            if loc in (MONSTER, SPELL):
                self._place(player, loc, slot, code, pos)
        elif op == 70:  # chaining
            code, _, _, _, _, player, _, _, desc, _ = r.read("I7BIB")
            self.chain.append((player, code & 0x7fffffff, desc))
            self.last_effect = code & 0x7fffffff if player == self.seat else 0
        elif op == 74:  # chain end
            self.chain.clear()
            self.last_effect = 0
        elif op in (91, 92, 94, 100):
            player, value = r.read("BI")
            if player not in (0, 1):
                raise ProtocolError("LP 更新的座位非法")
            if op == 94:
                self.lp[player] = value
            elif op == 92:
                self.lp[player] += value
            else:
                self.lp[player] = max(0, self.lp[player] - value)
            return "lp"
        elif op in range(10, 30) or op in (132, 140, 141, 142, 143, 144):
            raise ProtocolError(f"未支持的核心询问 MSG={op}")
        # 其他通知（例如动画、区域的全量查询）不转发给策略或日志。
        return None

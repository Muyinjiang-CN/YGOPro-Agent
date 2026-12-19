from __future__ import annotations

import io
import json
from pathlib import Path
import sqlite3
import struct
import tempfile
import unittest

from ygo_agent.app import demo, load_assets
from ygo_agent.bridge import BasicPolicy, JsonPolicy
from ygo_agent.client import Session, save_run
from ygo_agent.clock import BUDGET_NS, SECOND, BudgetExpired, TurnClock, recount
from ygo_agent.protocol import (
    DECK, HAND, MONSTER, VERSION, Decision, ProtocolError, frame, login, pack_deck,
    parse_prompt, receive,
)
from ygo_agent.review import export_review, render_match
from ygo_agent.view import PlayerView
from ygo_agent.models import DeckList


def game(op: int, data: bytes = b"") -> bytes:
    return frame(1, bytes([op]) + data)


def opening(seat: int = 1, limit: int = 0) -> bytes:
    # 大厅里始终是 0。猜拳后可能换边，计时和座位判断必须用 MSG_START。
    info = struct.pack("<IBBBBB3xiBBH", 0, 5, 0, 5, 0, 0, 8000, 5, 1, limit)
    start = struct.pack("<BBiiHHHH", seat, 5, 8000, 8000, 40, 15, 40, 0)
    return frame(0x12, info) + frame(0x13, b"\0") + frame(0x15) + game(4, start)


def turn(player: int) -> bytes:
    return game(40, bytes([player]))


def chain(player: int) -> bytes:
    return game(16, bytes([player]) + bytes(10))


def yesno(player: int) -> bytes:
    return game(13, struct.pack("<BI", player, 30))


def effect(code: int, zone: int, desc: int = 221) -> bytes:
    return struct.pack("<BBI4BI", 12, 1, code, 1, zone, 0, 1, desc)


class ScriptedRoom:
    """只在内存中交付测试包，主动拆帧；不创建网络监听。"""
    def __init__(self, stream: bytes, send_ns: int = 0):
        self.stream = io.BytesIO(stream)
        self.writes = []
        self.timeout = None
        self.ns = SECOND
        self.send_ns = send_ns

    def now(self):
        return self.ns

    def recv(self, n):
        self.ns += 10 * SECOND  # 虚拟等待，可累计远超 300 秒
        return self.stream.read(min(n, 2))

    def sendall(self, packet):
        self.writes.append(packet)
        self.ns += self.send_ns

    def gettimeout(self):
        return self.timeout

    def settimeout(self, value):
        self.timeout = value


class DelayedPolicy:
    def __init__(self, room, seconds):
        self.room = room
        self.seconds = iter(seconds)
        self.deadlines = []

    def choose(self, v, p):
        self.deadlines.append(v.deadline_ns - self.room.now())
        self.room.ns += next(self.seconds) * SECOND
        return Decision(p.request_id, (0,), "测试响应")


def setup(stream, times, send_ns=0, *, mode="paired"):
    room = ScriptedRoom(stream, send_ns)
    policy = DelayedPolicy(room, times)
    trace = io.StringIO()
    session = Session(b"test", policy, trace, {}, output=lambda s: None, now=room.now, clock_mode=mode)
    return session, room, policy


def events(session):
    return [json.loads(line) for line in session.trace.getvalue().splitlines()]


class DecisionClockTests(unittest.TestCase):
    def test_first_carries_time_through_other_turn_and_caps_credits(self):
        timer = TurnClock()
        self.assertEqual(timer.report()["remaining_ns"], BUDGET_NS)
        for turn_id, used in enumerate((230, 20, 5, 0, 0, 0, 0), start=1):
            timer.new_turn(turn_id, 1, turn_id % 2)
            timer.charge(used * SECOND)
        self.assertTrue(timer.going_first)
        self.assertEqual([w.available_ns // SECOND for w in timer.windows], [300, 100, 140, 165, 225, 255, 300])
        self.assertEqual([w.added_ns // SECOND for w in timer.windows], [0, 30, 60, 30, 60, 30, 45])
        self.assertEqual(timer.current.increment_ns, 60 * SECOND)

    def test_second_real_chain_choice_waits_transport_and_room_clock(self):
        # T1 对方回合交手坑。中间的洗牌、召唤、分片等待和慢发送均不计费。
        chain_choice = struct.pack("<BBBII", 1, 1, 0, 0, 0) + struct.pack("<BBI4BI", 0, 0, 101, 1, HAND, 2, 0, 10)
        stream = (opening(1, 180) + turn(0) + frame(0x18, struct.pack("<BxH", 1, 25))
                  + game(16, chain_choice) + game(32, b"\1") + game(33, b"\1\0") + game(60) + game(61)
                  + turn(1) + yesno(1) + turn(0) + chain(1) + yesno(1) + turn(1)
                  + game(5, b"\1\1") + frame(0x16))
        s, room, policy = setup(stream, [100, 25, 7], 12 * SECOND, mode="md")
        updates = []
        s.on_clock = lambda left, until: updates.append((left, until))
        s.play(room)
        self.assertFalse(s.timer.going_first)
        self.assertEqual(s.summary()["result"], "win")
        self.assertEqual(s.clock_acks, 1)
        self.assertIn(frame(0x15), room.writes)
        self.assertEqual([d // SECOND for d in policy.deadlines], [330, 290, 295])
        self.assertEqual([left // SECOND for left, until in updates if until], [330, 290, 295])
        self.assertEqual(updates[-1], (330 * SECOND, None))
        self.assertEqual([w.added_ns // SECOND for w in s.timer.windows], [30, 60, 30, 42])
        self.assertEqual(s.summary()["response"]["total_ms"], 180000)
        self.assertEqual(s.summary()["policy"]["count"], 3)
        self.assertEqual(s.summary()["timer"]["spent_ns"], 132 * SECOND)
        self.assertEqual(s.summary()["timer"]["opponent_ns"], 107 * SECOND)
        self.assertEqual(s.summary()["timer"]["automatic_requests"], 1)
        self.assertEqual(s.summary()["timer"], recount(events(s)))

    def test_no_choice_no_policy_and_no_debit(self):
        stream = opening() + turn(0) + chain(1) + game(5, b"\0\1") + frame(0x16)
        s, room, policy = setup(stream, [], 400 * SECOND, mode="md")
        s.play(room)
        self.assertFalse(policy.deadlines)
        self.assertEqual(s.timer.current.remaining_ns, 330 * SECOND)
        self.assertEqual(s.timer.current.automatic_requests, 1)
        self.assertEqual(room.writes[-1], frame(1, b"\xff" * 4))

    def test_send_time_does_not_expire_a_timely_decision(self):
        stream = opening(0) + turn(0) + yesno(0) + game(5, b"\0\1") + frame(0x16)
        s, room, _ = setup(stream, [299], 5 * SECOND, mode="md")
        s.play(room)
        self.assertEqual(s.timer.current.remaining_ns, SECOND)
        self.assertEqual(s.summary()["result"], "win")

    def test_deadline_on_opponent_turn_blocks_late_and_exactly_expired_answers(self):
        for delay in (40, 41):
            s, room, _ = setup(opening(0) + turn(0) + yesno(0) + turn(1) + yesno(0),
                               [290, delay], mode="md")
            with self.assertRaises(BudgetExpired):
                s.play(room)
            self.assertEqual(len(room.writes), 3)
            self.assertEqual(s.summary()["result"], "local_timeout")
            self.assertEqual(s.timer.current.remaining_ns, 0)
            self.assertFalse(events(s)[-1]["send_completed"])
            self.assertEqual(s.timer.report(), recount(events(s)))

    def test_legacy_trace_recount_preserves_old_charge_unless_overridden(self):
        stream = opening() + turn(0) + chain(1) + yesno(1) + game(5, b"\0\1") + frame(0x16)
        s, room, _ = setup(stream, [20, 30], SECOND)
        s.play(room)
        records = events(s)
        for record in records:
            record.pop("mode", None)
        self.assertEqual(recount(records)["spent_ns"], 52 * SECOND)
        self.assertEqual(recount(records, "md")["spent_ns"], 30 * SECOND)
        with self.assertRaises(ValueError):
            TurnClock("unknown")


class AssetTests(unittest.TestCase):
    def test_load_deck_and_readonly_catalog(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = sqlite3.connect(root / "cards.cdb")
            try:
                db.execute("CREATE TABLE datas (id, atk, def, level, type)")
                db.execute("CREATE TABLE texts (id, name, desc)")
                for code in range(1, 42):
                    db.execute("INSERT INTO datas VALUES (?, 1000, 800, 4, 17)", (code,))
                    db.execute("INSERT INTO texts VALUES (?, 'Sample', 'Description')", (code,))
                db.commit()
            finally:
                db.close()
            deck = root / "sample.ydk"
            deck.write_text("#main\n" + "\n".join(map(str, range(1, 41))) +
                            "\n#extra\n41\n!side\n", encoding="utf8")
            before = (root / "cards.cdb").read_bytes()
            assets = load_assets(root, deck)
            self.assertEqual(assets.counts, (40, 1, 0))
            self.assertEqual(assets.cards[10]["text"], "Description")
            self.assertEqual(assets.cards[10]["atk"], 1000)
            self.assertEqual((root / "cards.cdb").read_bytes(), before)
            deck.write_text(deck.read_text("utf8") + "111111\n", encoding="utf8")
            with self.assertRaises(ValueError):
                load_assets(root, deck)

    def test_missing_catalog_never_creates_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            deck = Path(tmp) / "sample.ydk"
            deck.write_text("#main\n" + "1\n" * 40, encoding="utf8")
            with self.assertRaises(FileNotFoundError):
                load_assets(Path(tmp), deck)
            self.assertFalse((Path(tmp) / "cards.cdb").exists())


class ReviewTests(unittest.TestCase):
    def test_review_export_is_local_and_never_overwrites(self):
        stream = opening() + turn(0) + chain(1) + yesno(1) + game(5, b"\1\1") + frame(0x16)
        session, room, _ = setup(stream, [1], mode="md")
        session.play(room)
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            root = folder / "game"
            root.mkdir()
            (root / "cards.cdb").touch()
            save_run(folder, session, "test", None)
            (folder / "events.jsonl").write_text(session.trace.getvalue(), encoding="utf8")
            target = folder / "review.html"
            export_review(root, [folder], target)
            self.assertIn("后攻 · 获胜", target.read_text("utf8"))
            self.assertNotIn(tmp, target.read_text("utf8"))
            with self.assertRaises(FileExistsError):
                export_review(root, [folder], target)
            with self.assertRaises(ValueError):
                export_review(root, [folder], root / "report.html")

    def test_decisions_and_automatic_requests_render_separately_and_escape_text(self):
        stream = opening() + turn(0) + chain(1) + yesno(1) + game(5, b"\1\1") + frame(0x16)
        s, room, _ = setup(stream, [3], mode="md")
        s.play(room)
        items = events(s)
        action = next(e for e in items if e["event"] == "action")
        action["decision"]["reason"] = "<script>bad()</script>"
        html = render_match(s.summary(), items, str, 1)
        self.assertIn("后攻 · 获胜", html)
        self.assertIn('data-cap="330"', html)
        self.assertIn('data-bonus="30"', html)
        self.assertIn('data-kind="auto" data-cost="0"', html)
        self.assertIn('data-kind="yesno" data-cost="3000000000"', html)
        self.assertIn("&lt;script&gt;", html)
        self.assertNotIn("<script>", html)

    def test_wrong_mode_or_mismatched_summary_is_rejected(self):
        for mode in ("md", "paired"):
            s, room, _ = setup(opening() + turn(0) + yesno(1) + game(5, b"\0\1") + frame(0x16),
                               [1], mode=mode)
            s.play(room)
            summary = s.summary()
            if mode == "md":
                summary["timer"]["spent_ns"] = 0
            with self.assertRaises(ValueError):
                render_match(summary, events(s), str, 1)


class ClockTests(unittest.TestCase):
    def test_first_shares_budget_with_opponent_and_resets_on_own_start(self):
        timer = TurnClock("paired")
        timer.new_turn(1, 0, 0)
        timer.charge(230 * SECOND)
        timer.new_turn(2, 0, 1)
        timer.charge(50 * SECOND)
        self.assertEqual(timer.current.remaining_ns, 20 * SECOND)
        timer.new_turn(3, 0, 0)
        self.assertEqual(timer.current.remaining_ns, BUDGET_NS)
        self.assertEqual(len(timer.windows), 2)

    def test_second_with_seat_swap_chains_and_waits(self):
        stream = opening() + b"".join(turn(p) + chain(1) for p in (0, 1, 0, 1))
        session, room, policy = setup(stream + game(5, b"\1\1") + frame(0x16), [70, 250, 49, 3])
        session.play(room)
        report = session.summary()
        self.assertEqual(report["result"], "win")
        self.assertEqual(report["seat"], 1)
        self.assertGreater(report["elapsed_s"], 300)
        self.assertEqual(policy.deadlines, [BUDGET_NS, BUDGET_NS, 50 * SECOND, BUDGET_NS])
        timer = report["timer"]
        self.assertEqual([(w["start_turn"], w["end_turn"], w["remaining_ns"] // SECOND)
                          for w in timer["windows"]], [(1, 1, 230), (2, 3, 1), (4, 4, 297)])
        self.assertEqual(timer["own_ns"], 253 * SECOND)
        self.assertEqual(timer["opponent_ns"], 119 * SECOND)
        self.assertEqual(timer, recount(events(session)))
        self.assertEqual(room.writes.count(frame(1, b"\xff" * 4)), 4)
        with tempfile.TemporaryDirectory() as tmp:
            save_run(Path(tmp), session, "test", None)
            self.assertEqual(json.loads((Path(tmp) / "summary.json").read_text("utf-8"))["timer"], timer)

    def test_real_chain_choice_during_opponents_turn_counts(self):
        # 我方先攻出牌用掉 287 秒，然后在对面回合用 12 秒发动连锁。
        prompt = struct.pack("<BBBII", 0, 1, 0, 0, 0) + struct.pack("<BBI4BI", 0, 0, 123, 0, HAND, 2, 0, 10)
        stream = opening(0) + turn(0) + game(13, struct.pack("<BI", 0, 30)) + turn(1) + game(16, prompt)
        s, room, policy = setup(stream + game(5, b"\0\1") + frame(0x16), [287, 12])
        s.play(room)
        self.assertEqual(policy.deadlines, [BUDGET_NS, 13 * SECOND])
        self.assertEqual(s.timer.current.remaining_ns, SECOND)
        self.assertEqual(room.writes[-1], frame(1, bytes(4)))

    def test_room_clock_ack_is_independent_of_local_clock(self):
        own = frame(0x18, struct.pack("<BxH", 1, 25))
        enemy = frame(0x18, struct.pack("<BxH", 0, 80))
        stream = opening(1, 180) + turn(1) + own + chain(1) + turn(0) + enemy + own + chain(1)
        s, room, policy = setup(stream + game(5, b"\0\1") + frame(0x16), [20, 6])
        s.play(room)
        self.assertEqual(s.clock_acks, 2)
        self.assertEqual(room.writes[-4:], [frame(0x15), frame(1, b"\xff" * 4)] * 2)
        self.assertEqual(policy.deadlines, [BUDGET_NS, 280 * SECOND])
        self.assertEqual(s.timer.current.remaining_ns, 274 * SECOND)
        self.assertEqual(s.view.clock, 25)
        self.assertEqual(s.summary()["result"], "loss")

    def test_overspending_during_opponent_turn_drops_late_answer(self):
        s, room, _ = setup(opening(0) + turn(0) + chain(0) + turn(1) + chain(0), [280, 21])
        with self.assertRaises(BudgetExpired):
            s.play(room)
        self.assertEqual(s.summary()["result"], "local_timeout")
        self.assertEqual(room.writes.count(frame(1, b"\xff" * 4)), 1)
        self.assertEqual(s.timer.current.remaining_ns, 0)
        self.assertEqual(s.timer.current.report()["overrun_ns"], SECOND)
        self.assertEqual(recount(events(s)), s.timer.report())
        self.assertFalse(events(s)[-1]["send_completed"])

    def test_socket_time_is_charged_and_post_send_overrun_is_explicit(self):
        s, room, _ = setup(opening(1) + turn(0) + chain(1), [299], 2 * SECOND)
        with self.assertRaises(BudgetExpired):
            s.play(room)
        self.assertEqual(s.timer.current.opponent_ns, 301 * SECOND)
        self.assertTrue(events(s)[-1]["send_completed"])

    def test_zero_remaining_cannot_start_another_choice(self):
        s, room, policy = setup(opening(0) + turn(0) + chain(0) + turn(1) + chain(0), [299], SECOND)
        with self.assertRaises(BudgetExpired):
            s.play(room)
        self.assertEqual(policy.deadlines, [BUDGET_NS])
        self.assertEqual(s.timer.current.remaining_ns, 0)

    def test_bad_timestamps_and_malformed_trace_do_not_generate_credit(self):
        timer = TurnClock()
        with self.assertRaises(ValueError):
            timer.new_turn(2, 0, 0)
        timer.new_turn(1, 1, 0)
        with self.assertRaises(ValueError):
            timer.charge(-1)
        with self.assertRaises(ValueError):
            timer.new_turn(2, 0, 0)
        with self.assertRaises(ValueError):
            recount([])


class ProtocolTests(unittest.TestCase):
    def test_login_and_combined_main_and_extra(self):
        packed = login("YGOAgent")
        self.assertEqual(len(packed), 43 + 51)
        self.assertEqual(struct.unpack_from("<H", packed, 46)[0], VERSION)
        deck = DeckList("d", tuple(range(1, 41)), tuple(range(41, 56)))
        self.assertEqual(struct.unpack("<57I", pack_deck(deck)), (55, 0, *range(1, 56)))
        alternate = pack_deck(DeckList("d", deck.main, (), (1,)))
        self.assertEqual(struct.unpack_from("<II", alternate), (40, 1))
        with self.assertRaises(ValueError):
            pack_deck(DeckList("d", deck.main, deck.extra, (1,) * 16))

    def test_malformed_frame_or_wrong_player(self):
        for blob in (b"\0\0", b"\3\0\1"):
            with self.assertRaises(ProtocolError):
                receive(ScriptedRoom(blob))
        with self.assertRaises(ProtocolError):
            parse_prompt(effect(123, MONSTER), 0, 1)
        with self.assertRaises(ProtocolError):
            parse_prompt(effect(123, MONSTER)[:-1], 1, 1)
        with self.assertRaises(ProtocolError):
            parse_prompt(effect(123, MONSTER) + b"\0", 1, 1)

    def test_spectator_never_submits_deck(self):
        room = ScriptedRoom(frame(0x12, bytes(20)) + frame(0x13, b"\x07"))
        s = Session(b"test", BasicPolicy({}), io.StringIO(), {})
        with self.assertRaisesRegex(ProtocolError, "席已满"):
            s.play(room)
        self.assertEqual(room.writes, [login("YGOAgent")])

    def test_prompt_masks_and_cardinality(self):
        raw = bytes([15, 1, 1, 2, 2, 2]) + struct.pack("<I4B", 71, 0, HAND, 3, 1)
        raw += struct.pack("<I4B", 72, 1, DECK, 13, 1)
        p = parse_prompt(raw, 1, 10)
        self.assertEqual([(a.card, a.slot) for a in p.actions[:2]], [(0, -1), (72, -1)])
        self.assertEqual(p.encode(Decision(10, (1, 0), "")), b"\2\1\0")
        for picks in ((0,), (0, 0), (0, 2), (-1, 1), (1, 3)):
            with self.assertRaises(ProtocolError):
                p.encode(Decision(10, picks, ""))
        with self.assertRaises(ProtocolError):
            p.encode(Decision(9, (0, 1), ""))

    def test_visibility(self):
        v = PlayerView(seat=1)
        v.observe(struct.pack("<BBBI", 90, 0, 1, 777))
        v.observe(struct.pack("<BI8BI", 50, 777, 0, HAND, 0, 0, 0, MONSTER, 2, 8, 0))
        self.assertEqual(v.hand, [])
        self.assertEqual(v.field(0), [0])
        self.assertNotIn("777", json.dumps(v.snapshot()))
        v.observe(struct.pack("<BI5B", 53, 777, 0, MONSTER, 2, 8, 4))
        self.assertEqual(v.field(0), [777])

    def test_mandatory_chain_keeps_original_index(self):
        raw = struct.pack("<BBBBII", 16, 1, 2, 0, 0, 0)
        raw += b"".join(struct.pack("<BBI4BI", 0, forced, 42, 1, MONSTER, 0, 1, 10)
                        for forced in (0, 1))
        p = parse_prompt(raw, 1, 91)
        self.assertEqual(len(p.actions), 1)
        self.assertEqual(p.encode(Decision(91, (0,), "")), struct.pack("<i", 1))

    def test_fusion_toggle_and_place(self):
        raw = bytes([26, 1, 1, 0, 1, 2, 1]) + struct.pack("<I4B", 123, 1, HAND, 0, 0) + b"\0"
        p = parse_prompt(raw, 1, 1)
        self.assertEqual(p.encode(Decision(1, (1,), "")), b"\xff" * 4)
        p = parse_prompt(struct.pack("<BBBI", 18, 1, 1, 0xffffffff ^ 4), 1, 2)
        self.assertEqual(p.encode(Decision(2, (0,), "")), b"\1\4\2")


class AgentInterfaceTests(unittest.TestCase):
    def test_demo_is_a_complete_json_lines_exchange(self):
        out = io.StringIO()
        demo(JsonPolicy(io.StringIO('{"request_id":1,"picks":[1]}\n'), out), lambda s: None)
        hello, request, end = map(json.loads, out.getvalue().splitlines())
        self.assertEqual(hello["api"], "ygo-agent/1")
        self.assertEqual([a["id"] for a in request["prompt"]["actions"]], [0, 1])
        self.assertEqual(hello["budget_ns"], BUDGET_NS)
        self.assertEqual(hello["mode"], "md")
        self.assertTrue(BUDGET_NS < request["remaining_ns"] <= 330 * SECOND)
        self.assertEqual(end["result"], "demo_ok")

    def test_stale_or_invalid_decision_cannot_send_a_game_response(self):
        for line in ('{"request_id":2,"picks":[0]}', '{"request_id":1,"picks":[true]}',
                     '{"request_id":1,"picks":[99]}', '{"request_id":1,"picks":[0,0]}', '{}'):
            room = ScriptedRoom(opening(1) + turn(0) + yesno(1))
            policy = JsonPolicy(io.StringIO(line + "\n"), io.StringIO())
            s = Session(b"test", policy, io.StringIO(), {}, lambda s: None)
            with self.assertRaises(ProtocolError):
                s.play(room)
            self.assertEqual(len(room.writes), 2)  # 登录、牌表与准备
            self.assertEqual(s.summary()["result"], "incomplete")

    def test_external_agent_can_answer_in_both_turns(self):
        room = ScriptedRoom(opening(0) + turn(0) + yesno(0) + turn(1) + chain(0) + yesno(0)
                            + game(5, b"\0\1") + frame(0x16))
        policy = JsonPolicy(io.StringIO('{"request_id":1,"picks":[0]}\n{"request_id":3,"picks":[0]}\n'),
                            io.StringIO())
        s = Session(b"test", policy, io.StringIO(), {}, lambda s: None)
        s.play(room)
        self.assertEqual(s.timer.windows[0].own_requests, 1)
        self.assertEqual(s.timer.current.opponent_requests, 1)
        self.assertEqual(len(s.timer.windows), 2)
        self.assertEqual(s.timer.current.automatic_requests, 1)
        self.assertEqual(s.summary()["result"], "win")

    def test_public_chain_and_hidden_backrow(self):
        v = PlayerView(seat=1)
        v.observe(struct.pack("<BI8BI", 50, 777, 0, HAND, 0, 0, 0, 8, 1, 8, 0))
        self.assertEqual(v.snapshot()["spells"][0]["card"], 0)
        v.observe(struct.pack("<BI7BIB", 70, 777, 0, 8, 1, 1, 0, 8, 1, 123, 1))
        self.assertEqual(v.snapshot()["chain"], [{"player": 0, "card": 777, "desc": 123}])
        v.observe(bytes([74]))
        self.assertEqual(v.snapshot()["chain"], [])

    def test_basic_policy_picks_higher_attack_from_real_group_indices(self):
        raw = bytes([11, 1, 2]) + struct.pack("<I3BI3B", 21, 1, HAND, 2, 22, 1, HAND, 4)
        p = parse_prompt(raw + bytes([0, 0, 0, 0, 0, 0, 1, 0]), 1, 2)
        policy = BasicPolicy({21: {"level": 3, "atk": 100}, 22: {"level": 4, "atk": 1900}})
        self.assertEqual(p.encode(policy.choose(PlayerView(seat=1), p)), struct.pack("<i", 1 << 16))

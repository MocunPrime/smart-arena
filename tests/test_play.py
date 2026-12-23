"""线上对弈测试：对局码 / 房间 / 走子 / 认输 / 人机 / HTTP 接口。"""
import json
import os
import sys
import threading
import unittest
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import arena.venue.server as venue_server  # noqa: E402
from arena.model import Color, GameType, Verdict  # noqa: E402
from arena.referee import TimeControl  # noqa: E402
from arena.play import PlayError, RoomManager, make_code, parse_color  # noqa: E402
from arena.play.room import ALPHABET  # noqa: E402
from arena.tournament import Tournament  # noqa: E402
from arena.venue.server import VenueServer  # noqa: E402

BLACK, WHITE = Color.BLACK, Color.WHITE


class CodeTest(unittest.TestCase):
    def test_make_code_format_and_dedupe(self):
        taken = {"AAAA"}
        for _ in range(200):
            code = make_code(taken)
            self.assertEqual(len(code), 4)
            self.assertTrue(set(code) <= set(ALPHABET))
            for bad in ("I", "O", "0", "1"):
                self.assertNotIn(bad, code)
            self.assertNotIn(code, taken)
            taken.add(code)

    def test_parse_color(self):
        self.assertIs(parse_color("black"), BLACK)
        self.assertIs(parse_color("B"), BLACK)
        self.assertIs(parse_color("白"), WHITE)
        self.assertIs(parse_color("执黑"), BLACK)
        self.assertIsNone(parse_color("紫"))


class RoomTest(unittest.TestCase):
    def setUp(self):
        self.t = Tournament()
        self.mgr = RoomManager(self.t)

    def test_create_join_and_full(self):
        room, seat = self.mgr.create(GameType.GO, size=9, host_name="甲")
        self.assertIs(seat.color, BLACK)
        self.assertFalse(room.is_full)
        self.assertEqual(room.status, "waiting")
        room2, seat2 = self.mgr.join(room.code, "乙", "WHITE")
        self.assertIs(seat2.color, WHITE)
        self.assertTrue(room.is_full)
        with self.assertRaises(PlayError):
            self.mgr.join(room.code, "丙")

    def test_join_duplicate_color(self):
        room, _ = self.mgr.create(GameType.GO, size=9, host_color=BLACK)
        with self.assertRaises(PlayError):
            self.mgr.join(room.code, "乙", "BLACK")

    def test_view_never_leaks_token(self):
        room, seat = self.mgr.create(GameType.GO, size=9)
        v = self.mgr.view(room, seat.token)
        self.assertNotIn(seat.token, json.dumps(v))
        self.assertIsNone(v["seat_tokens"])
        self.assertTrue(v["viewer"]["seated"])
        self.assertTrue(v["can_move"])            # 黑先，房主执黑
        self.assertFalse(self.mgr.view(room, None)["viewer"]["seated"])

    def test_illegal_moves(self):
        room, seat = self.mgr.create(GameType.GOMOKU, size=15)
        with self.assertRaises(PlayError):
            self.mgr.move(room.code, seat.token, 99, 99)        # 越界
        with self.assertRaises(PlayError):
            self.mgr.move(room.code, "not-a-token", 3, 3)       # 未落座
        self.mgr.move(room.code, seat.token, 7, 7)
        self.assertIs(room.referee.rules.get(7, 7), BLACK)
        with self.assertRaises(PlayError):                      # 同点重复
            self.mgr.move(room.code, seat.token, 7, 7)

    def test_go_occupied_point_and_wrong_turn(self):
        room, seat = self.mgr.create(GameType.GO, size=9)
        _, ws = self.mgr.join(room.code, "乙", "WHITE")
        self.mgr.move(room.code, seat.token, 4, 4)
        with self.assertRaises(PlayError):                      # 白方轮到，黑方再走
            self.mgr.move(room.code, seat.token, 2, 2)
        with self.assertRaises(PlayError):                      # 已有子
            self.mgr.move(room.code, ws.token, 4, 4)

    def test_pass_and_summary(self):
        room, seat = self.mgr.create(GameType.GO, size=9, mode="pvp")
        _, ws = self.mgr.join(room.code, "乙", "WHITE")
        self.mgr.pass_turn(room.code, seat.token)
        self.mgr.pass_turn(room.code, ws.token)                 # 白也停一手 -> 终局
        self.assertTrue(room.game_over)
        self.assertEqual(room.referee.summary()["first_pass"], "BLACK")

    def test_resign(self):
        room, seat = self.mgr.create(GameType.GO, size=9)
        res = self.mgr.resign(room.code, seat.token)
        self.assertTrue(room.game_over)
        self.assertEqual(room.referee.summary()["resigned"], "BLACK")
        self.assertIs(room.referee.verdict(), Verdict.WHITE_WIN)
        self.assertTrue(res["game_over"])
        self.assertIsNotNone(res["summary"])
        with self.assertRaises(PlayError):                      # 已终局不能再走
            self.mgr.move(room.code, seat.token, 2, 2)

    def test_pve_ai_replies(self):
        room, seat = self.mgr.create(GameType.GOMOKU, size=15, mode="pve",
                                     host_color=BLACK, host_name="人")
        self.assertTrue(room.seats[WHITE].is_ai)
        self.mgr.move(room.code, seat.token, 7, 7)
        self.assertGreaterEqual(len(room.referee.rules.moves), 2)  # AI 已应对
        self.assertIs(room.referee.rules.get(7, 7), BLACK)

    def test_pve_ai_moves_first_when_host_white(self):
        room, seat = self.mgr.create(GameType.GOMOKU, size=15, mode="pve",
                                     host_color=WHITE)
        self.assertTrue(room.seats[BLACK].is_ai)
        self.assertGreaterEqual(len(room.referee.rules.moves), 1)

    def test_reversi_pve_ai_legal(self):
        room, seat = self.mgr.create(GameType.REVERSI, size=8, mode="pve",
                                     host_color=BLACK)
        # 黑方走一手合法着法（由 AI 计算器给出一个合法点）
        legal = room.referee.rules.legal_moves(BLACK)
        self.assertTrue(legal)
        x, y = legal[0]
        self.mgr.move(room.code, seat.token, x, y)
        self.assertGreaterEqual(len(room.referee.rules.moves), 2)


class _RoomClock:
    """可手动推进的假时钟。"""

    def __init__(self, t=1000.0):
        self.t = float(t)

    def __call__(self):
        return self.t

    def tick(self, dt):
        self.t += dt


class TimeControlRoomTest(unittest.TestCase):
    def _mgr(self, tc):
        clock = _RoomClock()
        t = Tournament(default_time=tc, time_fn=clock)
        return RoomManager(t, auto_sweep=False), clock

    def test_view_exposes_time_control(self):
        mgr, _ = self._mgr(TimeControl(total=60, per_move=5))
        room, seat = mgr.create(GameType.GO, size=9, host_color=BLACK)
        v = mgr.view(room, seat.token)
        self.assertEqual(v["time_control"]["total"], 60)
        self.assertEqual(v["time_control"]["per_move"], 5)
        self.assertIsNotNone(v["move_clock"])
        self.assertAlmostEqual(v["move_clock"], 5, delta=0.5)

    def test_per_move_timeout_is_a_foul(self):
        mgr, clock = self._mgr(TimeControl(total=0, per_move=10))
        room, _ = mgr.create(GameType.GO, size=9, host_color=BLACK)
        clock.tick(11)
        results = mgr.tick_rooms()
        self.assertEqual(len(results), 1)
        self.assertEqual(room.referee.foul_count(BLACK), 1)
        self.assertFalse(room.game_over)          # 第一次只是警告

    def test_two_per_move_timeouts_lose(self):
        mgr, clock = self._mgr(TimeControl(total=0, per_move=10))
        room, _ = mgr.create(GameType.GO, size=9, host_color=BLACK)
        clock.tick(11); mgr.tick_rooms()
        clock.tick(11); mgr.tick_rooms()
        self.assertTrue(room.game_over)
        self.assertIs(room.referee.verdict(), Verdict.WHITE_WIN)

    def test_total_time_exhaustion_loses(self):
        mgr, clock = self._mgr(TimeControl(total=10, per_move=0))
        room, _ = mgr.create(GameType.GO, size=9, host_color=BLACK)
        clock.tick(11)
        mgr.tick_rooms()
        self.assertTrue(room.game_over)
        self.assertIs(room.referee.verdict(), Verdict.WHITE_WIN)

    def test_disabled_time_control_never_ticks(self):
        mgr, clock = self._mgr(TimeControl(total=0, per_move=0))
        room, _ = mgr.create(GameType.GO, size=9, host_color=BLACK)
        clock.tick(99999)
        self.assertEqual(mgr.tick_rooms(), [])
        self.assertFalse(room.game_over)

    def test_room_time_control_overrides_tournament_default(self):
        clock = _RoomClock()
        t = Tournament(default_time=TimeControl(total=0, per_move=0), time_fn=clock)
        mgr = RoomManager(t, auto_sweep=False)
        room, seat = mgr.create(GameType.GO, size=9, host_color=BLACK,
                                time_control=TimeControl(total=30, per_move=3))
        v = mgr.view(room, seat.token)
        self.assertEqual(v["time_control"]["total"], 30)
        self.assertEqual(v["time_control"]["per_move"], 3)

    def test_ticker_thread_actually_runs(self):
        import time as _t
        t = Tournament(default_time=TimeControl(total=0, per_move=0.3))
        mgr = RoomManager(t, auto_sweep=True, tick_interval=0.2)
        try:
            room, _ = mgr.create(GameType.GO, size=9, host_color=BLACK)
            deadline = _t.time() + 6
            while _t.time() < deadline and not room.game_over:
                _t.sleep(0.1)
            self.assertTrue(room.game_over, "后台计时线程未触发超时判负")
        finally:
            mgr.shutdown()


class PlayHttpTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._flag = venue_server.VENUE_ENABLED
        venue_server.VENUE_ENABLED = False           # 本阶段智慧赛场默认停用
        cls.t = Tournament()
        cls.venue = VenueServer(cls.t, host="127.0.0.1", port=0,
                                advertised_host="127.0.0.1")
        cls.venue.build()
        cls.thr = threading.Thread(target=cls.venue.httpd.serve_forever, daemon=True)
        cls.thr.start()
        cls.base = f"http://127.0.0.1:{cls.venue.port}"

    @classmethod
    def tearDownClass(cls):
        cls.venue.shutdown()
        venue_server.VENUE_ENABLED = cls._flag

    def _get(self, path, allow_error=False):
        try:
            with urllib.request.urlopen(self.base + path, timeout=5) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            if not allow_error:
                raise
            return e.code, e.read()

    def _post(self, path, obj, allow_error=False):
        data = json.dumps(obj).encode("utf-8")
        req = urllib.request.Request(self.base + path, data=data,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if not allow_error:
                raise
            return e.code, json.loads(e.read().decode("utf-8"))

    def test_lobby_and_game_page(self):
        st, body = self._get("/play")
        self.assertEqual(st, 200)
        self.assertTrue(body.decode("utf-8").startswith("<!doctype html"))
        st, body = self._get("/room/ABCD")
        self.assertEqual(st, 200)
        self.assertIn(b"game.js", body)

    def test_static_game_js_served(self):
        st, js = self._get("/static/game.js")
        self.assertEqual(st, 200)
        self.assertIn(b"drawBoard", js)
        self.assertIn(b"/move", js)

    def test_rooms_list_and_full_flow(self):
        st, body = self._get("/api/rooms")
        self.assertEqual(st, 200)
        self.assertIn("rooms", json.loads(body))
        st, d = self._post("/api/room/create",
                           {"game_type": "gomoku", "size": 15, "mode": "pvp",
                            "color": "BLACK", "name": "甲"})
        self.assertEqual(st, 201)
        code, token = d["code"], d["seat"]["token"]
        self.assertEqual(len(code), 4)
        st, d2 = self._post(f"/api/room/{code}/join", {"name": "乙", "color": "WHITE"})
        self.assertTrue(d2["ok"])
        tok2 = d2["seat"]["token"]
        st, m = self._post(f"/api/room/{code}/move", {"token": token, "x": 7, "y": 7})
        self.assertTrue(m["ok"])
        self.assertTrue(m["outcome"]["accepted"])
        self.assertEqual(m["view"]["board"][7][7], 1)
        st, m2 = self._post(f"/api/room/{code}/move", {"token": tok2, "x": 7, "y": 8})
        self.assertTrue(m2["outcome"]["accepted"])
        st, body = self._get(f"/api/room/{code}")
        self.assertNotIn(token, body.decode("utf-8"))
        self.assertNotIn(tok2, body.decode("utf-8"))

    def test_room_time_control_roundtrip(self):
        st, d = self._post("/api/room/create",
                           {"game_type": "go", "size": 9, "color": "BLACK",
                            "name": "甲", "time_total": 120, "time_per_move": 15})
        self.assertEqual(st, 201)
        code = d["code"]
        self.assertEqual(d["view"]["time_control"]["total"], 120)
        self.assertEqual(d["view"]["time_control"]["per_move"], 15)
        st, body = self._get(f"/api/room/{code}")
        v = json.loads(body)
        self.assertEqual(v["time_control"]["per_move"], 15)
        self.assertIsNotNone(v["move_clock"])

    def test_move_errors_return_400(self):
        st, d = self._post("/api/room/create",
                           {"game_type": "go", "size": 9, "color": "BLACK", "name": "甲"})
        code, token = d["code"], d["seat"]["token"]
        st, err = self._post(f"/api/room/{code}/move",
                             {"token": token, "x": 50, "y": 50}, allow_error=True)
        self.assertEqual(st, 400)
        self.assertIn("error", err)

    def test_ai_difficulty_api_and_create_validation(self):
        st, body = self._get("/api/ai-difficulties")
        self.assertEqual(st, 200)
        info = json.loads(body)
        expected = [
            "9k", "8k", "7k", "6k", "5k", "4k", "3k", "2k", "1k",
            "1d", "2d", "3d", "4d", "5d", "6d", "7d", "8d", "9d",
        ]
        self.assertEqual(info["default"], "5k")
        self.assertEqual([x["value"] for x in info["difficulties"]], expected)
        self.assertEqual([x["label"] for x in info["difficulties"]], [
            "9级", "8级", "7级", "6级", "5级", "4级", "3级", "2级", "1级",
            "1段", "2段", "3段", "4段", "5段", "6段", "7段", "8段", "9段",
        ])

        for page_path in ("/play", "/room/ABCD"):
            st, page = self._get(page_path)
            self.assertEqual(st, 200)
            for key in expected:
                self.assertIn(f'value="{key}"'.encode("utf-8"), page)

        st, d = self._post("/api/room/create", {
            "game_type": "go", "size": 9, "mode": "pve",
            "color": "BLACK", "name": "甲", "ai_difficulty": "9d",
        })
        self.assertEqual(st, 201)
        self.assertEqual(d["room"]["ai_difficulty"], "9d")
        self.assertEqual(d["room"]["ai_difficulty_cn"], "9段")
        self.assertEqual(d["view"]["ai_difficulty"], "9d")
        self.assertTrue(d["view"]["can_change_ai_difficulty"])

        st, err = self._post("/api/room/create", {
            "game_type": "go", "size": 9, "mode": "pve",
            "color": "BLACK", "name": "甲", "ai_difficulty": "10d",
        }, allow_error=True)
        self.assertEqual(st, 400)
        self.assertIn("9级", err["error"])

    def test_ai_difficulty_switch_and_static_no_store(self):
        st, d = self._post("/api/room/create", {
            "game_type": "gomoku", "size": 15, "mode": "pve",
            "color": "BLACK", "name": "甲", "ai_difficulty": "9k",
        })
        self.assertEqual(st, 201)
        code, token = d["code"], d["seat"]["token"]
        self.assertEqual(d["room"]["ai_difficulty_cn"], "9级")

        st, body = self._get(f"/api/room/{code}?token={token}")
        self.assertEqual(st, 200)
        self.assertTrue(json.loads(body)["can_change_ai_difficulty"])

        st, changed = self._post(f"/api/room/{code}/ai-difficulty", {
            "token": token, "difficulty": "9段",
        })
        self.assertEqual(st, 200)
        self.assertEqual(changed["ai_difficulty"], "9d")
        self.assertEqual(changed["room"]["ai_difficulty"], "9d")
        self.assertEqual(changed["view"]["ai_difficulty_cn"], "9段")

        st, err = self._post(f"/api/room/{code}/ai-difficulty", {
            "token": "bad-token", "difficulty": "9k",
        }, allow_error=True)
        self.assertEqual(st, 400)

        st, err = self._post(f"/api/room/{code}/ai-difficulty", {
            "token": token, "difficulty": "invalid",
        }, allow_error=True)
        self.assertEqual(st, 400)

        st, _ = self._post(f"/api/room/{code}/resign", {"token": token})
        self.assertEqual(st, 200)
        st, err = self._post(f"/api/room/{code}/ai-difficulty", {
            "token": token, "difficulty": "9k",
        }, allow_error=True)
        self.assertEqual(st, 400)

        st, pvp = self._post("/api/room/create", {
            "game_type": "go", "size": 9, "mode": "pvp",
            "color": "BLACK", "name": "乙",
        })
        self.assertEqual(st, 201)
        st, err = self._post(f"/api/room/{pvp['code']}/ai-difficulty", {
            "token": pvp["seat"]["token"], "difficulty": "9d",
        }, allow_error=True)
        self.assertEqual(st, 400)

        for path in ("/static/game.js", "/static/play.js", "/room/ABCD"):
            with self.subTest(path=path):
                with urllib.request.urlopen(self.base + path, timeout=5) as r:
                    self.assertEqual(r.headers.get("Cache-Control"), "no-store")

    def test_venue_disabled_by_default(self):
        st, _ = self._get("/api/tables", allow_error=True)
        self.assertEqual(st, 503)
        st, _ = self._get("/api/table/1", allow_error=True)
        self.assertEqual(st, 503)
        st, _ = self._get("/table/1", allow_error=True)
        self.assertEqual(st, 503)
        st, _ = self._get("/api/rooms")
        self.assertEqual(st, 200)

if __name__ == "__main__":
    unittest.main(verbosity=2)
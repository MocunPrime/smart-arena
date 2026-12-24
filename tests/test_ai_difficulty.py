"""人机 18 档难度与 KataGo 难度落子测试。"""
import io
import os
import sys
import time
import unittest
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from arena.ai import GtpClient, KataGoEvaluator  # noqa: E402
from arena.ai_difficulty import (  # noqa: E402
    AI_DIFFICULTY_ORDER,
    AI_DIFFICULTY_PROFILES,
    DEFAULT_AI_DIFFICULTY,
    ai_difficulty_label,
    ai_difficulty_options,
    parse_ai_difficulty,
)
from arena.model import Color, GameType  # noqa: E402
from arena.play import PlayError, RoomManager  # noqa: E402
from arena.play.ai_player import HeuristicPlayer  # noqa: E402
from arena.rules import create_rules  # noqa: E402
from arena.tournament import Tournament  # noqa: E402

BLACK, WHITE = Color.BLACK, Color.WHITE
EXPECTED_ORDER = (
    "9k", "8k", "7k", "6k", "5k", "4k", "3k", "2k", "1k",
    "1d", "2d", "3d", "4d", "5d", "6d", "7d", "8d", "9d",
)


class RecordingAI:
    def __init__(self):
        self.calls = []

    def choose(self, rules, color, difficulty=None):
        self.calls.append(difficulty)
        moves = rules.legal_moves(color)
        return moves[0] if moves else None


class FakeGtpClient:
    def __init__(self, reply="E5", fail_on=None):
        self.reply = reply
        self.fail_on = fail_on
        self.commands = []

    def command(self, cmd, timeout=30.0):
        self.commands.append(cmd)
        if self.fail_on and self.fail_on in cmd:
            raise RuntimeError("simulated engine error")
        if cmd.startswith("genmove "):
            return self.reply
        return ""


class AiDifficultyConfigTest(unittest.TestCase):
    def test_18_ranks_and_aliases(self):
        self.assertEqual(DEFAULT_AI_DIFFICULTY, "5k")
        self.assertEqual(AI_DIFFICULTY_ORDER, EXPECTED_ORDER)
        self.assertEqual(len(AI_DIFFICULTY_ORDER), 18)
        self.assertEqual(parse_ai_difficulty("9K"), "9k")
        self.assertEqual(parse_ai_difficulty("9级"), "9k")
        self.assertEqual(parse_ai_difficulty("五级"), "5k")
        self.assertEqual(parse_ai_difficulty("1段"), "1d")
        self.assertEqual(parse_ai_difficulty("9dan"), "9d")
        self.assertEqual(parse_ai_difficulty("五段"), "5d")
        self.assertEqual(parse_ai_difficulty("", default="9d"), "9d")
        self.assertEqual(parse_ai_difficulty(None, default="9d"), "9d")
        self.assertIsNone(parse_ai_difficulty("unknown"))

        # 旧版四档名称仍可用于旧链接 / 旧客户端
        self.assertEqual(parse_ai_difficulty("beginner"), "9k")
        self.assertEqual(parse_ai_difficulty("elementary"), "5k")
        self.assertEqual(parse_ai_difficulty("intermediate"), "1k")
        self.assertEqual(parse_ai_difficulty("advanced"), "9d")
        self.assertEqual(ai_difficulty_label("五段"), "5段")
        self.assertEqual(ai_difficulty_label("unknown"), "5级")

        options = ai_difficulty_options()
        self.assertEqual([x["value"] for x in options], list(EXPECTED_ORDER))
        self.assertEqual([x["label"] for x in options], [
            "9级", "8级", "7级", "6级", "5级", "4级", "3级", "2级", "1级",
            "1段", "2段", "3段", "4段", "5段", "6段", "7段", "8段", "9段",
        ])

    def test_visits_and_heuristic_probability_increase_with_rank(self):
        visits = [AI_DIFFICULTY_PROFILES[k]["max_visits"] for k in EXPECTED_ORDER]
        probabilities = [AI_DIFFICULTY_PROFILES[k]["best_probability"]
                         for k in EXPECTED_ORDER]
        self.assertEqual(visits, sorted(set(visits)))
        self.assertEqual(visits[0], 20)
        self.assertEqual(visits[-1], 400)
        self.assertEqual(probabilities, sorted(probabilities))
        self.assertLess(probabilities[0], 0.5)
        self.assertEqual(probabilities[-1], 1.0)

    def test_heuristic_moves_are_legal_across_games_and_all_ranks(self):
        cases = ((GameType.GO, 9), (GameType.GOMOKU, 15), (GameType.REVERSI, 8))
        for game_type, size in cases:
            for level in AI_DIFFICULTY_ORDER:
                with self.subTest(game_type=game_type.name, level=level):
                    rules = create_rules(game_type, size)
                    color = rules.to_play
                    point = HeuristicPlayer(seed=7).choose(
                        rules, color, difficulty=level)
                    self.assertIn(point, rules.legal_moves(color))

    def test_9k_explores_while_9d_takes_best(self):
        player = HeuristicPlayer(seed=1)
        rules = create_rules(GameType.GOMOKU, 15)
        player._rng.random = lambda: 0.99
        player._rng.choice = lambda pool: pool[-1]
        strongest = player.choose(rules, BLACK, difficulty="9d")
        weakest = player.choose(rules, BLACK, difficulty="9k")
        self.assertIn(strongest, rules.legal_moves(BLACK))
        self.assertIn(weakest, rules.legal_moves(BLACK))
        self.assertNotEqual(strongest, weakest)


class RoomAiDifficultyTest(unittest.TestCase):
    def setUp(self):
        self.ai = RecordingAI()
        self.mgr = RoomManager(Tournament(), ai_player=self.ai, auto_sweep=False)

    def test_create_stores_rank_and_host_can_switch_before_next_ai_move(self):
        room, seat = self.mgr.create(
            GameType.GOMOKU, size=15, mode="pve", host_color=BLACK,
            ai_difficulty="9k")
        self.assertEqual(room.ai_difficulty, "9k")
        self.assertEqual(room.seats[WHITE].name, "AI·9级")
        self.assertEqual(room.referee.names[WHITE], "AI·9级")
        host_view = self.mgr.view(room, seat.token)
        self.assertEqual(host_view["ai_difficulty"], "9k")
        self.assertEqual(host_view["ai_difficulty_cn"], "9级")
        self.assertTrue(host_view["can_change_ai_difficulty"])
        self.assertFalse(self.mgr.view(room, None)["can_change_ai_difficulty"])
        self.assertEqual(self.ai.calls, [])

        result = self.mgr.set_ai_difficulty(room.code, seat.token, "9段")
        self.assertEqual(result["ai_difficulty"], "9d")
        self.assertEqual(result["ai_difficulty_cn"], "9段")
        self.assertIn("下一手生效", result["message"])
        self.assertEqual(room.seats[WHITE].name, "AI·9段")
        self.assertEqual(room.referee.names[WHITE], "AI·9段")

        self.mgr.move(room.code, seat.token, 7, 7)
        self.assertEqual(self.ai.calls, ["9d"])
        self.assertGreaterEqual(len(room.referee.rules.moves), 2)

    def test_initial_ai_move_receives_selected_rank(self):
        room, _ = self.mgr.create(
            GameType.GOMOKU, size=15, mode="pve", host_color=WHITE,
            ai_difficulty="9d")
        self.assertEqual(room.ai_difficulty, "9d")
        self.assertEqual(self.ai.calls, ["9d"])
        self.assertGreaterEqual(len(room.referee.rules.moves), 1)

    def test_switch_rejections(self):
        room, seat = self.mgr.create(
            GameType.GOMOKU, size=15, mode="pve", host_color=BLACK)
        with self.assertRaises(PlayError):
            self.mgr.set_ai_difficulty(room.code, seat.token, "10d")
        with self.assertRaises(PlayError):
            self.mgr.set_ai_difficulty(room.code, "bad-token", "9d")

        room.seats[BLACK].is_host = False
        with self.assertRaises(PlayError):
            self.mgr.set_ai_difficulty(room.code, seat.token, "1k")
        room.seats[BLACK].is_host = True

        self.mgr.resign(room.code, seat.token)
        with self.assertRaises(PlayError):
            self.mgr.set_ai_difficulty(room.code, seat.token, "1d")

        pvp, _ = self.mgr.create(GameType.GO, size=9, mode="pvp")
        pvp_token = pvp.seats[BLACK].token
        with self.assertRaises(PlayError):
            self.mgr.set_ai_difficulty(pvp.code, pvp_token, "9d")


class KataGoDifficultyTest(unittest.TestCase):
    def _evaluator(self, client):
        ev = KataGoEvaluator()
        ev.client = client
        ev.available = True
        return ev

    def test_choose_sets_visits_for_all_18_ranks_and_restores_default(self):
        rules = create_rules(GameType.GO, 9)
        for level in EXPECTED_ORDER:
            with self.subTest(level=level):
                visits = AI_DIFFICULTY_PROFILES[level]["max_visits"]
                client = FakeGtpClient(reply="E5")
                ev = self._evaluator(client)
                point = ev.choose(rules, BLACK, difficulty=level)
                self.assertEqual(point, (4, 4))
                self.assertIn(f"kata-set-param maxVisits {visits}", client.commands)
                self.assertIn("kata-set-param allowResignation false", client.commands)
                self.assertIn("genmove black", client.commands)
                self.assertEqual(client.commands[-1],
                                 "kata-set-param maxVisits 500")

    def test_invalid_rank_defaults_to_5k(self):
        client = FakeGtpClient()
        ev = self._evaluator(client)
        ev.choose(create_rules(GameType.GO, 9), BLACK, difficulty="invalid")
        self.assertIn("kata-set-param maxVisits 80", client.commands)

    def test_pass_and_resign_return_none(self):
        rules = create_rules(GameType.GO, 9)
        for reply in ("pass", "resign"):
            with self.subTest(reply=reply):
                ev = self._evaluator(FakeGtpClient(reply=reply))
                self.assertIsNone(ev.choose(rules, BLACK, difficulty="9k"))

    def test_non_go_uses_rank_aware_fallback(self):
        client = FakeGtpClient()
        ev = self._evaluator(client)
        rules = create_rules(GameType.GOMOKU, 15)
        point = ev.choose(rules, BLACK, difficulty="9k")
        self.assertIn(point, rules.legal_moves(BLACK))
        self.assertEqual(client.commands, [])

    def test_engine_error_falls_back_and_restores_visits(self):
        client = FakeGtpClient(fail_on="genmove")
        ev = self._evaluator(client)
        rules = create_rules(GameType.GO, 9)
        point = ev.choose(rules, BLACK, difficulty="9k")
        self.assertIn(point, rules.legal_moves(BLACK))
        self.assertFalse(ev.available)
        self.assertIn("kata-set-param maxVisits 20", client.commands)
        self.assertEqual(client.commands[-1], "kata-set-param maxVisits 500")



class _ScriptedAnalyzeGtp(GtpClient):
    def __init__(self):
        super().__init__([])
        self.sent = []

    def raw_send(self, cmd):
        self.sent.append(cmd)
        if cmd:
            self._q.put("=")
            self._q.put("info move D4 visits 5 winrate 0.40")
            self._q.put("info move C3 visits 15 winrate 0.75")
            self._q.put("info move Q16 visits 99 winrate 0.99")
            self._q.put("")


class _FlakyAnalyzeClient(FakeGtpClient):
    def __init__(self):
        super().__init__()
        self.analyze_calls = 0

    def analyze(self, seconds=0.65, min_visits=12, interval_ms=10):
        self.analyze_calls += 1
        self.commands.append("kata-analyze")
        if self.analyze_calls == 1:
            raise RuntimeError("simulated analysis timeout")
        return ["info move D4 visits 20 winrate 0.75"]


class KataGoAnalysisTest(unittest.TestCase):
    def _evaluator(self, client):
        ev = KataGoEvaluator()
        ev.client = client
        ev.available = True
        return ev

    def test_analyze_stops_on_visits_and_leaves_no_stale_response(self):
        client = _ScriptedAnalyzeGtp()
        started = time.time()
        lines = client.analyze(seconds=5.0, min_visits=12)
        self.assertLess(time.time() - started, 2.0)
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[-1].startswith("info move C3"))
        self.assertTrue(client.sent[0].startswith("kata-analyze interval 10"))
        self.assertEqual(client.sent[-1], "")

        client.proc = SimpleNamespace(stdin=io.StringIO())
        client._q.put("= named")
        client._q.put("")
        self.assertEqual(client.command("name"), "named")

    def test_static_sync_uses_set_position_and_handles_white_to_play(self):
        client = FakeGtpClient()
        ev = self._evaluator(client)
        rules = create_rules(GameType.GO, 5, komi=0.0)
        rules.is_static_position = True
        rules.set(0, 0, BLACK)
        rules.set(0, 1, WHITE)
        rules.to_play = WHITE

        ev._sync(rules)

        self.assertIn("boardsize 5", client.commands)
        self.assertIn("clear_board", client.commands)
        self.assertIn("set_position B A5 W A4", client.commands)
        self.assertEqual(client.commands.count("play black pass"), 1)
        self.assertFalse(any(c.startswith("play white ") for c in client.commands))

        client.commands.clear()
        ev._sync(rules)
        self.assertNotIn("boardsize 5", client.commands)

    def test_sync_switches_rules_between_quiz_and_standard_go(self):
        client = FakeGtpClient()
        ev = self._evaluator(client)
        quiz = create_rules(GameType.GO, 5, komi=0.0)
        quiz.is_static_position = True
        standard = create_rules(GameType.GO, 19)

        ev._sync(quiz)
        self.assertIn("kata-set-rules " + ev._QUIZ_RULES, client.commands)

        client.commands.clear()
        ev._sync(standard)
        self.assertIn("kata-set-rules chinese", client.commands)

        client.commands.clear()
        ev._sync(quiz)
        self.assertIn("kata-set-rules " + ev._QUIZ_RULES, client.commands)

    def test_prepare_syncs_board_size_before_interactive_move(self):
        client = FakeGtpClient()
        ev = self._evaluator(client)
        rules = create_rules(GameType.GO, 19)
        self.assertTrue(ev.prepare(rules))
        self.assertIn("boardsize 19", client.commands)
        self.assertIn("clear_board", client.commands)

    def test_winrate_error_keeps_engine_available_for_next_move(self):
        client = _FlakyAnalyzeClient()
        ev = self._evaluator(client)
        rules = create_rules(GameType.GO, 5, komi=0.0)
        rules.to_play = BLACK

        first = ev.win_rate(rules)
        self.assertEqual(first.source, "heuristic")
        self.assertTrue(ev.available)

        second = ev.win_rate(rules)
        self.assertEqual(second.source, "katago")
        self.assertAlmostEqual(second.black_winrate, 0.75, places=6)
        self.assertEqual(client.analyze_calls, 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
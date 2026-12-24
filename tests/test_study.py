"""死活题改卷测试：题库 / 会话判定 / 连续做对 / 弃权记录 / HTTP 接口。"""
import copy
import http.client
import json
import os
import sys
import threading
import unittest
import urllib.error
import urllib.request
from tempfile import TemporaryDirectory

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from arena.ai import EvalResult  # noqa: E402
from arena.model import Color, GameType, MoveResult  # noqa: E402
from arena.play import RoomManager  # noqa: E402
from arena.study import (BUILTIN_PROBLEMS, ProblemLibrary, QuizError,  # noqa: E402
                         QuizSession, StudyManager, get_problem, list_problems,
                         parse_problem, parse_sgf_problems)
from arena.tournament import Tournament  # noqa: E402
from arena.venue.server import VenueServer  # noqa: E402

BLACK, WHITE = Color.BLACK, Color.WHITE


class ProblemBankTest(unittest.TestCase):
    def test_problem_count_and_difficulties(self):
        probs = list_problems()
        self.assertGreaterEqual(len(probs), 6)
        diffs = {p["difficulty"] for p in probs}
        for want in ("入门", "初级", "中级", "高级"):
            self.assertIn(want, diffs)
        for p in probs:                       # 列表不泄露解答
            self.assertNotIn("lines", p)
            self.assertGreaterEqual(p["mo_count"], 1)

    def test_get_problem_is_deep_copy(self):
        pid = BUILTIN_PROBLEMS[0]["id"]
        a = get_problem(pid)
        a["board"][0] = "OOOOO"
        b = get_problem(pid)
        self.assertEqual(b["board"][0], BUILTIN_PROBLEMS[0]["board"][0])

    def test_parse_problem_validation(self):
        with self.assertRaises(QuizError):     # 无解答线
            parse_problem({"id": "x", "board": ["..", ".."], "solver": "BLACK",
                           "target": [0, 0], "lines": []})
        with self.assertRaises(QuizError):     # 非法字符
            parse_problem({"id": "x", "board": ["ZZ"], "solver": "BLACK",
                           "target": [0, 0], "lines": [[["B", 0, 0]]]})
        with self.assertRaises(QuizError):     # target 越界
            parse_problem({"id": "x", "board": ["..", ".."], "solver": "BLACK",
                           "target": [5, 5], "lines": [[["B", 0, 0]]]})


def _editable_problem(pid=""):
    return {
        "id": pid,
        "name": "编辑测试题",
        "difficulty": "测试",
        "size": 5,
        "board": [".....", ".....", ".....", ".....", "....."],
        "solver": "BLACK",
        "target": None,
        "goal": "solve",
        "hint": "提示",
        "lines": [[["B", 1, 1], ["W", 2, 2], ["B", 3, 3]]],
    }


class ProblemLibraryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.library = ProblemLibrary(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_custom_problem_persists_after_reload(self):
        saved = self.library.save_problem(_editable_problem())
        self.assertTrue(saved["id"].startswith("custom-"))
        self.assertEqual(saved["source"], "custom")

        reloaded = ProblemLibrary(self.tmp.name)
        full = reloaded.get_problem(saved["id"], full=True)
        self.assertIsNotNone(full)
        self.assertEqual(full["name"], "编辑测试题")
        self.assertEqual(full["lines"], [[["B", 1, 1], ["W", 2, 2], ["B", 3, 3]]])
        self.assertTrue(reloaded.store_file.is_file())

    def test_builtin_override_and_restore(self):
        pid = BUILTIN_PROBLEMS[0]["id"]
        original = get_problem(pid)
        edited = copy.deepcopy(original)
        edited["name"] = original["name"] + "（修改）"
        saved = self.library.save_problem(edited)

        self.assertEqual(saved["id"], pid)
        self.assertTrue(saved["overridden"])
        override = self.library.get_problem(pid, full=True)
        self.assertEqual(override["name"], edited["name"])

        result = self.library.delete_problem(pid)
        self.assertTrue(result["restored_builtin"])
        restored = self.library.get_problem(pid, full=True)
        self.assertEqual(restored["name"], original["name"])

    def test_json_import_deduplicates_and_rejects_invalid(self):
        raw = _editable_problem("import-one")
        content = json.dumps([raw], ensure_ascii=False)
        first = self.library.import_content(content, fmt="json", name="测试集")
        self.assertEqual(first["imported"], 1)
        self.assertEqual(first["skipped"], 0)

        second = self.library.import_content(content, fmt="json", name="测试集")
        self.assertEqual(second["imported"], 0)
        self.assertEqual(second["skipped"], 1)
        self.assertEqual(len(self.library.list_problems()), len(BUILTIN_PROBLEMS) + 1)

        bad = copy.deepcopy(raw)
        bad["id"] = "bad-board"
        bad["board"] = ["Z...."] * 5
        with self.assertRaises(QuizError):
            self.library.import_content(json.dumps([bad]), fmt="json")

    def test_sgf_setup_branches_and_pl(self):
        sgf = """(;GM[1]FF[4]SZ[5]GN[Branch]PL[B]AB[aa][ba][ab]AW[bb]C[hint]
          (;B[cc];W[dd](;B[de])(;B[ce]))
        )"""
        problems = parse_sgf_problems(sgf, name="分支题")
        self.assertEqual(len(problems), 1)
        prob = problems[0]
        self.assertEqual(prob["solver"], "BLACK")
        self.assertEqual(prob["board"][0], "XX...")
        self.assertEqual(prob["board"][1], "XO...")
        self.assertEqual(prob["goal"], "solve")
        self.assertIsNone(prob["target"])
        self.assertEqual(len(prob["lines"]), 2)
        self.assertTrue(all(line[0][0] == "B" for line in prob["lines"]))

        imported = self.library.import_content(sgf, fmt="sgf", name="分支题")
        self.assertEqual(imported["imported"], 1)
        self.assertTrue(imported["problems"][0]["id"].startswith("sgf-"))


class QuizSessionTest(unittest.TestCase):
    def test_all_builtin_problems_solvable(self):
        for raw in BUILTIN_PROBLEMS:
            prob = get_problem(raw["id"])
            s = QuizSession(problem=prob)
            last = None
            for color, x, y in prob["lines"][0]:
                if color == prob["solver"][0]:
                    last = s.play(x, y)
            self.assertTrue(last["solved"], raw["id"])
            self.assertGreaterEqual(last["streak"], last["streak_needed"])

    def test_winrate_at_or_above_threshold(self):
        prob = get_problem(BUILTIN_PROBLEMS[0]["id"])
        s = QuizSession(problem=prob)
        first = prob["lines"][0][0]
        d = s.play(first[1], first[2])
        self.assertGreaterEqual(d["last_winrate"], d["threshold"])

    def test_engine_winrate_is_calibrated_for_correct_move(self):
        prob = get_problem(BUILTIN_PROBLEMS[0]["id"])

        class LowEngine:
            name = "katago"

            def win_rate(self, rules):
                return EvalResult(0.12, 0.88, source="katago")

        s = QuizSession(problem=prob, evaluator=LowEngine())
        first = prob["lines"][0][0]
        d = s.play(first[1], first[2])
        self.assertTrue(d["solved"])
        self.assertGreaterEqual(d["last_winrate"], d["threshold"])
        self.assertIn("校准", d["winrate_source"])

    def test_wrong_move_resets_streak(self):
        prob = get_problem("tsumego-p002")
        s = QuizSession(problem=prob)                     # streak_needed = 2
        first = prob["lines"][0][0]
        s.play(first[1], first[2])
        self.assertEqual(s.streak, 1)
        wrong = None
        for y in range(prob["size"]):
            for x in range(prob["size"]):
                if (x, y) == (first[1], first[2]):
                    continue
                if s._rules.is_legal(s.solver_color, x, y) is not MoveResult.OK:
                    continue
                if ("B", x, y) not in s._node.children:
                    wrong = (x, y)
                    break
            if wrong:
                break
        self.assertIsNotNone(wrong, "应能找到一个非正解的合法着点")
        d = s.play(wrong[0], wrong[1])
        self.assertEqual(d["streak"], 0)
        self.assertFalse(d["solved"])
        self.assertGreaterEqual(d["wrong_count"], 1)
        self.assertEqual(d["last_winrate"], 0.30)

    def test_engine_winrate_is_calibrated_for_wrong_move(self):
        prob = get_problem("tsumego-p002")

        class HighEngine:
            name = "katago"

            def win_rate(self, rules):
                return EvalResult(0.99, 0.01, source="katago")

        s = QuizSession(problem=prob, evaluator=HighEngine())
        wrong = None
        for y in range(prob["size"]):
            for x in range(prob["size"]):
                if ("B", x, y) in s._node.children:
                    continue
                if s._rules.is_legal(s.solver_color, x, y) is MoveResult.OK:
                    wrong = (x, y)
                    break
            if wrong:
                break
        self.assertIsNotNone(wrong)
        d = s.play(*wrong)
        self.assertEqual(d["wrong_count"], 1)
        self.assertEqual(d["streak"], 0)
        self.assertLess(d["last_winrate"], d["threshold"])

    def test_free_play_places_wrong_stones(self):
        # 缺陷回归：走错也要真的把子落在棋盘上，且能继续自由落子。
        prob = get_problem("tsumego-p002")
        s = QuizSession(problem=prob)
        solver = s.solver_color
        ch = "B" if solver is BLACK else "W"
        wrongs = []
        for y in range(prob["size"]):
            for x in range(prob["size"]):
                if (ch, x, y) in s._node.children:
                    continue
                if s._rules.is_legal(solver, x, y) is MoveResult.OK:
                    wrongs.append((x, y))
        self.assertGreaterEqual(len(wrongs), 2, "应至少有 2 个非正解合法点")
        before = sum(1 for row in s._board_ints() for v in row if v == int(solver))
        d = s.play(*wrongs[0])
        after = sum(1 for row in d["board"] for v in row if v == int(solver))
        self.assertEqual(after, before + 1)                 # 棋子真的落上去了
        self.assertEqual(d["to_play"], solver.name)        # 对手停一手，仍轮到自己
        self.assertFalse(d["solved"])
        d2 = s.play(*wrongs[1])                             # 还能继续自由落子
        after2 = sum(1 for row in d2["board"] for v in row if v == int(solver))
        self.assertEqual(after2, before + 2)
        self.assertEqual(d2["to_play"], solver.name)

    def test_display_board_is_padded_19_with_filler_stones(self):
        prob = get_problem(BUILTIN_PROBLEMS[0]["id"])
        session = QuizSession(problem=prob)
        view = session.to_dict()
        self.assertEqual(view["display_size"], 19)
        self.assertEqual(view["display_offset"], [7, 7])
        self.assertEqual(len(view["display_board"]), 19)
        self.assertTrue(all(len(row) == 19 for row in view["display_board"]))

        for y in range(prob["size"]):
            for x in range(prob["size"]):
                self.assertEqual(view["display_board"][7 + y][7 + x],
                                 view["board"][y][x])
        for y in range(19):
            for x in range(19):
                if 7 <= x < 12 and 7 <= y < 12:
                    continue
                self.assertIn(view["display_board"][y][x], (3, 4))

        # The padded view must not leak into rules or coordinates.
        self.assertEqual(view["size"], 5)
        self.assertEqual(session._rules.size, 5)
        self.assertEqual([len(row) for row in view["board"]], [5] * 5)

    def test_play_after_finished_raises(self):

        prob = get_problem(BUILTIN_PROBLEMS[0]["id"])
        s = QuizSession(problem=prob)
        first = prob["lines"][0][0]
        s.play(first[1], first[2])
        self.assertTrue(s.solved)
        with self.assertRaises(QuizError):
            s.play(first[1], first[2])


    def test_sgf_style_problem_without_target_finishes_at_leaf(self):
        prob = {
            "id": "sgf-no-target", "name": "????", "difficulty": "测试",
            "size": 5, "board": ["....."] * 5, "solver": "BLACK",
            "target": None, "goal": "solve", "hint": "",
            "lines": [[["B", 1, 1], ["W", 2, 2], ["B", 3, 3]]],
        }
        session = QuizSession(problem=prob)
        first = session.play(1, 1)
        self.assertFalse(first["finished"])
        final = session.play(3, 3)
        self.assertTrue(final["finished"])
        self.assertTrue(final["solved"])
        self.assertEqual(final["streak"], 2)


class StudyManagerTest(unittest.TestCase):
    def test_start_move_reset(self):
        mgr = StudyManager()
        s = mgr.start(BUILTIN_PROBLEMS[0]["id"])
        first = BUILTIN_PROBLEMS[0]["lines"][0][0]
        d = mgr.move(s.sid, first[1], first[2])
        self.assertTrue(d["solved"])
        r = mgr.reset(s.sid)
        self.assertFalse(r["solved"])
        self.assertEqual(r["history"], [])
        self.assertEqual(r["streak"], 0)

    def test_start_prepares_evaluator_for_problem_size(self):
        class PreparingEvaluator:
            def __init__(self):
                self.sizes = []

            def prepare(self, rules):
                self.sizes.append(rules.size)
                return True

        ev = PreparingEvaluator()
        mgr = StudyManager(evaluator=ev)
        session = mgr.start(BUILTIN_PROBLEMS[0]["id"])
        self.assertEqual(session._rules.size, 5)
        self.assertEqual(ev.sizes, [5])

    def test_unknown_problem(self):
        mgr = StudyManager()
        with self.assertRaises(QuizError):
            mgr.start("does-not-exist")

    def test_get_missing_session(self):
        mgr = StudyManager()
        with self.assertRaises(QuizError):
            mgr.get("nope")


class PassLogTest(unittest.TestCase):
    def test_pass_log_records_and_first_pass(self):
        t = Tournament()
        mgr = RoomManager(t)
        room, seat = mgr.create(GameType.GO, size=9, mode="pvp")
        _, ws = mgr.join(room.code, "乙", "WHITE")
        mgr.move(room.code, seat.token, 4, 4)          # 黑第 1 手
        mgr.move(room.code, ws.token, 3, 3)            # 白第 2 手
        mgr.pass_turn(room.code, seat.token)           # 黑弃权（在白第 2 手之后）
        mgr.pass_turn(room.code, ws.token)             # 白也弃权 -> 终局
        v = mgr.view(room, seat.token)
        self.assertIn("pass_log", v)
        self.assertEqual(v["first_pass"], "BLACK")
        log = v["pass_log"]
        self.assertEqual(len(log), 2)
        self.assertEqual(log[0]["color"], "BLACK")
        self.assertEqual(log[0]["after_move_no"], 2)
        self.assertEqual(log[0]["after_color"], "WHITE")
        self.assertEqual(log[0]["after_color_cn"], "白")
        self.assertEqual(log[1]["color"], "WHITE")
        self.assertEqual(log[1]["after_move_no"], 3)
        self.assertEqual(log[1]["after_color"], "BLACK")

    def test_first_pass_is_first_ever(self):
        t = Tournament()
        mgr = RoomManager(t)
        room, seat = mgr.create(GameType.GO, size=9, mode="pvp")
        _, ws = mgr.join(room.code, "乙", "WHITE")
        mgr.move(room.code, seat.token, 4, 4)          # 黑第 1 手
        mgr.pass_turn(room.code, ws.token)             # 白先弃权（在黑第 1 手之后）
        v = mgr.view(room, seat.token)
        self.assertEqual(v["first_pass"], "WHITE")
        self.assertEqual(v["pass_log"][0]["after_move_no"], 1)


class StudyHttpTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = TemporaryDirectory()
        cls.t = Tournament()
        cls.venue = VenueServer(cls.t, host="127.0.0.1", port=0,
                                advertised_host="127.0.0.1",
                                study_dir=cls.tmp.name)
        cls.venue.build()
        cls.thr = threading.Thread(target=cls.venue.httpd.serve_forever, daemon=True)
        cls.thr.start()
        cls.base = f"http://127.0.0.1:{cls.venue.port}"

    @classmethod
    def tearDownClass(cls):
        cls.venue.shutdown()
        cls.tmp.cleanup()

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

    def test_study_page_and_problems(self):
        st, body = self._get("/study")
        self.assertEqual(st, 200)
        self.assertIn(b"study.js", body)
        st, body = self._get("/api/study/problems")
        self.assertEqual(st, 200)
        probs = json.loads(body)["problems"]
        self.assertTrue(probs)
        self.assertNotIn("lines", probs[0])

    def test_study_script_uses_padded_19_board_and_rejects_filler_clicks(self):
        st, body = self._get("/static/study.js")
        self.assertEqual(st, 200)
        text = body.decode("utf-8")
        self.assertIn("Math.max(19", text)
        self.assertIn("display_offset", text)
        self.assertIn("x = gx - M.ox", text)
        self.assertIn("y = gy - M.oy", text)
        self.assertIn("x < 0 || y < 0 || x >= current.size", text)

    def test_editor_page_and_problem_detail(self):
        st, body = self._get("/study/editor")
        self.assertEqual(st, 200)
        self.assertIn(b"study_editor.js", body)

        pid = BUILTIN_PROBLEMS[0]["id"]
        st, body = self._get("/api/study/problem?id=" + pid)
        self.assertEqual(st, 200)
        payload = json.loads(body)
        self.assertEqual(payload["problem"]["id"], pid)
        self.assertIn("lines", payload["problem"])

    def test_save_delete_custom_problem_over_http(self):
        pid = "http-custom-editor"
        raw = _editable_problem(pid)
        st, saved = self._post("/api/study/problems/save", {"problem": raw})
        self.assertEqual(st, 200)
        self.assertEqual(saved["problem"]["id"], pid)
        self.assertEqual(saved["problem"]["source"], "custom")

        st, body = self._get("/api/study/problem?id=" + pid)
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(body)["problem"]["name"], "编辑测试题")

        st, result = self._post("/api/study/problems/delete", {"id": pid})
        self.assertEqual(st, 200)
        self.assertTrue(result["ok"])
        self.assertFalse(result["restored_builtin"])
        st, _body = self._get("/api/study/problem?id=" + pid, allow_error=True)
        self.assertEqual(st, 404)

    def test_import_sgf_over_http(self):
        sgf = """(;GM[1]FF[4]SZ[4]GN[HTTP]PL[W]AB[aa][ab]AW[bb]
          (;W[cc];B[dd];W[cd])
        )"""
        st, result = self._post("/api/study/import", {
            "content": sgf, "format": "sgf", "name": "HTTP 测试",
        })
        self.assertEqual(st, 200)
        self.assertEqual(result["imported"], 1)
        self.assertTrue(result["problems"][0]["id"].startswith("sgf-"))

    def test_oversized_post_is_rejected_before_body_read(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.venue.port, timeout=5)
        try:
            conn.putrequest("POST", "/api/study/import")
            conn.putheader("Content-Type", "application/json")
            conn.putheader("Content-Length", str(4 * 1024 * 1024))
            conn.endheaders()
            response = conn.getresponse()
            self.assertEqual(response.status, 413)
            payload = json.loads(response.read().decode("utf-8"))
            self.assertIn("error", payload)
        finally:
            conn.close()


    def test_study_flow(self):
        st, body = self._get("/api/study/problems")
        pid = json.loads(body)["problems"][0]["id"]
        st, d = self._post("/api/study/start", {"id": pid})
        self.assertEqual(st, 201)
        sid = d["sid"]
        self.assertIn("streak", d)
        prob = get_problem(pid)
        first = prob["lines"][0][0]
        st, mv = self._post(f"/api/study/{sid}/move",
                            {"x": first[1], "y": first[2]})
        self.assertEqual(st, 200)
        self.assertIn("last_winrate", mv)
        st, rs = self._post(f"/api/study/{sid}/reset", {})
        self.assertEqual(rs["streak"], 0)
        st, body = self._get(f"/api/study/{sid}")
        self.assertEqual(st, 200)
        view = json.loads(body)
        self.assertEqual(view["id"], pid)
        self.assertFalse(view["solved"])

    def test_study_errors(self):
        st, err = self._post("/api/study/nope/move", {"x": 0, "y": 0},
                             allow_error=True)
        self.assertEqual(st, 400)
        self.assertIn("error", err)
        st, err = self._post("/api/study/start", {"id": "missing"},
                             allow_error=True)
        self.assertEqual(st, 400)
        self.assertIn("error", err)


if __name__ == "__main__":
    unittest.main(verbosity=2)

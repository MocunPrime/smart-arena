"""死活题改卷：做题会话与判定。

判定规则（会议纪要）：人类每落一手，由（引擎 / 参考解答模型）给出这一步
的"胜率"；**连续若干手胜率都在阈值（默认 0.90）以上**，即判为做对。

无真实引擎时使用"参考解答模型"：踩在标准答案续着上记 ~0.95，走错记 ~0.30。
接入 KataGo 时使用引擎胜率，并由参考解答树校准局部死活题的整盘胜率失真。
展示层另将原题居中放到 19×19 棋盘，外围填充区只作视觉展示、不可落子。
"""
from __future__ import annotations

import secrets
import threading
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from ..model import Color, MoveResult
from ..rules.go import GoRules
from .library import ProblemLibrary
from .schema import QuizError, parse_problem, solver_move_count

BLACK, WHITE = Color.BLACK, Color.WHITE
COLOR_CHAR = {"B": BLACK, "W": WHITE}
DISPLAY_BOARD_SIZE = 19   # Quiz view is always shown on at least a 19x19 board.


class _Trie:
    """参考解答的字典树：把多条黑白解答线合并成一棵可逐手匹配的树。"""

    __slots__ = ("children",)

    def __init__(self) -> None:
        self.children: Dict[Tuple[str, int, int], "_Trie"] = {}


def _build_trie(lines: List[list]) -> _Trie:
    root = _Trie()
    for line in lines:
        node = root
        for color, x, y in line:
            node = node.children.setdefault((color, x, y), _Trie())
    return root


@dataclass
class QuizSession:
    """一次做题会话。"""

    problem: dict
    threshold: float = 0.90
    streak_needed: int = 0        # 0 = 自动取本题正解的关键手数
    evaluator: Optional[object] = None   # 传入 KataGo 评估器即用真实胜率改卷
    sid: str = field(default_factory=lambda: secrets.token_urlsafe(9))

    #: 渐进的做题线路（用于前端进程条）
    streak: int = 0
    wrong_count: int = 0
    solved: bool = False
    finished: bool = False
    message: str = ""
    last_winrate: Optional[float] = None
    history: List[dict] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.problem = parse_problem(self.problem)
        if not self.streak_needed:
            self.streak_needed = solver_move_count(self.problem)
        self._solver = BLACK if self.problem["solver"] == "BLACK" else WHITE
        self._target = (tuple(self.problem["target"])
                        if self.problem.get("target") else None)
        self.reset()

    # ------------------------------------------------------------------ 基本
    @property
    def solver_color(self) -> Color:
        return self._solver

    @property
    def to_play(self) -> Color:
        return self._rules.to_play

    @property
    def captured(self) -> bool:
        if self._target is None:
            return False
        return self._rules.get(self._target[0], self._target[1]) is Color.EMPTY

    def reset(self) -> None:
        self._rules = GoRules(size=self.problem["size"], komi=0.0)
        self._rules.is_static_position = True
        mp = {"X": BLACK, "O": WHITE, ".": Color.EMPTY}
        for y, row in enumerate(self.problem["board"]):
            for x, ch in enumerate(row):
                self._rules.set(x, y, mp[ch])
        self._rules.positions = [self._rules._snapshot()]
        self._rules.to_play = self._solver
        self._root = _build_trie(self.problem["lines"])
        self._node = self._root
        self.streak = 0
        self.wrong_count = 0
        self.solved = False
        self.finished = False
        self.message = "请落子：找出提掉被围白棋（黑棋）的手筋。"
        self.last_winrate = None
        self.history = []

    # ------------------------------------------------------------------ 落子
    def play(self, x: int, y: int) -> dict:
        """人类落一手（**自由落子**）：合法即落子，再按参考解答判定是否踩中要点。

        关键修复：走错时也会把棋子真正落在棋盘上（而不是"点了没反应"），
        并让对手停一手把行棋权交还给做题者，方便继续自由探索。
        """
        if self.finished or self.solved:
            raise QuizError("本题已结束，请重置后重做")
        if self._rules.to_play is not self._solver:
            # 正常流程下不会出现（对手着法由系统自动应）；保险起见自动应一手
            self._auto_reply()
        if self._rules.to_play is not self._solver and not self._rules.game_over:
            self._hand_back()      # 引擎无法应手时让对手停一手，保证始终能自由落子
        if not self._rules.in_bounds(int(x), int(y)):
            raise QuizError("落点越界")
        if self._rules.is_legal(self._solver, int(x), int(y)) is not MoveResult.OK:
            return self._wrong(x, y, note="这一点不能落子", place=False)
        key = ("B" if self._solver is BLACK else "W", int(x), int(y))
        child = self._node.children.get(key)
        if child is None:
            return self._wrong(x, y, place=True)          # 非正解：照样把子落在盘上
        return self._correct(x, y, child)

    def _correct(self, x: int, y: int, child: _Trie) -> dict:
        self._rules.play(self._solver, int(x), int(y))
        self._node = child
        self.streak += 1
        self.last_winrate = self._measure_winrate(
            fallback=min(0.99, 0.92 + 0.02 * self.streak), correct=True)
        self.history.append({"side": "human", "color": self._solver.name,
                             "x": int(x), "y": int(y), "winrate": self.last_winrate,
                             "correct": True})
        self.message = f"好手！胜率 {self.last_winrate:.0%}，已连续走对 {self.streak} 手。"
        self._auto_reply()
        complete = self.captured or (self._target is None and not self._node.children)
        if complete:
            self.finished = True
            if self.streak >= self.streak_needed:
                self.solved = True
                if self._target is not None:
                    self.message = (f"做对了！连续 {self.streak} 手胜率都在 "
                                    f"{self.threshold:.0%} 以上，目标棋被提。")
                else:
                    self.message = (f"做对了！已走完参考变化，连续 {self.streak} 手"
                                    f"胜率都在 {self.threshold:.0%} 以上。")
            else:
                self.message = "参考变化已走完，但仍需完成本题要求的关键手数。"
        return self.to_dict()

    def _wrong(self, x: int, y: int, note: str = "", place: bool = False) -> dict:
        """判为"非正解"的一手。

        ``place=True``（默认的自由落子）时把棋子真正落到棋盘上，并让对手停一手
        把行棋权交还给做题者；``place=False`` 只用于非法落点（不落子）。
        """
        if place and self._rules.is_legal(self._solver, int(x), int(y)) is MoveResult.OK:
            self._rules.play(self._solver, int(x), int(y))
        self.wrong_count += 1
        self.streak = 0
        self.last_winrate = self._measure_winrate(fallback=0.30, correct=False)
        self.history.append({"side": "human", "color": self._solver.name,
                             "x": int(x), "y": int(y), "winrate": self.last_winrate,
                             "correct": False, "placed": bool(place)})
        self.message = (note or f"这一步胜率只有约 {self.last_winrate:.0%}，不是要点。")
        self.message += ("（已落子，可继续自由尝试）" if place else "")
        self.message += "（连续做对计数已清零）"
        if place:
            self._hand_back()
        return self.to_dict()

    def _measure_winrate(self, fallback: float, correct: bool = True) -> float:
        """给本手一个可稳定用于改卷的胜率分。

        局部死活题的初始盘面通常只有几路，KataGo 的整盘胜率会因为棋盘
        外的巨大差异而失真：例如正确提子可能只显示 12%，而随手也可能
        显示 99%。因此正误始终由参考解答树判定，并用参考模型校准引擎
        胜率：命中正解的分数不低于回退值，未命中的分数不高于阈值。
        无引擎时直接使用参考模型。
        """
        ev = getattr(self, "evaluator", None)
        if ev is None:
            return round(float(fallback), 2)
        try:
            res = ev.win_rate(self._rules)
            wr = res.black_winrate if self._solver is BLACK else res.white_winrate
            score = max(0.0, min(1.0, float(wr)))
        except Exception:
            return round(float(fallback), 2)
        if correct:
            score = max(score, float(fallback))
        else:
            score = min(score, max(0.0, float(self.threshold) - 0.01))
        return round(max(0.0, min(1.0, score)), 2)

    def _hand_back(self) -> None:
        """对手停一手，把行棋权交还给做题者（自由落子时继续探索用）。"""
        if self._rules.to_play is self._solver or self._rules.game_over:
            return
        self._rules.play_pass(self._rules.to_play)

    def _auto_reply(self) -> None:
        """按参考解答自动替对手应一手（记进历史，不计入人类连对）。"""
        if self._rules.to_play is self._solver:
            return
        opp_char = "W" if self._solver is BLACK else "B"
        nxt = None
        for (color, x, y), node in self._node.children.items():
            if color == opp_char:
                nxt = ((color, x, y), node)
                break
        if nxt is None:
            return
        (color, x, y), node = nxt
        if self._rules.is_legal(self._rules.to_play, x, y) is not MoveResult.OK:
            return
        self._rules.play(self._rules.to_play, x, y)
        self._node = node
        self.history.append({"side": "engine", "color": self._rules.board[y][x].name,
                             "x": int(x), "y": int(y), "winrate": None, "correct": True})

    # ------------------------------------------------------------------ 视图
    def _display_view(self) -> Tuple[int, Tuple[int, int], List[List[int]]]:
        """Build a padded 19x19 presentation board without touching game rules.

        The logical problem keeps its original size and coordinates.  Cells
        outside the centered problem rectangle are filled visually: 3 = muted
        black filler stone, 4 = muted white filler stone.
        """
        size = self._rules.size
        display_size = max(DISPLAY_BOARD_SIZE, size)
        offset = (display_size - size) // 2
        display = [
            [3 + ((x + y) & 1) for x in range(display_size)]
            for y in range(display_size)
        ]
        for y in range(size):
            for x in range(size):
                display[offset + y][offset + x] = int(self._rules.get(x, y))
        return display_size, (offset, offset), display

    def to_dict(self) -> dict:
        display_size, display_offset, display_board = self._display_view()
        return {
            "sid": self.sid,
            "id": self.problem["id"],
            "name": self.problem["name"],
            "difficulty": self.problem["difficulty"],
            "size": self.problem["size"],
            "board": self._board_ints(),
            "display_size": display_size,
            "display_offset": list(display_offset),
            "display_board": display_board,
            "to_play": self._rules.to_play.name,
            "solver": self._solver.name,
            "target": list(self._target) if self._target is not None else None,
            "board_rows": list(self.problem["board"]),
            "hint": self.problem["hint"],
            "last_move": self._rules.last_move.to_dict() if self._rules.last_move else None,
            "streak": self.streak,
            "streak_needed": self.streak_needed,
            "wrong_count": self.wrong_count,
            "threshold": self.threshold,
            "solved": self.solved,
            "finished": self.finished,
            "last_winrate": self.last_winrate,
            "message": self.message,
            "history": list(self.history),
            "winrate_source": ("KataGo 引擎（参考解答校准）"
                               if getattr(self.evaluator, "name", "") == "katago"
                               else "参考解答模型"),
        }

    def _board_ints(self) -> List[List[int]]:
        return [[int(self._rules.get(x, y)) for x in range(self._rules.size)]
                for y in range(self._rules.size)]


class StudyManager:
    """做题会话管理（供 HTTP 层使用）。"""

    def __init__(self, max_sessions: int = 200, evaluator=None,
                 library: Optional[ProblemLibrary] = None):
        self._sessions: Dict[str, QuizSession] = {}
        self._lock = threading.Lock()
        self._max = max_sessions
        self._evaluator = evaluator
        self.library = library or ProblemLibrary()

    def list_problems(self) -> dict:
        return {"problems": self.library.list_problems()}

    def get_problem_full(self, pid: str) -> dict:
        return self.library.get_problem(pid, full=True)

    def save_problem(self, raw: dict) -> dict:
        return self.library.save_problem(raw)

    def delete_problem(self, pid: str) -> dict:
        return self.library.delete_problem(pid)

    def import_problems(self, content: str, fmt: str = "json",
                        name: str = "") -> dict:
        return self.library.import_content(content, fmt=fmt, name=name)

    def start(self, pid: str, streak_needed: Optional[int] = None,
              threshold: float = 0.90) -> QuizSession:
        prob = self.library.get_problem(pid, full=True)
        if prob is None:
            raise QuizError("没有这道题")
        with self._lock:
            if len(self._sessions) >= self._max:
                # 丢掉最早的一半，避免内存无上限增长
                for key in list(self._sessions)[: self._max // 2]:
                    self._sessions.pop(key, None)
            session = QuizSession(problem=prob, threshold=threshold,
                                  streak_needed=streak_needed or 0,
                                  evaluator=self._evaluator)
            self._sessions[session.sid] = session
        # Changing board size is the slow part of a KataGo analysis.  Pay it
        # while the user has just clicked "start", not on their first move.
        prepare = getattr(self._evaluator, "prepare", None)
        if callable(prepare):
            try:
                prepare(session._rules)
            except Exception:
                pass
        return session

    def get(self, sid: str) -> QuizSession:
        session = self._sessions.get(sid)
        if session is None:
            raise QuizError("做题会话不存在或已过期，请重新选题")
        return session

    def move(self, sid: str, x: int, y: int) -> dict:
        return self.get(sid).play(int(x), int(y))

    def reset(self, sid: str) -> dict:
        session = self.get(sid)
        session.reset()
        return session.to_dict()

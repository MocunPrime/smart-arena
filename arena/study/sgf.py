"""SGF 死活题导入。

只解析公开的 Smart Game Format 标准，不依赖 MultiGo 的私有安装目录或
可执行文件资源。一个 SGF 对局树导入为一题：根节点 AB/AW 作为初始棋盘，
所有黑/白变化路径合并为题的参考解答树。
"""
from __future__ import annotations

import hashlib
from typing import Dict, Iterable, List, Optional, Tuple

from .schema import QuizError, parse_problem

MAX_TREES = 1000
MAX_NODES = 200000


class _Node:
    __slots__ = ("props", "children")

    def __init__(self) -> None:
        self.props: Dict[str, List[str]] = {}
        self.children: List["_Node"] = []


class _Parser:
    def __init__(self, text: str) -> None:
        self.text = text
        self.pos = 0
        self.nodes = 0

    def _skip(self) -> None:
        while self.pos < len(self.text) and self.text[self.pos].isspace():
            self.pos += 1

    def _peek(self) -> str:
        self._skip()
        return self.text[self.pos] if self.pos < len(self.text) else ""

    def parse_collection(self) -> List[_Node]:
        games = []
        while True:
            self._skip()
            if self.pos >= len(self.text):
                break
            if self.text[self.pos] != "(":
                raise QuizError(f"SGF 格式错误：第 {self.pos + 1} 个字符处应为 '('")
            games.append(self._game_tree())
            if len(games) > MAX_TREES:
                raise QuizError(f"单个 SGF 最多导入 {MAX_TREES} 道题")
        if not games:
            raise QuizError("SGF 内容为空")
        return games

    def _game_tree(self) -> _Node:
        if self._peek() != "(":
            raise QuizError("SGF 变化树缺少 '('")
        self.pos += 1
        self._skip()
        if self._peek() != ";":
            raise QuizError("SGF 变化树缺少根节点")
        root = self._node()
        last = root
        while self._peek() == ";":
            last.children.append(self._node())
            last = last.children[-1]
        while self._peek() == "(":
            last.children.append(self._game_tree())
        if self._peek() != ")":
            raise QuizError("SGF 变化树缺少 ')'")
        self.pos += 1
        return root

    def _node(self) -> _Node:
        if self._peek() != ";":
            raise QuizError("SGF 节点缺少 ';'")
        self.pos += 1
        node = _Node()
        self.nodes += 1
        if self.nodes > MAX_NODES:
            raise QuizError("SGF 节点过多")
        while True:
            self._skip()
            if self.pos >= len(self.text):
                break
            if not self.text[self.pos].isalpha():
                break
            start = self.pos
            while self.pos < len(self.text) and self.text[self.pos].isalpha():
                self.pos += 1
            ident = self.text[start:self.pos].upper()
            values = []
            while self._peek() == "[":
                values.append(self._value())
            if not values:
                raise QuizError(f"SGF 属性 {ident} 缺少值")
            node.props.setdefault(ident, []).extend(values)
        return node

    def _value(self) -> str:
        if self.text[self.pos] != "[":
            raise QuizError("SGF 属性值缺少 '['")
        self.pos += 1
        out = []
        while self.pos < len(self.text):
            ch = self.text[self.pos]
            self.pos += 1
            if ch == "]":
                return "".join(out)
            if ch == "\\":
                if self.pos >= len(self.text):
                    break
                nxt = self.text[self.pos]
                self.pos += 1
                if nxt in ("\r", "\n"):
                    if nxt == "\r" and self.pos < len(self.text) and self.text[self.pos] == "\n":
                        self.pos += 1
                    continue
                out.append(nxt)
            else:
                out.append(ch)
        raise QuizError("SGF 属性值缺少 ']'")


def _first(props: Dict[str, List[str]], key: str, default: str = "") -> str:
    vals = props.get(key) or []
    return vals[0] if vals else default


def _size(props: Dict[str, List[str]]) -> int:
    raw = _first(props, "SZ", "19")
    try:
        value = int(str(raw).split(":", 1)[0])
    except (TypeError, ValueError):
        raise QuizError(f"SGF 棋盘尺寸无效：{raw}") from None
    if not (2 <= value <= 25):
        raise QuizError("SGF 棋盘尺寸必须在 2 到 25 之间")
    return value


def _point(value: str, size: int) -> Optional[Tuple[int, int]]:
    if not value or value == "tt":
        return None
    if len(value) < 2:
        return None
    x = ord(value[0].lower()) - ord("a")
    y = ord(value[1].lower()) - ord("a")
    if not (0 <= x < size and 0 <= y < size):
        return None
    return x, y


def _points(values: Iterable[str], size: int) -> Iterable[Tuple[int, int]]:
    for value in values:
        if ":" in value:
            left, right = value.split(":", 1)
            a, b = _point(left, size), _point(right, size)
            if a is None or b is None:
                continue
            for y in range(min(a[1], b[1]), max(a[1], b[1]) + 1):
                for x in range(min(a[0], b[0]), max(a[0], b[0]) + 1):
                    yield x, y
        else:
            point = _point(value, size)
            if point is not None:
                yield point


def _path_lines(root: _Node, size: int) -> List[List[List]]:
    lines: List[List[List]] = []

    def walk(node: _Node, moves: List[List]) -> None:
        current = list(moves)
        for color in ("B", "W"):
            for value in node.props.get(color, []):
                point = _point(value, size)
                if point is None:
                    if current:
                        lines.append(current)
                    return
                current.append([color, point[0], point[1]])
        if not node.children:
            if current:
                lines.append(current)
            return
        for child in node.children:
            walk(child, current)

    # 根节点里的着法也属于题目变化的一部分。
    walk(root, [])
    # 去重并保留顺序；同一前缀若分成多条线仍可由本题的 trie 合并。
    seen = set()
    unique = []
    for line in lines:
        key = tuple(tuple(ply) for ply in line)
        if key not in seen:
            seen.add(key)
            unique.append(line)
    return unique


def parse_sgf_problems(content: str, name: str = "", difficulty: str = "导入") -> List[dict]:
    if not isinstance(content, str) or not content.strip():
        raise QuizError("SGF 内容为空")
    games = _Parser(content).parse_collection()
    problems = []
    stem = (name or "").strip()
    digest = hashlib.sha1(content.encode("utf-8", errors="replace")).hexdigest()[:12]
    for index, root in enumerate(games, 1):
        props = root.props
        size = _size(props)
        board = [["." for _ in range(size)] for _ in range(size)]
        for x, y in _points(props.get("AB", []), size):
            board[y][x] = "X"
        for x, y in _points(props.get("AW", []), size):
            board[y][x] = "O"
        board_rows = ["".join(row) for row in board]
        lines = _path_lines(root, size)
        if not lines:
            raise QuizError(f"SGF 第 {index} 局没有可用的落子变化")

        solver = str(_first(props, "PL", "")).upper()
        if solver not in ("B", "W", "BLACK", "WHITE"):
            solver = lines[0][0][0]
        solver = "BLACK" if solver.startswith("B") else "WHITE"
        solver_char = solver[0]

        # 只保留从做题方开始、黑白交替的变化；与公共题解约定不一致的分支跳过。
        clean = []
        for line in lines:
            if line[0][0] != solver_char:
                continue
            norm = []
            ok = True
            for i, ply in enumerate(line):
                if i and ply[0] == line[i - 1][0]:
                    ok = False
                    break
                norm.append(ply)
            if ok and any(ply[0] == solver_char for ply in norm):
                clean.append(norm)
        if not clean:
            raise QuizError(f"SGF 第 {index} 局没有以做题方开始的有效变化")

        title = str(_first(props, "GN", "")).strip()
        if not title:
            title = f"{stem or 'SGF 死活题'} {index}" if len(games) > 1 else (stem or "SGF 死活题")
        comment = str(_first(props, "C", "")).strip()
        raw = {
            "id": f"sgf-{digest}-{index:03d}",
            "name": title[:120],
            "difficulty": difficulty or "导入",
            "size": size,
            "board": board_rows,
            "solver": solver,
            "target": None,
            "goal": "solve",
            "hint": comment[:2000],
            "lines": clean,
            "source": f"SGF：{stem}" if stem else "SGF 导入",
        }
        problems.append(parse_problem(raw))
    return problems

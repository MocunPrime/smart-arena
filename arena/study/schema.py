"""死活题数据模型：校验、规范化与前端摘要。"""
from __future__ import annotations

from typing import Iterable, List, Optional


class QuizError(Exception):
    """做题或题库操作错误。"""


def _text(value, field: str, limit: int, default: str = "") -> str:
    text = str(value if value is not None else default).strip()
    if len(text) > limit:
        raise QuizError(f"{field} 过长（最多 {limit} 个字符）")
    if any(ord(ch) < 32 and ch not in "\t\n\r" for ch in text):
        raise QuizError(f"{field} 含有非法控制字符")
    return text


def _coord(value, size: int, field: str) -> List[int]:
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise QuizError(f"{field} 应为 [x, y]")
    try:
        x, y = int(value[0]), int(value[1])
    except (TypeError, ValueError):
        raise QuizError(f"{field} 坐标必须为整数") from None
    if not (0 <= x < size and 0 <= y < size):
        raise QuizError(f"{field} 越界")
    return [x, y]


def parse_problem(raw: dict) -> dict:
    """校验并规范化一道题；``target`` 可省略，供 SGF 变化题使用。"""
    if not isinstance(raw, dict):
        raise QuizError("题目格式错误：应为对象")
    for key in ("id", "board", "solver"):
        if key not in raw:
            raise QuizError(f"题目缺少字段：{key}")

    pid = _text(raw.get("id"), "题目 ID", 80)
    if not pid:
        raise QuizError("题目 ID 不能为空")

    rows = raw.get("board")
    if not isinstance(rows, (list, tuple)) or not rows:
        raise QuizError("board 应为非空字符串数组")
    board = [str(row) for row in rows]
    try:
        size = int(raw.get("size") or len(board))
    except (TypeError, ValueError):
        raise QuizError("size 必须为整数") from None
    if not (2 <= size <= 25):
        raise QuizError("棋盘尺寸必须在 2 到 25 之间")
    if len(board) != size or any(len(row) != size for row in board):
        raise QuizError("棋盘尺寸与 size 不一致")
    if set("".join(board)) - set("XO."):
        raise QuizError("棋盘只允许 X / O / . 三种字符")

    solver = str(raw.get("solver") or "").upper()
    if solver not in ("BLACK", "B", "WHITE", "W"):
        raise QuizError("solver 只能是 BLACK / WHITE")
    solver = "BLACK" if solver.startswith("B") else "WHITE"
    solver_char = solver[0]

    target = raw.get("target")
    if target in (None, [], ""):
        target_norm: Optional[List[int]] = None
    else:
        target_norm = _coord(target, size, "target")

    raw_lines = raw.get("lines")
    if not isinstance(raw_lines, (list, tuple)) or not raw_lines:
        raise QuizError("题目至少需要一条参考解答线")
    if len(raw_lines) > 256:
        raise QuizError("参考解答线过多（最多 256 条）")
    lines = []
    for line_no, line in enumerate(raw_lines, 1):
        if not isinstance(line, (list, tuple)) or not line:
            raise QuizError(f"第 {line_no} 条解答线为空或格式错误")
        if len(line) > 500:
            raise QuizError(f"第 {line_no} 条解答线过长（最多 500 手）")
        norm = []
        for ply_no, ply in enumerate(line, 1):
            if not isinstance(ply, (list, tuple)) or len(ply) != 3:
                raise QuizError(f"解答线 {line_no} 第 {ply_no} 手格式错误")
            color, x, y = ply
            c = str(color).upper()
            if c not in ("B", "W", "BLACK", "WHITE"):
                raise QuizError("解答线颜色只能是 B / W")
            c = "B" if c.startswith("B") else "W"
            try:
                ix, iy = int(x), int(y)
            except (TypeError, ValueError):
                raise QuizError("解答线坐标必须为整数") from None
            if not (0 <= ix < size and 0 <= iy < size):
                raise QuizError(f"解答线 {line_no} 第 {ply_no} 手越界")
            norm.append([c, ix, iy])
        if norm[0][0] != solver_char:
            raise QuizError(f"第 {line_no} 条解答线必须从做题方落子开始")
        for idx in range(1, len(norm)):
            if norm[idx][0] == norm[idx - 1][0]:
                raise QuizError(f"第 {line_no} 条解答线的黑白手必须交替")
        lines.append(norm)

    name = _text(raw.get("name") or pid, "题目名称", 120)
    difficulty = _text(raw.get("difficulty") or "未分级", "难度", 40)
    goal = _text(raw.get("goal") or "capture", "目标类型", 40)
    hint = _text(raw.get("hint") or "", "提示", 2000)
    source = _text(raw.get("source") or "", "来源", 120)
    prob = {
        "id": pid,
        "name": name,
        "difficulty": difficulty,
        "size": size,
        "board": board,
        "solver": solver,
        "target": target_norm,
        "goal": goal,
        "hint": hint,
        "lines": lines,
    }
    if source:
        prob["source"] = source
    return prob


def solver_move_count(prob: dict) -> int:
    """参考解答中做题方的最少关键手数（至少为 1）。"""
    best = None
    for line in prob.get("lines", []):
        n = sum(1 for color, _x, _y in line if color == prob["solver"][0])
        best = n if best is None else min(best, n)
    return best or 1


def problem_summary(prob: dict, source: str = "builtin", overridden: bool = False) -> dict:
    """题库列表项：不向前端泄露解答坐标。"""
    return {
        "id": prob["id"],
        "name": prob["name"],
        "difficulty": prob["difficulty"],
        "size": prob["size"],
        "solver": prob["solver"],
        "goal": prob.get("goal", "capture"),
        "target": list(prob["target"]) if prob.get("target") else None,
        "mo_count": solver_move_count(prob),
        "board": [row for row in prob["board"]],
        "source": source,
        "overridden": bool(overridden),
    }


def validate_unique_ids(problems: Iterable[dict]) -> None:
    seen = set()
    for problem in problems:
        pid = problem["id"]
        if pid in seen:
            raise QuizError(f"题目 ID 重复：{pid}")
        seen.add(pid)

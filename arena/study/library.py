"""可持久化的死活题题库：内置题 + 用户自定义/导入题。"""
from __future__ import annotations

import copy
import json
import os
import secrets
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Dict, List, Optional

from .problems import BUILTIN_PROBLEMS
from .schema import QuizError, parse_problem, problem_summary
from .sgf import parse_sgf_problems

MAX_IMPORT_BYTES = 2 * 1024 * 1024
MAX_IMPORT_PROBLEMS = 1000


def _default_store_dir() -> Path:
    override = (os.environ.get("SMART_ARENA_STUDY_DIR") or "").strip()
    if override:
        return Path(override).expanduser().resolve()
    if getattr(sys, "frozen", False):
        base = Path(sys.executable).resolve().parent
    else:
        base = Path(__file__).resolve().parents[2]
    return base / "user-data" / "study"


class ProblemLibrary:
    """线程安全的题库仓库。

    内置题保持只读；编辑内置题时保存为同 ID 的自定义覆盖版本，删除覆盖后
    原内置题自动恢复。用户自己创建的题目可以增、改、删。
    """

    def __init__(self, store_dir: Optional[os.PathLike | str] = None) -> None:
        self.store_dir = Path(store_dir).resolve() if store_dir else _default_store_dir()
        self.store_file = self.store_dir / "problems.json"
        self._lock = threading.RLock()
        self._custom: Dict[str, dict] = {}
        self.last_error = ""
        self._load()

    # ------------------------------------------------------------------ 持久化
    def _load(self) -> None:
        with self._lock:
            self._custom = {}
            self.last_error = ""
            if not self.store_file.is_file():
                return
            try:
                data = json.loads(self.store_file.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    rows = data.get("problems", [])
                elif isinstance(data, list):
                    rows = data
                else:
                    raise ValueError("根对象应为题目数组或 {problems: [...]}")
                if not isinstance(rows, list):
                    raise ValueError("problems 应为数组")
            except Exception as exc:
                self.last_error = f"题库文件读取失败：{exc}"
                self._backup_bad_file()
                return
            for raw in rows[:MAX_IMPORT_PROBLEMS]:
                try:
                    prob = parse_problem(raw)
                except Exception as exc:
                    self.last_error = f"已跳过一条无效题目：{exc}"
                    continue
                self._custom[prob["id"]] = prob

    def _backup_bad_file(self) -> None:
        try:
            stamp = time.strftime("%Y%m%d-%H%M%S")
            target = self.store_file.with_name(f"problems.corrupt-{stamp}.json")
            os.replace(self.store_file, target)
        except Exception:
            pass

    def _save(self) -> None:
        with self._lock:
            self.store_dir.mkdir(parents=True, exist_ok=True)
            body = {
                "version": 1,
                "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                "problems": list(self._custom.values()),
            }
            fd, tmp_name = tempfile.mkstemp(prefix=".problems-", suffix=".tmp",
                                            dir=str(self.store_dir))
            try:
                with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
                    json.dump(body, fh, ensure_ascii=False, indent=2)
                    fh.write("\n")
                    fh.flush()
                    os.fsync(fh.fileno())
                os.replace(tmp_name, self.store_file)
            finally:
                try:
                    if os.path.exists(tmp_name):
                        os.remove(tmp_name)
                except OSError:
                    pass

    # ------------------------------------------------------------------ 查询
    def list_problems(self) -> List[dict]:
        with self._lock:
            builtin_ids = {p["id"] for p in BUILTIN_PROBLEMS}
            out = []
            for raw in BUILTIN_PROBLEMS:
                pid = raw["id"]
                if pid in self._custom:
                    out.append(problem_summary(self._custom[pid], "custom", True))
                else:
                    out.append(problem_summary(raw, "builtin", False))
            for pid, prob in self._custom.items():
                if pid not in builtin_ids:
                    out.append(problem_summary(prob, "custom", False))
            return out

    def get_problem(self, pid: str, full: bool = False) -> Optional[dict]:
        pid = str(pid or "").strip()
        if not pid:
            return None
        with self._lock:
            prob = self._custom.get(pid)
            if prob is None:
                prob = next((p for p in BUILTIN_PROBLEMS if p["id"] == pid), None)
            if prob is None:
                return None
            if full:
                return copy.deepcopy(prob)
            is_custom = pid in self._custom
            is_builtin = any(p["id"] == pid for p in BUILTIN_PROBLEMS)
            return problem_summary(prob, "custom" if is_custom else "builtin",
                                   bool(is_custom and is_builtin))

    # ------------------------------------------------------------------ 编辑
    def _new_id(self, prefix: str) -> str:
        while True:
            pid = f"{prefix}-{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}"
            if pid not in self._custom and not any(p["id"] == pid for p in BUILTIN_PROBLEMS):
                return pid

    def save_problem(self, raw: dict) -> dict:
        if not isinstance(raw, dict):
            raise QuizError("题目格式错误：应为对象")
        item = copy.deepcopy(raw)
        if not str(item.get("id") or "").strip():
            item["id"] = self._new_id("custom")
        if not str(item.get("source") or "").strip():
            item["source"] = "手工编辑"
        prob = parse_problem(item)
        with self._lock:
            self._custom[prob["id"]] = prob
            self._save()
        return self.get_problem(prob["id"], full=False)

    def delete_problem(self, pid: str) -> dict:
        pid = str(pid or "").strip()
        with self._lock:
            if pid in self._custom:
                del self._custom[pid]
                self._save()
                builtin = any(p["id"] == pid for p in BUILTIN_PROBLEMS)
                return {"deleted": pid, "restored_builtin": builtin}
            if any(p["id"] == pid for p in BUILTIN_PROBLEMS):
                raise QuizError("内置题不能直接删除；可先保存自定义覆盖版本，再删除覆盖")
            raise QuizError("没有这道自定义题")

    # ------------------------------------------------------------------ 导入
    def import_content(self, content: str, fmt: str = "json", name: str = "") -> dict:
        if not isinstance(content, str):
            raise QuizError("导入内容应为文本")
        raw_bytes = content.encode("utf-8", errors="replace")
        if len(raw_bytes) > MAX_IMPORT_BYTES:
            raise QuizError("导入文件过大（最大 2 MB）")
        fmt = (fmt or "").strip().lower()
        if fmt not in ("json", "sgf"):
            fmt = "sgf" if content.lstrip().startswith("(") else "json"

        if fmt == "sgf":
            problems = parse_sgf_problems(content, name=name)
        else:
            try:
                data = json.loads(content)
            except Exception as exc:
                raise QuizError(f"JSON 解析失败：{exc}") from None
            if isinstance(data, dict) and "problems" in data:
                rows = data.get("problems")
            elif isinstance(data, dict) and "board" in data:
                rows = [data]
            elif isinstance(data, list):
                rows = data
            else:
                raise QuizError("JSON 应为单题、题目数组或 {problems: [...]}")
            if not isinstance(rows, list):
                raise QuizError("JSON 中的 problems 应为数组")
            if len(rows) > MAX_IMPORT_PROBLEMS:
                raise QuizError(f"单次最多导入 {MAX_IMPORT_PROBLEMS} 道题")
            problems = []
            for index, raw in enumerate(rows, 1):
                if not isinstance(raw, dict):
                    raise QuizError(f"第 {index} 道题不是对象")
                item = copy.deepcopy(raw)
                if not str(item.get("id") or "").strip():
                    item["id"] = f"import-{int(time.time())}-{index:04d}-{secrets.token_hex(2)}"
                if not str(item.get("name") or "").strip() and name:
                    item["name"] = f"{name} #{index}"
                if not str(item.get("source") or "").strip():
                    item["source"] = f"JSON：{name}" if name else "JSON 导入"
                problems.append(parse_problem(item))

        if len(problems) > MAX_IMPORT_PROBLEMS:
            raise QuizError(f"单次最多导入 {MAX_IMPORT_PROBLEMS} 道题")

        imported = []
        skipped = 0
        errors = []
        builtin_ids = {p["id"] for p in BUILTIN_PROBLEMS}
        with self._lock:
            seen = set(self._custom) | builtin_ids
            for prob in problems:
                pid = prob["id"]
                if pid in seen:
                    skipped += 1
                    errors.append(f"{prob.get('name') or pid}：题目 ID 已存在，已跳过")
                    continue
                self._custom[pid] = prob
                seen.add(pid)
                imported.append(prob)
            if imported:
                self._save()
        return {
            "imported": len(imported),
            "skipped": skipped,
            "errors": errors[:30],
            "problems": [problem_summary(p, "custom", False) for p in imported],
            "store_file": str(self.store_file),
        }

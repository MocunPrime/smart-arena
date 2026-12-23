"""人机对弈难度定义（后端、前端与 KataGo 共用）。

难度采用围棋常见的 18 档分级：

* 级位：9级 → 1级（数字越小越强）
* 段位：1段 → 9段（数字越大越强）

难度不是只改显示名称：

* 启发式 AI 按难度改变候选范围与“最优手”概率；
* KataGo AI 按难度改变 ``maxVisits``，搜索量越大棋力越强；
* 房间各自保存难度，切换后从 AI 的下一手开始生效。
"""
from __future__ import annotations

from typing import Dict, List, Optional

#: 默认 5级，兼顾新手熟悉流程与正常对弈体验
DEFAULT_AI_DIFFICULTY = "5k"

#: 由易到强：9级 → 1级，1段 → 9段
AI_DIFFICULTY_ORDER = (
    "9k", "8k", "7k", "6k", "5k", "4k", "3k", "2k", "1k",
    "1d", "2d", "3d", "4d", "5d", "6d", "7d", "8d", "9d",
)

# key, 中文标签, maxVisits, 选择最优手概率, 探索候选比例, 最小候选池, 说明
_LEVEL_SPECS = (
    ("9k", "9级", 20, 0.200, 0.300, 8, "最弱档，经常尝试次优变化，适合熟悉落子与规则。"),
    ("8k", "8级", 30, 0.260, 0.270, 8, "会基本应对，但容易错过复杂变化。"),
    ("7k", "7级", 45, 0.320, 0.240, 7, "开始具备基础攻防，仍会主动尝试不同变化。"),
    ("6k", "6级", 60, 0.390, 0.210, 6, "能处理常见局部手段，计算深度较浅。"),
    ("5k", "5级", 80, 0.460, 0.180, 6, "默认档，适合日常入门练习与人机对弈。"),
    ("4k", "4级", 100, 0.530, 0.150, 5, "基础较稳，偶尔会走出次优手。"),
    ("3k", "3级", 120, 0.600, 0.120, 4, "攻防判断较完整，失误逐步减少。"),
    ("2k", "2级", 140, 0.670, 0.100, 4, "接近级位高段，重视局部要点与基本死活。"),
    ("1k", "1级", 160, 0.740, 0.080, 3, "级位最高档，着法较稳定。"),
    ("1d", "1段", 180, 0.800, 0.070, 3, "进入段位档，搜索量进一步提高。"),
    ("2d", "2段", 200, 0.850, 0.060, 3, "能够较稳定地把握常见攻防。"),
    ("3d", "3段", 225, 0.890, 0.050, 2, "计算更深入，较少选择明显次优手。"),
    ("4d", "4段", 250, 0.920, 0.040, 2, "具备较强局部计算与全局平衡能力。"),
    ("5d", "5段", 275, 0.950, 0.030, 2, "高段位档，重视复杂变化与关键着法。"),
    ("6d", "6段", 300, 0.970, 0.020, 2, "搜索量高，失误率很低。"),
    ("7d", "7段", 325, 0.985, 0.010, 2, "接近最高强度，尽量选择最佳变化。"),
    ("8d", "8段", 360, 0.995, 0.005, 2, "很高搜索量，仅保留极小探索概率。"),
    ("9d", "9段", 400, 1.000, 0.000, 1, "最高档，始终选择当前最佳着法并使用最高搜索量。"),
)

AI_DIFFICULTY_PROFILES: Dict[str, dict] = {
    key: {
        "label": label,
        "description": description,
        "max_visits": visits,
        "best_probability": probability,
        "explore_fraction": explore_fraction,
        "min_pool": min_pool,
    }
    for key, label, visits, probability, explore_fraction, min_pool, description in _LEVEL_SPECS
}

#: 兼容旧版四档名称、常见英文别名与中文写法
_ALIASES = {
    "beginner": "9k", "easy": "9k", "入门": "9k", "简单": "9k", "新手": "9k",
    "elementary": "5k", "novice": "5k", "初级": "5k",
    "intermediate": "1k", "medium": "1k", "normal": "1k", "中级": "1k", "普通": "1k",
    "advanced": "9d", "hard": "9d", "expert": "9d", "高级": "9d", "困难": "9d",
}

_CN_NUMBERS = {
    "一": "1", "二": "2", "三": "3", "四": "4", "五": "5",
    "六": "6", "七": "7", "八": "8", "九": "9",
}

for _key in AI_DIFFICULTY_ORDER:
    _number, _kind = _key[:-1], _key[-1]
    _cn_kind = "级" if _kind == "k" else "段"
    _ALIASES[_key] = _key
    _ALIASES[f"{_number}{_cn_kind}"] = _key
    _ALIASES[f"{_number}{'kyu' if _kind == 'k' else 'dan'}"] = _key
    _ALIASES[f"{'kyu' if _kind == 'k' else 'dan'}{_number}"] = _key
    for _cn_number, _digit in _CN_NUMBERS.items():
        if _digit == _number:
            _ALIASES[f"{_cn_number}{_cn_kind}"] = _key


def _normalize(value) -> str:
    text = str(value).strip().lower()
    return (text.replace(" ", "").replace("\t", "")
                .replace("級", "级").replace("段位", "段").replace("级位", "级"))


def parse_ai_difficulty(value, default: Optional[str] = None) -> Optional[str]:
    """解析难度；空值返回 ``default``，非法值返回 ``None``。

    支持 ``9k`` / ``9d`` / ``9级`` / ``9段`` / ``9kyu`` / ``9dan`` 等写法，
    并兼容旧版 ``beginner`` / ``elementary`` / ``intermediate`` / ``advanced``。
    """
    if value is None:
        return default
    text = _normalize(value)
    if not text:
        return default
    return _ALIASES.get(text)


def ai_difficulty_label(value, default: Optional[str] = None) -> str:
    key = parse_ai_difficulty(value)
    if key is None:
        return default if default is not None else str(
            AI_DIFFICULTY_PROFILES[DEFAULT_AI_DIFFICULTY]["label"])
    return str(AI_DIFFICULTY_PROFILES[key]["label"])


def ai_difficulty_options() -> List[dict]:
    """供 JSON API / 前端下拉框使用的有序 18 档选项。"""
    return [
        {
            "value": key,
            "label": AI_DIFFICULTY_PROFILES[key]["label"],
            "description": AI_DIFFICULTY_PROFILES[key]["description"],
        }
        for key in AI_DIFFICULTY_ORDER
    ]
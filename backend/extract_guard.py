"""
backend/extract_guard.py — §13.6.5 数据抽取防幻觉双铁律（互斥词拦截 + Quote-Before-Value 原文硬校验 + 表内守恒校核）

纯 Python 标准库实现，零外部依赖。
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

# 常见工程槽位互斥词表（Anti-Aliases）：防止口径串槽（如把地下室面积抽成地上面积、把建安费抽成总投资）
ANTI_ALIASES: Dict[str, List[str]] = {
    "above_ground_area": ["地下", "不计容", "地下面积", "地下建筑", "人防车库"],
    "underground_area": ["地上", "计容", "地上面积", "地上建筑"],
    "site_area": ["代征", "总建面", "总建筑面积", "建筑面积"],
    "total_investment": ["建安", "工程费", "单项", "不含", "工程建设其他费", "预备费"],
    "class_count": ["原规划", "现状旧", "原有班级", "旧校"],
    "eng_cost": ["总投资", "其他费", "预备费", "建设期利息"],
    "other_cost": ["总投资", "建安", "工程费", "预备费"],
    "reserve_cost": ["总投资", "建安", "工程费", "其他费"],
    "far": ["绿地率", "建筑密度"],
    "green_ratio": ["容积率", "建筑密度"],
}

_NORM_STRIP_RE = re.compile(
    r"[\s\u3000，,。\.、；;：:！？!\?（）\(\)【】\[\]《》<>“”\"'‘’\-—–~·/\\|]+"
)
_NUM_TOKEN_RE = re.compile(r"\d+(?:\.\d+)?")


def _normalize_for_match(text: str) -> str:
    if not text:
        return ""
    # 去除千分位逗号（在标点剥离前先标准化数字中的逗号）
    s = re.sub(r"(?<=\d),(?=\d{3}\b)", "", text)
    s = _NORM_STRIP_RE.sub("", s)
    return s.lower()


def _extract_numeric_tokens(text: str) -> List[str]:
    if not text:
        return []
    s = re.sub(r"(?<=\d),(?=\d{3}\b)", "", text)
    return _NUM_TOKEN_RE.findall(s)


def check_anti_alias_conflict(
    slot_key: str,
    raw_quote: str,
    extra_anti_aliases: Optional[Dict[str, List[str]]] = None,
) -> Optional[str]:
    """检查槽位引文是否命中互斥词（Anti-Alias）；命中返回冲突原因字符串，否则返回 None。"""
    if not slot_key or not raw_quote:
        return None
    forbidden: List[str] = list(ANTI_ALIASES.get(slot_key, []))
    if extra_anti_aliases and slot_key in extra_anti_aliases:
        for kw in extra_anti_aliases[slot_key]:
            if kw and kw not in forbidden:
                forbidden.append(kw)
    if not forbidden:
        return None

    quote_lower = raw_quote.lower()
    for kw in forbidden:
        if kw and kw.lower() in quote_lower:
            return f"槽位 {slot_key} 的引文命中互斥词『{kw}』，疑似口径串槽"
    return None


def verify_quote_in_source(raw_quote: str, source_text: str) -> bool:
    """
    Quote-Before-Value 原文硬校验：
    1. 去空白与中英文标点归一化后，执行精确子串命中；
    2. 对较长引文（归一化后 >= 12 字）启用滑动片段容错（覆盖换行/OCR 轻微缺损），
       但同时强制要求引文中出现的所有数字串均存在于原文中，杜绝“真句子+假数值”幻觉。
    """
    norm_q = _normalize_for_match(raw_quote)
    norm_src = _normalize_for_match(source_text)
    if not norm_q or not norm_src:
        return False

    if norm_q in norm_src:
        return True

    # 长句滑动片段容错
    if len(norm_q) >= 12:
        # 强制校核引文内所有数字在原文中真实出现
        q_nums = _extract_numeric_tokens(raw_quote)
        if q_nums:
            src_nums = set(_extract_numeric_tokens(source_text))
            for num in q_nums:
                if num not in src_nums and num not in norm_src:
                    return False

        win = min(10, max(6, len(norm_q) // 3))
        stride = max(2, win // 2)
        windows = [
            norm_q[i : i + win]
            for i in range(0, len(norm_q) - win + 1, stride)
        ]
        if norm_q[-win:] not in windows:
            windows.append(norm_q[-win:])
        if not windows:
            return False
        hits = sum(1 for w in windows if w in norm_src)
        return (hits / len(windows)) >= 0.65

    return False


def _to_float(val: Any) -> Optional[float]:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(val)
    if isinstance(val, dict):
        return _to_float(val.get("value"))
    if isinstance(val, str):
        s = val.strip().replace(",", "")
        m = re.search(r"-?\d+(?:\.\d+)?", s)
        if m:
            try:
                return float(m.group(0))
            except ValueError:
                return None
    return None


def check_table_conservation(
    slots_map: Dict[str, Any],
    tol_pct: float = 0.005,
) -> List[Dict[str, Any]]:
    """
    校验关键工程量与造价表内守恒关系：
    1. above_ground_area + underground_area == total_area
    2. eng_cost + other_cost + reserve_cost == total_investment
    返回失衡项列表，每项包含误差值、相对误差与精准重抽纠偏提示。
    """
    violations: List[Dict[str, Any]] = []

    above = _to_float(slots_map.get("above_ground_area"))
    under = _to_float(slots_map.get("underground_area"))
    total_area = _to_float(slots_map.get("total_area"))
    if above is not None and under is not None and total_area is not None and total_area > 0:
        calc_sum = above + under
        diff = round(calc_sum - total_area, 4)
        rel_err = abs(diff) / abs(total_area)
        if rel_err > tol_pct:
            violations.append(
                {
                    "rule": "area_conservation",
                    "equation": "above_ground_area + underground_area == total_area",
                    "expected": total_area,
                    "actual_sum": round(calc_sum, 4),
                    "diff": diff,
                    "rel_err_pct": round(rel_err * 100.0, 3),
                    "tolerance_pct": round(tol_pct * 100.0, 3),
                    "slots": ["above_ground_area", "underground_area", "total_area"],
                    "reextract_hint": (
                        f"面积表内守恒失衡：地上面积({above}) + 地下面积({under}) = {round(calc_sum, 4)}，"
                        f"与总建筑面积({total_area})相差 {diff:+.4f}（相对误差 {rel_err * 100:.2f}% > 容差 {tol_pct * 100:.2f}%）。"
                        "请重抽核查是否误将不计容面积/代征用地混入，或漏提地下人防/车库面积。"
                    ),
                }
            )

    eng = _to_float(slots_map.get("eng_cost"))
    other = _to_float(slots_map.get("other_cost"))
    reserve = _to_float(slots_map.get("reserve_cost"))
    total_inv = _to_float(slots_map.get("total_investment"))
    if (
        eng is not None
        and other is not None
        and reserve is not None
        and total_inv is not None
        and total_inv > 0
    ):
        calc_sum = eng + other + reserve
        diff = round(calc_sum - total_inv, 4)
        rel_err = abs(diff) / abs(total_inv)
        if rel_err > tol_pct:
            violations.append(
                {
                    "rule": "investment_conservation",
                    "equation": "eng_cost + other_cost + reserve_cost == total_investment",
                    "expected": total_inv,
                    "actual_sum": round(calc_sum, 4),
                    "diff": diff,
                    "rel_err_pct": round(rel_err * 100.0, 3),
                    "tolerance_pct": round(tol_pct * 100.0, 3),
                    "slots": ["eng_cost", "other_cost", "reserve_cost", "total_investment"],
                    "reextract_hint": (
                        f"投资表内守恒失衡：工程费用({eng}) + 工程建设其他费({other}) + 预备费({reserve}) = {round(calc_sum, 4)}，"
                        f"与总投资({total_inv})相差 {diff:+.4f}（相对误差 {rel_err * 100:.2f}% > 容差 {tol_pct * 100:.2f}%）。"
                        "请重抽核查是否误将单项工程费/建安费当作总投资，或遗漏土地/建设期利息口径。"
                    ),
                }
            )

    return violations


def guard_extracted_candidates(
    candidates: List[Dict[str, Any]],
    source_text: str,
    extra_anti_aliases: Optional[Dict[str, List[str]]] = None,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """
    批量防幻觉守卫：
    - 拦截互斥词冲突（code='anti_alias_conflict'）
    - 拦截原文未命中引文（code='unverified_quote'）
    - 对通过校验的候选项额外执行表内守恒检查，若失衡则附带 warning（code='table_conservation_mismatch'）
    返回 (filtered, warnings)。
    """
    filtered: List[Dict[str, Any]] = []
    warnings: List[Dict[str, Any]] = []

    for cand in candidates:
        if not isinstance(cand, dict):
            continue
        item = dict(cand)
        slot_key = str(item.get("slot_key") or item.get("key") or "").strip()
        raw_quote = str(item.get("raw_quote") or item.get("quote") or "").strip()

        conflict = check_anti_alias_conflict(slot_key, raw_quote, extra_anti_aliases=extra_anti_aliases)
        if conflict:
            warnings.append(
                {
                    "slot_key": slot_key,
                    "code": "anti_alias_conflict",
                    "reason": conflict,
                    "raw_quote": raw_quote,
                    "value": item.get("value"),
                }
            )
            continue

        if not verify_quote_in_source(raw_quote, source_text):
            warnings.append(
                {
                    "slot_key": slot_key,
                    "code": "unverified_quote",
                    "reason": f"槽位 {slot_key} 的引文未在原文中核验通过，已拦截疑似幻觉值",
                    "raw_quote": raw_quote,
                    "value": item.get("value"),
                }
            )
            continue

        item["quote_verified"] = True
        filtered.append(item)

    slots_map = {
        str(c.get("slot_key") or c.get("key") or ""): c.get("value")
        for c in filtered
        if (c.get("slot_key") or c.get("key"))
    }
    for viol in check_table_conservation(slots_map):
        warnings.append(
            {
                "slot_key": ",".join(viol["slots"]),
                "code": "table_conservation_mismatch",
                "reason": viol["reextract_hint"],
                "detail": viol,
            }
        )

    return filtered, warnings

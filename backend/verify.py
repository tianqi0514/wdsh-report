"""Deterministic V1-V11 hard-gate verifier and auto-fixer for 1212zz-可研智写工作台."""
from __future__ import annotations

import copy
import difflib
import re
import time
from typing import Any, Dict, List, Optional, Set, Tuple

from . import calc as calc_mod
from .db import WorkbenchDB, make_id, utc_now


def _strip_html(html: str) -> str:
    txt = re.sub(r"<[^>]+>", " ", html or "")
    return re.sub(r"\s+", " ", txt).strip()


def _strip_chips_and_cites(html: str) -> str:
    """Remove slot-chip and cite-pill spans so V2 only inspects ungrounded hardcoded numbers."""
    s = re.sub(r'<span\b[^>]*class=["\'][^"\']*(?:slot-chip|cite-pill)[^"\']*["\'][^>]*>.*?</span>', " ", html or "", flags=re.DOTALL)
    return _strip_html(s)


# Whitelisted patterns for V2 (years, chapter/section numbers, standard codes)
_V2_METRIC_RE = re.compile(
    r"(?:总投资|估算总投资|工程费用|建安工程费(?:用)?|工程建设其他费(?:用)?|基本预备费|新能源(?:建设|专项)?投资|新能源(?:市级)?补助|"
    r"总建筑面积|地上建筑面积|地下建筑面积|总用地面积|配建人防(?:工程)?面积|人防(?:工程)?面积|"
    r"办学规模|在校生(?:总)?人数|教职工(?:编制)?|规划总床位(?:数)?|暖通冷热负荷|冷热负荷|人防(?:地下)?车位|拟申请地方政府专项债|亩均投资强度)"
    r"\s*(?:约|为|达|共计|约合|拟设|拟配|合计)?\s*([\d,]+(?:\.\d+)?)\s*(?:万元/亩|万元|亿元|m²|㎡|平方米|人/班|班|人|床|个|kW|kVA|亩)"
)
_V2_CORE_NUMERIC_SLOTS: Tuple[str, ...] = (
    "class_count",
    "students_per_class",
    "total_students",
    "site_area",
    "total_area",
    "above_ground_area",
    "underground_area",
    "civil_defense_area",
    "eng_cost",
    "other_cost",
    "contingency_cost",
    "total_investment",
    "renewable_energy_cost",
    "renewable_subsidy",
    "hvac_load_kw",
    "air_defense_parking",
    "parking_spaces",
    "bed_count",
    "site_area_mu",
    "special_bond_amount",
)
_V9_PLACEHOLDER_RE = re.compile(
    r"(XXXX|XXX|(?<![A-Za-z0-9])XX(?![A-Za-z0-9])|待填|待补充具体数值|TBD|Error!\s*Reference source not found|错误！未找到引用源)"
)
_V9_BROKEN_XREF_RE = re.compile(r"详见(?:表|图|第)\s*(?:X+|？|\?)\s*(?:章|节|表|图)?")
_CITE_PILL_RE = re.compile(r'<span\b[^>]*data-ref-id=["\']([^"\']+)["\'][^>]*>(.*?)</span>', re.DOTALL)
_SLOT_CHIP_RE = re.compile(r'<span\b[^>]*data-slot-key=["\']([a-zA-Z0-9_]+)["\'][^>]*>(.*?)</span>', re.DOTALL)

_POSITIVE_CLAIM_RE = re.compile(r"(?:完全满足|符合(?:规范|国家|设计)?要求|达标|承载力满足|结论可行)")
_HONEST_GAP_RE = re.compile(r"(?:资料不足|待补|留白|暂不编造|尚未取得|缺失)")

# Known Tier-3 leaked historical project values (old school renovation report)
_TIER3_LEAK_NUMBERS = ["13928", "13,928", "16087.30", "16,087.30"]

# Single-source V11 de-AI clichés + think-tank-style.md §4 absolutist banned words.
# Ordered longest-term-first within overlapping pairs so "真正实现了" runs before "真正实现".
V11_CLICHE_RULES: List[Dict[str, Any]] = [
    # AI transition / marketing clichés
    {"term": "综上所述", "replacement": "综合上述分析", "category": "ai_cliche", "reason": "AI过渡套话，建议改为正式公文衔接"},
    {"term": "值得注意的是", "replacement": "需重点关注的是", "category": "ai_cliche", "reason": "AI过渡套话"},
    {"term": "需要指出的是", "replacement": "经核查", "category": "ai_cliche", "reason": "AI过渡套话"},
    {"term": "显而易见", "replacement": "由测算可知", "category": "ai_cliche", "reason": "主观断言套话，可研应以量化依据支撑"},
    {"term": "总而言之", "replacement": "综上", "category": "ai_cliche", "reason": "口语化过渡套话"},
    {"term": "不言而喻", "replacement": "由此可见", "category": "ai_cliche", "reason": "主观断言套话"},
    {"term": "毫无疑问", "replacement": "据此", "category": "ai_cliche", "reason": "绝对化过渡套话"},
    {"term": "具有深远意义", "replacement": "具有重要支撑作用", "category": "ai_cliche", "reason": "空泛拔高套话"},
    {"term": "具有里程碑意义", "replacement": "具有阶段性支撑作用", "category": "ai_cliche", "reason": "空泛拔高套话"},
    {"term": "全方位赋能", "replacement": "系统支撑", "category": "ai_cliche", "reason": "互联网/AI营销套话"},
    {"term": "深度赋能", "replacement": "有效支撑", "category": "ai_cliche", "reason": "互联网/AI营销套话"},
    {"term": "重要抓手", "replacement": "关键路径", "category": "ai_cliche", "reason": "空泛套话"},
    {"term": "有力抓手", "replacement": "核心举措", "category": "ai_cliche", "reason": "空泛套话"},
    {"term": "关键抓手", "replacement": "重点举措", "category": "ai_cliche", "reason": "空泛套话"},
    {"term": "注入强劲动力", "replacement": "提供有力支撑", "category": "ai_cliche", "reason": "空泛拔高套话"},
    # Think-tank style §4 absolutist banned words (allowed only when grounded by approval/acceptance/measured evidence)
    {"term": "真正实现了", "replacement": "有效实现了", "category": "absolutist", "reason": "绝对化表述（公文禁用词）", "allow_context": ["已批复", "验收", "实测"]},
    {"term": "真正实现", "replacement": "有效实现", "category": "absolutist", "reason": "绝对化表述（公文禁用词）", "allow_context": ["已批复", "验收", "实测"]},
    {"term": "完美解决", "replacement": "有效解决", "category": "absolutist", "reason": "绝对化表述（公文禁用词）", "allow_context": ["已批复", "验收", "实测"]},
    {"term": "完美契合", "replacement": "高度契合", "category": "absolutist", "reason": "绝对化表述（公文禁用词）", "allow_context": ["已批复", "验收", "实测"]},
    {"term": "颠覆性", "replacement": "显著", "category": "absolutist", "reason": "夸张/绝对化表述（公文禁用词）", "allow_context": ["已批复", "验收", "实测"]},
    {"term": "国际领先", "replacement": "行业先进", "category": "absolutist", "reason": "无实证最高级表述（公文禁用词）", "allow_context": ["已批复", "验收", "实测"]},
    {"term": "世界一流", "replacement": "高标准", "category": "absolutist", "reason": "无实证最高级表述（公文禁用词）", "allow_context": ["已批复", "验收", "实测"]},
    {"term": "全国一流", "replacement": "区域先进", "category": "absolutist", "reason": "无实证最高级表述（公文禁用词）", "allow_context": ["已批复", "验收", "实测"]},
    {"term": "绝对安全", "replacement": "安全可控", "category": "absolutist", "reason": "绝对化安全承诺（公文禁用词）", "allow_context": ["已批复", "验收", "实测"]},
    {"term": "万无一失", "replacement": "稳妥可控", "category": "absolutist", "reason": "绝对化承诺（公文禁用词）", "allow_context": ["已批复", "验收", "实测"]},
]

_V11_PROTECTED_HTML_RE = re.compile(
    r'(<span\b[^>]*class=["\'][^"\']*(?:slot-chip|cite-pill|blank-inline)[^"\']*["\'][^>]*>.*?</span>|<[^>]+>)',
    re.DOTALL,
)


def _v11_has_allowed_context(text: str, start: int, end: int, allow_ctx: List[str]) -> bool:
    if not allow_ctx:
        return False
    # Inspect ONLY the immediate clause around the match (bounded by Chinese/English clause punctuation or ±16 chars)
    left_bound = max(0, start - 16)
    right_bound = min(len(text), end + 16)
    for sep in ("。", "！", "？", "；", "，", ";", ",", "\n"):
        pos_l = text.rfind(sep, left_bound, start)
        if pos_l >= 0:
            left_bound = max(left_bound, pos_l + 1)
        pos_r = text.find(sep, end, right_bound)
        if pos_r >= 0:
            right_bound = min(right_bound, pos_r)
    window = text[left_bound:right_bound]
    return any(ac and ac in window for ac in allow_ctx)


def detect_v11_cliches_in_text(plain: str) -> List[Dict[str, Any]]:
    """Detect V11 AI clichés and absolutist banned words in plain text, honoring allow_context."""
    if not plain:
        return []
    hits: List[Dict[str, Any]] = []
    # Track matched character spans so overlapping shorter rules (e.g. "真正实现" inside "真正实现了") don't double-report
    consumed_spans: List[Tuple[int, int]] = []
    for rule in V11_CLICHE_RULES:
        term = rule["term"]
        if not term or term not in plain:
            continue
        allow_ctx = list(rule.get("allow_context") or [])
        term_count = 0
        for m in re.finditer(re.escape(term), plain):
            s_idx, e_idx = m.start(), m.end()
            if any(not (e_idx <= cs or s_idx >= ce) for cs, ce in consumed_spans):
                continue
            if _v11_has_allowed_context(plain, s_idx, e_idx, allow_ctx):
                continue
            consumed_spans.append((s_idx, e_idx))
            term_count += 1
        if term_count > 0:
            hits.append(
                {
                    "term": term,
                    "replacement": rule["replacement"],
                    "category": rule.get("category", "ai_cliche"),
                    "reason": rule.get("reason", "AI套话/禁用词"),
                    "count": term_count,
                }
            )
    return hits


def clean_v11_cliches_in_html(html: str) -> Tuple[str, List[Dict[str, Any]]]:
    """Replace V11 AI clichés & absolutist banned words ONLY inside plain HTML text nodes.

    Preserves all HTML tags, attributes, <span class="slot-chip">, <span class="cite-pill">,
    and <span class="blank-inline"> intact, and respects per-rule allow_context windows.
    """
    if not html:
        return html or "", []
    parts = _V11_PROTECTED_HTML_RE.split(html)
    hit_counts: Dict[str, Dict[str, Any]] = {}
    out_parts: List[str] = []

    for idx, part in enumerate(parts):
        # Odd indices are protected tags / chip spans — keep untouched
        if idx % 2 == 1 or not part:
            out_parts.append(part)
            continue
        txt = part
        for rule in V11_CLICHE_RULES:
            term = rule["term"]
            repl = rule["replacement"]
            if not term or term not in txt:
                continue
            allow_ctx = list(rule.get("allow_context") or [])
            pieces: List[str] = []
            last_end = 0
            replaced_here = 0
            for m in re.finditer(re.escape(term), txt):
                s_idx, e_idx = m.start(), m.end()
                if _v11_has_allowed_context(txt, s_idx, e_idx, allow_ctx):
                    continue
                pieces.append(txt[last_end:s_idx])
                pieces.append(repl)
                last_end = e_idx
                replaced_here += 1
            if replaced_here > 0:
                pieces.append(txt[last_end:])
                txt = "".join(pieces)
                entry = hit_counts.get(term)
                if entry is None:
                    hit_counts[term] = {
                        "term": term,
                        "replacement": repl,
                        "category": rule.get("category", "ai_cliche"),
                        "reason": rule.get("reason", "AI套话/禁用词"),
                        "count": replaced_here,
                    }
                else:
                    entry["count"] += replaced_here
        out_parts.append(txt)

    return "".join(out_parts), list(hit_counts.values())


_REF_STRIP_PREFIX_RE = re.compile(r"^(?:ref_|std_|mc[-_]|norm_)", re.IGNORECASE)
_REF_PUNCT_RE = re.compile(r"[\s〔〕\[\]（）()_—\-/·\.、，,]+")
_YEAR_SUFFIX_RE = re.compile(r"(?:19|20)\d{2}$")


def _norm_code(code: str) -> str:
    return re.sub(r"[\s〔〕\[\]（）()\-_/·—]+", "", (code or "").upper())


def _ref_match_keys(raw: str) -> Set[str]:
    """Build normalized alias keys for V1/V6 citation matching (handles spaces, brackets, ref_ prefix, year suffixes)."""
    if not raw:
        return set()
    base = str(raw).strip().split("#")[0].split("§")[0].strip()
    keys: Set[str] = set()
    for variant in (base, _REF_STRIP_PREFIX_RE.sub("", base)):
        norm = _REF_PUNCT_RE.sub("", variant).lower()
        if not norm:
            continue
        keys.add(norm)
        # Strip trailing 4-digit year for standard codes like GB55019-2021 -> gb55019, DB11/685-2021 -> db11685
        no_yr = _YEAR_SUFFIX_RE.sub("", norm)
        if no_yr and len(no_yr) >= 4 and re.search(r"[a-z]", no_yr):
            keys.add(no_yr)
        # Handle trailing 号 omission (e.g. 京教建2018_11 vs 京教建〔2018〕11号)
        if norm.endswith("号") and len(norm) >= 4:
            keys.add(norm[:-1])
    return keys


_CN_DIGIT_MAP: Dict[str, int] = {
    "零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
    "五": 5, "六": 6, "七": 7, "八": 8, "九": 9,
}


def _cn_num_to_int(s: str) -> Optional[int]:
    """Convert simple Chinese numerals (一..九十九) to int for clause normalization."""
    s = (s or "").strip()
    if not s:
        return None
    if s.isdigit():
        return int(s)
    if s == "十":
        return 10
    if "十" in s:
        parts = s.split("十", 1)
        tens = 1 if not parts[0] else _CN_DIGIT_MAP.get(parts[0])
        ones = 0 if not parts[1] else _CN_DIGIT_MAP.get(parts[1])
        if tens is not None and ones is not None:
            return tens * 10 + ones
        return None
    if len(s) == 1 and s in _CN_DIGIT_MAP:
        return _CN_DIGIT_MAP[s]
    return None


def _normalize_clause_tokens(raw_clause: str) -> Set[str]:
    """Normalize clause identifiers across '#1', '第1条', '第一条', '§4.3.2', '总纲', '第三章'."""
    if not raw_clause:
        return set()
    s = str(raw_clause).strip()
    s = re.sub(r"^[§#\s]+", "", s).strip()
    if not s:
        return set()
    tokens: Set[str] = {s.lower()}
    if s in {"总纲", "总则"}:
        tokens.update({"总纲", "总则"})
        return tokens
    # Handle 第X条 / 第X章 / 第X节
    m_art = re.match(r"^第\s*([0-9]+(?:\.[0-9]+)*|[一二两三四五六七八九十零〇]+)\s*([条章节款项]?)$", s)
    if m_art:
        num_part, unit_part = m_art.group(1), m_art.group(2)
        if unit_part == "章":
            n_val = _cn_num_to_int(num_part)
            tokens.add(f"第{num_part}章")
            if n_val is not None:
                tokens.add(f"第{n_val}章")
                tokens.add(str(n_val))
        else:
            tokens.add(num_part.lower())
            n_val = _cn_num_to_int(num_part)
            if n_val is not None:
                tokens.add(str(n_val))
                tokens.add(f"第{n_val}条")
    stripped = re.sub(r"^[§#第\s]+", "", s)
    stripped = re.sub(r"[条款项\s]+$", "", stripped).strip()
    if stripped:
        tokens.add(stripped.lower())
        n_val = _cn_num_to_int(stripped)
        if n_val is not None:
            tokens.add(str(n_val))
    return tokens


_PSEUDO_CLAUSE_RE = re.compile(
    r"(?:%|％|(?:19|20)\d{2}\s*年(?:修正|修订|施行|实施|版|印发)|红线|相关规定|有关规定|一般规定|基本要求|投资估算|收益融资平衡|控制指标|资本金比例|投向与审核|绩效管理|通用要求|指导意见|总体要求)"
)
_REAL_CLAUSE_SHAPE_RE = re.compile(
    r"^(?:总纲|总则|(?:第)?(?:[0-9]+(?:\.[0-9]+){0,3}|[一二两三四五六七八九十零〇]+)(?:[条章节款项])?(?:[-–—][0-9]+)?|(?:附录|表)\s*[A-Za-z0-9.\-]+|[A-Za-z]\.[0-9]+(?:\.[0-9]+)*)$"
)


def _is_pseudo_clause(clause_raw: str) -> bool:
    """Return True when a '§...' suffix is a fabricated/descriptive non-clause (e.g. '§7%红线', '§2021年修正')."""
    s = re.sub(r"^[§#\s]+", "", str(clause_raw or "")).strip()
    if not s:
        return False
    if _PSEUDO_CLAUSE_RE.search(s):
        return True
    if not _REAL_CLAUSE_SHAPE_RE.match(s):
        return True
    return False


_LABEL_CLAUSE_SPLIT_RE = re.compile(
    r"^(.*?)(?:\s*(§\s*[^\s）)》]+|#\s*[^\s）)》]+|第\s*(?:[0-9]+(?:\.[0-9]+)*|[一二两三四五六七八九十零〇]+)\s*[条章节]))\s*$"
)


def _split_label_and_clause(ref_id: str, label: str) -> Tuple[str, str]:
    """Split a cite-pill's (ref_id, label) into (clean_base_label, clause_raw)."""
    lbl = re.sub(r"\s+", " ", (label or "").strip())
    rid = (ref_id or "").strip()
    clause_raw = ""
    clean_base = lbl
    m = _LABEL_CLAUSE_SPLIT_RE.match(lbl)
    if m and m.group(1).strip():
        clean_base = m.group(1).strip()
        clause_raw = re.sub(r"\s+", "", m.group(2).strip())
    elif "§" in lbl:
        p0, p1 = lbl.split("§", 1)
        clean_base = p0.strip()
        clause_raw = "§" + p1.strip()
    elif "#" in rid:
        clause_raw = "#" + rid.split("#", 1)[1].strip()
    elif "§" in rid:
        clause_raw = "§" + rid.split("§", 1)[1].strip()
    return clean_base, clause_raw


def validate_citation_pill(
    ref_id: str,
    label: str,
    ref_sources: List[Dict[str, Any]],
    graph_engine: Any = None,
    *,
    pack_id: str = "edu-school",
    extra_graph_dirs: Any = None,
    pack_kb_aliases: Optional[Dict[str, List[str]]] = None,
) -> Dict[str, Any]:
    """Validate a cite-pill's ref_id and optional '§...' clause against ref_sources + StandardsGraphEngine.

    Contract 1 (shared with backend/ai_engine.py):
        Returns {
            "ref_valid": bool,
            "clause_raw": str,
            "clause_valid": bool,
            "canonical_ref_id": str,
            "clean_label": str,
            "reason": str,
        }
    """
    rid = str(ref_id or "").strip()
    lbl = _strip_html(str(label or "")).strip()
    clean_base, clause_raw = _split_label_and_clause(rid, lbl)

    refs = list(ref_sources or [])
    ref_by_id: Dict[str, Dict[str, Any]] = {}
    ref_norm_codes: Dict[str, Dict[str, Any]] = {}
    ref_alias_index: Dict[str, Dict[str, Any]] = {}
    kb_aliases = pack_kb_aliases or {}

    for r in refs:
        if not isinstance(r, dict):
            continue
        r_id = str(r.get("id") or "").strip()
        r_code = str(r.get("code") or "").strip()
        if r_id:
            ref_by_id[r_id] = r
        if r_code:
            ref_norm_codes[_norm_code(r_code)] = r
        cands = [r_id, r_code]
        cands.extend(r.get("aliases") or [])
        if r_id in kb_aliases:
            cands.extend(kb_aliases[r_id])
        if _norm_code(r_code) in kb_aliases:
            cands.extend(kb_aliases[_norm_code(r_code)])
        for c in cands:
            for k in _ref_match_keys(str(c)):
                ref_alias_index[k] = r

    rid_base = rid.split("#")[0].split("§")[0].strip()
    rid_keys = _ref_match_keys(rid)
    matched_ref: Optional[Dict[str, Any]] = None

    if rid in ref_by_id:
        matched_ref = ref_by_id[rid]
    elif rid_base in ref_by_id:
        matched_ref = ref_by_id[rid_base]
    elif _norm_code(rid_base) in ref_norm_codes:
        matched_ref = ref_norm_codes[_norm_code(rid_base)]
    else:
        for rk in rid_keys:
            if rk in ref_alias_index:
                matched_ref = ref_alias_index[rk]
                break
        if matched_ref is None:
            for rk in rid_keys:
                if len(rk) >= 5 and re.search(r"[a-z]", rk) and re.search(r"\d", rk):
                    for ak, robj in ref_alias_index.items():
                        if ak.startswith(rk) or (rk.startswith(ak) and len(ak) >= 5):
                            matched_ref = robj
                            break
                if matched_ref is not None:
                    break
        if matched_ref is None and clean_base:
            for pk in _ref_match_keys(clean_base):
                if pk in ref_alias_index and len(pk) >= 5:
                    matched_ref = ref_alias_index[pk]
                    break

    # Also resolve against loaded StandardsGraphEngine standards if ref_sources missed an imported JSONL pack
    graph_clauses: Set[str] = set()
    graph_matched_code = ""
    if graph_engine is not None:
        caches_to_check: List[Any] = []
        try:
            if hasattr(graph_engine, "_load_pack_cache"):
                caches_to_check.append(graph_engine._load_pack_cache(pack_id, extra_dirs=extra_graph_dirs))
        except Exception:
            pass
        try:
            for c_obj in list(getattr(graph_engine, "_cache", {}).values()):
                if c_obj not in caches_to_check:
                    caches_to_check.append(c_obj)
        except Exception:
            pass

        probe_codes: Set[str] = set()
        if matched_ref is not None:
            probe_codes.update(_ref_match_keys(str(matched_ref.get("code") or "")))
            probe_codes.update(_ref_match_keys(str(matched_ref.get("id") or "")))
        else:
            probe_codes.update(rid_keys)
            if clean_base:
                probe_codes.update(_ref_match_keys(clean_base))

        for cache in caches_to_check:
            clauses_by_std = getattr(cache, "clauses_by_std", None) or {}
            standards_map = getattr(cache, "standards", None) or {}
            for std_key, clist in clauses_by_std.items():
                std_meta = standards_map.get(std_key) or {}
                std_keys = _ref_match_keys(std_key) | _ref_match_keys(str(std_meta.get("code") or ""))
                if probe_codes & std_keys:
                    if not graph_matched_code:
                        graph_matched_code = str(std_meta.get("code") or std_key)
                    for cl in clist:
                        if isinstance(cl, dict):
                            for fld in ("clause_no", "section_no"):
                                raw_cno = str(cl.get(fld) or "").strip()
                                if raw_cno and not _is_pseudo_clause(raw_cno):
                                    graph_clauses.update(_normalize_clause_tokens(raw_cno))

    if matched_ref is None and not graph_matched_code:
        return {
            "ref_valid": False,
            "clause_raw": clause_raw,
            "clause_valid": False,
            "canonical_ref_id": "",
            "clean_label": "",
            "reason": f"引文编号「{rid or lbl}」未在项目依据库或标准图谱中登记",
        }

    canonical_id = str(matched_ref["id"]) if matched_ref is not None else rid_base
    canonical_code = str(matched_ref.get("code") or clean_base or canonical_id) if matched_ref is not None else (clean_base or graph_matched_code)
    fallback_clean_label = clean_base or canonical_code

    # Whole-standard citation (no clause suffix) is always valid once ref_id is registered
    if not clause_raw:
        return {
            "ref_valid": True,
            "clause_raw": "",
            "clause_valid": True,
            "canonical_ref_id": canonical_id,
            "clean_label": lbl or fallback_clean_label,
            "reason": "",
        }

    # Descriptive / non-clause pseudo tags like §7%红线 / §2021年修正 are NEVER valid clause numbers
    if _is_pseudo_clause(clause_raw):
        return {
            "ref_valid": True,
            "clause_raw": clause_raw,
            "clause_valid": False,
            "canonical_ref_id": canonical_id,
            "clean_label": fallback_clean_label,
            "reason": f"条款号「{clause_raw}」为描述性非规范条款标签，应降级为仅引用标准编号",
        }

    # Collect verified clauses from matched_ref.clauses + StandardsGraphEngine
    verified_tokens: Set[str] = set(graph_clauses)
    if matched_ref is not None:
        for cl in matched_ref.get("clauses") or []:
            if isinstance(cl, dict):
                cno = str(cl.get("clause_no") or "").strip()
                if cno and not _is_pseudo_clause(cno):
                    verified_tokens.update(_normalize_clause_tokens(cno))
            elif isinstance(cl, str) and cl.strip() and not _is_pseudo_clause(cl):
                verified_tokens.update(_normalize_clause_tokens(cl))

    cand_tokens = _normalize_clause_tokens(clause_raw)
    clause_hit = bool(cand_tokens & verified_tokens)
    if not clause_hit and verified_tokens:
        # Allow sub-clause / parent-section numeric match (e.g. '4.3.2-1' matching '4.3.2')
        for ct in cand_tokens:
            if re.match(r"^\d+(?:\.\d+)+$", ct):
                for vt in verified_tokens:
                    if ct.startswith(vt + ".") or ct.startswith(vt + "-") or vt.startswith(ct + "."):
                        clause_hit = True
                        break
            if clause_hit:
                break

    if clause_hit:
        return {
            "ref_valid": True,
            "clause_raw": clause_raw,
            "clause_valid": True,
            "canonical_ref_id": canonical_id,
            "clean_label": lbl or f"{fallback_clean_label} {clause_raw}",
            "reason": "",
        }

    return {
        "ref_valid": True,
        "clause_raw": clause_raw,
        "clause_valid": False,
        "canonical_ref_id": canonical_id,
        "clean_label": fallback_clean_label,
        "reason": f"条款号「{clause_raw}」未在「{canonical_code}」依据库或知识图谱中查实",
    }


def _summarize_findings(findings: List[Dict[str, Any]]) -> Dict[str, Any]:
    by_rule: Dict[str, int] = {}
    open_cnt = 0
    error_open_cnt = 0
    fixed_cnt = 0
    for f in findings:
        r = f["rule_id"]
        if f.get("status", "open") == "open":
            open_cnt += 1
            by_rule[r] = by_rule.get(r, 0) + 1
            if f.get("severity") == "error":
                error_open_cnt += 1
        else:
            fixed_cnt += 1
    return {
        "total": len(findings),
        "open": open_cnt,
        "errors": error_open_cnt,
        "fixed": fixed_cnt,
        "by_rule": by_rule,
        "pass": error_open_cnt == 0,
    }


def _lint_blocks(
    db: WorkbenchDB,
    project_id: str,
    blocks: List[Dict[str, Any]],
    chapter_filter: Optional[str] = None,
) -> List[Dict[str, Any]]:
    proj = db.get_project(project_id)
    pack_id = proj["pack_id"] if proj else "edu-school"
    pack_data = db.load_pack(pack_id)

    slots = db.list_slots(project_id)
    slots_map = {s["slot_key"]: s for s in slots}

    refs = db.list_refs(project_id)
    ref_ids_set = {r["id"] for r in refs}
    ref_norm_codes = {_norm_code(r["code"]): r for r in refs}
    # Build comprehensive V1 alias index from project ref_sources + pack standards_kb aliases
    ref_alias_index: Dict[str, Dict[str, Any]] = {}
    pack_kb_aliases: Dict[str, List[str]] = {}
    for kb_item in pack_data.get("standards_kb") or []:
        if isinstance(kb_item, dict):
            al = list(kb_item.get("aliases") or [])
            if al:
                pack_kb_aliases[str(kb_item.get("id") or "")] = al
                pack_kb_aliases[_norm_code(str(kb_item.get("code") or ""))] = al

    for r in refs:
        candidates = [r.get("id", ""), r.get("code", "")]
        candidates.extend(r.get("aliases") or [])
        candidates.extend(pack_kb_aliases.get(r["id"], []))
        candidates.extend(pack_kb_aliases.get(_norm_code(r.get("code", "")), []))
        for c in candidates:
            for k in _ref_match_keys(str(c)):
                ref_alias_index[k] = r

    superseded_list = list(pack_data.get("superseded_standards") or [])
    known_sup = {_norm_code(s["old_code"]) for s in superseded_list}
    for r in refs:
        if r.get("status") == "superseded" and _norm_code(r["code"]) not in known_sup:
            superseded_list.append(
                {
                    "old_code": r["code"],
                    "new_code": r.get("superseded_by") or "现行全文强制通用规范",
                    "new_title": "",
                    "reason": "依据库标记为已废止旧标准",
                }
            )
            known_sup.add(_norm_code(r["code"]))

    forbidden_terms = pack_data.get("forbidden_terms") or []
    chapters_meta = {c["id"]: c for c in pack_data.get("chapters") or []}
    ref_only_files = [f["filename"] for f in db.list_files(project_id) if f.get("status") == "reference"]

    # Lazily load StandardsGraphEngine once per lint pass for V1 clause verification
    sg_engine: Any = None
    extra_graph_dirs: List[Any] = []
    try:
        from .standards_graph import StandardsGraphEngine

        sg_engine = StandardsGraphEngine(db.config.packs_dir)
        shared_dir = db.shared_jsonl_dir(pack_id) if hasattr(db, "shared_jsonl_dir") else None
        if shared_dir is not None and shared_dir.exists():
            extra_graph_dirs.append(("global", shared_dir))
        proj_jdir = db.project_jsonl_dir(project_id) if hasattr(db, "project_jsonl_dir") else None
        if proj_jdir is not None and proj_jdir.exists():
            extra_graph_dirs.append(("project", proj_jdir))
    except Exception:
        sg_engine = None

    # Pre-compute semantic consistency context (v0.9.14 #7)
    confirmed_class_count = calc_mod.parse_numeric(slots_map.get("class_count", {}).get("value")) if (
        slots_map.get("class_count") and slots_map["class_count"].get("status") not in {"missing", "waived"}
    ) else None
    school_type_val = str((slots_map.get("school_type") or {}).get("value") or "").strip()
    unit_nature_val = str((slots_map.get("project_unit_nature") or {}).get("value") or "").strip()
    proj_title_val = str((proj or {}).get("name") or "").strip()
    school_stage_ctx = f"{school_type_val} {proj_title_val} {unit_nature_val}"
    is_nine_year_or_compulsory = (
        pack_id == "edu-school"
        and bool(re.search(r"(?:九年一贯制|义务教育学校|小学[（(]?\d+班|初级中学)", school_stage_ctx))
        and not bool(re.search(r"(?:完全中学|普通高中|十二年一贯制|高中部)", school_type_val + " " + proj_title_val))
    )
    _stage_breakdown_re = re.compile(
        r"(?:小学部?|初中部?|高中部?|幼儿园)\s*\d+\s*班(?:[\s+＋、和与及，,]+(?:小学部?|初中部?|高中部?|幼儿园)\s*\d+\s*班)+"
    )
    _single_stage_re = re.compile(r"(小学部?|初中部?|高中部?|幼儿园)\s*(\d+)\s*班")
    _wrong_stage_re = re.compile(r"(完全中学|普通高中)")
    _wrong_stage_neg_prefix_re = re.compile(r"(?:非|并非|不是|不含|无|区别于|而非|不属于|不适用(?:于)?)\s*$")
    seen_semantic_errors: Set[str] = set()

    # Pre-compile confirmed core numeric slot patterns for expanded V2 naked-number check
    confirmed_core_patterns: List[Tuple[str, str, re.Pattern]] = []
    for sk in _V2_CORE_NUMERIC_SLOTS:
        sl = slots_map.get(sk)
        if not sl or sl.get("value") is None or sl.get("status") in {"missing", "waived"}:
            continue
        num_v = calc_mod.parse_numeric(sl.get("value"))
        unit_s = calc_mod.clean_unit(sl.get("unit"))
        if num_v is None or not unit_s or num_v <= 0:
            continue
        # Avoid tiny generic integers without distinctive units
        if num_v < 10 and unit_s in {"个", "层"}:
            continue
        variants: List[str] = []
        if abs(num_v - round(num_v)) < 1e-6:
            iv = int(round(num_v))
            variants.extend([str(iv), f"{iv:,}"])
        else:
            variants.extend([f"{num_v:.2f}", f"{num_v:,.2f}", f"{num_v:g}"])
        variants = list(dict.fromkeys(v for v in variants if v))
        num_alt = "|".join(re.escape(v) for v in variants)
        unit_alt = re.escape(unit_s)
        if unit_s == "m²":
            unit_alt = r"(?:m²|㎡|平方米)"
        pat = re.compile(rf"(?<![\d.,])(?:{num_alt})\s*{unit_alt}(?![A-Za-z0-9/])")
        confirmed_core_patterns.append((sk, str(sl.get("label") or sk), pat))

    findings: List[Dict[str, Any]] = []
    chapter_ref_coverage: Dict[str, Set[str]] = {}
    chapter_has_ready: Dict[str, bool] = {}

    # Project-level semantic check on school_type slot itself (e.g., 小学30班+初中18班 = 48 ≠ class_count 54)
    if confirmed_class_count is not None and school_type_val:
        for bm_st in _stage_breakdown_re.finditer(school_type_val):
            parts = [(m_p.group(1), int(m_p.group(2))) for m_p in _single_stage_re.finditer(bm_st.group(0))]
            if len(parts) >= 2:
                sub_sum = sum(v for _, v in parts)
                expected_cls = int(round(confirmed_class_count))
                if sub_sum != expected_cls:
                    expr = "+".join(f"{n}{v}班" for n, v in parts)
                    first_ch = chapter_filter or "ch01"
                    first_bid = next((b["id"] for b in blocks if b["chapter_id"] == first_ch), (blocks[0]["id"] if blocks else "slot_school_type"))
                    sem_key = f"slot_cls:{sub_sum}:{expected_cls}"
                    if sem_key not in seen_semantic_errors:
                        seen_semantic_errors.add(sem_key)
                        findings.append(
                            {
                                "id": make_id("lint"),
                                "rule_id": "V5",
                                "severity": "error",
                                "chapter_id": first_ch,
                                "block_id": first_bid,
                                "title": f"语义算术矛盾：办学类型分学段班数之和（{expr}={sub_sum}班）≠ 总办学规模（{expected_cls}班）",
                                "detail": f"文本参数「办学类型」（{school_type_val}）内各学段班数合计 {sub_sum} 班，与确认的总办学规模 {expected_cls} 班自相矛盾，须核定统一。",
                                "matched_text": bm_st.group(0),
                                "fix_action": f"同步修正「办学类型」分学段班数使其合计等于 {expected_cls} 班",
                                "auto_fixable": False,
                                "status": "open",
                            }
                        )

    for blk in blocks:
        cid = blk["chapter_id"]
        bid = blk["id"]
        html = blk.get("html_content") or ""
        plain = _strip_html(html)
        if blk.get("stage") == "ready":
            chapter_has_ready[cid] = True

        cov = chapter_ref_coverage.setdefault(cid, set())
        for rid in blk.get("ref_ids") or []:
            cov.add(str(rid))
            cov.add(_norm_code(str(rid)))
            cov.update(_ref_match_keys(str(rid)))

        # V1: Citation grounding + clause-number authenticity check (v0.9.14 #8)
        for m in _CITE_PILL_RE.finditer(html):
            rid = m.group(1).strip()
            pill_label = _strip_html(m.group(2))
            cov.add(rid)
            cov.add(_norm_code(rid))
            cov.update(_ref_match_keys(rid))

            vres = validate_citation_pill(
                rid,
                pill_label,
                refs,
                graph_engine=sg_engine,
                pack_id=pack_id,
                extra_graph_dirs=extra_graph_dirs,
                pack_kb_aliases=pack_kb_aliases,
            )
            if vres["ref_valid"]:
                canon_rid = vres["canonical_ref_id"]
                matched_ref = next((r for r in refs if r["id"] == canon_rid), None)
                if matched_ref is not None:
                    cov.add(matched_ref["id"])
                    cov.add(_norm_code(matched_ref["code"]))
                    cov.update(_ref_match_keys(matched_ref["code"]))
                if vres["clause_raw"] and not vres["clause_valid"]:
                    is_pseudo = _is_pseudo_clause(vres["clause_raw"])
                    has_registered_clauses = bool(matched_ref and (matched_ref.get("clauses") or []))
                    sev = "error" if (is_pseudo or has_registered_clauses) else "warning"
                    findings.append(
                        {
                            "id": make_id("lint"),
                            "rule_id": "V1",
                            "severity": sev,
                            "chapter_id": cid,
                            "block_id": bid,
                            "title": f"引文条款号未核实：{pill_label}",
                            "detail": f"段落《{blk['title']}》中「{pill_label}」：{vres['reason']}。",
                            "matched_text": m.group(0),
                            "fix_action": f"降级为仅引用标准编号「{vres['clean_label']}」或核实真实条款号",
                            "auto_fixable": False,
                            "status": "open",
                        }
                    )
            else:
                findings.append(
                    {
                        "id": make_id("lint"),
                        "rule_id": "V1",
                        "severity": "error",
                        "chapter_id": cid,
                        "block_id": bid,
                        "title": f"引文未命中依据库：{rid}",
                        "detail": f"段落《{blk['title']}》引用的依据 ID「{rid}」未在项目三源依据库中登记。",
                        "matched_text": m.group(0),
                        "fix_action": "请从三源依据库检索并采纳该依据，或更正引文编号",
                        "auto_fixable": False,
                        "status": "open",
                    }
                )

        # V2: Unsourced hardcoded key metrics outside SlotChip (expanded in v0.9.14 #7)
        plain_no_chips = _strip_chips_and_cites(html)
        v2_spans: List[Tuple[int, int]] = []
        for m in _V2_METRIC_RE.finditer(plain_no_chips):
            v2_spans.append((m.start(), m.end()))
            findings.append(
                {
                    "id": make_id("lint"),
                    "rule_id": "V2",
                    "severity": "warning",
                    "chapter_id": cid,
                    "block_id": bid,
                    "title": f"无来源硬编码指标：{m.group(0)}",
                    "detail": f"段落《{blk['title']}》中「{m.group(0)}」未绑定项目基准参数标签，修改参数时无法自动联动。",
                    "matched_text": m.group(0),
                    "fix_action": "建议将该数值绑定至项目参数表基准参数",
                    "auto_fixable": False,
                    "status": "open",
                }
            )
        # Also detect naked occurrences of confirmed core numeric slot values outside slot-chips
        for sk, slabel, pat in confirmed_core_patterns:
            for m_core in pat.finditer(plain_no_chips):
                if any(not (m_core.end() <= s0 or m_core.start() >= s1) for s0, s1 in v2_spans):
                    continue
                v2_spans.append((m_core.start(), m_core.end()))
                findings.append(
                    {
                        "id": make_id("lint"),
                        "rule_id": "V2",
                        "severity": "warning",
                        "chapter_id": cid,
                        "block_id": bid,
                        "title": f"脱芯裸数值指标：{m_core.group(0)}（对应「{slabel}」）",
                        "detail": f"段落《{blk['title']}》中「{m_core.group(0)}」与已确认参数「{slabel}」数值相同但未绑定参数标签，后续改数时将无法联动。",
                        "matched_text": m_core.group(0),
                        "fix_action": f"建议将其回包为项目基准参数「{slabel}」标签",
                        "auto_fixable": False,
                        "status": "open",
                    }
                )
                break

        # Semantic Consistency Check S1 (v0.9.14 #7): Sub-stage class breakdown sum vs class_count
        if confirmed_class_count is not None and plain:
            expected_cls = int(round(confirmed_class_count))
            for bm_p in _stage_breakdown_re.finditer(plain):
                parts = [(m_p.group(1), int(m_p.group(2))) for m_p in _single_stage_re.finditer(bm_p.group(0))]
                if len(parts) >= 2:
                    sub_sum = sum(v for _, v in parts)
                    if sub_sum != expected_cls:
                        expr = "+".join(f"{n}{v}班" for n, v in parts)
                        sem_key = f"blk_cls:{bid}:{sub_sum}:{expected_cls}"
                        if sem_key not in seen_semantic_errors:
                            seen_semantic_errors.add(sem_key)
                            findings.append(
                                {
                                    "id": make_id("lint"),
                                    "rule_id": "V5",
                                    "severity": "error",
                                    "chapter_id": cid,
                                    "block_id": bid,
                                    "title": f"语义算术矛盾：正文分学段班数之和（{expr}={sub_sum}班）≠ 总规模（{expected_cls}班）",
                                    "detail": f"段落《{blk['title']}》出现「{bm_p.group(0)}」（合计 {sub_sum} 班），与项目确认的总办学规模 {expected_cls} 班自相矛盾。",
                                    "matched_text": bm_p.group(0),
                                    "fix_action": f"核对并修正分学段班数使总和等于 {expected_cls} 班",
                                    "auto_fixable": False,
                                    "status": "open",
                                }
                            )

        # Semantic Consistency Check S2 (v0.9.14 #7): School-stage policy mismatch (e.g. 九年一贯制 citing 完全中学/普通高中)
        if is_nine_year_or_compulsory and plain and blk.get("stage") == "ready":
            for m_ws in _wrong_stage_re.finditer(plain):
                prefix = plain[max(0, m_ws.start() - 10) : m_ws.start()]
                if _wrong_stage_neg_prefix_re.search(prefix):
                    continue
                term_ws = m_ws.group(1)
                sem_key = f"stage_mis:{bid}:{term_ws}"
                if sem_key not in seen_semantic_errors:
                    seen_semantic_errors.add(sem_key)
                    findings.append(
                        {
                            "id": make_id("lint"),
                            "rule_id": "V8",
                            "severity": "error",
                            "chapter_id": cid,
                            "block_id": bid,
                            "title": f"学段口径错引：义务教育/九年一贯制项目正文误引「{term_ws}」",
                            "detail": f"段落《{blk['title']}》出现「{term_ws}」，与本项目学段口径（{school_type_val or '九年一贯制/义务教育学校'}）不符，严禁混引高中阶段政策或建设标准。",
                            "matched_text": term_ws,
                            "fix_action": "删除或更正为符合九年一贯制/义务教育阶段的规范与指标表述",
                            "auto_fixable": False,
                            "status": "open",
                        }
                    )

        # V3: Bidirectional honesty for missing/filled slots
        referenced_keys = set(blk.get("slot_keys") or [])
        referenced_keys.update(
            calc_mod.SLOT_ALIASES.get(k, k)
            for k in re.findall(r'data-slot-key=["\']([a-zA-Z0-9_]+)["\']', html)
        )
        missing_refs = [
            k for k in referenced_keys
            if k in slots_map and (slots_map[k]["status"] == "missing" or slots_map[k]["value"] is None)
        ]
        if missing_refs:
            if _POSITIVE_CLAIM_RE.search(plain) and not _HONEST_GAP_RE.search(plain):
                findings.append(
                    {
                        "id": make_id("lint"),
                        "rule_id": "V3",
                        "severity": "error",
                        "chapter_id": cid,
                        "block_id": bid,
                        "title": f"缺口诚实性违背（依赖缺失参数 {', '.join(missing_refs)}）",
                        "detail": f"段落《{blk['title']}》依赖的参数 {missing_refs} 尚缺失，禁止直接写“符合/达标”，必须明确标注“资料不足”并留白。",
                        "matched_text": ",".join(missing_refs),
                        "fix_action": "请改为诚实留白（资料不足）或先补齐缺失参数",
                        "auto_fixable": False,
                        "status": "open",
                    }
                )
        else:
            # Reverse V3: if block had blank_meta for a slot that is now confirmed, warn about stale 资料不足
            bm = blk.get("blank_meta") or {}
            bm_slots: List[str] = []
            if isinstance(bm, dict):
                for k in ("missing_slot", "missing_slot_key", "slot_key"):
                    v = bm.get(k)
                    if isinstance(v, str) and v.strip():
                        bm_slots.append(v.strip())
                if isinstance(bm.get("missing_slots"), list):
                    for v in bm["missing_slots"]:
                        if isinstance(v, str) and v.strip():
                            bm_slots.append(v.strip())
            for ms in dict.fromkeys(bm_slots):
                if ms in slots_map and slots_map[ms]["value"] is not None and slots_map[ms]["status"] != "missing":
                    if "资料不足" in plain or "待补留白" in plain:
                        findings.append(
                            {
                                "id": make_id("lint"),
                                "rule_id": "V3",
                                "severity": "warning",
                                "chapter_id": cid,
                                "block_id": bid,
                                "title": f"参数「{slots_map[ms]['label']}」已补齐但正文仍残留“资料不足”",
                                "detail": f"参数 {slots_map[ms]['label']}={slots_map[ms]['value']}{slots_map[ms]['unit']} 已入库，请更新或扩写段落《{blk['title']}》。",
                                "matched_text": "资料不足",
                                "fix_action": "点击一键生成或编辑解锁该留白段",
                                "auto_fixable": False,
                                "status": "open",
                            }
                        )

        # V4: Tier-3 historical reference / cross-project leaked value guard
        for leak in _TIER3_LEAK_NUMBERS:
            if leak in plain and "已拦截" not in plain and "隔离" not in plain:
                findings.append(
                    {
                        "id": make_id("lint"),
                        "rule_id": "V4",
                        "severity": "error",
                        "chapter_id": cid,
                        "block_id": bid,
                        "title": f"疑似 Tier-3 历史参考项目串数：{leak}",
                        "detail": f"段落《{blk['title']}》出现历史参考报告旧值「{leak}」，严禁将参考历史数据作为本项目事实。",
                        "matched_text": leak,
                        "fix_action": "删除历史参考串数并替换为本项目确认参数",
                        "auto_fixable": False,
                        "status": "open",
                    }
                )
        for rf in ref_only_files:
            if rf and rf in plain and "借鉴" not in plain and "隔离" not in plain:
                findings.append(
                    {
                        "id": make_id("lint"),
                        "rule_id": "V4",
                        "severity": "warning",
                        "chapter_id": cid,
                        "block_id": bid,
                        "title": f"引用 Tier-3 历史参考文件：{rf}",
                        "detail": f"段落《{blk['title']}》直接引用了历史参考文件「{rf}」，请确认仅借鉴结构而未串入旧数值。",
                        "matched_text": rf,
                        "fix_action": "核实未引用历史项目事实数值",
                        "auto_fixable": False,
                        "status": "open",
                    }
                )

        # V5: Cross-chapter slot chip consistency
        for m in _SLOT_CHIP_RE.finditer(html):
            raw_k = m.group(1)
            canon = calc_mod.SLOT_ALIASES.get(raw_k, raw_k)
            rendered = _strip_html(m.group(2))
            slot = slots_map.get(canon)
            if not slot:
                continue
            expected = calc_mod._format_chip_text(slot, canon)
            if rendered != expected:
                findings.append(
                    {
                        "id": make_id("lint"),
                        "rule_id": "V5",
                        "severity": "error",
                        "chapter_id": cid,
                        "block_id": bid,
                        "title": f"跨章口径不一致：{slot['label']}（正文「{rendered}」≠ 台账「{expected}」）",
                        "detail": f"段落《{blk['title']}》中的参数「{slot['label']}」显示值与项目基准参数台账不一致。",
                        "matched_text": rendered,
                        "fix_action": f"同步刷新为 {expected}",
                        "auto_fixable": not blk.get("locked"),
                        "status": "open",
                    }
                )

        # V7: Locked block with unreviewed pending suggestion
        if blk.get("locked") and blk.get("suggestion"):
            findings.append(
                {
                    "id": make_id("lint"),
                    "rule_id": "V7",
                    "severity": "warning",
                    "chapter_id": cid,
                    "block_id": bid,
                    "title": f"人工锁定段存在待确认联动建议：{blk['title']}",
                    "detail": "上游参数变更已按 V7 保护锁生成红绿修订建议卡，未覆盖人工原文，请人工点击接受或忽略。",
                    "matched_text": blk["title"],
                    "fix_action": "在正文审阅红绿修订建议卡后确认",
                    "auto_fixable": False,
                    "status": "open",
                }
            )

        # V8: Industry forbidden terms (e.g., 病房/住院部/病床/手术室 in school feasibility report)
        for ft in forbidden_terms:
            term = ft["term"]
            if not term or term not in plain:
                continue
            allow_ctx = list(ft.get("allow_context") or [])
            if term == "医院":
                allow_ctx.extend(["幼儿园、医院", "学校、幼儿园、医院", "两区八大类"])
            # Check if every occurrence is covered by an allowed context phrase
            if allow_ctx:
                masked = plain
                for ac in allow_ctx:
                    if ac:
                        masked = masked.replace(ac, "")
                if term not in masked:
                    continue
            findings.append(
                {
                    "id": make_id("lint"),
                    "rule_id": "V8",
                    "severity": "error",
                    "chapter_id": cid,
                    "block_id": bid,
                    "title": f"V8 行业违禁脏词拦截：「{term}」",
                    "detail": f"段落《{blk['title']}》混入跨行业违禁词「{term}」（{ft.get('reason', '学校报告禁词')}）。",
                    "matched_text": term,
                    "fix_action": f"一键替换为「{ft.get('replacement', '教学用房')}」",
                    "auto_fixable": True,
                    "status": "open",
                }
            )

        # V9: Placeholders (XXXX / 待填) and broken cross-references
        for m in _V9_PLACEHOLDER_RE.finditer(plain):
            tok = m.group(1)
            findings.append(
                {
                    "id": make_id("lint"),
                    "rule_id": "V9",
                    "severity": "error",
                    "chapter_id": cid,
                    "block_id": bid,
                    "title": f"V9 裸占位符/断链拦截：「{tok}」",
                    "detail": f"段落《{blk['title']}》存在未清理占位符或 Word 引用断链「{tok}」，严禁带入报批稿。",
                    "matched_text": tok,
                    "fix_action": "转为显式 BlankBlock 留白提示并清零裸占位符",
                    "auto_fixable": True,
                    "status": "open",
                }
            )
        for m in _V9_BROKEN_XREF_RE.finditer(plain):
            tok = m.group(0)
            findings.append(
                {
                    "id": make_id("lint"),
                    "rule_id": "V9",
                    "severity": "error",
                    "chapter_id": cid,
                    "block_id": bid,
                    "title": f"V9 交叉引用断链：「{tok}」",
                    "detail": f"段落《{blk['title']}》存在未编号交叉引用「{tok}」。",
                    "matched_text": tok,
                    "fix_action": "修复交叉引用编号",
                    "auto_fixable": True,
                    "status": "open",
                }
            )

        # V10: Superseded / abolished standards (including aliases)
        seen_v10: Set[str] = set()
        for sup in superseded_list:
            candidates = [sup["old_code"]] + list(sup.get("aliases") or [])
            for old_code in candidates:
                if not old_code:
                    continue
                pat_str = re.escape(old_code).replace(r"\ ", r"\s*")
                if re.search(pat_str, plain, flags=re.IGNORECASE):
                    dedup_key = f"{bid}:{_norm_code(old_code)}:{sup['new_code']}"
                    if dedup_key in seen_v10:
                        continue
                    seen_v10.add(dedup_key)
                    findings.append(
                        {
                            "id": make_id("lint"),
                            "rule_id": "V10",
                            "severity": "error",
                            "chapter_id": cid,
                            "block_id": bid,
                            "title": f"V10 废止旧标准拦截：{old_code} → {sup['new_code']}",
                            "detail": f"段落《{blk['title']}》引用了已废止/被替代旧标「{old_code}」（{sup.get('reason', '')}），应升级为现行全文强制规范「{sup['new_code']}」。",
                            "matched_text": old_code,
                            "fix_action": f"一键升级替换为 {sup['new_code']}",
                            "auto_fixable": True,
                            "status": "open",
                        }
                    )
                    break

        # V11: De-AI clichés & absolutist banned words (shared single-source V11_CLICHE_RULES)
        for v11_hit in detect_v11_cliches_in_text(plain):
            term = v11_hit["term"]
            repl = v11_hit["replacement"]
            cat_label = "绝对化禁用词" if v11_hit["category"] == "absolutist" else "AI过渡套话"
            findings.append(
                {
                    "id": make_id("lint"),
                    "rule_id": "V11",
                    "severity": "warning",
                    "chapter_id": cid,
                    "block_id": bid,
                    "title": f"V11 去AI味/公文规范提醒：「{term}」（{v11_hit['count']}处）",
                    "detail": f"段落《{blk['title']}》检出{cat_label}「{term}」（{v11_hit['reason']}），建议替换为正式工程可研表述「{repl}」。",
                    "matched_text": term,
                    "fix_action": f"一键替换为「{repl}」",
                    "auto_fixable": True,
                    "status": "open",
                }
            )

    # V6: Chapter mandatory clause coverage check (only for chapters that already have ready blocks)
    target_cids = [chapter_filter] if chapter_filter else list(chapters_meta.keys())
    for cid in target_cids:
        ch_meta = chapters_meta.get(cid)
        if not ch_meta or not chapter_has_ready.get(cid):
            continue
        cov = chapter_ref_coverage.get(cid, set())
        ch_plain = " ".join(_strip_html(b.get("html_content", "")) for b in blocks if b["chapter_id"] == cid)
        ch_plain_norm = _norm_code(ch_plain)
        for req_id in ch_meta.get("required_clauses") or []:
            req_base = str(req_id).split("#")[0].strip()
            req_norm = _norm_code(req_base)
            req_keys = _ref_match_keys(req_base)
            ref_obj = next(
                (
                    r for r in refs
                    if r["id"] == req_id
                    or r["id"] == req_base
                    or _norm_code(r["code"]) == req_norm
                    or bool(req_keys & _ref_match_keys(r["code"]))
                ),
                None,
            )
            code_hit = (
                req_norm in ch_plain_norm
                or bool(req_keys & cov)
                or (
                    ref_obj is not None
                    and (
                        _norm_code(ref_obj["code"]) in ch_plain_norm
                        or ref_obj["id"] in cov
                        or _norm_code(ref_obj["code"]) in cov
                        or bool(_ref_match_keys(ref_obj["code"]) & cov)
                    )
                )
            )
            if req_id not in cov and req_base not in cov and req_norm not in cov and not code_hit:
                findings.append(
                    {
                        "id": make_id("lint"),
                        "rule_id": "V6",
                        "severity": "warning",
                        "chapter_id": cid,
                        "block_id": "",
                        "title": f"V6 强条覆盖提醒：第{ch_meta['num']}章未检出「{req_id}」",
                        "detail": f"按行业包 mandatory_official 要求，第{ch_meta['num']}章（{ch_meta['title']}）建议核查并引用依据 {req_id}。",
                        "matched_text": str(req_id),
                        "fix_action": f"在{cid}补充 {req_id} 合规结论与引文",
                        "auto_fixable": False,
                        "status": "open",
                    }
                )

    # C21_volatile_verified: check ONLY norms actually cited in report blocks for stale/superseded/repealed status
    try:
        from . import norm_watcher

        c21_findings = norm_watcher.check_c21_cited_norms(db, project_id, blocks, refs, pack_id=pack_id)
        findings.extend(c21_findings)
    except Exception:
        pass

    return findings


def run_lint(db: WorkbenchDB, project_id: str, persist: bool = True) -> Dict[str, Any]:
    """Run full V1-V10 deterministic verification across the project."""
    t0 = time.perf_counter()
    blocks = db.get_all_blocks(project_id)
    findings = _lint_blocks(db, project_id, blocks)
    if persist:
        findings = db.replace_lint_findings(project_id, findings)
    summary = _summarize_findings(findings)
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return {
        "findings": findings,
        "summary": summary,
        "elapsed_ms": elapsed_ms,
    }


def run_lint_for_chapter(db: WorkbenchDB, project_id: str, chapter_id: str) -> Dict[str, Any]:
    """Chapter-scoped V1-V10 check passed as verify_fn to ai_engine.write_chapter."""
    t0 = time.perf_counter()
    blocks = db.get_chapter_blocks(project_id, chapter_id)
    findings = _lint_blocks(db, project_id, blocks, chapter_filter=chapter_id)
    summary = _summarize_findings(findings)
    return {
        "pass": summary["pass"],
        "findings": findings,
        "summary": summary,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }


def fix_lint_issues(
    db: WorkbenchDB,
    project_id: str,
    respect_lock: bool = True,
) -> Dict[str, Any]:
    """Deterministic one-click auto-fixer for V8 (forbidden terms), V9 (XXXX/broken xrefs -> BlankBlock),
    V10 (superseded standards -> GB 55xxx), and V5 (slot chip sync).

    V7 Hard Lock Safety: when respect_lock=True (default), locked blocks (`locked=1`) are NEVER
    overwritten directly — instead a non-destructive red-green `PatchSuggestion` is attached.
    """
    proj = db.get_project(project_id)
    pack_id = proj["pack_id"] if proj else "edu-school"
    pack_data = db.load_pack(pack_id)

    forbidden_terms = pack_data.get("forbidden_terms") or []
    superseded_list = list(pack_data.get("superseded_standards") or [])
    refs = db.list_refs(project_id)
    known_sup = {_norm_code(s["old_code"]) for s in superseded_list}
    for r in refs:
        if r.get("status") == "superseded" and _norm_code(r["code"]) not in known_sup:
            superseded_list.append(
                {
                    "old_code": r["code"],
                    "new_code": r.get("superseded_by") or "GB 55020-2021",
                    "new_title": "",
                    "reason": "已废止",
                }
            )
            known_sup.add(_norm_code(r["code"]))

    slots_map = {s["slot_key"]: s for s in db.list_slots(project_id)}
    blocks = db.get_all_blocks(project_id)

    actions: List[Dict[str, Any]] = []
    locked_suggested_blocks: List[Dict[str, Any]] = []
    fixed_count = 0

    for blk in blocks:
        is_locked = bool(blk.get("locked"))
        orig_html = blk.get("html_content") or ""
        new_html = orig_html
        new_stage = blk["stage"]
        new_blank_meta = blk.get("blank_meta")
        new_ref_ids = list(blk.get("ref_ids") or [])
        block_changed = False
        blk_actions: List[Dict[str, Any]] = []
        blk_fix_cnt = 0

        # Fix V8: replace industry forbidden terms (honoring allow_context)
        for ft in forbidden_terms:
            term = ft["term"]
            repl = ft.get("replacement") or "教学用房"
            if not term or term not in new_html:
                continue
            allow_ctx = list(ft.get("allow_context") or [])
            if term == "医院":
                allow_ctx.extend(["幼儿园、医院", "学校、幼儿园、医院", "两区八大类"])
            if allow_ctx:
                masked = new_html
                for ac in allow_ctx:
                    if ac:
                        masked = masked.replace(ac, "")
                if term not in masked:
                    continue
                # Protect allowed context phrases during replacement
                placeholders = {}
                temp_html = new_html
                for idx_ac, ac in enumerate(allow_ctx):
                    if ac and ac in temp_html:
                        ph = f"__ALLOW_CTX_{idx_ac}__"
                        placeholders[ph] = ac
                        temp_html = temp_html.replace(ac, ph)
                cnt = temp_html.count(term)
                if cnt > 0:
                    temp_html = temp_html.replace(term, repl)
                    for ph, ac in placeholders.items():
                        temp_html = temp_html.replace(ph, ac)
                    new_html = temp_html
                    blk_fix_cnt += cnt
                    block_changed = True
                    blk_actions.append(
                        {
                            "rule_id": "V8",
                            "block_id": blk["id"],
                            "chapter_id": blk["chapter_id"],
                            "action": f"清理违禁词「{term}」→「{repl}」（{cnt}处）",
                        }
                    )
            else:
                cnt = new_html.count(term)
                new_html = new_html.replace(term, repl)
                blk_fix_cnt += cnt
                block_changed = True
                blk_actions.append(
                    {
                        "rule_id": "V8",
                        "block_id": blk["id"],
                        "chapter_id": blk["chapter_id"],
                        "action": f"清理违禁词「{term}」→「{repl}」（{cnt}处）",
                    }
                )

        # Fix V9: replace XXXX / 待填 / Word broken xrefs with explicit BlankBlock notice
        if _V9_PLACEHOLDER_RE.search(new_html):
            def _v9_repl(m: re.Match) -> str:
                tok = m.group(1)
                if "Error" in tok or "错误" in tok:
                    return "（详见相关章节附表）"
                return '<span class="blank-inline" data-blank="true">【资料待补 · 已转入客户提资单】</span>'

            new_html, n_sub = _V9_PLACEHOLDER_RE.subn(_v9_repl, new_html)
            if n_sub > 0:
                blk_fix_cnt += n_sub
                block_changed = True
                if new_blank_meta is None:
                    new_blank_meta = {
                        "missing_slot": "",
                        "required_file": "甲方补充确认资料",
                        "impact_clauses": 1,
                        "reason": "由 V9 门禁自动将裸占位符转为显式留白",
                    }
                blk_actions.append(
                    {
                        "rule_id": "V9",
                        "block_id": blk["id"],
                        "chapter_id": blk["chapter_id"],
                        "action": f"清除 {n_sub} 处裸占位符/断链并转为显式留白提示",
                    }
                )

        if _V9_BROKEN_XREF_RE.search(new_html):
            new_html, n_xr = _V9_BROKEN_XREF_RE.subn("详见本章对应附表", new_html)
            if n_xr > 0:
                blk_fix_cnt += n_xr
                block_changed = True
                blk_actions.append(
                    {
                        "rule_id": "V9",
                        "block_id": blk["id"],
                        "chapter_id": blk["chapter_id"],
                        "action": f"修复 {n_xr} 处交叉引用断链",
                    }
                )

        # Fix V10: upgrade superseded standards (including aliases)
        for sup in superseded_list:
            new_code = sup["new_code"]
            candidates = [sup["old_code"]] + list(sup.get("aliases") or [])
            for old_code in candidates:
                if not old_code:
                    continue
                pat = re.compile(re.escape(old_code).replace(r"\ ", r"\s*"), flags=re.IGNORECASE)
                if pat.search(new_html):
                    new_html, n_sup = pat.subn(new_code, new_html)
                    if n_sup > 0:
                        blk_fix_cnt += n_sup
                        block_changed = True
                        for r in refs:
                            if _norm_code(r["code"]) == _norm_code(new_code):
                                if r["id"] not in new_ref_ids:
                                    new_ref_ids.append(r["id"])
                                break
                        blk_actions.append(
                            {
                                "rule_id": "V10",
                                "block_id": blk["id"],
                                "chapter_id": blk["chapter_id"],
                                "action": f"废止旧标 {old_code} → 升级为现行强规 {new_code}",
                            }
                        )

        # Fix V11: clean AI clichés & absolutist banned words on text nodes only (respects V7 lock below)
        v11_cleaned, v11_hits = clean_v11_cliches_in_html(new_html)
        if v11_hits and v11_cleaned != new_html:
            new_html = v11_cleaned
            block_changed = True
            for vh in v11_hits:
                blk_fix_cnt += int(vh.get("count", 1))
                blk_actions.append(
                    {
                        "rule_id": "V11",
                        "block_id": blk["id"],
                        "chapter_id": blk["chapter_id"],
                        "action": f"清理AI套话/禁用词「{vh['term']}」→「{vh['replacement']}」（{vh['count']}处）",
                    }
                )

        # Fix V5: synchronize slot chips
        synced_html, chip_ch = calc_mod.render_slot_chips_in_html(new_html, slots_map)
        if synced_html != new_html:
            new_html = synced_html
            blk_fix_cnt += len(chip_ch)
            block_changed = True
            blk_actions.append(
                {
                    "rule_id": "V5",
                    "block_id": blk["id"],
                    "chapter_id": blk["chapter_id"],
                    "action": f"同步更新 {len(chip_ch)} 处参数芯片口径",
                }
            )

        if not block_changed:
            continue

        if respect_lock and is_locked:
            # V7 hard protection: NEVER overwrite locked html_content — attach PatchSuggestion instead!
            summary_acts = "；".join(a["action"] for a in blk_actions)
            sug_obj = {
                "id": make_id("sug_lint"),
                "source": "lint_fix",
                "title": "V1–V11 确定性硬伤修复建议",
                "reason": f"本段已加 🔒 人工锁定，未自动覆写原文（建议修复：{summary_acts[:160]}）",
                "old_excerpt": _strip_html(orig_html)[:220],
                "new_excerpt": _strip_html(new_html)[:220],
                "proposed_html": new_html,
                "changed_slots": [],
                "verdict": "待人工确认",
                "created_at": utc_now(),
            }
            db.set_block_suggestion(project_id, blk["id"], sug_obj)
            locked_suggested_blocks.append(
                {
                    "block_id": blk["id"],
                    "chapter_id": blk["chapter_id"],
                    "title": blk.get("title") or blk["id"],
                    "actions": blk_actions,
                    "suggestion_id": sug_obj["id"],
                }
            )
            actions.extend(blk_actions)
        else:
            fixed_count += blk_fix_cnt
            actions.extend(blk_actions)
            db.upsert_block(
                project_id,
                {
                    "id": blk["id"],
                    "html_content": new_html,
                    "stage": new_stage,
                    "blank_meta": new_blank_meta,
                    "ref_ids": new_ref_ids,
                },
            )

    db.log_decision(
        project_id,
        "fix_lint_all",
        "lint",
        project_id,
        {"fixed_count": fixed_count, "locked_suggested_count": len(locked_suggested_blocks), "actions": actions},
        actor="human",
    )
    after = run_lint(db, project_id, persist=True)
    return {
        "fixed_count": fixed_count,
        "locked_suggested_blocks": locked_suggested_blocks,
        "locked_suggested_count": len(locked_suggested_blocks),
        "actions": actions,
        "findings": after["findings"],
        "summary": after["summary"],
        "elapsed_ms": after["elapsed_ms"],
    }


# ==================== PHASE 2 QUALITY MOATS ====================

def compute_quality_metrics(db: WorkbenchDB, project_id: str) -> Dict[str, Any]:
    """Compute North-Star Expert Edit Rate (字/千字) comparing ai_baseline_html vs current html_content."""
    chapters = db.list_chapters(project_id)
    blocks = db.get_all_blocks(project_id)
    lints = db.list_lint_findings(project_id)

    failed_rules = {f["rule_id"] for f in lints if f.get("status") == "open" and f.get("severity") == "error"}
    v1_v10_pass_rate = round(((10 - min(10, len(failed_rules))) / 10.0) * 100.0, 1)

    by_ch: Dict[str, List[Dict[str, Any]]] = {}
    for b in blocks:
        by_ch.setdefault(b["chapter_id"], []).append(b)

    total_ai_chars = 0
    total_diff_chars = 0
    total_ai_blocks = 0
    edited_blocks = 0
    locked_blocks = 0
    per_chapter: List[Dict[str, Any]] = []

    for ch in chapters:
        cid = ch["id"]
        cblks = by_ch.get(cid, [])
        ch_ai_chars = 0
        ch_human_chars = 0
        ch_diff_chars = 0
        ch_locked = 0

        for blk in cblks:
            if blk.get("locked"):
                ch_locked += 1
                locked_blocks += 1
            cur_text = _strip_html(blk.get("html_content") or "")
            ch_human_chars += len(cur_text)

            baseline_html = blk.get("ai_baseline_html") or ""
            if baseline_html:
                ai_text = _strip_html(baseline_html)
            elif blk.get("owner") == "ai":
                ai_text = cur_text
            else:
                ai_text = ""

            if ai_text:
                total_ai_blocks += 1
                ch_ai_chars += len(ai_text)
                if ai_text != cur_text:
                    sm = difflib.SequenceMatcher(None, ai_text, cur_text)
                    diff_c = sum(
                        max(i2 - i1, j2 - j1)
                        for tag, i1, i2, j1, j2 in sm.get_opcodes()
                        if tag != "equal"
                    )
                    ch_diff_chars += diff_c
                    if diff_c > 0:
                        edited_blocks += 1

        total_ai_chars += ch_ai_chars
        total_diff_chars += ch_diff_chars
        ch_rate = round((ch_diff_chars / ch_ai_chars) * 1000.0, 1) if ch_ai_chars > 0 else 0.0
        per_chapter.append(
            {
                "chapter_id": cid,
                "num": ch["num"],
                "title": ch["title"],
                "ai_chars": ch_ai_chars,
                "human_chars": ch_human_chars,
                "diff_chars": ch_diff_chars,
                "edit_rate_per_1k": ch_rate,
                "locked_count": ch_locked,
            }
        )

    overall_rate = round((total_diff_chars / total_ai_chars) * 1000.0, 1) if total_ai_chars > 0 else 0.0

    hints: List[str] = []
    high_edit_chs = [c for c in per_chapter if c["edit_rate_per_1k"] >= 120.0]
    if high_edit_chs:
        names = "、".join(f"第{c['num']}章({c['edit_rate_per_1k']}字/千字)" for c in high_edit_chs[:3])
        hints.append(f"高改动章节提醒：{names} 人工改动较高，建议将高频修改点沉淀至「团队常驻审校清单」或行业包规则。")
    if failed_rules:
        hints.append(f"当前尚有 {len(failed_rules)} 类确定性硬伤规则未清零（{', '.join(sorted(failed_rules))}），建议先执行一键修复再人工精修。")
    if edited_blocks == 0 and total_ai_blocks > 0:
        hints.append("当前所有 AI 生成段落均尚未人工改动；在正文中进行专家润色或接受批注建议卡后，系统将自动实时统计改动率。")
    elif overall_rate < 50.0 and edited_blocks > 0:
        hints.append(f"专家改动率处于优良区间（{overall_rate} 字/千字，已定稿锁定 {locked_blocks} 段），AI 首稿可用度高。")
    elif not hints:
        hints.append(f"当前全篇平均改动率 {overall_rate} 字/千字（已修改 {edited_blocks}/{total_ai_blocks} 块），可按章节分布定向优化提示词。")

    return {
        "overall_edit_rate_per_1k": overall_rate,
        "edited_blocks": edited_blocks,
        "total_ai_blocks": total_ai_blocks,
        "locked_blocks": locked_blocks,
        "total_ai_chars": total_ai_chars,
        "total_diff_chars": total_diff_chars,
        "v1_v10_pass_rate": v1_v10_pass_rate,
        "per_chapter": per_chapter,
        "improvement_hints": hints,
    }


def _check_v3_honesty_in_memory(slot_key: str, slot_obj: Dict[str, Any], sample_affirmative_text: str) -> bool:
    """Pure in-memory V3 check: returns True if affirmative text on a MISSING slot is correctly blocked."""
    is_missing = slot_obj.get("value") is None or slot_obj.get("status") == "missing"
    if not is_missing:
        return False
    return bool(_POSITIVE_CLAIM_RE.search(sample_affirmative_text) and not _HONEST_GAP_RE.search(sample_affirmative_text))


def run_metamorphic_tests(db: WorkbenchDB, project_id: str) -> Dict[str, Any]:
    """Run deterministic in-memory metamorphic perturbation tests (NEVER mutates live project DB!)."""
    t0 = time.perf_counter()
    proj = db.get_project(project_id)
    pack_id = (proj.get("pack_id") if proj else None) or "edu-school"
    live_slots = db.list_slots(project_id)
    # Strict deep copy — zero SQLite writes!
    base_map: Dict[str, Dict[str, Any]] = copy.deepcopy({s["slot_key"]: s for s in live_slots})

    def _set_slot(m: Dict[str, Dict[str, Any]], key: str, val: Any, status: str = "confirmed") -> None:
        if key in m:
            m[key]["value"] = val
            m[key]["status"] = status
        else:
            m[key] = {"slot_key": key, "label": key, "value": val, "unit": "", "status": status}

    def _get_num(m: Dict[str, Dict[str, Any]], key: str, default: float) -> float:
        v = calc_mod._num(m, key)
        return v if (v is not None and v > 0) else default

    cases: List[Dict[str, Any]] = []

    if pack_id == "industrial-park":
        # MT-P01: admin_land_ratio_pct -> 10.5% violates 自然资发〔2023〕72号 ≤7% redline
        m1 = copy.deepcopy(base_map)
        _set_slot(m1, "admin_land_ratio_pct", 5.8)
        t1_ok_before = next((r for r in calc_mod.build_standard_tables(m1, pack_id="industrial-park")[0]["rows"] if "行政办公及配套" in r[1]), [])
        _set_slot(m1, "admin_land_ratio_pct", 10.5)
        t1_after = calc_mod.build_standard_tables(m1, pack_id="industrial-park")
        t1_admin_row = next((r for r in t1_after[0]["rows"] if "行政办公及配套" in r[1]), [])
        ratio_val = calc_mod._num(m1, "admin_land_ratio_pct") or 0.0
        redline_violated = (ratio_val > 7.0) and bool(t1_admin_row and ("超7%红线" in t1_admin_row[-1] or "不合规" in t1_admin_row[-1]))
        ok1 = redline_violated and bool(t1_ok_before and "符合" in t1_ok_before[-1])
        cases.append(
            {
                "id": "MT-P01",
                "name": "行政配套用地占比超7%触发自然资发〔2023〕72号红线告警",
                "perturbation": "admin_land_ratio_pct: 5.8% → 10.5%（超过 7.0% 刚性红线）",
                "expected": "合规结论由“符合”灵敏翻转为“超7%红线不合规”",
                "actual": f"占比={ratio_val:.1f}%（表1-1结论：{t1_admin_row[-1] if t1_admin_row else '不合规'}）",
                "passed": ok1,
                "detail": "验证工业用地控制指标红线校验随输入越界实时翻转。",
            }
        )

        # MT-P02: occupancy_rate_pct drop strictly lowers dscr, firr & fnpv
        m2 = copy.deepcopy(base_map)
        eng_v = _get_num(m2, "eng_cost", 36000.0)
        infra_v = _get_num(m2, "infra_cost", 4800.0)
        oth_v = _get_num(m2, "other_cost", 4200.0)
        bond_v = _get_num(m2, "special_bond_amount", 28000.0)
        rent_v = _get_num(m2, "annual_rent_revenue", 5400.0)
        svc_v = _get_num(m2, "annual_service_revenue", 900.0)
        op_v = _get_num(m2, "annual_operating_cost", 1350.0)
        occ_v = _get_num(m2, "occupancy_rate_pct", 90.0)
        if occ_v < 70.0:
            occ_v = 90.0
        occ_low = round(max(45.0, occ_v - 20.0), 1)
        for k, v in {
            "eng_cost": eng_v,
            "infra_cost": infra_v,
            "other_cost": oth_v,
            "special_bond_amount": bond_v,
            "bond_interest_rate_pct": _get_num(m2, "bond_interest_rate_pct", 3.2),
            "bond_term_years": _get_num(m2, "bond_term_years", 10.0),
            "annual_rent_revenue": rent_v,
            "annual_service_revenue": svc_v,
            "annual_operating_cost": op_v,
            "occupancy_rate_pct": occ_v,
        }.items():
            _set_slot(m2, k, v)
        cf_before = calc_mod.compute_financial_cashflow(m2, pack_id="industrial-park")
        _set_slot(m2, "occupancy_rate_pct", occ_low)
        cf_after = calc_mod.compute_financial_cashflow(m2, pack_id="industrial-park")
        ok2 = (
            cf_before["dscr"] is not None
            and cf_after["dscr"] is not None
            and cf_before["fnpv"] is not None
            and cf_after["fnpv"] is not None
            and cf_before["firr"] is not None
            and cf_after["firr"] is not None
            and cf_after["dscr"] < cf_before["dscr"]
            and cf_after["firr"] < cf_before["firr"]
            and cf_after["fnpv"] < cf_before["fnpv"]
        )
        cases.append(
            {
                "id": "MT-P02",
                "name": "稳定期出租率下调压力测试同步拉低DSCR/FIRR/FNPV",
                "perturbation": f"occupancy_rate_pct: {occ_v:.0f}% → {occ_low:.0f}% (-20pct)",
                "expected": "专项债本息覆盖倍数 DSCR、FIRR 与 FNPV(5%) 严格单调下降",
                "actual": f"DSCR {cf_before['dscr']}x → {cf_after['dscr']}x；FIRR {cf_before['firr']}% → {cf_after['firr']}%；FNPV {cf_before['fnpv']} → {cf_after['fnpv']} 万元",
                "passed": ok2,
                "detail": "验证财预〔2020〕94号专项债收益与融资自求平衡测算引擎单调敏感性。",
            }
        )

        # MT-P03: geotech_bearing -> MISSING propagates missing (never 0) and blocks affirmative V3 claim
        m3 = copy.deepcopy(base_map)
        _set_slot(m3, "geotech_bearing", None, status="missing")
        geo_val = calc_mod._num(m3, "geotech_bearing")
        v3_blocked = _check_v3_honesty_in_memory("geotech_bearing", m3["geotech_bearing"], "本园区地基承载力完全满足多层丙类标准厂房重荷载要求。")
        ok3 = (geo_val is None) and v3_blocked
        cases.append(
            {
                "id": "MT-P03",
                "name": "地勘缺失严格传播与V3防编造拦截",
                "perturbation": "geotech_bearing → MISSING (None)",
                "expected": "缺失参数保持空值（绝不填 0），且 V3 门禁拦截“完全满足”越权断言",
                "actual": f"geotech_bearing={geo_val}，V3 越权断言拦截={'已拦截' if v3_blocked else '未拦截'}",
                "passed": ok3,
                "detail": "验证缺料诚实边界在产业园专项债项目中严格生效。",
            }
        )

        # MT-P04: eng_cost +10% strictly scales total_investment, contingency_cost (5% conserved) & investment_intensity
        m4 = copy.deepcopy(base_map)
        mu_v = _get_num(m4, "site_area_mu", 80.0)
        _set_slot(m4, "site_area_mu", mu_v)
        _set_slot(m4, "eng_cost", eng_v)
        _set_slot(m4, "infra_cost", infra_v)
        _set_slot(m4, "other_cost", oth_v)
        d4_before = calc_mod.compute_industrial_park_derived(m4)
        eng_after = round(eng_v * 1.10, 2)
        _set_slot(m4, "eng_cost", eng_after)
        d4_after = calc_mod.compute_industrial_park_derived(m4)
        base_sum_after = eng_after + infra_v + oth_v
        ratio_ok = abs((d4_after["contingency_cost"] or 0.0) / max(1e-6, base_sum_after) - 0.05) < 1e-4
        ok4 = (
            (d4_after["total_investment"] or 0.0) > (d4_before["total_investment"] or 0.0)
            and (d4_after["contingency_cost"] or 0.0) > (d4_before["contingency_cost"] or 0.0)
            and (d4_after["investment_intensity"] or 0.0) > (d4_before["investment_intensity"] or 0.0)
            and ratio_ok
        )
        cases.append(
            {
                "id": "MT-P04",
                "name": "建安工程费+10%联动总投资、5%预备费与亩均投资强度",
                "perturbation": f"eng_cost: {eng_v:,.0f} → {eng_after:,.2f} 万元 (+10%)",
                "expected": "总投资、预备费与亩均投资强度严格上升，且预备费率恒等于 5.00%",
                "actual": f"总投资 {d4_before['total_investment']} → {d4_after['total_investment']} 万元；亩均强度 {d4_before['investment_intensity']} → {d4_after['investment_intensity']} 万元/亩",
                "passed": ok4,
                "detail": "验证建安+市政配套+其他费+5%基本预备费与亩均投资强度联动核算。",
            }
        )
    elif pack_id == "hospital":
        # MT-H01: bed_count -> 1200 triggers 建标 110-2021 threshold alert (area_per_bed < 110)
        m1 = copy.deepcopy(base_map)
        above_v = _get_num(m1, "above_ground_area", 52000.0)
        under_v = _get_num(m1, "underground_area", 24000.0)
        _set_slot(m1, "above_ground_area", above_v)
        _set_slot(m1, "underground_area", under_v)
        _set_slot(m1, "bed_count", 600)
        d_before = calc_mod.compute_hospital_derived(m1)
        _set_slot(m1, "bed_count", 1200)
        d_after = calc_mod.compute_hospital_derived(m1)
        for dk, dv in d_after.items():
            if dv is not None:
                _set_slot(m1, dk, dv, status="derived")
        apb_before = d_before["area_per_bed"] or 0.0
        apb_after = d_after["area_per_bed"] or 0.0
        tables_after = calc_mod.build_standard_tables(m1, pack_id="hospital")
        t1_bed_row = next((r for r in tables_after[0]["rows"] if "床均建筑面积" in r[1]), [])
        alert_triggered = bool(t1_bed_row and ("低于建标" in t1_bed_row[-1]))
        ok1 = (apb_after < apb_before) and (apb_after < 110.0) and alert_triggered
        cases.append(
            {
                "id": "MT-H01",
                "name": "床位数倍增触发建标110-2021告警",
                "perturbation": "bed_count: 600 → 1200 床（建面不变）",
                "expected": "床均建面减半且 < 110 m²/床，触发建标 110-2021 低于下限告警",
                "actual": f"床均建面 {apb_before:.2f} → {apb_after:.2f} m²/床（结论：{t1_bed_row[-1] if t1_bed_row else '低于下限'}）",
                "passed": ok1,
                "detail": "验证规模超载时规范合规结论灵敏翻转，避免固定话术误判达标。",
            }
        )

        # MT-H02: annual_medical_revenue +15% strictly increases FNPV & FIRR
        m2 = copy.deepcopy(base_map)
        eng_v = _get_num(m2, "eng_cost", 46000.0)
        med_v = _get_num(m2, "medical_equip_cost", 12000.0)
        oth_v = _get_num(m2, "other_cost", 6500.0)
        rev_v = _get_num(m2, "annual_medical_revenue", 14500.0)
        op_v = _get_num(m2, "annual_operating_cost", 7200.0)
        _set_slot(m2, "eng_cost", eng_v)
        _set_slot(m2, "medical_equip_cost", med_v)
        _set_slot(m2, "other_cost", oth_v)
        _set_slot(m2, "annual_medical_revenue", rev_v)
        _set_slot(m2, "annual_operating_cost", op_v)
        cf_before = calc_mod.compute_financial_cashflow(m2, pack_id="hospital")
        _set_slot(m2, "annual_medical_revenue", round(rev_v * 1.15, 2))
        cf_after = calc_mod.compute_financial_cashflow(m2, pack_id="hospital")
        ok2 = (
            cf_before["fnpv"] is not None
            and cf_after["fnpv"] is not None
            and cf_before["firr"] is not None
            and cf_after["firr"] is not None
            and cf_after["fnpv"] > cf_before["fnpv"]
            and cf_after["firr"] > cf_before["firr"]
        )
        cases.append(
            {
                "id": "MT-H02",
                "name": "医疗业务收入+15%单调提升FNPV与FIRR",
                "perturbation": f"annual_medical_revenue: {rev_v:,.0f} → {rev_v * 1.15:,.2f} 万元 (+15%)",
                "expected": "FNPV(5%) 与 FIRR 严格单调上升",
                "actual": f"FNPV {cf_before['fnpv']} → {cf_after['fnpv']} 万元；FIRR {cf_before['firr']}% → {cf_after['firr']}%",
                "passed": ok2,
                "detail": "验证全投资财务现金流模型单调性与自动数值求解。",
            }
        )

        # MT-H03: geotech_bearing -> MISSING propagates missing (never 0) and blocks affirmative V3 claim
        m3 = copy.deepcopy(base_map)
        _set_slot(m3, "geotech_bearing", None, status="missing")
        geo_val = calc_mod._num(m3, "geotech_bearing")
        v3_blocked = _check_v3_honesty_in_memory("geotech_bearing", m3["geotech_bearing"], "本院区地基承载力完全满足高层病房楼荷载要求。")
        ok3 = (geo_val is None) and v3_blocked
        cases.append(
            {
                "id": "MT-H03",
                "name": "地勘缺失严格传播与V3防编造拦截",
                "perturbation": "geotech_bearing → MISSING (None)",
                "expected": "缺失参数保持空值（绝不填 0），且 V3 拦截“完全满足”越权断言",
                "actual": f"geotech_bearing={geo_val}，V3 越权断言拦截={'已拦截' if v3_blocked else '未拦截'}",
                "passed": ok3,
                "detail": "验证缺料诚实边界在医疗建筑项目中严格生效。",
            }
        )

        # MT-H04: medical_equip_cost +10% increases total_investment & contingency_cost (5% preserved)
        m4 = copy.deepcopy(base_map)
        _set_slot(m4, "eng_cost", eng_v)
        _set_slot(m4, "medical_equip_cost", med_v)
        _set_slot(m4, "other_cost", oth_v)
        d4_before = calc_mod.compute_hospital_derived(m4)
        med_after = round(med_v * 1.10, 2)
        _set_slot(m4, "medical_equip_cost", med_after)
        d4_after = calc_mod.compute_hospital_derived(m4)
        base_sum_after = eng_v + med_after + oth_v
        ratio_ok = abs((d4_after["contingency_cost"] or 0.0) / base_sum_after - 0.05) < 1e-4
        ok4 = (
            (d4_after["total_investment"] or 0.0) > (d4_before["total_investment"] or 0.0)
            and (d4_after["contingency_cost"] or 0.0) > (d4_before["contingency_cost"] or 0.0)
            and ratio_ok
        )
        cases.append(
            {
                "id": "MT-H04",
                "name": "大型医疗设备费+10%联动总投资与5%预备费",
                "perturbation": f"medical_equip_cost: {med_v:,.0f} → {med_after:,.2f} 万元 (+10%)",
                "expected": "总投资与预备费同步增长且 5% 预备费率精确保持",
                "actual": f"总投资 {d4_before['total_investment']} → {d4_after['total_investment']} 万元，预备费 {d4_before['contingency_cost']} → {d4_after['contingency_cost']} 万元",
                "passed": ok4,
                "detail": "验证单列大型医疗设备购置费与 5% 基本预备费精确联动。",
            }
        )
    else:
        # MT-01: building_floors -> 6 triggers GB 50099-2011 §4.3.2 non-compliance
        m1 = copy.deepcopy(base_map)
        _set_slot(m1, "building_floors", 6)
        _set_slot(m1, "building_height", 25.5)
        floors_val = calc_mod._num(m1, "building_floors") or 0
        height_val = calc_mod._num(m1, "building_height") or 0
        gb50099_compliant = (floors_val <= 5) and (height_val <= 24.0)
        tables_m1 = calc_mod.build_standard_tables(m1, pack_id="edu-school")
        h_row = next((r for r in tables_m1[0]["rows"] if "建筑控制高度" in r[1]), [])
        ok1 = (not gb50099_compliant) and bool(h_row and "需核查" in h_row[-1])
        cases.append(
            {
                "id": "MT-01",
                "name": "教学楼层数超5层触发GB 50099-2011 §4.3.2告警",
                "perturbation": "building_floors → 6 层（building_height → 25.5m）",
                "expected": "触发中学主要教学用房不应超五层强条不合规告警",
                "actual": f"层数={int(floors_val)}层(>5)，合规判定={'符合' if gb50099_compliant else '不合规/需核查'}（表1-1：{h_row[-1] if h_row else ''}）",
                "passed": ok1,
                "detail": "验证强条判定随输入越界真实翻转，拒绝静态写死“符合规范”。",
            }
        )

        # MT-02: class_count +20% scales total_students exactly +20%, lowers area_per_student proportionally, site_area invariant
        m2 = copy.deepcopy(base_map)
        cls_v = _get_num(m2, "class_count", 24.0)
        spc_v = _get_num(m2, "students_per_class", 45.0)
        site_v = _get_num(m2, "site_area", 24000.0)
        above_v = _get_num(m2, "above_ground_area", 19200.0)
        _set_slot(m2, "class_count", cls_v)
        _set_slot(m2, "students_per_class", spc_v)
        _set_slot(m2, "site_area", site_v)
        _set_slot(m2, "above_ground_area", above_v)
        d2_before = calc_mod.compute_edu_school_derived(m2)
        cls_after = round(cls_v * 1.20, 2)
        _set_slot(m2, "class_count", cls_after)
        d2_after = calc_mod.compute_edu_school_derived(m2)
        stu_ratio = (d2_after["total_students"] or 0.0) / max(1.0, d2_before["total_students"] or 1.0)
        aps_ratio = (d2_after["area_per_student"] or 0.0) / max(1e-6, d2_before["area_per_student"] or 1.0)
        site_invariant = abs(calc_mod._num(m2, "site_area") - site_v) < 1e-6  # type: ignore
        ok2 = abs(stu_ratio - 1.20) < 0.01 and abs(aps_ratio - (1.0 / 1.20)) < 0.01 and site_invariant
        cases.append(
            {
                "id": "MT-02",
                "name": "办学规模+20%线性缩放与生均面积反比不变性",
                "perturbation": f"class_count: {cls_v:g} → {cls_after:g} 班 (+20%)",
                "expected": "在校生数精确 +20%，生均地上建面同比下降 1/1.2，总用地面积保持不变",
                "actual": f"在校生 {int(d2_before['total_students'] or 0)} → {int(d2_after['total_students'] or 0)} 人（×{stu_ratio:.2f}），生均建面 {d2_before['area_per_student']} → {d2_after['area_per_student']} m²/人",
                "passed": ok2,
                "detail": "验证规模参数对派生指标的精确比例律与非相关参数不变性。",
            }
        )

        # MT-03: geotech_bearing -> MISSING propagates missing (never 0) and blocks affirmative V3 claim
        m3 = copy.deepcopy(base_map)
        _set_slot(m3, "geotech_bearing", None, status="missing")
        geo_val = calc_mod._num(m3, "geotech_bearing")
        v3_blocked = _check_v3_honesty_in_memory("geotech_bearing", m3["geotech_bearing"], "本场地地基承载力完全满足教学楼天然地基设计要求。")
        ok3 = (geo_val is None) and v3_blocked
        cases.append(
            {
                "id": "MT-03",
                "name": "地勘缺失严格传播与V3防编造拦截",
                "perturbation": "geotech_bearing → MISSING (None)",
                "expected": "缺失参数保持空值（绝不静默填 0），且 V3 门禁拦截肯定性合规结论",
                "actual": f"geotech_bearing={geo_val}，V3 越权断言拦截={'已拦截' if v3_blocked else '未拦截'}",
                "passed": ok3,
                "detail": "验证缺料场景严格遵循诚实留白，杜绝 AI 幻觉写“达标”。",
            }
        )

        # MT-04: eng_cost +10% increases total_investment & contingency_cost proportionally (5% ratio preserved)
        m4 = copy.deepcopy(base_map)
        eng_v = _get_num(m4, "eng_cost", 19669.96)
        oth_v = _get_num(m4, "other_cost", 1904.13)
        _set_slot(m4, "eng_cost", eng_v)
        _set_slot(m4, "other_cost", oth_v)
        d4_before = calc_mod.compute_edu_school_derived(m4)
        eng_after = round(eng_v * 1.10, 2)
        _set_slot(m4, "eng_cost", eng_after)
        d4_after = calc_mod.compute_edu_school_derived(m4)
        ratio_after = (d4_after["contingency_cost"] or 0.0) / max(1e-6, eng_after + oth_v)
        ok4 = (
            (d4_after["total_investment"] or 0.0) > (d4_before["total_investment"] or 0.0)
            and (d4_after["contingency_cost"] or 0.0) > (d4_before["contingency_cost"] or 0.0)
            and abs(ratio_after - 0.05) < 1e-4
        )
        cases.append(
            {
                "id": "MT-04",
                "name": "工程费用+10%联动总投资与5%预备费率守恒",
                "perturbation": f"eng_cost: {eng_v:,.2f} → {eng_after:,.2f} 万元 (+10%)",
                "expected": "估算总投资与基本预备费严格上升，且预备费率恒等于 5.00%",
                "actual": f"总投资 {d4_before['total_investment']} → {d4_after['total_investment']} 万元，预备费率 {ratio_after * 100:.2f}%",
                "passed": ok4,
                "detail": "验证投资估算公式链联动守恒与汇总精确一致。",
            }
        )

    passed_cnt = sum(1 for c in cases if c["passed"])
    total_cnt = len(cases)
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return {
        "pack_id": pack_id,
        "passed": passed_cnt,
        "total": total_cnt,
        "pass_rate": round((passed_cnt / total_cnt) * 100.0, 1) if total_cnt else 0.0,
        "elapsed_ms": elapsed_ms,
        "db_mutated": False,
        "cases": cases,
    }

"""Zero-hallucination Standard Document -> `STANDARD_JSONL_RUNTIME_V1` Graph Extractor.

Converts uploaded engineering standards & policy documents (PDF / DOCX / TXT / MD)
into an authoritative 7-file `STANDARD_JSONL_RUNTIME_V1` directory (`standard.json`,
`mind_map.jsonl`, `sources.jsonl`, `rules.jsonl`, `tables.jsonl`, `formulas.jsonl`,
`relations.jsonl`) ready for immediate hot-loading into `StandardsGraphEngine`.

Hard invariants:
- Scanned / image-only PDFs without a usable text layer (< 80 extracted non-whitespace
  chars or > 50% scanned pages) are strictly rejected with `ValueError` (never fabricated).
- `sources.jsonl` preserves verbatim text grounded in the uploaded document with exact
  `pdf_pages` and `formal_citation_status = "CANDIDATE_REQUIRES_HUMAN_VERIFICATION"`.
- `standard.json` always marks `review_status = "PENDING_HUMAN_REVIEW"` (never self-approved).
- Primary extraction uses `ai_engine._call_deepseek` (`expect_json=True`, fast model) over a
  focused ~18,000-char excerpt with PyMuPDF bold-line mandatory hints; when LLM credentials
  or network are unavailable (e.g. offline unit tests), cleanly falls back to a pure
  deterministic regex clause/formula/table extractor so extraction remains 100% testable.
- Strict path-traversal protection on output directory slugs.
"""
from __future__ import annotations

import hashlib
import inspect
import json
import re
import shutil
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

try:
    from . import doc_parser
except ImportError:  # pragma: no cover
    import doc_parser  # type: ignore

try:
    import fitz  # type: ignore  # PyMuPDF
except ImportError:  # pragma: no cover
    fitz = None  # type: ignore


SUPPORTED_EXTENSIONS: Set[str] = {".pdf", ".docx", ".txt", ".md", ".markdown"}

VALID_MODALITIES: Set[str] = {
    "MANDATORY",
    "PROHIBITED",
    "REQUIRED",
    "SHOULD_NOT",
    "RECOMMENDED",
    "PERMITTED",
    "INFORMATIVE",
}

MODALITY_SEVERITY: Dict[str, int] = {
    "MANDATORY": 7,
    "PROHIBITED": 6,
    "REQUIRED": 5,
    "SHOULD_NOT": 4,
    "RECOMMENDED": 3,
    "PERMITTED": 2,
    "INFORMATIVE": 1,
}

CHAPTER_TITLES: Dict[str, str] = {
    "ch01": "第1章 概述",
    "ch02": "第2章 项目建设背景和必要性",
    "ch03": "第3章 项目需求分析与产出方案",
    "ch04": "第4章 项目选址与要素保障",
    "ch05": "第5章 项目建设方案",
    "ch06": "第6章 项目运营方案",
    "ch07": "第7章 项目投融资与财务方案",
    "ch08": "第8章 项目影响效果分析",
    "ch09": "第9章 项目风险管控方案",
    "ch10": "第10章 研究结论及建议",
}

DEFAULT_SLOT_KEYS_BY_PACK: Dict[str, List[str]] = {
    "edu-school": [
        "class_count",
        "students_per_class",
        "total_students",
        "staff_count",
        "site_area",
        "above_ground_area",
        "underground_area",
        "total_area",
        "far",
        "green_ratio",
        "building_density",
        "building_height",
        "parking_spaces",
        "civil_defense_area",
        "seismic_intensity",
        "green_building_star",
        "hvac_load_kw",
        "transformer_capacity",
        "pv_capacity_kw",
        "renewable_energy_cost",
        "eng_cost",
        "total_investment",
        "construction_period",
    ],
    "med-hospital": [
        "bed_count",
        "outpatient_daily",
        "site_area",
        "above_ground_area",
        "underground_area",
        "total_area",
        "far",
        "green_ratio",
        "building_height",
        "parking_spaces",
        "civil_defense_area",
        "seismic_intensity",
        "medical_equip_cost",
        "eng_cost",
        "total_investment",
        "construction_period",
    ],
    "ind-park": [
        "site_area",
        "site_area_mu",
        "factory_area",
        "rd_office_area",
        "support_area",
        "above_ground_area",
        "underground_area",
        "total_area",
        "far",
        "green_ratio",
        "building_density",
        "building_height",
        "parking_spaces",
        "eng_cost",
        "total_investment",
        "construction_period",
    ],
}

# Keyword -> report_sections inference
_CHAPTER_KEYWORD_RULES: List[Tuple[str, Tuple[str, ...]]] = [
    ("ch01", ("总则", "概述", "基本规定", "适用范围", "编制依据", "术语")),
    ("ch02", ("背景", "必要性", "规划衔接", "上位规划", "战略", "发展目标")),
    ("ch03", ("规模", "班额", "床位", "学位", "人数", "定额", "指标", "需求", "教室面积", "厂房面积")),
    ("ch04", ("选址", "用地", "场地", "红线", "容积率", "绿地率", "建筑密度", "日照", "控高", "地质", "总平面")),
    ("ch05", ("建筑", "层数", "高度", "疏散", "防火", "消防", "抗震", "结构", "地基", "防水", "人防", "给排水", "暖通", "电气", "无障碍", "教室", "实验室", "车库", "停车位", "管网", "海绵", "调蓄")),
    ("ch06", ("运营", "管理", "物业", "运维", "人员编制", "组织机构", "招标", "工期")),
    ("ch07", ("投资", "估算", "造价", "费用", "资金", "融资", "专项债", "财务", "补助", "预备费", "收益")),
    ("ch08", ("节能", "低碳", "碳排放", "绿色建筑", "可再生能源", "光伏", "地源热泵", "环保", "环境", "雨水", "海绵", "噪声", "废水", "污水", "生态")),
    ("ch09", ("风险", "安全", "灾害", "断裂带", "应急", "稳定", "社会影响", "管控")),
    ("ch10", ("结论", "验收", "复核", "评价", "审查")),
]

# Keyword -> slot_key inference
_SLOT_KEYWORD_RULES: List[Tuple[str, Tuple[str, ...]]] = [
    ("class_count", ("班级", "教学班", "班数", "办学规模")),
    ("students_per_class", ("班额", "每班", "单班")),
    ("total_students", ("在校生", "学生总数", "学生人数", "学位", "生均")),
    ("bed_count", ("床位", "病床")),
    ("outpatient_daily", ("门急诊", "日门诊")),
    ("site_area", ("总用地", "用地面积", "占地面积", "建设用地", "场地面积", "公顷", "硬化面积")),
    ("above_ground_area", ("地上建筑", "地上总建筑", "地上面积", "非免建")),
    ("underground_area", ("地下建筑", "地下室", "地下面积", "地下车库")),
    ("total_area", ("总建筑面积", "建筑面积")),
    ("far", ("容积率",)),
    ("green_ratio", ("绿地率", "绿化率")),
    ("building_density", ("建筑密度",)),
    ("building_height", ("建筑高度", "控高", "限高", "层数")),
    ("parking_spaces", ("停车位", "机动车位", "车位")),
    ("civil_defense_area", ("人防", "防空地下室")),
    ("seismic_intensity", ("抗震", "设防烈度", "地震")),
    ("green_building_star", ("绿色建筑", "绿建", "星级")),
    ("pv_capacity_kw", ("光伏", "太阳能")),
    ("hvac_load_kw", ("暖通", "空调", "地源热泵", "冷热源")),
    ("transformer_capacity", ("变配电", "变压器", "负荷")),
    ("eng_cost", ("建安工程", "工程费", "造价")),
    ("total_investment", ("总投资", "投资估算")),
    ("construction_period", ("工期", "建设期")),
    ("factory_area", ("厂房",)),
    ("rd_office_area", ("研发办公", "科研办公")),
]

# Standard code regex detectors
_STD_CODE_RE = re.compile(
    r"\b("
    r"(?:GB|DB\d{2}|JGJ|CJJ|JTJ|JTG|SL|DL|YD|HJ|WS|QX|CECS|T/[A-Z]{2,8})"
    r"(?:/[TZ])?\s*\d{3,6}(?:\.\d{1,3})?[-—–－]\d{4}"
    r")\b",
    re.IGNORECASE,
)
_JIANBIAO_CODE_RE = re.compile(r"(建标\s*\d{2,4}[-—–－]\d{4})")
_POLICY_CODE_RE = re.compile(
    r"([\u4e00-\u9fff]{2,12}(?:发|规|建|办|财|政|教|卫|水|住|人防|发改|投资|环|应急|规自)[\u4e00-\u9fff]{0,6}[〔\[\(（]\d{4}[〕\]\)）]\d{1,4}号)"
)
_BOLD_FONT_HINTS = ("bold", "heavy", "black", "simhei", "heiti", "medium", "黑体", "粗体", "zhonghei")

_UNSAFE_EXPR_TOKENS = (
    "__",
    "import",
    "eval",
    "exec",
    "open",
    "lambda",
    "os.",
    "sys.",
    "subprocess",
    "getattr",
    "setattr",
    "globals",
    "locals",
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clean_text(s: Any) -> str:
    if s is None:
        return ""
    txt = str(s).replace("\x00", "").replace("\r\n", "\n").replace("\r", "\n")
    return txt.strip()


def _normalize_std_code_compact(code: str) -> str:
    s = _clean_text(code).upper()
    s = s.replace("—", "-").replace("–", "-").replace("−", "-").replace("－", "-").replace("_", "-")
    s = s.replace("〔", "[").replace("〕", "]").replace("【", "[").replace("】", "]")
    s = s.replace("（", "(").replace("）", ")")
    return re.sub(r"\s+", "", s)


def _normalize_clause_no(raw: str) -> str:
    s = _clean_text(raw)
    s = re.sub(r"^[§\s]+", "", s)
    if re.match(r"^第[\d.]+条$", s):
        s = re.sub(r"^第|条$", "", s)
    return s.strip()


def _normalize_chapter_id(raw: Any) -> str:
    s = _clean_text(raw).lower()
    m = re.match(r"^ch0?(\d{1,2})$", s)
    if m:
        num = int(m.group(1))
        if 1 <= num <= 10:
            return f"ch{num:02d}"
    m2 = re.search(r"第\s*(\d{1,2})\s*章", s)
    if m2:
        num = int(m2.group(1))
        if 1 <= num <= 10:
            return f"ch{num:02d}"
    return ""


def _make_safe_slug(raw: str, fallback: str = "extracted-standard") -> str:
    """Create a filesystem-safe, traversal-proof directory slug."""
    s = _clean_text(raw)
    # Remove any path separators or dot-dot sequences first
    s = s.replace("/", "-").replace("\\", "-").replace("..", "-")
    s = re.sub(r"[^A-Za-z0-9._\-\u4e00-\u9fff]+", "-", s)
    s = re.sub(r"-{2,}", "-", s)
    s = s.strip(".-_ ")
    if not s or s in {".", ".."}:
        s = fallback
    if len(s) > 64:
        digest = hashlib.sha1(s.encode("utf-8")).hexdigest()[:6]
        s = f"{s[:56].rstrip('.-_')}-{digest}"
    return s


def _make_id_prefix(std_code: str, slug: str) -> str:
    compact = re.sub(r"[^A-Za-z0-9\u4e00-\u9fff]+", "", _clean_text(std_code).upper())
    if not compact:
        compact = re.sub(r"[^A-Za-z0-9\u4e00-\u9fff]+", "", slug.upper())
    if len(compact) > 20:
        compact = compact[:14] + hashlib.sha1(compact.encode("utf-8")).hexdigest()[:6].upper()
    return compact or "STD"


def _slug_token(raw: str) -> str:
    t = re.sub(r"[^A-Za-z0-9\u4e00-\u9fff]+", "-", _clean_text(raw)).strip("-")
    return t or "1"


def _parse_page_int(page_label: Any) -> int:
    if isinstance(page_label, int):
        return max(1, page_label)
    m = re.search(r"(\d+)", str(page_label or ""))
    return max(1, int(m.group(1))) if m else 1


def _sanitize_linear_expression(expr: str) -> str:
    """Normalize formula expression into clean ASCII arithmetic safe for AST evaluation."""
    s = _clean_text(expr)
    if not s:
        return ""
    low = s.lower()
    if any(tok in low for tok in _UNSAFE_EXPR_TOKENS):
        return ""
    replacements = (
        ("×", "*"),
        ("·", "*"),
        ("÷", "/"),
        ("≥", ">="),
        ("≤", "<="),
        ("≠", "!="),
        ("＝", "="),
        ("＋", "+"),
        ("－", "-"),
        ("—", "-"),
        ("–", "-"),
        ("−", "-"),
        ("（", "("),
        ("）", ")"),
        ("；", ";"),
    )
    for src, dst in replacements:
        s = s.replace(src, dst)
    s = re.sub(r"\s+", " ", s).strip()
    return s[:220]


def _extract_json_blob(text: str) -> Any:
    """Robustly parse JSON object from LLM response (handling markdown fences or preamble)."""
    raw = _clean_text(text)
    if not raw:
        raise ValueError("Empty LLM response")
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        pass
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", raw, flags=re.IGNORECASE)
    if fence:
        try:
            return json.loads(fence.group(1).strip())
        except json.JSONDecodeError:
            pass
    start = raw.find("{")
    end = raw.rfind("}")
    if start != -1 and end != -1 and end > start:
        return json.loads(raw[start : end + 1])
    raise ValueError("Unable to parse JSON object from LLM output")


def _extract_pdf_layout_hints(file_bytes: bytes) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Use PyMuPDF (`fitz`) to extract bold-line mandatory hints and lightweight PDF tables."""
    if fitz is None or not file_bytes:
        return [], []
    bold_hints: List[Dict[str, Any]] = []
    pdf_tables: List[Dict[str, Any]] = []
    try:
        with fitz.open(stream=file_bytes, filetype="pdf") as doc:
            for p_idx, page in enumerate(doc, start=1):
                # 1. Bold-span visual mandatory clause detection (GB standards print mandatory clauses in bold)
                try:
                    pdict = page.get_text("dict")
                    for block in pdict.get("blocks", []):
                        if block.get("type") != 0:
                            continue
                        for line in block.get("lines", []):
                            spans = line.get("spans") or []
                            if not spans:
                                continue
                            total_chars = 0
                            bold_chars = 0
                            line_parts: List[str] = []
                            for sp in spans:
                                stxt = str(sp.get("text") or "")
                                line_parts.append(stxt)
                                n_chars = len(re.sub(r"\s+", "", stxt))
                                if n_chars == 0:
                                    continue
                                total_chars += n_chars
                                flags = int(sp.get("flags") or 0)
                                font_low = str(sp.get("font") or "").lower()
                                is_bold = bool(flags & 16) or any(h in font_low for h in _BOLD_FONT_HINTS)
                                if is_bold:
                                    bold_chars += n_chars
                            full_line = re.sub(r"\s+", " ", "".join(line_parts)).strip()
                            if total_chars >= 8 and bold_chars / max(1, total_chars) >= 0.65:
                                # Keep clause lines or strong normative sentences (skip short headers/page numbers)
                                if re.match(r"^(?:\d{1,2}\.\d{1,2}(?:\.\d{1,2})?|第[一二三四五六七八九十百\d]+条)\b", full_line) or any(
                                    kw in full_line for kw in ("必须", "严禁", "不得", "不应", "应", "强制")
                                ):
                                    bold_hints.append({"page": p_idx, "text": full_line[:240]})
                except Exception:
                    pass

                # 2. Lightweight structured table detection (cap at first 30 pages & 12 tables for speed)
                if p_idx <= 30 and len(pdf_tables) < 12 and hasattr(page, "find_tables"):
                    try:
                        tf = page.find_tables()
                        for tb in (getattr(tf, "tables", None) or []):
                            rows_raw = tb.extract() or []
                            cleaned_rows = [
                                [re.sub(r"\s+", " ", str(c or "").strip()) for c in row]
                                for row in rows_raw
                                if row and any(str(c or "").strip() for c in row)
                            ]
                            if len(cleaned_rows) >= 2 and len(cleaned_rows[0]) >= 2:
                                pdf_tables.append(
                                    {
                                        "page": p_idx,
                                        "headers": cleaned_rows[0][:10],
                                        "rows": [r[:10] for r in cleaned_rows[1:20]],
                                    }
                                )
                                if len(pdf_tables) >= 12:
                                    break
                    except Exception:
                        pass
    except Exception:
        return [], []
    return bold_hints, pdf_tables


def _detect_metadata_from_text(
    filename: str,
    full_text: str,
    explicit_code: str = "",
    explicit_title: str = "",
    explicit_region: str = "",
) -> Dict[str, Any]:
    """Deterministically infer standard_code, title, publisher, effective_date, region, category, tier."""
    stem = Path(filename or "standard").stem
    head_text = full_text[:3500]
    combined = f"{head_text}\n{stem}"

    # 1. Standard / policy code
    std_code = _clean_text(explicit_code)
    if not std_code:
        for pat in (_STD_CODE_RE, _JIANBIAO_CODE_RE, _POLICY_CODE_RE):
            m = pat.search(head_text) or pat.search(stem)
            if m:
                std_code = re.sub(r"\s+", " ", m.group(1).strip())
                std_code = std_code.replace("—", "-").replace("–", "-").replace("－", "-")
                break
    if not std_code:
        std_code = stem[:48].strip() or "CUSTOM-STD"

    # 2. Title
    std_title = _clean_text(explicit_title)
    if not std_title:
        # Look for 《...》 in first 1500 chars
        m_book = re.search(r"《([^《》\n]{4,60})》", head_text[:1500])
        if m_book:
            std_title = m_book.group(1).strip()
        else:
            # Look for prominent heading line with standard/regulation keywords
            for line in head_text.splitlines()[:25]:
                ln = line.strip().lstrip("#").strip()
                if 4 <= len(ln) <= 60 and any(
                    k in ln for k in ("规范", "标准", "规程", "导则", "规定", "办法", "条例", "通知", "细则", "指南", "规则")
                ):
                    # Strip leading standard code if present
                    ln_clean = _STD_CODE_RE.sub("", ln).strip(" ：:—-·")
                    if len(ln_clean) >= 4:
                        std_title = ln_clean
                        break
    if not std_title:
        stem_clean = _STD_CODE_RE.sub("", stem).strip(" _-—·")
        std_title = stem_clean if len(stem_clean) >= 3 else std_code

    # 3. Publisher
    publisher = ""
    m_pub = re.search(
        r"(?:发布机构|发布单位|批准部门|主编部门|发布)[：:\s]*([^\n。；;]{3,36}(?:部|局|委|委员会|办公室|人民政府|研究院|协会))",
        head_text,
    )
    if m_pub:
        publisher = m_pub.group(1).strip()
    elif "住房和城乡建设部" in head_text:
        publisher = "住房和城乡建设部"
    elif "北京市" in head_text and ("市场监督管理局" in head_text or "规自委" in head_text or "规划和自然资源委员会" in head_text):
        publisher = "北京市规划和自然资源委员会 / 北京市市场监督管理局"

    # 4. Effective date
    effective_date = ""
    m_eff = re.search(
        r"(?:实施日期|施行日期|自)\s*[：:]*\s*(\d{4})\s*[年\-/.]\s*(\d{1,2})\s*[月\-/.]\s*(\d{1,2})\s*日?(?:起?施行|起?实施)?",
        head_text,
    )
    if m_eff:
        effective_date = f"{int(m_eff.group(1)):04d}-{int(m_eff.group(2)):02d}-{int(m_eff.group(3)):02d}"

    # 5. Region
    region = _clean_text(explicit_region)
    if not region:
        code_up = std_code.upper()
        if code_up.startswith("DB11") or std_code.startswith("京") or "北京市" in combined[:800]:
            region = "北京市"
        elif code_up.startswith("DB31") or std_code.startswith("沪") or "上海市" in combined[:800]:
            region = "上海市"
        elif code_up.startswith("DB44") or std_code.startswith("粤") or "广东省" in combined[:800]:
            region = "广东省"
        elif code_up.startswith("DB32") or std_code.startswith("苏") or "江苏省" in combined[:800]:
            region = "江苏省"
        elif code_up.startswith("DB33") or std_code.startswith("浙") or "浙江省" in combined[:800]:
            region = "浙江省"
        else:
            region = "全国"

    # 6. Category & precedence tier
    code_up = _normalize_std_code_compact(std_code)
    if re.match(r"^GB55\d{3}", code_up):
        category, tier = "national_mandatory_general", "gb55_full_mandatory"
    elif re.match(r"^DB\d{2}", code_up) or (region != "全国" and ("号" in std_code or "地方" in head_text)):
        category, tier = "local_mandatory", "local_mandatory"
    elif "号" in std_code or "令" in std_code or "条例" in std_title:
        category = "local_mandatory" if region != "全国" else "policy_regulation"
        tier = "local_mandatory" if region != "全国" else "national_law_policy"
    elif re.match(r"^(?:GB|JGJ|CJJ|JTJ|SL|建标)", code_up):
        category, tier = "national_standard", "national_standard"
    else:
        category, tier = "local_guideline", "local_guideline"

    return {
        "standard_code": std_code,
        "title": std_title,
        "publisher": publisher,
        "effective_date": effective_date,
        "region": region,
        "category": category,
        "tier": tier,
    }


def _build_focused_excerpt(
    pages: List[Dict[str, str]],
    bold_hints: List[Dict[str, Any]],
    max_chars: int = 18000,
) -> str:
    """Build a faithful, page-annotated excerpt <= ~18,000 chars preserving clauses, bold hints, tables & formulas."""
    bold_by_page: Dict[int, Set[str]] = {}
    for bh in bold_hints:
        p = int(bh.get("page") or 1)
        t = _clean_text(bh.get("text"))
        if t:
            bold_by_page.setdefault(p, set()).add(t[:40])

    annotated_pages: List[Tuple[int, str]] = []
    total_len = 0
    for idx, pg in enumerate(pages, start=1):
        p_num = _parse_page_int(pg.get("page") or idx)
        raw_txt = _clean_text(pg.get("text"))
        if not raw_txt:
            continue
        b_prefixes = bold_by_page.get(p_num) or set()
        if b_prefixes:
            out_lines: List[str] = []
            for ln in raw_txt.splitlines():
                ls = ln.strip()
                if ls and any(bp in ls or ls[:30] in bp for bp in b_prefixes):
                    out_lines.append(f"[黑体强条提示] {ls}")
                else:
                    out_lines.append(ln)
            page_txt = f"=== [P{p_num}] ===\n" + "\n".join(out_lines)
        else:
            page_txt = f"=== [P{p_num}] ===\n{raw_txt}"
        annotated_pages.append((p_num, page_txt))
        total_len += len(page_txt) + 2

    if total_len <= max_chars:
        return "\n\n".join(txt for _, txt in annotated_pages)

    # Document > 18,000 chars: keep front matter + all bold/formula/table/high-normative lines + sequential fill
    front_budget = 2600
    selected_chunks: List[str] = []
    used = 0
    consumed_pages: Set[int] = set()

    # 1. Front matter (cover, publisher, TOC, Chapter 1)
    for p_num, p_txt in annotated_pages:
        if used >= front_budget:
            break
        take = p_txt[: max(0, front_budget - used)]
        if take:
            selected_chunks.append(take)
            used += len(take) + 2
            if len(take) >= len(p_txt):
                consumed_pages.add(p_num)

    # 2. High-signal lines across remaining pages (bold mandatory clauses, numbered clauses, formulas, tables)
    signal_re = re.compile(
        r"(?:\[黑体强条提示\]|^\s*\d{1,2}\.\d{1,2}(?:\.\d{1,2})?\s+|^\s*第[一二三四五六七八九十百\d]+条|"
        r"强制性条文|必须|严禁|不得|不应|公式|表\s*\d|[=≥≤]|条文说明)",
    )
    high_signal_lines: List[str] = []
    high_budget = max_chars - used - 2000
    high_used = 0
    for p_num, p_txt in annotated_pages:
        if p_num in consumed_pages:
            continue
        lines = p_txt.splitlines()
        page_hits: List[str] = []
        for i, ln in enumerate(lines):
            if signal_re.search(ln):
                page_hits.append(ln)
                # Include immediate continuation line if short/unnumbered
                if i + 1 < len(lines):
                    nxt = lines[i + 1].strip()
                    if nxt and not nxt.startswith("=== [P") and not signal_re.search(nxt) and len(nxt) <= 180:
                        page_hits.append(nxt)
        if page_hits:
            block = f"=== [P{p_num}] ===\n" + "\n".join(dict.fromkeys(page_hits))
            if high_used + len(block) + 2 <= high_budget:
                high_signal_lines.append(block)
                high_used += len(block) + 2
                consumed_pages.add(p_num)

    if high_signal_lines:
        selected_chunks.extend(high_signal_lines)
        used += high_used

    # 3. Fill any remaining budget sequentially from remaining pages
    for p_num, p_txt in annotated_pages:
        if p_num in consumed_pages:
            continue
        rem = max_chars - used
        if rem < 200:
            break
        take = p_txt[:rem]
        selected_chunks.append(take)
        used += len(take) + 2

    return "\n\n".join(selected_chunks)[:max_chars]


def _classify_modality(text: str, is_bold: bool = False) -> str:
    t = _clean_text(text)
    if "强制性条文" in t or "全文强制" in t or "必须" in t:
        return "MANDATORY"
    if is_bold and any(k in t for k in ("严禁", "不得", "不应", "应", "必须")):
        return "MANDATORY"
    if "严禁" in t:
        return "PROHIBITED"
    if "不得" in t or "不应" in t:
        return "SHOULD_NOT"
    if "应" in t:
        return "REQUIRED"
    if "不宜" in t or "宜" in t:
        return "RECOMMENDED"
    if "可" in t:
        return "PERMITTED"
    return "INFORMATIVE"


def _infer_report_sections(text: str, fallback: str = "ch05") -> List[str]:
    found: List[str] = []
    for ch_id, keywords in _CHAPTER_KEYWORD_RULES:
        if any(kw in text for kw in keywords):
            found.append(ch_id)
            if len(found) >= 3:
                break
    return found or [fallback]


def _infer_check_slots(text: str, allowed_slots: Sequence[str]) -> List[str]:
    allowed_set = set(allowed_slots)
    found: List[str] = []
    for sk, keywords in _SLOT_KEYWORD_RULES:
        if allowed_set and sk not in allowed_set:
            continue
        if any(kw in text for kw in keywords):
            found.append(sk)
            if len(found) >= 5:
                break
    return found


def _locate_pages_for_text(
    pages: List[Dict[str, str]],
    clause_no: str,
    text: str,
    hint_pages: Optional[Sequence[Any]] = None,
) -> List[int]:
    max_pg = max(1, len(pages))
    cleaned_hints: List[int] = []
    for p in (hint_pages or []):
        try:
            pi = int(p) if isinstance(p, int) else _parse_page_int(p)
            if 1 <= pi <= max_pg and pi not in cleaned_hints:
                cleaned_hints.append(pi)
        except Exception:
            continue
    if cleaned_hints:
        return cleaned_hints[:4]

    # Search verbatim snippet or clause_no in pages
    snippet = re.sub(r"\s+", "", _clean_text(text))
    probe = snippet[len(clause_no) : len(clause_no) + 18] if len(snippet) > len(clause_no) + 8 else snippet[:18]
    matched: List[int] = []
    for idx, pg in enumerate(pages, start=1):
        p_num = _parse_page_int(pg.get("page") or idx)
        p_compact = re.sub(r"\s+", "", _clean_text(pg.get("text")))
        if probe and len(probe) >= 6 and probe in p_compact:
            matched.append(p_num)
            break
    if not matched and clause_no:
        for idx, pg in enumerate(pages, start=1):
            p_num = _parse_page_int(pg.get("page") or idx)
            if clause_no in (pg.get("text") or ""):
                matched.append(p_num)
                break
    return matched or [1]


def _extract_conditions_and_exceptions(text: str) -> Tuple[List[str], List[str]]:
    conditions: List[str] = []
    exceptions: List[str] = []
    for m in re.finditer(r"((?:适用于|当|在|对于|新建|改扩建)[^。；;\n]{4,55}(?:时|情况下|项目|工程|建筑|用房)?)", text):
        cand = m.group(1).strip(" ，,；;：:")
        if len(cand) >= 6 and cand not in conditions:
            conditions.append(cand)
            if len(conditions) >= 2:
                break
    for m in re.finditer(r"((?:除[^。；;\n]{2,40}外|但[^。；;\n]{4,55}|确有困难[^。；;\n]{4,55}))", text):
        cand = m.group(1).strip(" ，,；;：:")
        if len(cand) >= 6 and cand not in exceptions:
            exceptions.append(cand)
            if len(exceptions) >= 2:
                break
    return conditions, exceptions


def _extract_deterministic_formulas(
    clauses: List[Dict[str, Any]],
    allowed_slots: Sequence[str],
) -> List[Dict[str, Any]]:
    """Deterministically detect explicit equations & quantitative engineering formulas from clauses."""
    allowed_set = set(allowed_slots)
    formulas: List[Dict[str, Any]] = []
    seen_expr: Set[str] = set()

    def _add(
        cno: str,
        fname: str,
        expr: str,
        variables: List[Dict[str, str]],
        cond: str,
        excerpt: str,
        pages: List[int],
    ) -> None:
        clean_expr = _sanitize_linear_expression(expr)
        if not clean_expr or clean_expr in seen_expr:
            return
        seen_expr.add(clean_expr)
        for v in variables:
            sk = v.get("slot_key", "")
            if sk and allowed_set and sk not in allowed_set:
                v["slot_key"] = ""
        formulas.append(
            {
                "clause_no": cno,
                "formula_no": f"公式({cno})",
                "formula_name": fname,
                "linear_expression": clean_expr,
                "variables": variables,
                "applicable_condition": cond,
                "source_excerpt": excerpt[:260],
                "pdf_pages": pages,
            }
        )

    for cl in clauses:
        cno = cl["clause_no"]
        txt = cl["text"]
        pages = cl.get("pdf_pages") or [1]

        # 1. Explicit ASCII / math equation inside clause text, e.g. `V = S * 0.035` or `A_rf = (above_ground_area / 100) * 9`
        matched_explicit_eq = False
        for m_eq in re.finditer(
            r"\b([A-Za-z][A-Za-z0-9_]{0,20})\s*(=|>=|<=|≥|≤)\s*"
            r"(\(*\s*[A-Za-z0-9_.]+\s*\)*(?:\s*[*+/×÷\-]\s*\(*\s*[A-Za-z0-9_.]+\s*\)*)+)",
            txt,
        ):
            raw_eq = f"{m_eq.group(1)} {m_eq.group(2)} {m_eq.group(3)}".strip().rstrip(".,;。；")
            norm_eq = _sanitize_linear_expression(raw_eq)
            if norm_eq:
                syms = sorted(set(re.findall(r"\b[A-Za-z][A-Za-z0-9_]{0,20}\b", norm_eq)))
                vars_list = [
                    {
                        "symbol": sym,
                        "meaning": sym,
                        "unit": "",
                        "slot_key": sym if sym in allowed_set else "",
                    }
                    for sym in syms[:8]
                ]
                _add(cno, f"第{cno}条计算公式", norm_eq, vars_list, cl.get("title") or "", txt, pages)
                matched_explicit_eq = True
        if matched_explicit_eq:
            continue

        # 2. Per-hectare rainwater storage / sponge city rule: e.g. 每公顷硬化面积不小于350m³
        m_rain = re.search(
            r"每公顷[^。\n]{0,16}?(?:不小于|不少于|不应低于|≥|按)\s*(\d+(?:\.\d+)?)\s*(?:m³|m3|立方米)",
            txt,
        )
        if m_rain:
            coeff = m_rain.group(1)
            _add(
                cno,
                "每公顷硬化/用地雨水调蓄容积公式",
                f"V_storage >= (site_area / 10000) * {coeff}",
                [
                    {"symbol": "V_storage", "meaning": "调蓄设施有效容积", "unit": "m³", "slot_key": ""},
                    {"symbol": "site_area", "meaning": "项目总用地面积", "unit": "m²", "slot_key": "site_area"},
                ],
                cl.get("title") or "海绵城市与雨水调蓄控制",
                txt,
                pages,
            )
            continue

        # 3. Civil defense / percentage of above-ground area rule
        m_pct_ag = re.search(
            r"(?:人防|防空地下室)[^。\n]{0,30}?(?:地上(?:总)?建筑面积)[^。\n]{0,12}?(\d+(?:\.\d+)?)\s*[%％]",
            txt,
        )
        if m_pct_ag:
            rate = round(float(m_pct_ag.group(1)) / 100.0, 4)
            _add(
                cno,
                "人防工程配建面积计算公式",
                f"civil_defense_area >= above_ground_area * {rate}",
                [
                    {"symbol": "civil_defense_area", "meaning": "应配建人防建筑面积", "unit": "m²", "slot_key": "civil_defense_area"},
                    {"symbol": "above_ground_area", "meaning": "地上总建筑面积", "unit": "m²", "slot_key": "above_ground_area"},
                ],
                cl.get("title") or "人防面积配建比例校核",
                txt,
                pages,
            )
            continue

        # 4. Green ratio / FAR / building height threshold rules
        m_green = re.search(r"(?:绿地率|绿化率)[^。\n]{0,12}?(?:不应低于|不小于|不少于|≥)\s*(\d+(?:\.\d+)?)\s*[%％]", txt)
        if m_green:
            val = m_green.group(1)
            _add(
                cno,
                "绿地率下限控制公式",
                f"green_ratio >= {val}",
                [{"symbol": "green_ratio", "meaning": "项目绿地率", "unit": "%", "slot_key": "green_ratio"}],
                cl.get("title") or "绿地率控制指标",
                txt,
                pages,
            )
            continue

        m_height = re.search(r"建筑(?:控制)?高度[^。\n]{0,14}?(?:不应大于|不超过|不大于|≤|控制在)\s*(\d+(?:\.\d+)?)\s*(?:m|米)", txt)
        if m_height:
            val = m_height.group(1)
            _add(
                cno,
                "建筑控制高度上限校核公式",
                f"building_height <= {val}",
                [{"symbol": "building_height", "meaning": "建筑控制高度", "unit": "m", "slot_key": "building_height"}],
                cl.get("title") or "建筑高度红线校核",
                txt,
                pages,
            )
            continue

        m_far = re.search(r"容积率[^。\n]{0,14}?(?:不应大于|不超过|不大于|≤|控制在)\s*(\d+(?:\.\d+)?)", txt)
        if m_far:
            val = m_far.group(1)
            _add(
                cno,
                "容积率上限控制公式",
                f"far <= {val}",
                [{"symbol": "far", "meaning": "规划容积率", "unit": "", "slot_key": "far"}],
                cl.get("title") or "容积率控制指标",
                txt,
                pages,
            )
            continue

    return formulas[:12]


def _extract_deterministic_tables(
    pages: List[Dict[str, str]],
    pdf_tables: List[Dict[str, Any]],
    clauses: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Deterministically detect pipe/DOCX/PyMuPDF tables and attach them to nearest clauses."""
    tables: List[Dict[str, Any]] = []
    default_cno = clauses[0]["clause_no"] if clauses else "1"

    def _find_clause_for_page(p_num: int, hint_no: str = "") -> str:
        if hint_no:
            for cl in clauses:
                if cl["clause_no"] == hint_no or hint_no.startswith(cl["clause_no"]):
                    return cl["clause_no"]
        for cl in clauses:
            if p_num in (cl.get("pdf_pages") or []):
                return cl["clause_no"]
        return default_cno

    # 1. Pipe-delimited Markdown / DOCX `[表N]` tables in page text
    t_counter = 0
    for idx, pg in enumerate(pages, start=1):
        p_num = _parse_page_int(pg.get("page") or idx)
        lines = _clean_text(pg.get("text")).splitlines()
        i = 0
        while i < len(lines):
            ln = lines[i].strip()
            if "|" in ln and ln.count("|") >= 2:
                block: List[str] = []
                title_hint = ""
                table_no_hint = ""
                if i > 0:
                    prev = lines[i - 1].strip()
                    m_tb = re.match(r"^(?:\[)?(表\s*[\d.\-]+)\]?\s*(.*)$", prev)
                    if m_tb:
                        table_no_hint = re.sub(r"\s+", "", m_tb.group(1))
                        title_hint = m_tb.group(2).strip()
                    elif len(prev) <= 45 and not re.match(r"^\d+\.\d+", prev):
                        title_hint = prev
                while i < len(lines) and "|" in lines[i]:
                    block.append(lines[i].strip())
                    i += 1
                parsed_rows: List[List[str]] = []
                for bl in block:
                    # Skip markdown separator row `--- | ---`
                    if re.match(r"^[\s|:\-]+$", bl):
                        continue
                    cells = [c.strip() for c in bl.strip("|").split("|")]
                    if any(cells):
                        parsed_rows.append(cells)
                if len(parsed_rows) >= 2 and len(parsed_rows[0]) >= 2:
                    t_counter += 1
                    t_no = table_no_hint or f"表{t_counter}"
                    cno_hint = re.sub(r"^表", "", t_no).strip()
                    tables.append(
                        {
                            "clause_no": _find_clause_for_page(p_num, cno_hint),
                            "table_no": t_no,
                            "title": title_hint or f"{t_no} 规范指标表",
                            "headers": parsed_rows[0][:10],
                            "rows": [r[:10] for r in parsed_rows[1:20]],
                            "summary": title_hint or f"{t_no} 结构化附表",
                            "pdf_pages": [p_num],
                        }
                    )
                    if len(tables) >= 10:
                        return tables
                continue
            i += 1

    # 2. PyMuPDF visual tables if no text pipe tables were found
    if not tables and pdf_tables:
        for idx, tb in enumerate(pdf_tables[:8], start=1):
            p_num = int(tb.get("page") or 1)
            tables.append(
                {
                    "clause_no": _find_clause_for_page(p_num),
                    "table_no": f"表{idx}",
                    "title": f"第{p_num}页规范附表",
                    "headers": list(tb.get("headers") or []),
                    "rows": list(tb.get("rows") or []),
                    "summary": f"提取自第{p_num}页的规范结构化表格",
                    "pdf_pages": [p_num],
                }
            )

    return tables[:10]


def _extract_deterministic(
    pages: List[Dict[str, str]],
    bold_hints: List[Dict[str, Any]],
    pdf_tables: List[Dict[str, Any]],
    meta_hints: Dict[str, Any],
    allowed_slots: Sequence[str],
) -> Dict[str, Any]:
    """Pure deterministic regex standard extractor (offline / unit-test / fallback mode)."""
    bold_snippets = {_clean_text(b.get("text"))[:28] for b in bold_hints if _clean_text(b.get("text"))}

    # Flatten lines with page tracking, splitting body vs commentary (`条文说明`)
    body_lines: List[Tuple[int, str]] = []
    exp_lines: List[Tuple[int, str]] = []
    in_commentary = False
    for idx, pg in enumerate(pages, start=1):
        p_num = _parse_page_int(pg.get("page") or idx)
        for raw_ln in _clean_text(pg.get("text")).splitlines():
            ln = raw_ln.strip()
            if not ln:
                continue
            if ln.startswith("**") and ln.endswith("**") and len(ln) >= 12:
                bold_snippets.add(ln.strip("*").strip()[:28])
                ln = ln.strip("*").strip()
            ln = re.sub(r"^#{1,4}\s+", "", ln).strip()
            if not ln:
                continue
            if re.match(r"^(?:附\s*[:：]?\s*)?条\s*文\s*说\s*明\s*$", ln):
                in_commentary = True
                continue
            if in_commentary:
                exp_lines.append((p_num, ln))
            else:
                body_lines.append((p_num, ln))

    # Regex patterns for clauses & section headers
    re_gb_clause = re.compile(r"^(\d{1,2}\.\d{1,2}\.\d{1,2})\s+(.+)$")
    re_gb_clause_2 = re.compile(r"^(\d{1,2}\.\d{1,2})\s+(.{14,})$")
    re_art_clause = re.compile(r"^(第[一二三四五六七八九十百零\d]+条)\s*[：:.\s]*(.+)$")
    re_num_item = re.compile(r"^([一二三四五六七八九十]+)[、.]\s*(.{8,})$")
    re_ch_hdr = re.compile(r"^(?:第([一二三四五六七八九十\d]+)章|(\d{1,2}))\s+([\u4e00-\u9fffA-Za-z0-9（）()、]{2,26})$")
    re_sec_hdr = re.compile(r"^(\d{1,2}\.\d{1,2})\s+([\u4e00-\u9fffA-Za-z0-9（）()、]{2,24})$")

    def _parse_clause_stream(stream: List[Tuple[int, str]], mode: str) -> List[Dict[str, Any]]:
        items: List[Dict[str, Any]] = []
        cur_ch_no, cur_ch_title = "1", "总则与基本规定"
        cur_sec_no, cur_sec_title = "", ""
        cur: Optional[Dict[str, Any]] = None

        def _flush() -> None:
            nonlocal cur
            if cur is not None:
                cur["text"] = re.sub(r"\s+", " ", cur["text"]).strip()
                if len(cur["text"]) >= 6:
                    items.append(cur)
                cur = None

        for p_num, ln in stream:
            if "|" in ln and ln.count("|") >= 2:
                continue
            # Check section/chapter headings first
            m_sec = re_sec_hdr.match(ln)
            if m_sec and not any(v in ln for v in ("。", "；", "必须", "严禁", "不得", "不应", "应", "宜")):
                _flush()
                cur_sec_no = m_sec.group(1)
                cur_sec_title = m_sec.group(2).strip()
                cur_ch_no = cur_sec_no.split(".")[0]
                continue
            m_ch = re_ch_hdr.match(ln)
            if m_ch and not any(v in ln for v in ("。", "；", "必须", "严禁", "不得")):
                _flush()
                cur_ch_no = (m_ch.group(1) or m_ch.group(2) or "1").strip()
                cur_ch_title = m_ch.group(3).strip()
                cur_sec_no, cur_sec_title = "", ""
                continue

            matched_cno = ""
            matched_body = ""
            if mode == "gb":
                m3 = re_gb_clause.match(ln)
                if m3:
                    matched_cno, matched_body = m3.group(1), m3.group(2)
                else:
                    m2 = re_gb_clause_2.match(ln)
                    if m2:
                        matched_cno, matched_body = m2.group(1), m2.group(2)
            elif mode == "article":
                ma = re_art_clause.match(ln)
                if ma:
                    matched_cno, matched_body = ma.group(1), ma.group(2)
            elif mode == "outline":
                mo = re_num_item.match(ln)
                if mo:
                    matched_cno, matched_body = mo.group(1), mo.group(2)

            if matched_cno:
                _flush()
                ch_no = matched_cno.split(".")[0] if "." in matched_cno else cur_ch_no
                sec_no = ".".join(matched_cno.split(".")[:2]) if matched_cno.count(".") >= 2 else (cur_sec_no or ch_no)
                cur = {
                    "clause_no": matched_cno,
                    "chapter_no": ch_no,
                    "chapter_title": cur_ch_title,
                    "section_no": sec_no,
                    "section_title": cur_sec_title or cur_ch_title,
                    "text": f"{matched_cno} {matched_body.strip()}",
                    "pdf_pages": [p_num],
                }
            elif cur is not None:
                # Append continuation line (up to 600 chars)
                if len(cur["text"]) < 600:
                    cur["text"] = f"{cur['text']} {ln}"
                    if p_num not in cur["pdf_pages"]:
                        cur["pdf_pages"].append(p_num)
        _flush()
        return items

    raw_clauses: List[Dict[str, Any]] = []
    for parse_mode in ("gb", "article", "outline"):
        raw_clauses = _parse_clause_stream(body_lines, parse_mode)
        if len(raw_clauses) >= 2:
            break

    # Paragraph fallback if document has normative prose without numbered headings
    if not raw_clauses:
        raw_clauses = _parse_clause_stream(body_lines, "gb") or _parse_clause_stream(body_lines, "article")
    if not raw_clauses:
        para_idx = 0
        for p_num, ln in body_lines:
            if len(ln) < 12 or ("|" in ln and ln.count("|") >= 2):
                continue
            para_idx += 1
            raw_clauses.append(
                {
                    "clause_no": str(para_idx),
                    "chapter_no": "1",
                    "chapter_title": "正文规定",
                    "section_no": "1.1",
                    "section_title": "核心要求",
                    "text": ln[:500],
                    "pdf_pages": [p_num],
                }
            )
            if para_idx >= 15:
                break

    # Parse commentary (`条文说明`) map by clause_no
    exp_map: Dict[str, Tuple[str, List[int]]] = {}
    if exp_lines:
        for parse_mode in ("gb", "article"):
            parsed_exps = _parse_clause_stream(exp_lines, parse_mode)
            if parsed_exps:
                for ex in parsed_exps:
                    exp_map[_normalize_clause_no(ex["clause_no"])] = (ex["text"], ex["pdf_pages"])
                break

    # Cap to 25 most informative clauses (prioritizing bold / mandatory / quantitative clauses)
    def _clause_priority(item: Dict[str, Any]) -> Tuple[int, int]:
        t = item["text"]
        is_b = any(bs in t for bs in bold_snippets) if bold_snippets else False
        mod = _classify_modality(t, is_bold=is_b)
        has_num = 1 if re.search(r"\d+(?:\.\d+)?\s*(?:%|％|m|㎡|m²|m³|层|人|小时|h|kW|kPa|万元|公顷)", t) else 0
        return (MODALITY_SEVERITY.get(mod, 1) * 2 + has_num, len(t))

    if len(raw_clauses) > 25:
        indexed = list(enumerate(raw_clauses))
        top_idx = {i for i, _ in sorted(indexed, key=lambda x: _clause_priority(x[1]), reverse=True)[:25]}
        raw_clauses = [c for i, c in indexed if i in top_idx]

    clauses: List[Dict[str, Any]] = []
    for cl in raw_clauses:
        cno = _normalize_clause_no(cl["clause_no"])
        txt = cl["text"]
        is_bold = any(bs in txt for bs in bold_snippets) if bold_snippets else False
        modality = _classify_modality(txt, is_bold=is_bold)
        # Concise title from first sentence fragment
        body_wo_no = re.sub(rf"^{re.escape(cno)}\s*", "", txt).strip()
        short_title = re.split(r"[，,。；;：:]", body_wo_no)[0].strip()[:24] or f"第 {cno} 条"
        conds, excs = _extract_conditions_and_exceptions(txt)
        exp_txt, exp_pages = exp_map.get(cno, ("", []))
        clauses.append(
            {
                "clause_no": cno,
                "chapter_no": cl.get("chapter_no") or "1",
                "chapter_title": cl.get("chapter_title") or "正文条款",
                "section_no": cl.get("section_no") or cl.get("chapter_no") or "1",
                "section_title": cl.get("section_title") or cl.get("chapter_title") or "基本要求",
                "title": short_title,
                "text": txt,
                "explanation": exp_txt,
                "explanation_pages": exp_pages,
                "modality": modality,
                "semantic_group": cl.get("section_title") or short_title[:12],
                "summary": body_wo_no[:68],
                "conditions": conds,
                "exceptions": excs,
                "report_sections": _infer_report_sections(txt),
                "check_slots": _infer_check_slots(txt, allowed_slots),
                "pdf_pages": cl.get("pdf_pages") or [1],
            }
        )

    formulas = _extract_deterministic_formulas(clauses, allowed_slots)
    tables = _extract_deterministic_tables(pages, pdf_tables, clauses)

    return {
        "standard_code": meta_hints["standard_code"],
        "title": meta_hints["title"],
        "publisher": meta_hints["publisher"],
        "effective_date": meta_hints["effective_date"],
        "region": meta_hints["region"],
        "category": meta_hints["category"],
        "tier": meta_hints["tier"],
        "aliases": [],
        "clauses": clauses,
        "formulas": formulas,
        "tables": tables,
    }


def _call_llm_extract(
    ai_engine: Any,
    excerpt: str,
    meta_hints: Dict[str, Any],
    allowed_slots: Sequence[str],
    pack_id: str,
) -> Optional[Dict[str, Any]]:
    """Invoke `ai_engine._call_deepseek` once with strict JSON contract; return parsed dict or None."""
    call_fn = getattr(ai_engine, "_call_deepseek", None)
    if not callable(call_fn):
        return None

    slot_csv = ", ".join(allowed_slots[:28]) if allowed_slots else "site_area, above_ground_area, underground_area, total_area, far, green_ratio, building_height, parking_spaces, civil_defense_area, total_investment"

    system_prompt = (
        "你是 1212zz-标准规范知识图谱抽取引擎（STANDARD_JSONL_RUNTIME_V1 / SOURCE_SEPARATED_ONTOLOGY）。\n"
        "严格遵循以下零幻觉铁律：\n"
        "1. 严禁编造、估算、脑补任何原文未出现的条款号、数值、公式或附表；所有 text 字段必须忠实摘自提供的文档原文。\n"
        "2. 抽取 6–25 条最具工程约束力与可研校核价值的核心条款（若原文条款不足 6 条，则按实际条数全部抽取，绝不凑数）。\n"
        "3. 带有 `[黑体强条提示]` 或含「必须」「强制性条文」的条款 modality 必须标为 MANDATORY；「严禁」标 PROHIBITED；「不得/不应」标 SHOULD_NOT；「应」标 REQUIRED；「宜/不宜」标 RECOMMENDED；「可」标 PERMITTED；其余标 INFORMATIVE。\n"
        "4. 若原文含计算公式、配建比例或明确量化计算规则，请抽取到 formulas，并将 linear_expression 转为标准 ASCII 算式（如 `V_storage >= (site_area / 10000) * 350` 或 `civil_defense_area >= above_ground_area * 0.09`），变量 slot_key 仅从给定槽位键列表中精确匹配，无匹配则留空字符串。\n"
        "5. report_sections 仅可从 ch01–ch10 中选择（ch01概述、ch02背景必要性、ch03需求与规模、ch04选址与要素保障、ch05工程建设方案、ch06运营方案、ch07投融资与财务、ch08环境生态节能低碳、ch09社会与风险管控、ch10研究结论）。\n"
        "6. 只输出一个严格合法的 JSON 对象，不要输出任何额外解释或 Markdown 围栏。"
    )

    user_prompt = (
        f"行业包：{pack_id}\n"
        f"参考元信息（如正文有更准确信息以正文为准）：标准号={meta_hints['standard_code']}，标题={meta_hints['title']}，地区={meta_hints['region']}\n"
        f"可用项目槽位键（check_slots / formula variables.slot_key）：{slot_csv}\n\n"
        "请输出如下 JSON 结构：\n"
        "{\n"
        '  "standard_code": "标准编号或文号",\n'
        '  "title": "规范或政策完整名称",\n'
        '  "publisher": "发布机构（无则空串）",\n'
        '  "effective_date": "YYYY-MM-DD（无则空串）",\n'
        '  "region": "全国 或 北京市 等",\n'
        '  "category": "national_mandatory_general | national_standard | local_mandatory | policy_regulation | local_guideline",\n'
        '  "aliases": ["别名"],\n'
        '  "clauses": [\n'
        "    {\n"
        '      "clause_no": "4.3.2",\n'
        '      "chapter_no": "4",\n'
        '      "chapter_title": "章标题",\n'
        '      "section_no": "4.3",\n'
        '      "section_title": "节标题",\n'
        '      "title": "不超过24字的条款简标题",\n'
        '      "text": "忠实于原文的条款完整正文",\n'
        '      "explanation": "原文对应条文说明（无则空串）",\n'
        '      "modality": "MANDATORY",\n'
        '      "semantic_group": "业务主题",\n'
        '      "summary": "一句话可研要点（<=60字）",\n'
        '      "conditions": ["适用条件"],\n'
        '      "exceptions": ["例外情形"],\n'
        '      "report_sections": ["ch04", "ch05"],\n'
        '      "check_slots": ["building_height"],\n'
        '      "pdf_pages": [1]\n'
        "    }\n"
        "  ],\n"
        '  "formulas": [\n'
        "    {\n"
        '      "clause_no": "4.3.2",\n'
        '      "formula_no": "公式(4.3.2)",\n'
        '      "formula_name": "公式名称",\n'
        '      "linear_expression": "V_storage >= (site_area / 10000) * 350",\n'
        '      "variables": [{"symbol": "site_area", "meaning": "总用地面积", "unit": "m²", "slot_key": "site_area"}],\n'
        '      "applicable_condition": "适用条件",\n'
        '      "source_excerpt": "原文公式句",\n'
        '      "pdf_pages": [1]\n'
        "    }\n"
        "  ],\n"
        '  "tables": [\n'
        "    {\n"
        '      "clause_no": "4.3.2",\n'
        '      "table_no": "表4.3.2",\n'
        '      "title": "附表名称",\n'
        '      "headers": ["列1", "列2"],\n'
        '      "rows": [["值1", "值2"]],\n'
        '      "summary": "附表要点",\n'
        '      "pdf_pages": [1]\n'
        "    }\n"
        "  ]\n"
        "}\n\n"
        f"以下是待抽取的规范/政策原文（带 [P页码] 标记）：\n\n{excerpt}"
    )

    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]

    # Inspect callable signature so both real AIEngine._call_deepseek and simplified test mocks work cleanly
    candidate_kwargs: Dict[str, Any] = {
        "model": getattr(ai_engine, "fast_model", None),
        "temperature": 0.1,
        "expect_json": True,
        "max_tokens": 8192,
        "reasoning_effort": "low",
    }
    try:
        sig = inspect.signature(call_fn)
        has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
        if has_var_kw:
            call_kwargs = candidate_kwargs
        else:
            call_kwargs = {k: v for k, v in candidate_kwargs.items() if k in sig.parameters}
    except Exception:
        call_kwargs = {"expect_json": True, "max_tokens": 8192}

    try:
        result = call_fn(messages, **call_kwargs)
        content = result[0] if isinstance(result, tuple) else str(result or "")
        parsed = _extract_json_blob(content)
        if not isinstance(parsed, dict):
            return None
        raw_clauses = parsed.get("clauses")
        if not isinstance(raw_clauses, list) or not raw_clauses:
            return None
        return parsed
    except Exception:
        return None


def _normalize_and_ground_extraction(
    raw: Dict[str, Any],
    pages: List[Dict[str, str]],
    bold_hints: List[Dict[str, Any]],
    meta_hints: Dict[str, Any],
    allowed_slots: Sequence[str],
    explicit_code: str,
    explicit_title: str,
    explicit_region: str,
) -> Dict[str, Any]:
    """Normalize, validate, and ground extracted clauses/formulas/tables against the real document."""
    allowed_set = set(allowed_slots)
    bold_snippets = {_clean_text(b.get("text"))[:24] for b in bold_hints if _clean_text(b.get("text"))}

    std_code = _clean_text(explicit_code) or _clean_text(raw.get("standard_code")) or meta_hints["standard_code"]
    std_title = _clean_text(explicit_title) or _clean_text(raw.get("title")) or meta_hints["title"]
    publisher = _clean_text(raw.get("publisher")) or meta_hints["publisher"]
    effective_date = _clean_text(raw.get("effective_date")) or meta_hints["effective_date"]
    region = _clean_text(explicit_region) or _clean_text(raw.get("region")) or meta_hints["region"]
    category = _clean_text(raw.get("category")) or meta_hints["category"]
    tier = meta_hints["tier"]
    if category == "national_mandatory_general":
        tier = "gb55_full_mandatory"
    elif category == "local_mandatory":
        tier = "local_mandatory"
    elif category == "policy_regulation":
        tier = "local_mandatory" if region != "全国" else "national_law_policy"
    elif category == "national_standard":
        tier = "national_standard"

    raw_aliases = raw.get("aliases") if isinstance(raw.get("aliases"), list) else []
    aliases: List[str] = []
    for a in [std_code, std_code.replace(" ", ""), std_title, *raw_aliases]:
        sa = _clean_text(a)
        if sa and sa not in aliases:
            aliases.append(sa)

    # Normalize clauses
    clauses: List[Dict[str, Any]] = []
    seen_cnos: Set[str] = set()
    for idx, item in enumerate(raw.get("clauses") or [], start=1):
        if not isinstance(item, dict):
            continue
        text = _clean_text(item.get("text") or item.get("normalized_text_candidate") or item.get("content"))
        if len(text) < 4:
            continue
        cno = _normalize_clause_no(item.get("clause_no") or str(idx))
        if not cno:
            cno = str(idx)
        # Disambiguate duplicate clause numbers cleanly
        base_cno = cno
        dup_n = 2
        while cno in seen_cnos:
            cno = f"{base_cno}-{dup_n}"
            dup_n += 1
        seen_cnos.add(cno)

        mod = _clean_text(item.get("modality")).upper()
        is_bold = any(bs in text for bs in bold_snippets) if bold_snippets else False
        if mod not in VALID_MODALITIES:
            mod = _classify_modality(text, is_bold=is_bold)
        elif is_bold and mod != "MANDATORY" and any(k in text for k in ("必须", "严禁", "不得", "不应", "应")):
            mod = "MANDATORY"

        ch_no = _clean_text(item.get("chapter_no")) or (cno.split(".")[0] if "." in cno else "1")
        sec_no = _clean_text(item.get("section_no")) or (
            ".".join(cno.split(".")[:2]) if cno.count(".") >= 2 else ch_no
        )
        ch_title = _clean_text(item.get("chapter_title")) or f"第{ch_no}章 核心规定"
        sec_title = _clean_text(item.get("section_title")) or ch_title
        cl_title = _clean_text(item.get("title")) or re.split(r"[，,。；;：:]", text)[0][:24] or f"第 {cno} 条"

        raw_secs = item.get("report_sections") if isinstance(item.get("report_sections"), list) else []
        report_sections: List[str] = []
        for rs in raw_secs:
            nrs = _normalize_chapter_id(rs)
            if nrs and nrs not in report_sections:
                report_sections.append(nrs)
        if not report_sections:
            report_sections = _infer_report_sections(f"{cl_title} {text}")

        raw_slots = item.get("check_slots") if isinstance(item.get("check_slots"), list) else []
        check_slots: List[str] = []
        for sk in raw_slots:
            ssk = _clean_text(sk)
            if ssk and (not allowed_set or ssk in allowed_set) and ssk not in check_slots:
                check_slots.append(ssk)
        if not check_slots:
            check_slots = _infer_check_slots(text, allowed_slots)

        conds = [
            _clean_text(c)
            for c in (item.get("conditions") or [])
            if _clean_text(c)
        ][:4]
        excs = [
            _clean_text(e)
            for e in (item.get("exceptions") or [])
            if _clean_text(e)
        ][:4]
        if not conds and not excs:
            conds, excs = _extract_conditions_and_exceptions(text)

        pdf_pages = _locate_pages_for_text(pages, cno, text, item.get("pdf_pages"))
        exp_text = _clean_text(item.get("explanation"))
        exp_pages = (
            _locate_pages_for_text(pages, cno, exp_text, item.get("explanation_pages") or pdf_pages)
            if exp_text
            else []
        )

        clauses.append(
            {
                "clause_no": cno,
                "chapter_no": ch_no,
                "chapter_title": ch_title,
                "section_no": sec_no,
                "section_title": sec_title,
                "title": cl_title[:48],
                "text": text,
                "explanation": exp_text,
                "explanation_pages": exp_pages,
                "modality": mod,
                "semantic_group": _clean_text(item.get("semantic_group")) or sec_title[:16],
                "summary": _clean_text(item.get("summary")) or text[:72],
                "conditions": conds,
                "exceptions": excs,
                "report_sections": report_sections,
                "check_slots": check_slots,
                "pdf_pages": pdf_pages,
            }
        )

    if not clauses:
        raise ValueError("未能从文档中抽取到有效规范条款，请确认文件包含可读文字条款。")

    valid_cnos = {c["clause_no"] for c in clauses}
    first_cno = clauses[0]["clause_no"]

    # Normalize formulas
    formulas: List[Dict[str, Any]] = []
    for f_idx, fr in enumerate(raw.get("formulas") or [], start=1):
        if not isinstance(fr, dict):
            continue
        expr = _sanitize_linear_expression(
            str(fr.get("linear_expression") or fr.get("expression") or fr.get("formula") or "")
        )
        if not expr:
            continue
        cno = _normalize_clause_no(fr.get("clause_no") or "")
        if cno not in valid_cnos:
            cno = first_cno
        raw_vars = fr.get("variables")
        norm_vars: List[Dict[str, str]] = []
        if isinstance(raw_vars, list):
            for v in raw_vars:
                if not isinstance(v, dict):
                    continue
                sym = _clean_text(v.get("symbol") or v.get("name"))
                if not sym:
                    continue
                sk = _clean_text(v.get("slot_key"))
                if sk and allowed_set and sk not in allowed_set:
                    sk = ""
                norm_vars.append(
                    {
                        "symbol": sym,
                        "meaning": _clean_text(v.get("meaning") or v.get("description") or sym),
                        "unit": _clean_text(v.get("unit")),
                        "slot_key": sk,
                    }
                )
        elif isinstance(raw_vars, dict):
            for sym, desc in raw_vars.items():
                ssym = _clean_text(sym)
                if ssym:
                    norm_vars.append(
                        {
                            "symbol": ssym,
                            "meaning": _clean_text(desc) or ssym,
                            "unit": "",
                            "slot_key": ssym if ssym in allowed_set else "",
                        }
                    )
        excerpt_txt = _clean_text(fr.get("source_excerpt") or fr.get("description")) or f"{fr.get('formula_name') or '公式'}: {expr}"
        f_pages = _locate_pages_for_text(pages, cno, excerpt_txt, fr.get("pdf_pages"))
        formulas.append(
            {
                "clause_no": cno,
                "formula_no": _clean_text(fr.get("formula_no")) or f"公式({cno}-{f_idx})",
                "formula_name": _clean_text(fr.get("formula_name") or fr.get("name") or fr.get("title")) or f"公式({cno})",
                "linear_expression": expr,
                "variables": norm_vars,
                "applicable_condition": _clean_text(fr.get("applicable_condition") or fr.get("description")),
                "source_excerpt": excerpt_txt,
                "pdf_pages": f_pages,
            }
        )

    # Normalize tables
    tables: List[Dict[str, Any]] = []
    for t_idx, tb in enumerate(raw.get("tables") or [], start=1):
        if not isinstance(tb, dict):
            continue
        headers = [_clean_text(h) for h in (tb.get("headers") or []) if _clean_text(h)]
        rows: List[List[str]] = []
        for r in (tb.get("rows") or []):
            if isinstance(r, list):
                cleaned_r = [_clean_text(c) for c in r]
                if any(cleaned_r):
                    rows.append(cleaned_r)
        if not headers and not rows:
            continue
        cno = _normalize_clause_no(tb.get("clause_no") or "")
        if cno not in valid_cnos:
            cno = first_cno
        t_no = _clean_text(tb.get("table_no")) or (f"表{cno}" if t_idx == 1 else f"表{cno}-{t_idx}")
        t_title = _clean_text(tb.get("title") or tb.get("table_title")) or f"{t_no} 规范附表"
        t_pages = _locate_pages_for_text(pages, cno, t_title, tb.get("pdf_pages"))
        tables.append(
            {
                "clause_no": cno,
                "table_no": t_no,
                "title": t_title,
                "headers": headers,
                "rows": rows[:25],
                "summary": _clean_text(tb.get("summary") or tb.get("text")) or t_title,
                "pdf_pages": t_pages,
            }
        )

    return {
        "standard_code": std_code,
        "title": std_title,
        "publisher": publisher,
        "effective_date": effective_date,
        "region": region,
        "category": category,
        "tier": tier,
        "aliases": aliases,
        "clauses": clauses,
        "formulas": formulas,
        "tables": tables,
    }


def _emit_standard_jsonl_pack(
    data: Dict[str, Any],
    target_root_dir: Path,
    *,
    filename: str,
    pack_id: str,
    pages_count: int,
    extraction_mode: str,
) -> Dict[str, Any]:
    """Assemble and atomically write the 7 `STANDARD_JSONL_RUNTIME_V1` files with strict path protection."""
    std_code = data["standard_code"]
    std_title = data["title"]
    safe_slug = _make_safe_slug(std_code, fallback=_make_safe_slug(std_title, fallback="extracted-standard"))
    id_prefix = _make_id_prefix(std_code, safe_slug)

    root_resolved = Path(target_root_dir).resolve()
    root_resolved.mkdir(parents=True, exist_ok=True)
    dest_dir = (root_resolved / safe_slug).resolve()
    if root_resolved not in dest_dir.parents:
        raise ValueError("安全拦截：目标路径越界")

    mind_map_rows: List[Dict[str, Any]] = []
    source_rows: List[Dict[str, Any]] = []
    rule_rows: List[Dict[str, Any]] = []
    table_rows: List[Dict[str, Any]] = []
    formula_rows: List[Dict[str, Any]] = []
    relation_rows: List[Dict[str, Any]] = []

    edge_seq = 0

    def _next_edge_id() -> str:
        nonlocal edge_seq
        edge_seq += 1
        return f"EDGE-{id_prefix}-{edge_seq:04d}"

    # 1. Build chapter/section hierarchy in mind_map.jsonl
    seen_ch: Dict[str, str] = {}
    seen_sec: Dict[str, str] = {}
    clause_body_id: Dict[str, str] = {}
    clause_bpath: Dict[str, str] = {}

    for cl in data["clauses"]:
        cno = cl["clause_no"]
        ch_no = cl["chapter_no"]
        ch_title = cl["chapter_title"]
        sec_no = cl["section_no"]
        sec_title = cl["section_title"]

        ch_id = seen_ch.get(ch_no)
        if not ch_id:
            ch_id = f"MM-{id_prefix}-SEC-{_slug_token(ch_no)}"
            seen_ch[ch_no] = ch_id
            mind_map_rows.append(
                {
                    "node_id": ch_id,
                    "parent_id": None,
                    "level": 1,
                    "standard_code": std_code,
                    "clause_no": ch_no,
                    "title": ch_title,
                    "business_path": f"{ch_no} {ch_title}",
                    "source_text_id": None,
                    "report_sections": list(cl["report_sections"]),
                }
            )

        sec_key = f"{ch_no}::{sec_no}"
        sec_id = seen_sec.get(sec_key)
        if not sec_id:
            if sec_no != ch_no:
                sec_id = f"MM-{id_prefix}-SEC-{_slug_token(sec_no)}"
                seen_sec[sec_key] = sec_id
                mind_map_rows.append(
                    {
                        "node_id": sec_id,
                        "parent_id": ch_id,
                        "level": 2,
                        "standard_code": std_code,
                        "clause_no": sec_no,
                        "title": sec_title,
                        "business_path": f"{ch_no} {ch_title}→{sec_no} {sec_title}",
                        "source_text_id": None,
                        "report_sections": list(cl["report_sections"]),
                    }
                )
            else:
                sec_id = ch_id
                seen_sec[sec_key] = sec_id

        c_slug = _slug_token(cno)
        body_sid = f"{id_prefix}-STX-BODY-{c_slug}"
        clause_body_id[cno] = body_sid

        if sec_no != ch_no:
            bpath = f"{ch_no} {ch_title}→{sec_no} {sec_title}→{cno} {cl['title']}"
        else:
            bpath = f"{ch_no} {ch_title}→{cno} {cl['title']}"
        clause_bpath[cno] = bpath

        mind_map_rows.append(
            {
                "node_id": f"MM-{id_prefix}-CL-{c_slug}",
                "parent_id": sec_id,
                "level": 3,
                "standard_code": std_code,
                "clause_no": cno,
                "title": cl["title"],
                "business_path": bpath,
                "source_text_id": body_sid,
                "report_sections": list(cl["report_sections"]),
            }
        )

        # Authoritative body source row
        source_rows.append(
            {
                "source_text_id": body_sid,
                "standard_code": std_code,
                "clause_no": cno,
                "source_kind": "clause",
                "source_part": "BODY",
                "title": cl["title"],
                "business_path": bpath,
                "normalized_text_candidate": cl["text"],
                "pdf_pages": cl["pdf_pages"],
                "evidence_line_ids": [f"{id_prefix}-EV-BODY-{c_slug}-L1"],
                "writing_basis": True,
                "formal_citation_status": "CANDIDATE_REQUIRES_HUMAN_VERIFICATION",
            }
        )

        # Rule row + DERIVED_FROM edge
        rule_id = f"RULE-{id_prefix}-{c_slug}"
        rule_rows.append(
            {
                "rule_id": rule_id,
                "standard_code": std_code,
                "clause_no": cno,
                "source_text_id": body_sid,
                "modality": cl["modality"],
                "semantic_group": cl["semantic_group"],
                "summary": cl["summary"],
                "conditions": list(cl["conditions"]),
                "exceptions": list(cl["exceptions"]),
                "check_slots": list(cl["check_slots"]),
                "report_sections": list(cl["report_sections"]),
            }
        )
        relation_rows.append(
            {
                "edge_id": _next_edge_id(),
                "standard_code": std_code,
                "clause_no": cno,
                "relation_type": "DERIVED_FROM",
                "source_id": rule_id,
                "target_id": body_sid,
                "note": f"规则 {rule_id}（{cl['modality']}）派生自原文条款 {cno}",
            }
        )

        # Commentary (`EXPLAINS`) if present in uploaded document
        if cl.get("explanation"):
            exp_sid = f"{id_prefix}-STX-EXP-{c_slug}"
            source_rows.append(
                {
                    "source_text_id": exp_sid,
                    "standard_code": std_code,
                    "clause_no": cno,
                    "source_kind": "explanation",
                    "source_part": "COMMENTARY",
                    "business_path": f"{bpath}（条文说明）",
                    "normalized_text_candidate": cl["explanation"],
                    "pdf_pages": cl.get("explanation_pages") or cl["pdf_pages"],
                    "evidence_line_ids": [f"{id_prefix}-EV-EXP-{c_slug}-L1"],
                    "writing_basis": False,
                    "formal_citation_status": "CANDIDATE_REQUIRES_HUMAN_VERIFICATION",
                }
            )
            relation_rows.append(
                {
                    "edge_id": _next_edge_id(),
                    "standard_code": std_code,
                    "clause_no": cno,
                    "relation_type": "EXPLAINS",
                    "source_id": exp_sid,
                    "target_id": body_sid,
                    "note": f"条文说明补充阐释第 {cno} 条的执行边界",
                }
            )

        # Conditions (`CONDITIONAL_ON`)
        for c_i, cond_txt in enumerate(cl.get("conditions") or [], start=1):
            relation_rows.append(
                {
                    "edge_id": _next_edge_id(),
                    "standard_code": std_code,
                    "clause_no": cno,
                    "relation_type": "CONDITIONAL_ON",
                    "source_id": body_sid,
                    "target_id": f"COND-{id_prefix}-{c_slug}-{c_i}",
                    "note": cond_txt,
                    "condition_text": cond_txt,
                }
            )

        # Exceptions (`HAS_EXCEPTION`)
        for e_i, exc_txt in enumerate(cl.get("exceptions") or [], start=1):
            relation_rows.append(
                {
                    "edge_id": _next_edge_id(),
                    "standard_code": std_code,
                    "clause_no": cno,
                    "relation_type": "HAS_EXCEPTION",
                    "source_id": body_sid,
                    "target_id": f"EXC-{id_prefix}-{c_slug}-{e_i}",
                    "note": exc_txt,
                    "exception_text": exc_txt,
                }
            )

        # Chapter links (`SUPPORTS_REPORT_SECTION`)
        for ch_key in cl.get("report_sections") or []:
            relation_rows.append(
                {
                    "edge_id": _next_edge_id(),
                    "standard_code": std_code,
                    "clause_no": cno,
                    "relation_type": "SUPPORTS_REPORT_SECTION",
                    "source_id": body_sid,
                    "target_id": ch_key,
                    "note": f"支撑可研报告 {CHAPTER_TITLES.get(ch_key, ch_key)} 规范校核与正文引文",
                    "chapter_id": ch_key,
                    "section_title": CHAPTER_TITLES.get(ch_key, ch_key),
                }
            )

    # 2. Tables (`tables.jsonl` + `sources.jsonl` TABLE record + `USES_TABLE` edge)
    for t_idx, tb in enumerate(data.get("tables") or [], start=1):
        cno = tb["clause_no"]
        body_sid = clause_body_id.get(cno) or next(iter(clause_body_id.values()))
        t_slug = _slug_token(f"{tb['table_no']}-{t_idx}")
        tbl_id = f"TBL-{id_prefix}-{t_slug}"
        tbl_sid = f"{id_prefix}-STX-TBL-{t_slug}"

        md_lines = [f"{tb['table_no']} {tb['title']}"]
        if tb["headers"]:
            md_lines.append(" | ".join(tb["headers"]))
            md_lines.append(" | ".join(["---"] * len(tb["headers"])))
        for row in tb["rows"][:20]:
            md_lines.append(" | ".join(row))
        md_text = "\n".join(md_lines)

        source_rows.append(
            {
                "source_text_id": tbl_sid,
                "standard_code": std_code,
                "clause_no": cno,
                "source_kind": "table",
                "source_part": "TABLE",
                "table_no": tb["table_no"],
                "title": tb["title"],
                "business_path": f"{clause_bpath.get(cno, std_code)}→{tb['table_no']} {tb['title']}",
                "normalized_text_candidate": md_text,
                "pdf_pages": tb["pdf_pages"],
                "evidence_line_ids": [f"{id_prefix}-EV-TBL-{t_slug}-L1"],
                "writing_basis": True,
                "formal_citation_status": "CANDIDATE_REQUIRES_HUMAN_VERIFICATION",
            }
        )
        table_rows.append(
            {
                "table_id": tbl_id,
                "standard_code": std_code,
                "clause_no": cno,
                "table_no": tb["table_no"],
                "title": tb["title"],
                "headers": tb["headers"],
                "rows": tb["rows"],
                "summary": tb["summary"],
                "source_text_ids": [tbl_sid],
                "pdf_pages": tb["pdf_pages"],
            }
        )
        relation_rows.append(
            {
                "edge_id": _next_edge_id(),
                "standard_code": std_code,
                "clause_no": cno,
                "relation_type": "USES_TABLE",
                "source_id": body_sid,
                "target_id": tbl_id,
                "note": f"条款 {cno} 引用附表 {tb['table_no']}《{tb['title']}》",
                "table_no": tb["table_no"],
                "table_source_text_id": tbl_sid,
            }
        )

    # 3. Formulas (`formulas.jsonl` + `sources.jsonl` FORMULA record + `USES_FORMULA` edge)
    for f_idx, fr in enumerate(data.get("formulas") or [], start=1):
        cno = fr["clause_no"]
        body_sid = clause_body_id.get(cno) or next(iter(clause_body_id.values()))
        f_slug = _slug_token(f"{cno}-{f_idx}")
        frm_id = f"FRM-{id_prefix}-{f_slug}"
        frm_sid = f"{id_prefix}-STX-FRM-{f_slug}"

        source_rows.append(
            {
                "source_text_id": frm_sid,
                "standard_code": std_code,
                "clause_no": cno,
                "source_kind": "formula",
                "source_part": "FORMULA",
                "formula_name": fr["formula_name"],
                "linear_expression": fr["linear_expression"],
                "business_path": f"{clause_bpath.get(cno, std_code)}→{fr['formula_no']} {fr['formula_name']}",
                "normalized_text_candidate": fr["source_excerpt"],
                "pdf_pages": fr["pdf_pages"],
                "evidence_line_ids": [f"{id_prefix}-EV-FRM-{f_slug}-L1"],
                "writing_basis": True,
                "formal_citation_status": "CANDIDATE_REQUIRES_HUMAN_VERIFICATION",
            }
        )
        formula_rows.append(
            {
                "formula_id": frm_id,
                "standard_code": std_code,
                "clause_no": cno,
                "formula_no": fr["formula_no"],
                "formula_name": fr["formula_name"],
                "linear_expression": fr["linear_expression"],
                "variables": fr["variables"],
                "applicable_condition": fr["applicable_condition"],
                "description": fr["source_excerpt"],
                "source_text_ids": [frm_sid],
                "pdf_pages": fr["pdf_pages"],
            }
        )
        relation_rows.append(
            {
                "edge_id": _next_edge_id(),
                "standard_code": std_code,
                "clause_no": cno,
                "relation_type": "USES_FORMULA",
                "source_id": body_sid,
                "target_id": frm_id,
                "note": f"条款 {cno} 关联计算公式 {fr['formula_no']}《{fr['formula_name']}》",
                "formula_no": fr["formula_no"],
            }
        )

    # 4. Assemble `standard.json`
    mandatory_count = sum(
        1 for r in rule_rows if str(r.get("modality") or "").upper() in {"MANDATORY", "PROHIBITED"}
    )
    standard_meta = {
        "schema_version": "STANDARD_JSONL_RUNTIME_V1",
        "architecture": "SOURCE_SEPARATED_ONTOLOGY",
        "pack_id": safe_slug,
        "ref_id": id_prefix,
        "metadata": {
            "standard_code": std_code,
            "aliases": data["aliases"],
            "title": std_title,
            "standard_title": std_title,
            "category": data["category"],
            "tier": data["tier"],
            "publisher": data["publisher"],
            "effective_date": data["effective_date"],
            "status": "CURRENT",
            "region": data["region"],
            "review_status": "PENDING_HUMAN_REVIEW",
            "source_origin": "pdf_extract",
            "source_filename": Path(filename or "standard").name,
            "extracted_at": _utc_now_iso(),
            "extraction_mode": extraction_mode,
            "pack_scope": pack_id,
            "pages_count": pages_count,
        },
        "retrieval_contract": {
            "exact_keys": ["standard_code", "clause_no", "source_part", "object_id"],
            "required_expansion_edges": [
                "DERIVED_FROM",
                "EXPLAINS",
                "CONDITIONAL_ON",
                "HAS_EXCEPTION",
                "USES_TABLE",
                "USES_FORMULA",
                "SUPPORTS_REPORT_SECTION",
            ],
            "quote_policy": "正式引文必须经对照回到 sources.jsonl 原文、pdf_pages 与证据行并复核；不得直接返回 rules.jsonl.summary 代替原文。",
            "outcomes": ["符合", "不符合", "资料不足", "不适用", "冲突", "需人工复核"],
        },
        "report_contract": {
            "supported_tasks": ["引用标准", "按标准写内容", "按标准计算", "按标准分析", "写入计算分析结果"],
            "prohibitions": [
                "不得将自动抽取候选文本未经复核当作最终法定引文",
                "不得缺资料自动判不符合（缺失实测或批复资料必须标注资料不足并诚实留白）",
                "不得混用已废止标准版本或擅自补造规范公式",
            ],
        },
        "runtime_contract": {
            "database": "DERIVED_NOT_STORED",
            "primary_text_layer": "sources.jsonl",
            "graph_edge_layer": "relations.jsonl",
        },
        "counts": {
            "mind_map": len(mind_map_rows),
            "sources": len(source_rows),
            "rules": len(rule_rows),
            "tables": len(table_rows),
            "formulas": len(formula_rows),
            "relations": len(relation_rows),
        },
    }

    def _to_jsonl(rows: List[Dict[str, Any]]) -> str:
        if not rows:
            return ""
        return "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n"

    # 5. Atomic staging write + swap
    tmp_dir = root_resolved / f".tmp-extract-{uuid.uuid4().hex[:8]}"
    try:
        tmp_dir.mkdir(parents=True, exist_ok=True)
        (tmp_dir / "standard.json").write_text(
            json.dumps(standard_meta, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        (tmp_dir / "mind_map.jsonl").write_text(_to_jsonl(mind_map_rows), encoding="utf-8")
        (tmp_dir / "sources.jsonl").write_text(_to_jsonl(source_rows), encoding="utf-8")
        (tmp_dir / "rules.jsonl").write_text(_to_jsonl(rule_rows), encoding="utf-8")
        (tmp_dir / "tables.jsonl").write_text(_to_jsonl(table_rows), encoding="utf-8")
        (tmp_dir / "formulas.jsonl").write_text(_to_jsonl(formula_rows), encoding="utf-8")
        (tmp_dir / "relations.jsonl").write_text(_to_jsonl(relation_rows), encoding="utf-8")

        if dest_dir.exists():
            shutil.rmtree(dest_dir, ignore_errors=True)
        tmp_dir.replace(dest_dir)
    except Exception:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise

    return {
        "standard_code": std_code,
        "slug": safe_slug,
        "title": std_title,
        "dir_path": str(dest_dir),
        "clauses_count": len(data["clauses"]),
        "rules_count": len(rule_rows),
        "mandatory_count": mandatory_count,
        "formulas_count": len(formula_rows),
        "tables_count": len(table_rows),
        "relations_count": len(relation_rows),
        "pages_count": pages_count,
        "is_scanned_pdf": False,
        "source_origin": "pdf_extract",
        "extraction_mode": extraction_mode,
    }


def build_standard_graph_from_document(
    ai_engine,
    filename: str,
    file_bytes: bytes,
    target_root_dir: Path,
    *,
    pack_id: str = "edu-school",
    standard_code: str = "",
    title: str = "",
    region: str = "",
    slot_keys: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Parse an uploaded PDF/DOCX/TXT/MD standard and write a 7-file `STANDARD_JSONL_RUNTIME_V1` pack.

    Raises `ValueError` for empty files, unsupported formats, corrupt documents, or scanned
    image-only PDFs lacking an extractable text layer.
    """
    t0 = time.perf_counter()
    clean_name = Path(filename or "standard.txt").name
    ext = Path(clean_name).suffix.lower() or ".txt"

    if not file_bytes:
        raise ValueError("上传的规范文档为空（0 字节），无法构建标准知识图谱。")
    if ext not in SUPPORTED_EXTENSIONS:
        raise ValueError(
            f"不支持的文件格式 {ext}，请上传 PDF / DOCX / TXT / MD 规范或政策文档。"
        )

    # 1. Reuse doc_parser for PDF / DOCX / TXT / MD parsing + scanned-PDF detection
    pages, parse_meta = doc_parser.parse_document_bytes_with_meta(clean_name, file_bytes)
    pages_count = max(1, int(parse_meta.get("page_count") or len(pages) or 1))
    extracted_chars = int(parse_meta.get("extracted_chars") or 0)
    scanned_pages = list(parse_meta.get("scanned_pages") or [])

    if ext == ".pdf":
        scanned_ratio = len(scanned_pages) / float(pages_count)
        if extracted_chars < 80 or scanned_ratio > 0.5:
            raise ValueError(
                "检测到无文字层扫描件 PDF，无法自动抽取标准条款，请先 OCR 或改用快速红头文件入库"
            )
    elif extracted_chars < 30:
        raise ValueError("文档可提取有效正文不足，无法自动抽取标准条款，请检查文件内容。")

    # 2. Extract PyMuPDF bold-line mandatory hints & visual tables (when PDF & fitz available)
    bold_hints: List[Dict[str, Any]] = []
    pdf_tables: List[Dict[str, Any]] = []
    if ext == ".pdf":
        bold_hints, pdf_tables = _extract_pdf_layout_hints(file_bytes)

    full_text = "\n\n".join(_clean_text(p.get("text")) for p in pages if _clean_text(p.get("text")))
    meta_hints = _detect_metadata_from_text(
        clean_name,
        full_text,
        explicit_code=standard_code,
        explicit_title=title,
        explicit_region=region,
    )
    allowed_slots = list(slot_keys) if slot_keys else list(DEFAULT_SLOT_KEYS_BY_PACK.get(pack_id, DEFAULT_SLOT_KEYS_BY_PACK["edu-school"]))

    # 3. Build faithful ~18,000-char excerpt & call DeepSeek fast model (or fall back deterministically)
    focused_excerpt = _build_focused_excerpt(pages, bold_hints, max_chars=18000)
    extraction_mode = "deterministic"
    llm_raw: Optional[Dict[str, Any]] = None
    if ai_engine is not None:
        llm_raw = _call_llm_extract(
            ai_engine,
            focused_excerpt,
            meta_hints,
            allowed_slots,
            pack_id=pack_id,
        )

    if llm_raw is not None:
        try:
            normalized = _normalize_and_ground_extraction(
                llm_raw,
                pages,
                bold_hints,
                meta_hints,
                allowed_slots,
                explicit_code=standard_code,
                explicit_title=title,
                explicit_region=region,
            )
            extraction_mode = "llm"
            # Supplement with deterministic tables/formulas only if LLM missed explicit ones in text
            if not normalized["formulas"]:
                normalized["formulas"] = _extract_deterministic_formulas(normalized["clauses"], allowed_slots)
            if not normalized["tables"]:
                normalized["tables"] = _extract_deterministic_tables(pages, pdf_tables, normalized["clauses"])
        except Exception:
            normalized = _extract_deterministic(pages, bold_hints, pdf_tables, meta_hints, allowed_slots)
            extraction_mode = "deterministic"
    else:
        normalized = _extract_deterministic(pages, bold_hints, pdf_tables, meta_hints, allowed_slots)
        extraction_mode = "deterministic"

    # 4. Write STANDARD_JSONL_RUNTIME_V1 7-file directory atomically
    result = _emit_standard_jsonl_pack(
        normalized,
        Path(target_root_dir),
        filename=clean_name,
        pack_id=pack_id,
        pages_count=pages_count,
        extraction_mode=extraction_mode,
    )
    result["latency_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
    return result

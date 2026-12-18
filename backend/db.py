"""SQLite persistence layer (meta workbench.db + per-project 报告上下文.db) and pack loaders."""
from __future__ import annotations

import difflib
import html as html_lib
import json
import math
import os
import re
import shutil
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

import yaml

from .config import WorkbenchConfig


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def make_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def _to_json(val: Any) -> str:
    return json.dumps(val, ensure_ascii=False)


def _from_json(raw: Optional[str], default: Any) -> Any:
    if raw is None or raw == "":
        return default
    try:
        return json.loads(raw)
    except Exception:
        return default


# ==================== SERVER-SIDE BLOCK HTML SANITIZER (v0.9.14 [D-06] DEFENSE-IN-DEPTH) ====================

_SANITIZE_DROP_CONTENT_TAGS = {
    "script",
    "style",
    "iframe",
    "object",
    "embed",
    "applet",
    "svg",
    "math",
    "form",
    "textarea",
    "button",
    "select",
    "option",
    "meta",
    "link",
    "base",
}

_SANITIZE_ALLOWED_TAGS = {
    "p",
    "div",
    "section",
    "article",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "blockquote",
    "pre",
    "ul",
    "ol",
    "li",
    "details",
    "summary",
    "hr",
    "br",
    "table",
    "thead",
    "tbody",
    "tfoot",
    "tr",
    "th",
    "td",
    "caption",
    "colgroup",
    "col",
    "span",
    "strong",
    "b",
    "em",
    "i",
    "u",
    "s",
    "del",
    "ins",
    "strike",
    "sup",
    "sub",
    "code",
    "mark",
    "font",
    "a",
    "img",
    "figure",
    "figcaption",
    "input",
}

_SANITIZE_VOID_TAGS = {"br", "hr", "img", "input", "col"}

_SANITIZE_SAFE_ATTRS = {
    "class",
    "id",
    "title",
    "colspan",
    "rowspan",
    "scope",
    "align",
    "valign",
    "open",
    "start",
    "target",
    "rel",
    "alt",
    "width",
    "height",
    "dir",
    "lang",
}

_SANITIZE_SAFE_STYLE_PROPS = {
    "color",
    "background-color",
    "background",
    "font-family",
    "font-size",
    "font-weight",
    "font-style",
    "text-align",
    "text-decoration",
    "line-height",
    "margin-left",
    "padding-left",
    "text-indent",
    "width",
    "min-width",
    "max-width",
    "vertical-align",
}

_SAFE_HREF_RE = re.compile(r"^(?:https?://|mailto:|tel:|#|/)", re.IGNORECASE)
_SAFE_IMG_SRC_RE = re.compile(
    r"^(?:https?://|/|data:image/(?:png|jpeg|jpg|gif|webp);base64,[A-Za-z0-9+/=\s]+$)",
    re.IGNORECASE,
)
_SAFE_CSS_COLOR_RE = re.compile(
    r"^(?:#[0-9a-fA-F]{3,8}|rgba?\(\s*[\d.,%\s/]+\)|hsla?\(\s*[\d.,%\s/a-zA-Z]+\)|transparent|inherit|currentColor|[a-zA-Z]{3,24})$"
)
_DANGEROUS_CSS_RE = re.compile(
    r"(?:url\s*\(|expression\s*\(|javascript\s*:|vbscript\s*:|@import|-moz-binding|behavior\s*:|[<>\\])",
    re.IGNORECASE,
)
_UNCLOSED_DANGEROUS_TAG_RE = re.compile(
    r"<(?:script|style|iframe|object|embed|svg|img)\b[^>]*?(?:\bon[a-z]+\s*=[^>]*$|$)",
    re.IGNORECASE,
)
_DATA_ATTR_NAME_RE = re.compile(r"^data-[a-z0-9_-]+$")


def _sanitize_url(url: str, *, for_image: bool = False) -> Optional[str]:
    if not url:
        return None
    cleaned = re.sub(r"[\x00-\x20\x7f]+", "", url).strip()
    if not cleaned:
        return None
    rx = _SAFE_IMG_SRC_RE if for_image else _SAFE_HREF_RE
    if rx.match(cleaned):
        return url.strip()
    return None


def _sanitize_inline_style(style_val: str) -> str:
    if not style_val:
        return ""
    safe_parts: List[str] = []
    for decl in style_val.split(";"):
        if ":" not in decl:
            continue
        prop, val = decl.split(":", 1)
        p = prop.strip().lower()
        v = val.strip()
        if not p or not v or p not in _SANITIZE_SAFE_STYLE_PROPS:
            continue
        if _DANGEROUS_CSS_RE.search(v):
            continue
        if p in {"color", "background-color", "background"}:
            if not _SAFE_CSS_COLOR_RE.match(v):
                continue
        safe_parts.append(f"{p}:{v}")
    return "; ".join(safe_parts)


class _BlockHTMLSanitizer(HTMLParser):
    """Allowlist HTML sanitizer stripping all XSS vectors while preserving Plate + 可研 domain HTML losslessly."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self._out: List[str] = []
        self._drop_stack: List[str] = []

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        t = tag.lower()
        if self._drop_stack:
            if t not in _SANITIZE_VOID_TAGS:
                self._drop_stack.append(t)
            return
        if t in _SANITIZE_DROP_CONTENT_TAGS:
            if t not in _SANITIZE_VOID_TAGS:
                self._drop_stack.append(t)
            return
        if t not in _SANITIZE_ALLOWED_TAGS:
            return

        attr_map = {k.lower(): v for k, v in attrs if k}
        if t == "input":
            if str(attr_map.get("type") or "").strip().lower() != "checkbox":
                return
            clean_attrs: List[Tuple[str, Optional[str]]] = [("type", "checkbox")]
            if "checked" in attr_map and str(attr_map.get("checked") or "").lower() != "false":
                clean_attrs.append(("checked", "checked"))
            if "disabled" in attr_map:
                clean_attrs.append(("disabled", "disabled"))
            if attr_map.get("class"):
                clean_attrs.append(("class", str(attr_map["class"])))
            for k, v in attrs:
                kl = (k or "").lower()
                if _DATA_ATTR_NAME_RE.match(kl):
                    clean_attrs.append((kl, "" if v is None else str(v)))
            self._emit_open(t, clean_attrs, void=True)
            return

        clean_attrs = []
        has_valid_img_src = False
        has_blank_target = False
        has_rel = False

        for raw_k, raw_v in attrs:
            if not raw_k:
                continue
            k = raw_k.lower()
            if k.startswith("on") or k in {"srcdoc", "formaction", "xlink:href", "xmlns"}:
                continue
            v = "" if raw_v is None else str(raw_v)

            if k == "href":
                if t == "a":
                    safe_u = _sanitize_url(v, for_image=False)
                    if safe_u:
                        clean_attrs.append(("href", safe_u))
                continue
            if k == "src":
                if t == "img":
                    safe_u = _sanitize_url(v, for_image=True)
                    if safe_u:
                        clean_attrs.append(("src", safe_u))
                        has_valid_img_src = True
                continue
            if k == "style":
                safe_s = _sanitize_inline_style(v)
                if safe_s:
                    clean_attrs.append(("style", safe_s))
                continue
            if k == "target":
                tv = v.strip().lower()
                if tv in {"_blank", "_self"}:
                    clean_attrs.append(("target", tv))
                    if tv == "_blank":
                        has_blank_target = True
                continue
            if k == "rel":
                has_rel = True
                clean_attrs.append(("rel", v))
                continue
            if k in {"colspan", "rowspan"}:
                m_num = re.match(r"^\s*(\d{1,2})\s*$", v)
                if m_num:
                    clean_attrs.append((k, m_num.group(1)))
                continue
            if k in _SANITIZE_SAFE_ATTRS or _DATA_ATTR_NAME_RE.match(k):
                clean_attrs.append((k, v))

        if t == "img" and not has_valid_img_src:
            return
        if t == "a" and has_blank_target and not has_rel:
            clean_attrs.append(("rel", "noopener noreferrer"))

        self._emit_open(t, clean_attrs, void=(t in _SANITIZE_VOID_TAGS))

    def _emit_open(self, tag: str, clean_attrs: List[Tuple[str, Optional[str]]], *, void: bool) -> None:
        if clean_attrs:
            parts = []
            for k, v in clean_attrs:
                if v is None:
                    parts.append(k)
                else:
                    parts.append(f'{k}="{html_lib.escape(v, quote=True)}"')
            attr_s = " " + " ".join(parts)
        else:
            attr_s = ""
        self._out.append(f"<{tag}{attr_s}>")

    def handle_startendtag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if self._drop_stack:
            if t == self._drop_stack[-1]:
                self._drop_stack.pop()
            elif t in self._drop_stack:
                while self._drop_stack and self._drop_stack[-1] != t:
                    self._drop_stack.pop()
                if self._drop_stack:
                    self._drop_stack.pop()
            return
        if t in _SANITIZE_ALLOWED_TAGS and t not in _SANITIZE_VOID_TAGS:
            self._out.append(f"</{t}>")

    def handle_data(self, data: str) -> None:
        if self._drop_stack or not data:
            return
        self._out.append(html_lib.escape(data, quote=False))

    def handle_entityref(self, name: str) -> None:
        if self._drop_stack:
            return
        self._out.append(f"&{name};")

    def handle_charref(self, name: str) -> None:
        if self._drop_stack:
            return
        self._out.append(f"&#{name};")

    def get_html(self) -> str:
        return "".join(self._out)


def sanitize_block_html(raw_html: Any) -> str:
    """Sanitize block HTML on server writes against all XSS vectors while preserving Plate + domain tags."""
    if raw_html is None:
        return ""
    s = str(raw_html)
    if not s:
        return ""
    s = _UNCLOSED_DANGEROUS_TAG_RE.sub("", s)
    parser = _BlockHTMLSanitizer()
    parser.feed(s)
    parser.close()
    return parser.get_html()


def _sanitize_suggestion_obj(suggestion: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Sanitize any HTML fields embedded inside a block suggestion dict before DB persistence."""
    if not isinstance(suggestion, dict):
        return suggestion
    cleaned = dict(suggestion)
    for html_key in ("proposed_html", "new_html", "full_replacement_html"):
        if html_key in cleaned and isinstance(cleaned[html_key], str):
            cleaned[html_key] = sanitize_block_html(cleaned[html_key])
    return cleaned


def parse_numeric(val: Any) -> Optional[float]:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        fval = float(val)
        return fval if math.isfinite(fval) else None
    s = str(val).strip().replace(",", "")
    if not s or s.upper() in {"MISSING", "NULL", "NONE", "N/A", "NAN", "INF", "+INF", "-INF", "INFINITY", "+INFINITY", "-INFINITY", "待补", "缺失"}:
        return None
    try:
        fval = float(s)
        return fval if math.isfinite(fval) else None
    except ValueError:
        return None


def format_slot_value(val: Any) -> Any:
    if val is None:
        return None
    if isinstance(val, float) and not math.isfinite(val):
        return None
    if isinstance(val, str) and val.strip().upper() in {"NAN", "INF", "+INF", "-INF", "INFINITY", "+INFINITY", "-INFINITY"}:
        return None
    num = parse_numeric(val)
    if num is not None and math.isfinite(num):
        if abs(num) < 1e15 and abs(num - round(num)) < 1e-9:
            return int(round(num))
        return round(num, 2)
    return str(val)


def build_fts_tokens(text: str) -> str:
    """Create CJK bigrams + alphanumeric tokens so SQLite FTS5 unicode61 matches Chinese cleanly."""
    if not text:
        return ""
    tokens: List[str] = []
    # Alphanumeric & standard code tokens (e.g., GB, 55020, 2021, DB11, 1309, 304)
    for m in re.findall(r"[A-Za-z0-9][A-Za-z0-9._/\-]*", text):
        tokens.append(m.lower())
        parts = re.split(r"[._/\-]+", m.lower())
        if len(parts) > 1:
            tokens.extend(p for p in parts if p)
    # CJK contiguous runs -> overlapping bigrams + unigrams for 1-char runs
    for run in re.findall(r"[\u4e00-\u9fff]+", text):
        if len(run) == 1:
            tokens.append(run)
        else:
            for i in range(len(run) - 1):
                tokens.append(run[i : i + 2])
            if len(run) <= 6:
                tokens.append(run)
    # Deduplicate preserving order (limit size reasonably)
    seen = set()
    out = []
    for t in tokens:
        if t not in seen:
            seen.add(t)
            out.append(t)
            if len(out) >= 4000:
                break
    return " ".join(out)


# ==================== BUILT-IN FALLBACK DEFAULTS (overridden by packs/edu-school/*) ====================

DEFAULT_CHAPTERS: List[Dict[str, Any]] = [
    {"id": "ch01", "num": 1, "title": "概述", "wave": 3, "stage_label": "第三阶段 · 总纲收口", "required_clauses": ["304-2023"]},
    {"id": "ch02", "num": 2, "title": "项目背景和建设必要性", "wave": 1, "stage_label": "第一阶段 · 基础方案", "required_clauses": ["304-2023"]},
    {"id": "ch03", "num": 3, "title": "需求分析与产出方案", "wave": 1, "stage_label": "第一阶段 · 基础方案", "required_clauses": ["GB50099", "RF-106"]},
    {"id": "ch04", "num": 4, "title": "项目选址与要素保障", "wave": 1, "stage_label": "第一阶段 · 基础方案", "required_clauses": ["GB50099"]},
    {"id": "ch05", "num": 5, "title": "项目建设方案", "wave": 1, "stage_label": "第一阶段 · 基础方案", "required_clauses": ["GB50099", "GWY-744", "BJ-GREEN", "BJ-16", "DB11-685", "BJ-1309", "GB55037", "GB55020"]},
    {"id": "ch06", "num": 6, "title": "项目运营方案", "wave": 2, "stage_label": "第二阶段 · 评估测算", "required_clauses": ["GB55037"]},
    {"id": "ch07", "num": 7, "title": "投融资与财务方案", "wave": 2, "stage_label": "第二阶段 · 评估测算", "required_clauses": ["BJ-1309", "304-2023"]},
    {"id": "ch08", "num": 8, "title": "影响效果分析", "wave": 2, "stage_label": "第二阶段 · 评估测算", "required_clauses": ["BJ-GREEN", "DB11-685"]},
    {"id": "ch09", "num": 9, "title": "项目风险管控方案", "wave": 2, "stage_label": "第二阶段 · 评估测算", "required_clauses": ["304-2023"]},
    {"id": "ch10", "num": 10, "title": "研究结论及建议", "wave": 3, "stage_label": "第三阶段 · 总纲收口", "required_clauses": ["304-2023"]},
]

DEFAULT_SLOT_SCHEMA: List[Dict[str, Any]] = [
    {"slot_key": "project_unit_name", "group_name": "项目基础信息", "label": "项目单位名称", "type": "text", "unit": "", "required": True, "formula": ""},
    {"slot_key": "project_unit_nature", "group_name": "项目基础信息", "label": "项目单位性质与职责", "type": "text", "unit": "", "required": True, "formula": ""},
    {"slot_key": "class_count", "group_name": "办学规模", "label": "办学规模", "unit": "班", "formula": ""},
    {"slot_key": "students_per_class", "group_name": "办学规模", "label": "每班人数上限", "unit": "人/班", "formula": ""},
    {"slot_key": "total_students", "group_name": "办学规模", "label": "在校生总数", "unit": "人", "formula": "class_count × students_per_class", "derived": True},
    {"slot_key": "staff_count", "group_name": "办学规模", "label": "教职工编制", "unit": "人", "formula": "(2.9 + 0.6) × class_count", "derived": True},
    {"slot_key": "site_area", "group_name": "用地与建筑", "label": "总用地面积", "unit": "m²", "formula": ""},
    {"slot_key": "above_ground_area", "group_name": "用地与建筑", "label": "地上建筑面积", "unit": "m²", "formula": ""},
    {"slot_key": "underground_area", "group_name": "用地与建筑", "label": "地下建筑面积", "unit": "m²", "formula": ""},
    {"slot_key": "total_area", "group_name": "用地与建筑", "label": "总建筑面积", "unit": "m²", "formula": "above_ground_area + underground_area", "derived": True},
    {"slot_key": "building_height", "group_name": "用地与建筑", "label": "建筑控制高度", "unit": "m", "formula": ""},
    {"slot_key": "far", "group_name": "用地与建筑", "label": "容积率", "unit": "", "formula": "above_ground_area / site_area", "derived": True},
    {"slot_key": "land_per_student", "group_name": "用地与建筑", "label": "生均用地面积", "unit": "m²/人", "formula": "site_area / total_students", "derived": True},
    {"slot_key": "area_per_student", "group_name": "用地与建筑", "label": "生均地上建筑面积", "unit": "m²/人", "formula": "above_ground_area / total_students", "derived": True},
    {"slot_key": "civil_defense_area", "group_name": "用地与建筑", "label": "配建人防面积", "unit": "m²", "formula": "above_ground_area × 9%", "derived": True},
    {"slot_key": "air_defense_parking", "group_name": "用地与建筑", "label": "人防停车位", "unit": "个", "formula": ""},
    {"slot_key": "geotech_bearing", "group_name": "地勘与专项", "label": "地基承载力特征值", "unit": "kPa", "formula": ""},
    {"slot_key": "hvac_load_kw", "group_name": "地勘与专项", "label": "暖通地源热泵负荷", "unit": "kW", "formula": ""},
    {"slot_key": "duration_months", "group_name": "地勘与专项", "label": "建设工期", "unit": "个月", "formula": ""},
    {"slot_key": "eng_cost", "group_name": "投资与补助", "label": "工程费用", "unit": "万元", "formula": ""},
    {"slot_key": "other_cost", "group_name": "投资与补助", "label": "工程建设其他费", "unit": "万元", "formula": ""},
    {"slot_key": "contingency_cost", "group_name": "投资与补助", "label": "基本预备费(5%)", "unit": "万元", "formula": "(eng_cost + other_cost) × 5%", "derived": True},
    {"slot_key": "total_investment", "group_name": "投资与补助", "label": "估算总投资", "unit": "万元", "formula": "eng_cost + other_cost + contingency_cost", "derived": True},
    {"slot_key": "renewable_energy_cost", "group_name": "投资与补助", "label": "新能源建设投资", "unit": "万元", "formula": ""},
    {"slot_key": "renewable_subsidy", "group_name": "投资与补助", "label": "新能源30%市级补助", "unit": "万元", "formula": "renewable_energy_cost × 30% (京发改〔2023〕1309号)", "derived": True},
]

DEFAULT_HOSPITAL_SLOT_SCHEMA: List[Dict[str, Any]] = [
    {"slot_key": "project_unit_name", "group_name": "项目基础信息", "label": "项目单位名称", "type": "text", "unit": "", "required": True, "formula": ""},
    {"slot_key": "project_unit_nature", "group_name": "项目基础信息", "label": "项目单位性质与职责", "type": "text", "unit": "", "required": True, "formula": ""},
    {"slot_key": "bed_count", "group_name": "医疗规模", "label": "总床位数", "unit": "床", "formula": ""},
    {"slot_key": "outpatient_daily", "group_name": "医疗规模", "label": "日门急诊量", "unit": "人次/日", "formula": ""},
    {"slot_key": "site_area", "group_name": "用地与建筑", "label": "总用地面积", "unit": "m²", "formula": ""},
    {"slot_key": "above_ground_area", "group_name": "用地与建筑", "label": "地上建筑面积", "unit": "m²", "formula": ""},
    {"slot_key": "underground_area", "group_name": "用地与建筑", "label": "地下建筑面积", "unit": "m²", "formula": ""},
    {"slot_key": "total_area", "group_name": "用地与建筑", "label": "总建筑面积", "unit": "m²", "formula": "above_ground_area + underground_area", "derived": True},
    {"slot_key": "far", "group_name": "用地与建筑", "label": "容积率", "unit": "", "formula": "above_ground_area / site_area", "derived": True},
    {"slot_key": "area_per_bed", "group_name": "用地与建筑", "label": "床均建筑面积", "unit": "m²/床", "formula": "total_area / bed_count", "derived": True},
    {"slot_key": "building_floors", "group_name": "用地与建筑", "label": "主楼地上层数", "unit": "层", "formula": ""},
    {"slot_key": "building_height", "group_name": "用地与建筑", "label": "建筑控制高度", "unit": "m", "formula": ""},
    {"slot_key": "civil_defense_area", "group_name": "用地与建筑", "label": "配建人防面积", "unit": "m²", "formula": "above_ground_area × 9%", "derived": True},
    {"slot_key": "parking_spaces", "group_name": "用地与建筑", "label": "机动车停车位", "unit": "个", "formula": ""},
    {"slot_key": "seismic_intensity", "group_name": "抗震与专项", "label": "抗震设防烈度", "unit": "度", "formula": ""},
    {"slot_key": "seismic_category", "group_name": "抗震与专项", "label": "抗震设防类别", "unit": "", "formula": ""},
    {"slot_key": "green_star", "group_name": "抗震与专项", "label": "绿色建筑星级", "unit": "", "formula": ""},
    {"slot_key": "geotech_bearing", "group_name": "抗震与专项", "label": "地基承载力特征值", "unit": "kPa", "formula": ""},
    {"slot_key": "duration_months", "group_name": "抗震与专项", "label": "建设工期", "unit": "个月", "formula": ""},
    {"slot_key": "eng_cost", "group_name": "投资与财务", "label": "建安工程费用", "unit": "万元", "formula": ""},
    {"slot_key": "medical_equip_cost", "group_name": "投资与财务", "label": "大型医疗设备购置费", "unit": "万元", "formula": ""},
    {"slot_key": "other_cost", "group_name": "投资与财务", "label": "工程建设其他费", "unit": "万元", "formula": ""},
    {"slot_key": "contingency_cost", "group_name": "投资与财务", "label": "基本预备费(5%)", "unit": "万元", "formula": "(eng_cost + medical_equip_cost + other_cost) × 5%", "derived": True},
    {"slot_key": "total_investment", "group_name": "投资与财务", "label": "估算总投资", "unit": "万元", "formula": "eng_cost + medical_equip_cost + other_cost + contingency_cost", "derived": True},
    {"slot_key": "annual_medical_revenue", "group_name": "投资与财务", "label": "达产年医疗业务收入", "unit": "万元/年", "formula": ""},
    {"slot_key": "annual_operating_cost", "group_name": "投资与财务", "label": "达产年运营成本费用", "unit": "万元/年", "formula": ""},
]

DEFAULT_HOSPITAL_FORBIDDEN_TERMS: List[Dict[str, str]] = [
    {"term": "普通教室", "reason": "教育建筑串词，严禁出现在综合医院可研中", "replacement": "标准诊室/病房"},
    {"term": "教学班", "reason": "教育建筑规模指标串词，医院应使用床位数", "replacement": "护理单元/床位"},
    {"term": "生均建筑面积", "reason": "教育建筑指标串词，医院应使用床均建筑面积", "replacement": "床均建筑面积"},
    {"term": "生均用地", "reason": "教育建筑指标串词，医院应使用床均用地面积", "replacement": "床均用地面积"},
    {"term": "环形跑道", "reason": "学校运动场地串词，医院项目中不得出现", "replacement": "康复活动庭院"},
    {"term": "标准操场", "reason": "学校运动场地串词，医院项目中不得出现", "replacement": "院区绿化广场"},
    {"term": "中小学校设计规范", "reason": "错误引用教育建筑规范，医院应引用 GB 51039-2014", "replacement": "综合医院建筑设计规范"},
    {"term": "在校生人数", "reason": "教育建筑指标串词，医院应使用日门急诊量/总床位数", "replacement": "日门急诊量/住院床位数"},
]

DEFAULT_HOSPITAL_RUBRICS: List[Dict[str, Any]] = [
    {"id": "rb_hosp_01", "category": "院感与流线", "question": "洁污分流、医患分流、感染疾病科独立分区与发热门诊三区两通道是否符合 GB 51039-2014？", "scope_chapters": "ch05", "is_team_pinned": 1},
    {"id": "rb_hosp_02", "category": "规模对标", "question": "床均建筑面积是否对标《建标 110-2021》（110–116 m²/床）及七项医疗用房面积分配比例？", "scope_chapters": "ch03,ch05", "is_team_pinned": 1},
    {"id": "rb_hosp_03", "category": "设备配置与造价", "question": "大型医疗设备购置费是否在投资估算中单列并说明乙类大型医用设备配置许可前置条件？", "scope_chapters": "ch05,ch07", "is_team_pinned": 1},
    {"id": "rb_hosp_04", "category": "生命线保障", "question": "手术部/ICU双回路一级负荷（含柴油发电机应急电源）及医用气体汇流排冗余配置是否落实？", "scope_chapters": "ch05,ch06", "is_team_pinned": 1},
    {"id": "rb_hosp_05", "category": "抗震减隔震", "question": "高烈度设防区综合医院是否依据国务院令第744号第16条与GB 55002-2021落实隔震减震措施？", "scope_chapters": "ch05,ch07,ch09", "is_team_pinned": 1},
]

DEFAULT_HOSPITAL_STANDARDS_KB: List[Dict[str, Any]] = [
    {"id": "304-2023", "ref_type": "policy", "code": "发改投资规〔2023〕304号", "title": "政府投资项目可行性研究报告编写通用大纲", "status": "current", "superseded_by": "", "publisher": "国家发展改革委", "pub_date": "2023-03-29", "url": "https://www.ndrc.gov.cn/", "adopted": 1, "summary": "政府投资项目可研十章编写通用大纲。", "clauses": []},
    {"id": "GB51039", "ref_type": "standard", "code": "GB 51039-2014", "title": "综合医院建筑设计规范", "status": "current", "superseded_by": "", "publisher": "住房和城乡建设部", "pub_date": "2014-08-27", "url": "", "adopted": 1, "summary": "规定综合医院总平面洁污分区、门诊急诊、医技、住院部、院感隔离及医疗工艺设计要求。", "clauses": [{"clause_no": "5.1.1", "title": "医疗功能分区与洁污流线", "text": "综合医院功能布局应满足医疗工艺流程，严格实行洁污分流、医患分流及人物分流。", "pdf_pages": "P18", "modality": "mandatory"}]},
    {"id": "JB110-2021", "ref_type": "standard", "code": "建标 110-2021", "title": "综合医院建设标准", "status": "current", "superseded_by": "", "publisher": "国家卫健委/住建部", "pub_date": "2021-05-01", "url": "", "adopted": 1, "summary": "规定综合医院床均建筑面积指标（500–800床规模110–116 m²/床）及七项医疗用房面积分配比例。", "clauses": [{"clause_no": "第17条", "title": "床均建筑面积指标", "text": "综合医院七项基本用房床均建筑面积宜控制在110–116 m²/床，按需配套地下车库及科研教学用房。", "pdf_pages": "P6", "modality": "mandatory"}]},
    {"id": "GB50333", "ref_type": "standard", "code": "GB 50333-2013", "title": "医院洁净手术部建筑技术规范", "status": "current", "superseded_by": "", "publisher": "住房和城乡建设部", "pub_date": "2013-11-29", "url": "", "adopted": 1, "summary": "规范洁净手术室分级（I–IV级）、洁污双通道及净化空调压差控制。", "clauses": []},
    {"id": "GB50751", "ref_type": "standard", "code": "GB 50751-2012", "title": "医用气体工程技术规范", "status": "current", "superseded_by": "", "publisher": "住房和城乡建设部", "pub_date": "2012-01-21", "url": "", "adopted": 1, "summary": "规范医用氧气、负压吸引、压缩空气及备用汇流排冗余供气安全。", "clauses": []},
    {"id": "GB55037", "ref_type": "standard", "code": "GB 55037-2022", "title": "建筑防火通用规范（全文强制）", "status": "current", "superseded_by": "", "publisher": "住房和城乡建设部", "pub_date": "2022-12-27", "url": "", "adopted": 1, "summary": "全文强制防火规范，替代 GB 50016-2014 强条，规定医院避难间与消防设施要求。", "clauses": []},
    {"id": "GB55020", "ref_type": "standard", "code": "GB 55020-2021", "title": "建筑给水排水与节水通用规范（全文强制）", "status": "current", "superseded_by": "", "publisher": "住房和城乡建设部", "pub_date": "2021-09-08", "url": "", "adopted": 1, "summary": "全文强制给排水规范，替代 GBJ50015-2003。", "clauses": []},
    {"id": "GB55002", "ref_type": "standard", "code": "GB 55002-2021", "title": "建筑与市政工程抗震通用规范（全文强制）", "status": "current", "superseded_by": "", "publisher": "住房和城乡建设部", "pub_date": "2021-07-30", "url": "", "adopted": 1, "summary": "三级医院属于重点设防类（乙类）建筑，须加强抗震与减隔震措施。", "clauses": []},
    {"id": "GB55024", "ref_type": "standard", "code": "GB 55024-2022", "title": "建筑电气与智能化通用规范（全文强制）", "status": "current", "superseded_by": "", "publisher": "住房和城乡建设部", "pub_date": "2022-03-10", "url": "", "adopted": 1, "summary": "规定医院手术部、ICU、急诊等一级负荷中特别重要负荷须配置双电源及柴油发电机应急电源。", "clauses": []},
    {"id": "GWY-744", "ref_type": "policy", "code": "国务院令第744号", "title": "建设工程抗震管理条例", "status": "current", "superseded_by": "", "publisher": "国务院", "pub_date": "2021-07-19", "url": "https://www.gov.cn/", "adopted": 1, "summary": "高烈度区新建医院等两区八大类建筑应当采用隔震减震技术。", "clauses": []},
]

DEFAULT_INDUSTRIAL_PARK_SLOT_SCHEMA: List[Dict[str, Any]] = [
    {"slot_key": "project_unit_name", "group_name": "项目基础信息", "label": "项目单位名称", "type": "text", "unit": "", "required": True, "formula": ""},
    {"slot_key": "project_unit_nature", "group_name": "项目基础信息", "label": "项目单位性质与职责", "type": "text", "unit": "", "required": True, "formula": ""},
    {"slot_key": "site_area_mu", "group_name": "用地与规模", "label": "项目占地面积(亩)", "unit": "亩", "formula": ""},
    {"slot_key": "site_area", "group_name": "用地与规模", "label": "总用地面积", "unit": "m²", "formula": "site_area_mu × 666.67", "derived": True},
    {"slot_key": "above_ground_area", "group_name": "用地与规模", "label": "地上建筑面积", "unit": "m²", "formula": ""},
    {"slot_key": "underground_area", "group_name": "用地与规模", "label": "地下建筑面积", "unit": "m²", "formula": ""},
    {"slot_key": "total_area", "group_name": "用地与规模", "label": "总建筑面积", "unit": "m²", "formula": "above_ground_area + underground_area", "derived": True},
    {"slot_key": "factory_area", "group_name": "建筑功能分配", "label": "标准厂房建筑面积", "unit": "m²", "formula": ""},
    {"slot_key": "rd_office_area", "group_name": "建筑功能分配", "label": "研发办公建筑面积", "unit": "m²", "formula": ""},
    {"slot_key": "support_area", "group_name": "建筑功能分配", "label": "配套服务设施面积", "unit": "m²", "formula": ""},
    {"slot_key": "leasable_area", "group_name": "建筑功能分配", "label": "可租赁产业面积", "unit": "m²", "formula": "factory_area + rd_office_area", "derived": True},
    {"slot_key": "admin_land_ratio_pct", "group_name": "用地与控制指标", "label": "行政办公及配套用地占比", "unit": "%", "formula": ""},
    {"slot_key": "far", "group_name": "用地与控制指标", "label": "容积率", "unit": "", "formula": "above_ground_area / site_area", "derived": True},
    {"slot_key": "building_density", "group_name": "用地与控制指标", "label": "建筑密度", "unit": "%", "formula": ""},
    {"slot_key": "green_rate", "group_name": "用地与控制指标", "label": "绿地率", "unit": "%", "formula": ""},
    {"slot_key": "building_floors", "group_name": "用地与控制指标", "label": "厂房地上层数", "unit": "层", "formula": ""},
    {"slot_key": "building_height", "group_name": "用地与控制指标", "label": "建筑控制高度", "unit": "m", "formula": ""},
    {"slot_key": "parking_spaces", "group_name": "用地与控制指标", "label": "机动车停车位", "unit": "个", "formula": ""},
    {"slot_key": "seismic_intensity", "group_name": "地勘与专项", "label": "抗震设防烈度", "unit": "度", "formula": ""},
    {"slot_key": "green_star", "group_name": "地勘与专项", "label": "绿色建筑星级", "unit": "", "formula": ""},
    {"slot_key": "geotech_bearing", "group_name": "地勘与专项", "label": "地基承载力特征值", "unit": "kPa", "formula": ""},
    {"slot_key": "duration_months", "group_name": "地勘与专项", "label": "建设工期", "unit": "个月", "formula": ""},
    {"slot_key": "eng_cost", "group_name": "投资与专项债", "label": "建安工程费用", "unit": "万元", "formula": ""},
    {"slot_key": "infra_cost", "group_name": "投资与专项债", "label": "市政管网及园区配套费", "unit": "万元", "formula": ""},
    {"slot_key": "other_cost", "group_name": "投资与专项债", "label": "工程建设其他费", "unit": "万元", "formula": ""},
    {"slot_key": "contingency_cost", "group_name": "投资与专项债", "label": "基本预备费(5%)", "unit": "万元", "formula": "(eng_cost + infra_cost + other_cost) × 5%", "derived": True},
    {"slot_key": "total_investment", "group_name": "投资与专项债", "label": "估算总投资", "unit": "万元", "formula": "eng_cost + infra_cost + other_cost + contingency_cost", "derived": True},
    {"slot_key": "investment_intensity", "group_name": "投资与专项债", "label": "亩均投资强度", "unit": "万元/亩", "formula": "total_investment / site_area_mu", "derived": True},
    {"slot_key": "special_bond_amount", "group_name": "投资与专项债", "label": "拟申请专项债额度", "unit": "万元", "formula": ""},
    {"slot_key": "bond_interest_rate_pct", "group_name": "投资与专项债", "label": "专项债发行利率", "unit": "%", "formula": ""},
    {"slot_key": "bond_term_years", "group_name": "投资与专项债", "label": "专项债存续期限", "unit": "年", "formula": ""},
    {"slot_key": "annual_rent_revenue", "group_name": "运营与收益平衡", "label": "满租年租金收入", "unit": "万元/年", "formula": ""},
    {"slot_key": "annual_service_revenue", "group_name": "运营与收益平衡", "label": "年物业及增值服务收入", "unit": "万元/年", "formula": ""},
    {"slot_key": "annual_operating_cost", "group_name": "运营与收益平衡", "label": "达产年运营维护成本", "unit": "万元/年", "formula": ""},
    {"slot_key": "occupancy_rate_pct", "group_name": "运营与收益平衡", "label": "稳定期出租率", "unit": "%", "formula": ""},
    {"slot_key": "dscr", "group_name": "运营与收益平衡", "label": "专项债本息覆盖倍数(DSCR)", "unit": "倍", "formula": "运营期净现金流合计 / 专项债本息合计", "derived": True},
]

DEFAULT_INDUSTRIAL_PARK_FORBIDDEN_TERMS: List[Dict[str, str]] = [
    {"term": "普通教室", "reason": "教育建筑串词，严禁出现在产业园区可研中", "replacement": "标准厂房车间"},
    {"term": "教学班", "reason": "教育建筑规模串词，产业园应使用亩数/厂房面积", "replacement": "标准厂房单元"},
    {"term": "生均建筑面积", "reason": "教育建筑指标串词，产业园应使用亩均投资强度/容积率", "replacement": "亩均建筑面积"},
    {"term": "环形跑道", "reason": "学校运动场地串词，产业园不得出现", "replacement": "园区公共绿地"},
    {"term": "中小学校设计规范", "reason": "教育建筑规范串词，产业园应引用自然资发〔2023〕72号/GB 55037-2022", "replacement": "工业项目建设用地控制指标"},
    {"term": "在校生人数", "reason": "教育建筑指标串词，产业园应使用园区就业岗位/入驻企业数", "replacement": "园区从业人数"},
    {"term": "办学规模", "reason": "教育建筑指标串词，产业园应使用产业园建设规模", "replacement": "园区开发规模"},
    {"term": "住院部", "reason": "医疗建筑串词，严禁出现在产业园区可研中", "replacement": "生产制造区"},
    {"term": "洁净手术部", "reason": "医疗建筑串词，严禁出现在产业园区可研中", "replacement": "高标准洁净厂房"},
    {"term": "床均面积", "reason": "医疗建筑指标串词，产业园应使用亩均产值/投资强度", "replacement": "单位面积产出"},
    {"term": "医用气体", "reason": "医疗专项串词，产业园应使用工业压缩空气/工艺气站", "replacement": "工业工艺气站"},
    {"term": "综合医院建筑设计规范", "reason": "医疗建筑规范串词，严禁出现在产业园区可研中", "replacement": "建筑防火通用规范"},
    {"term": "日门急诊量", "reason": "医疗建筑指标串词，产业园不得出现", "replacement": "园区日均货运及通勤量"},
    {"term": "编制床位", "reason": "医疗建筑指标串词，产业园不得出现", "replacement": "标准厂房工位/套数"},
    {"term": "发热门诊", "reason": "医疗建筑串词，严禁出现在产业园区可研中", "replacement": "园区应急值守站"},
]

DEFAULT_INDUSTRIAL_PARK_RUBRICS: List[Dict[str, Any]] = [
    {"id": "rb_park_01", "category": "工业用地红线", "question": "项目容积率下限、亩均投资强度及行政办公与生活服务设施用地占比（≤7%）是否严格满足自然资发〔2023〕72号要求？", "scope_chapters": "ch03,ch04,ch05", "is_team_pinned": 1},
    {"id": "rb_park_02", "category": "厂房工艺与防火", "question": "丙类多层标准厂房耐火等级（二级及以上）、防火分区面积、大跨度楼面活荷载及货运装卸流线是否满足 GB 55037-2022？", "scope_chapters": "ch05", "is_team_pinned": 1},
    {"id": "rb_park_03", "category": "专项债收益平衡", "question": "地方政府专项债券本息覆盖倍数（DSCR）是否 ≥1.20 倍且资本金比例 ≥20%，严格符合财预〔2020〕94号自求平衡要求？", "scope_chapters": "ch07,ch10", "is_team_pinned": 1},
    {"id": "rb_park_04", "category": "压力敏感性测试", "question": "是否针对出租率下行与租金波动开展专项债覆盖倍数压力测试，并制定去化不及预期时的风险缓释预案？", "scope_chapters": "ch07,ch09", "is_team_pinned": 1},
    {"id": "rb_park_05", "category": "环保与能耗准入", "question": "园区入驻产业环保准入负面清单、生产废水预处理、屋顶分布式光伏及能耗双控指标是否明确落地？", "scope_chapters": "ch05,ch08", "is_team_pinned": 1},
]

DEFAULT_INDUSTRIAL_PARK_STANDARDS_KB: List[Dict[str, Any]] = [
    {"id": "304-2023", "ref_type": "policy", "code": "发改投资规〔2023〕304号", "title": "政府投资项目可行性研究报告编写通用大纲", "status": "current", "superseded_by": "", "publisher": "国家发展改革委", "pub_date": "2023-03-29", "url": "https://www.ndrc.gov.cn/", "adopted": 1, "summary": "政府投资及专项债项目可研十章编写通用大纲。", "clauses": []},
    {"id": "ZRZF-2023-72", "ref_type": "policy", "code": "自然资发〔2023〕72号", "title": "工业项目建设用地控制指标", "status": "current", "superseded_by": "", "publisher": "自然资源部", "pub_date": "2023-05-24", "url": "https://www.mnr.gov.cn/", "adopted": 1, "summary": "替代国土资发〔2008〕24号，规定工业项目容积率下限、亩均投资强度及行政办公与生活服务设施用地占比不得超过总用地面积的7%（严禁建造成套住宅、专家楼、宾馆、招待所）。", "clauses": [{"clause_no": "第4条", "title": "行政办公及生活服务设施用地占比红线", "text": "工业项目所需行政办公及生活服务设施用地面积不得超过工业项目总用地面积的7%。", "pdf_pages": "P3", "modality": "mandatory"}]},
    {"id": "CY-2020-94", "ref_type": "policy", "code": "财预〔2020〕94号", "title": "关于加快地方政府专项债券发行使用有关工作的通知", "status": "current", "superseded_by": "", "publisher": "财政部", "pub_date": "2020-07-28", "url": "https://www.mof.gov.cn/", "adopted": 1, "summary": "明确地方政府专项债券项目必须实现收益与融资自求平衡，项目对应政府性基金收入或专项收入须覆盖专项债本息（通常要求本息覆盖倍数 DSCR ≥ 1.2 倍）。", "clauses": [{"clause_no": "第3条", "title": "收益与融资自求平衡", "text": "专项债券项目必须具有一定收益，融资规模与项目收益相平衡，项目运营期净收益应合理覆盖债券本息（DSCR ≥ 1.20）。", "pdf_pages": "P2", "modality": "mandatory"}]},
    {"id": "GB55037", "ref_type": "standard", "code": "GB 55037-2022", "title": "建筑防火通用规范（全文强制）", "status": "current", "superseded_by": "", "publisher": "住房和城乡建设部", "pub_date": "2022-12-27", "url": "", "adopted": 1, "summary": "全文强制防火规范，规定丙类多层标准厂房耐火等级、防火间距、消防车道及安全疏散距离。", "clauses": []},
    {"id": "GB55001", "ref_type": "standard", "code": "GB 55001-2021", "title": "工程结构通用规范（全文强制）", "status": "current", "superseded_by": "", "publisher": "住房和城乡建设部", "pub_date": "2021-04-09", "url": "", "adopted": 1, "summary": "规范大跨度标准厂房楼面活荷载（≥5.0–8.0 kN/m²）、吊车荷载及结构可靠度。", "clauses": []},
    {"id": "GB55002", "ref_type": "standard", "code": "GB 55002-2021", "title": "建筑与市政工程抗震通用规范（全文强制）", "status": "current", "superseded_by": "", "publisher": "住房和城乡建设部", "pub_date": "2021-07-30", "url": "", "adopted": 1, "summary": "规范标准厂房与配套设施抗震设防分类及大跨度结构抗震验算。", "clauses": []},
    {"id": "GB55020", "ref_type": "standard", "code": "GB 55020-2021", "title": "建筑给水排水与节水通用规范（全文强制）", "status": "current", "superseded_by": "", "publisher": "住房和城乡建设部", "pub_date": "2021-09-08", "url": "", "adopted": 1, "summary": "规范园区生产给水、雨污分流、工业废水预处理及中水回用。", "clauses": []},
    {"id": "GB55024", "ref_type": "standard", "code": "GB 55024-2022", "title": "建筑电气与智能化通用规范（全文强制）", "status": "current", "superseded_by": "", "publisher": "住房和城乡建设部", "pub_date": "2022-03-10", "url": "", "adopted": 1, "summary": "规范标准厂房 10kV 供配电、预留扩容负荷及智慧园区安防能管系统。", "clauses": []},
    {"id": "GB55015", "ref_type": "standard", "code": "GB 55015-2021", "title": "建筑节能与可再生能源利用通用规范（全文强制）", "status": "current", "superseded_by": "", "publisher": "住房和城乡建设部", "pub_date": "2021-09-08", "url": "", "adopted": 1, "summary": "规定新建工业建筑屋顶分布式光伏发电系统安装比例与碳排放强度核算要求。", "clauses": []},
    {"id": "GWY-712", "ref_type": "policy", "code": "国务院令第712号", "title": "政府投资条例", "status": "current", "superseded_by": "", "publisher": "国务院", "pub_date": "2019-04-14", "url": "https://www.gov.cn/", "adopted": 1, "summary": "规范政府投资项目审批程序、资金来源落实与严禁违法违规举债融资。", "clauses": []},
]

DEFAULT_FORBIDDEN_TERMS: List[Dict[str, str]] = [
    {"term": "住院部", "reason": "医疗建筑串词，严禁出现在学校可研中", "replacement": "教学综合楼"},
    {"term": "病房", "reason": "医疗建筑串词，严禁出现在学校可研中", "replacement": "普通教室"},
    {"term": "病床", "reason": "医疗建筑串词，严禁出现在学校可研中", "replacement": "学位"},
    {"term": "床位数", "reason": "医疗建筑串词，严禁出现在学校可研中", "replacement": "学位数"},
    {"term": "手术室", "reason": "医疗建筑串词，严禁出现在学校可研中", "replacement": "理化生实验室"},
    {"term": "洁净手术部", "reason": "医疗建筑串词，严禁出现在学校可研中", "replacement": "实验教学区"},
    {"term": "洁净走廊", "reason": "医疗建筑串词，严禁出现在学校可研中", "replacement": "教学内廊"},
    {"term": "门诊楼", "reason": "医疗建筑串词，严禁出现在学校可研中", "replacement": "综合教学楼"},
    {"term": "诊察室", "reason": "医疗建筑串词，严禁出现在学校可研中", "replacement": "保健室"},
    {"term": "医技楼", "reason": "医疗建筑串词，严禁出现在学校可研中", "replacement": "实验楼"},
    {"term": "发热门诊", "reason": "医疗建筑串词，严禁出现在学校可研中", "replacement": "校医观察室"},
]

DEFAULT_SUPERSEDED_STANDARDS: List[Dict[str, str]] = [
    {"old_code": "GBJ50015-2003", "new_code": "GB 55020-2021", "new_title": "建筑给水排水与节水通用规范", "reason": "旧版建筑给水排水设计规范已废止，须执行全文强制通用规范"},
    {"old_code": "GB 50015-2003", "new_code": "GB 55020-2021", "new_title": "建筑给水排水与节水通用规范", "reason": "旧版规范已由 GB 55020-2021 全文强制通用规范替代"},
    {"old_code": "GB 50016-2014", "new_code": "GB 55037-2022", "new_title": "建筑防火通用规范", "reason": "防火强制条文已由 GB 55037-2022 替代，须优先引用全文强规"},
    {"old_code": "GB50016-2014", "new_code": "GB 55037-2022", "new_title": "建筑防火通用规范", "reason": "防火强制条文已由 GB 55037-2022 替代，须优先引用全文强规"},
    {"old_code": "GB 50011-2010", "new_code": "GB 55002-2021", "new_title": "建筑与市政工程抗震通用规范", "reason": "抗震强制条文已由 GB 55002-2021 替代"},
    {"old_code": "GB 50189-2015", "new_code": "GB 55015-2021", "new_title": "建筑节能与可再生能源利用通用规范", "reason": "节能强条已由 GB 55015-2021 替代"},
]

DEFAULT_REVIEW_RUBRICS: List[Dict[str, Any]] = [
    {
        "id": "rub_seismic",
        "category": "结构抗震",
        "question": "高烈度设防地区新建学校是否落实国务院令第744号第16条隔震减震强制要求及增量造价？",
        "scope_chapters": "ch05,ch07",
        "is_team_pinned": 1,
    },
    {
        "id": "rub_green3",
        "category": "绿建与造价",
        "question": "绿色建筑三星与减震阻尼器增量费用是否在投资估算表中单列说明，防止财评核减？",
        "scope_chapters": "ch05,ch07,ch08",
        "is_team_pinned": 1,
    },
    {
        "id": "rub_renewable",
        "category": "政策补助",
        "question": "地源热泵/可再生能源装机占比是否≥60%，是否测算京发改〔2023〕1309号30%市级资金补助？",
        "scope_chapters": "ch05,ch07",
        "is_team_pinned": 1,
    },
    {
        "id": "rub_rooftop",
        "category": "高密度校园安全",
        "question": "紧凑用地屋面操场的浮筑隔声减振（≤55dB）与防攀爬防抛物护栏是否充分论证？",
        "scope_chapters": "ch04,ch05",
        "is_team_pinned": 1,
    },
    {
        "id": "rub_geotech",
        "category": "地勘与热响应",
        "question": "正式地勘及岩土热响应测试缺失时，是否诚实留白并列入《客户补充提资单》？",
        "scope_chapters": "ch04,ch05,ch10",
        "is_team_pinned": 1,
    },
]

DEFAULT_STANDARDS_KB: List[Dict[str, Any]] = [
    {
        "id": "304-2023",
        "ref_type": "policy",
        "code": "发改投资规〔2023〕304号",
        "title": "政府投资项目可行性研究报告编写通用大纲",
        "status": "current",
        "superseded_by": "",
        "publisher": "国家发展改革委",
        "pub_date": "2023-03-29",
        "url": "https://www.ndrc.gov.cn/",
        "adopted": 1,
        "summary": "政府投资项目可研须完整覆盖概述、背景必要性、需求与产出、选址与要素保障、建设方案、运营方案、投融资与财务、影响效果、风险管控与研究结论共十章。",
        "clauses": [
            {"clause_no": "总纲", "title": "十章编写架构", "text": "政府投资项目可行性研究报告应按照概述、项目建设背景和必要性、项目需求分析与产出方案、项目选址与要素保障、项目建设方案、项目运营方案、项目投融资与财务方案、项目影响效果分析、项目风险管控方案、研究结论及建议十章编制。", "commentary": "本项目 1–10 章结构严格对标 304 号文通用大纲。", "pdf_pages": "P1-P4", "modality": "mandatory"}
        ],
    },
    {
        "id": "GB50099",
        "ref_type": "standard",
        "code": "GB 50099-2011",
        "title": "中小学校设计规范",
        "status": "current",
        "superseded_by": "",
        "publisher": "住房和城乡建设部",
        "pub_date": "2011-01-01",
        "url": "",
        "adopted": 1,
        "summary": "各类中学的主要教学用房不应设在五层以上，小学不应设在四层以上；规范生均用地与建筑层数安全要求。",
        "clauses": [
            {"clause_no": "4.3.2", "title": "主要教学用房层数限制", "text": "各类小学的主要教学用房不应设在四层以上，各类中学的主要教学用房不应设在五层以上。", "commentary": "规划教学楼与实验楼层数及建筑总高须严格校核本条强制性要求。", "pdf_pages": "P17", "modality": "mandatory"},
            {"clause_no": "4.2.3", "title": "校园总平面与动静分区", "text": "教学用房应布置在日照充足、空气流通、安静的地段，与运动场之间应采取防噪声措施。", "commentary": "总平面布局应合理划分教学静区与体育运动动区，并设置有效隔声降噪措施。", "pdf_pages": "P14", "modality": "mandatory"},
        ],
    },
    {
        "id": "GB55037",
        "ref_type": "standard",
        "code": "GB 55037-2022",
        "title": "建筑防火通用规范（全文强制）",
        "status": "current",
        "superseded_by": "",
        "publisher": "住房和城乡建设部",
        "pub_date": "2022-12-27",
        "url": "",
        "adopted": 1,
        "summary": "全文强制通用规范，优先级高于旧版 GB 50016-2014 对应条文，规定建筑耐火等级、疏散及消防给水设施。",
        "clauses": [
            {"clause_no": "2.1.1", "title": "全文强制与耐火等级", "text": "建筑耐火等级及消防给水设施必须满足全文强制通用规范要求，地下耐火等级不应低于一级。", "commentary": "本项目地下耐火等级一级、地上二级，地下设612m³消防水池与自动喷淋系统。", "pdf_pages": "P3", "modality": "mandatory"}
        ],
    },
    {
        "id": "GB55020",
        "ref_type": "standard",
        "code": "GB 55020-2021",
        "title": "建筑给水排水与节水通用规范（全文强制）",
        "status": "current",
        "superseded_by": "",
        "publisher": "住房和城乡建设部",
        "pub_date": "2021-09-08",
        "url": "",
        "adopted": 1,
        "summary": "全文强制通用规范，废止替代 GBJ50015-2003 / GB 50015-2003 旧版强条，要求公共建筑采用节水器具并满足给排水安全。",
        "clauses": [
            {"clause_no": "3.1.1", "title": "给水排水与节水强制要求", "text": "建筑给水排水系统应保障水质安全与用水效率，公共建筑应全面采用一级节水器具。", "commentary": "替代旧版 GBJ50015-2003，本项目一级节水器具普及率100%。", "pdf_pages": "P5", "modality": "mandatory"}
        ],
    },
    {
        "id": "GB55002",
        "ref_type": "standard",
        "code": "GB 55002-2021",
        "title": "建筑与市政工程抗震通用规范（全文强制）",
        "status": "current",
        "superseded_by": "",
        "publisher": "住房和城乡建设部",
        "pub_date": "2021-07-30",
        "url": "",
        "adopted": 1,
        "summary": "全文强制抗震通用规范，规定学校等重点设防类（乙类）建筑抗震设防标准与减隔震设计要求。",
        "clauses": [
            {"clause_no": "2.1.2", "title": "学校抗震设防类别", "text": "中小学教学用房属于重点设防类（乙类），应按高于本地区抗震设防烈度一度的要求加强其抗震措施。", "commentary": "北京8度设防区须结合国务院令第744号采用减震或隔震技术。", "pdf_pages": "P4", "modality": "mandatory"}
        ],
    },
    {
        "id": "GWY-744",
        "ref_type": "policy",
        "code": "国务院令第744号",
        "title": "建设工程抗震管理条例",
        "status": "current",
        "superseded_by": "",
        "publisher": "国务院",
        "pub_date": "2021-07-19",
        "url": "https://www.gov.cn/",
        "adopted": 1,
        "summary": "高烈度设防地区（北京8度）新建学校、幼儿园、医院等“两区八大类”建筑应当采用隔震减震技术。",
        "clauses": [
            {"clause_no": "第16条", "title": "两区八大类隔震减震强制要求", "text": "位于高烈度设防地区、地震重点监视防御区的新建学校、幼儿园、医院等建筑应当按照国家有关规定采用隔震减震等技术，保证发生本区域设防地震时能够满足正常使用要求。", "commentary": "1#实验楼、2#教学楼采用金属剪切型阻尼器，3#综合楼采用屈曲约束支撑。", "pdf_pages": "P4", "modality": "mandatory"}
        ],
    },
    {
        "id": "BJ-1309",
        "ref_type": "policy",
        "code": "京发改〔2023〕1309号",
        "title": "北京市关于全面推进新能源供热高质量发展的实施意见",
        "status": "current",
        "superseded_by": "",
        "publisher": "北京市发展和改革委员会",
        "pub_date": "2023-08-18",
        "url": "https://fgw.beijing.gov.cn/",
        "adopted": 1,
        "summary": "禁止新建独立燃气锅炉；新能源和可再生能源供热装机占比达60%及以上给予新能源建设投资30%市政府固定资产投资补助。",
        "clauses": [
            {"clause_no": "二(四)", "title": "30%市政府固定资产投资补助政策", "text": "耦合常规能源供热方案中新能源和可再生能源装机占比不低于60%，达60%及以上给予新能源建设投资30%的市政府固定资产投资支持，且需接入市新能源监管平台。", "commentary": "本项目2台地源热泵+3台空气源热泵实现100%可再生能源供热装机，完全符合30%补助条件。", "pdf_pages": "P3", "modality": "recommended"}
        ],
    },
    {
        "id": "BJ-GREEN",
        "ref_type": "local",
        "code": "北京市建筑绿色发展条例",
        "title": "北京市建筑绿色发展条例（政府投资学校绿建三星）",
        "status": "current",
        "superseded_by": "",
        "publisher": "北京市人大常委会",
        "pub_date": "2023-11-24",
        "url": "",
        "adopted": 1,
        "summary": "政府投资公共建筑与学校执行绿色建筑三星标准，绿色建材应用比例不小于70%，同步落实光伏与智慧照明。",
        "clauses": [
            {"clause_no": "第22条", "title": "政府投资项目绿建三星要求", "text": "政府投资的新建学校等公共建筑应按绿色建筑三星级标准设计建造，绿色建材应用比例不低于70%。", "commentary": "已在第5章与第7章投资估算中同步落实绿建三星方案及增量费用。", "pdf_pages": "P8", "modality": "mandatory"}
        ],
    },
    {
        "id": "BJ-16",
        "ref_type": "local",
        "code": "京政办发〔2022〕16号",
        "title": "北京市人民政府办公厅关于进一步发展装配式建筑的实施意见",
        "status": "current",
        "superseded_by": "",
        "publisher": "北京市人民政府办公厅",
        "pub_date": "2022-05-12",
        "url": "",
        "adopted": 1,
        "summary": "新立项政府投资地上建面3000m²以上新建建筑采用装配式建筑，装配率/预制率满足北京市标准（预制率≥40%）。",
        "clauses": [
            {"clause_no": "二(一)", "title": "政府投资项目装配式门槛", "text": "新立项政府投资地上建筑面积3000平方米以上的新建建筑应采用装配式建筑，单体预制率不小于40%。", "commentary": "1#实验楼、2#教学楼、3#综合楼预制率均不小于40%。", "pdf_pages": "P2", "modality": "mandatory"}
        ],
    },
    {
        "id": "RF-106",
        "ref_type": "local",
        "code": "京人防发〔2020〕106号",
        "title": "结合建设项目配建人防工程面积指标计算规则",
        "status": "current",
        "superseded_by": "",
        "publisher": "北京市人民防空办公室",
        "pub_date": "2020-09-20",
        "url": "",
        "adopted": 1,
        "summary": "容积率 r≤1.5 时，人防工程面积指标不小于地上建筑面积的 9%，平战结合用作地下车库。",
        "clauses": [
            {"clause_no": "第3条", "title": "9%人防面积核算规则", "text": "规划容积率不大于1.5的民用建筑项目，应按不小于地上总建筑面积的9%配建防空地下室。", "commentary": "地上19200m² × 9% = 1728m²，平时可停放43–45辆车。", "pdf_pages": "P2", "modality": "mandatory"}
        ],
    },
    {
        "id": "DB11-685",
        "ref_type": "local",
        "code": "DB11/685-2021",
        "title": "雨水控制与利用工程设计规范（海绵城市）",
        "status": "current",
        "superseded_by": "",
        "publisher": "北京市市场监督管理局",
        "pub_date": "2021-07-01",
        "url": "",
        "adopted": 1,
        "summary": "硬化面积超10000m²的新建项目每千平米硬化面积配建不少于50m³雨水调蓄设施，年径流总量控制率达85%。",
        "clauses": [
            {"clause_no": "4.2.3", "title": "雨水调蓄容积与年径流控制率", "text": "建设用地硬化面积超过10000m²时，应按每千平方米硬化面积配建不少于50m³调蓄设施，年径流总量控制率不低于85%。", "commentary": "本项目硬化16800m²，设360m³+485m³调蓄池，下凹绿地40%，透水铺装70%。", "pdf_pages": "P12", "modality": "mandatory"}
        ],
    },
    {
        "id": "GBJ50015-2003",
        "ref_type": "standard",
        "code": "GBJ50015-2003",
        "title": "建筑给水排水设计规范（已废止）",
        "status": "superseded",
        "superseded_by": "GB 55020-2021",
        "publisher": "原建设部",
        "pub_date": "2003-04-01",
        "url": "",
        "adopted": 0,
        "summary": "已废止旧标准，相关强制条文已由 GB 55020-2021《建筑给水排水与节水通用规范》替代。",
        "clauses": [],
    },
    {
        "id": "GB50016-2014",
        "ref_type": "standard",
        "code": "GB 50016-2014",
        "title": "建筑设计防火规范（强条已由GB 55037-2022替代）",
        "status": "superseded",
        "superseded_by": "GB 55037-2022",
        "publisher": "住房和城乡建设部",
        "pub_date": "2014-08-27",
        "url": "",
        "adopted": 0,
        "summary": "旧版防火规范强制条文已废止并被全文强制规范 GB 55037-2022 替代。",
        "clauses": [],
    },
]


def _default_liangma_demo() -> Dict[str, Any]:
    """Faithful structured fallback seed for 「朝阳区将台乡亮马J新建学校项目（示范）」."""
    return {
        "project": {
            "id": "liangma-demo",
            "name": "朝阳区将台乡亮马J新建学校项目（示范）",
            "pack_id": "edu-school",
            "location": "北京市朝阳区将台乡1016-031地块",
            "stage_summary": "可研报批审查稿（待核3处评审差异·1处地勘留白）",
            "is_demo": 1,
        },
        "slots": [
            {"slot_key": "project_unit_name", "group_name": "项目基础信息", "label": "项目单位名称", "value": "北京市朝阳区教育委员会", "unit": "", "status": "confirmed", "owner": "human", "locked": 1, "source_file": "项目建设需求书_v1.pdf", "source_page": "P1", "source_quote": "项目单位（建设单位）名称：北京市朝阳区教育委员会。"},
            {"slot_key": "project_unit_nature", "group_name": "项目基础信息", "label": "项目单位性质与职责", "value": "区级政府教育行政主管部门（机关法人），负责区域内公办义务教育及高中阶段学校规划建设、政府投资项目组织实施与建成后移交运维管理", "unit": "", "status": "confirmed", "owner": "human", "locked": 1, "source_file": "项目建设需求书_v1.pdf", "source_page": "P1", "source_quote": "项目单位性质与建设管理职责：区级政府教育行政主管部门（机关法人），统筹区域内公办学校规划建设与运维管理。"},
            {"slot_key": "class_count", "group_name": "办学规模", "label": "办学规模", "value": 24, "unit": "班", "status": "confirmed", "owner": "human", "locked": 1, "source_file": "项目建设需求书_v1.pdf", "source_page": "P2", "source_quote": "新建24班完全中学（清华附中朝阳将台校区），每班不超过45人。"},
            {"slot_key": "students_per_class", "group_name": "办学规模", "label": "每班人数上限", "value": 45, "unit": "人/班", "status": "confirmed", "owner": "human", "locked": 1, "source_file": "京教建〔2018〕11号", "source_page": "P1", "source_quote": "完全中学每班不超过45名学生。"},
            {"slot_key": "site_area", "group_name": "用地与建筑", "label": "总用地面积", "value": 24000, "unit": "m²", "status": "confirmed", "owner": "human", "locked": 1, "source_file": "2018规(朝)测字0024号_测量成果.pdf", "source_page": "P1", "source_quote": "朝阳区将台乡1016-031地块，A331基础教育用地，2.4公顷(24000m²)。"},
            {"slot_key": "above_ground_area", "group_name": "用地与建筑", "label": "地上建筑面积", "value": 19200, "unit": "m²", "status": "confirmed", "owner": "human", "locked": 1, "source_file": "2018规(朝)测字0024号_测量成果.pdf", "source_page": "P2", "source_quote": "容积率≤0.8，地上最大计容建筑面积19200m²。"},
            {"slot_key": "underground_area", "group_name": "用地与建筑", "label": "地下建筑面积", "value": 8228, "unit": "m²", "status": "confirmed", "owner": "human", "locked": 1, "source_file": "方案设计总说明.pdf", "source_page": "P59", "source_quote": "地下建筑面积8228m²（含人防车库、风雨操场及设备机房）。"},
            {"slot_key": "building_height", "group_name": "用地与建筑", "label": "建筑控制高度", "value": 18, "unit": "m", "status": "confirmed", "owner": "human", "locked": 1, "source_file": "2018规(朝)测字0024号_测量成果.pdf", "source_page": "P2", "source_quote": "建筑控制高度≤18.0m（地上4层、地下1层）。"},
            {"slot_key": "eng_cost", "group_name": "投资与补助", "label": "工程费用", "value": 19669.96, "unit": "万元", "status": "conflict", "owner": "ai", "locked": 0, "source_file": "投资估算初版.xlsx", "source_page": "P9", "source_quote": "工程费用19669.96万元（评审纪要拟调增至20491.64万元）。"},
            {"slot_key": "other_cost", "group_name": "投资与补助", "label": "工程建设其他费", "value": 1904.13, "unit": "万元", "status": "confirmed", "owner": "ai", "locked": 0, "source_file": "投资估算初版.xlsx", "source_page": "P9", "source_quote": "工程建设其他费1904.13万元。"},
            {"slot_key": "renewable_energy_cost", "group_name": "投资与补助", "label": "新能源建设投资", "value": 1280, "unit": "万元", "status": "confirmed", "owner": "ai", "locked": 0, "source_file": "方案设计总说明.pdf", "source_page": "P104", "source_quote": "地源热泵（180孔×150m）及空气源热泵复合新能源系统建设投资1280万元。"},
            {"slot_key": "duration_months", "group_name": "地勘与专项", "label": "建设工期", "value": 23, "unit": "个月", "status": "conflict", "owner": "ai", "locked": 0, "source_file": "项目建设需求书_v1.pdf", "source_page": "P9", "source_quote": "初版建议总工期23个月（评审纪要调整为28个月）。"},
            {"slot_key": "air_defense_parking", "group_name": "用地与建筑", "label": "人防停车位", "value": 43, "unit": "个", "status": "conflict", "owner": "ai", "locked": 0, "source_file": "人防测算初稿.pdf", "source_page": "P43", "source_quote": "按40m²/辆测算约43辆（评审纪要优化核定为45个）。"},
            {"slot_key": "hvac_load_kw", "group_name": "地勘与专项", "label": "暖通地源热泵负荷", "value": 502, "unit": "kW", "status": "confirmed", "owner": "ai", "locked": 0, "source_file": "暖通专业提资单_v2.docx", "source_page": "P106", "source_quote": "地源热泵机房冬季峰值配电负荷由414kW调增至502kW。"},
            {"slot_key": "geotech_bearing", "group_name": "地勘与专项", "label": "地基承载力特征值", "value": None, "unit": "kPa", "status": "missing", "owner": "ai", "locked": 0, "source_file": "缺失（待正式地勘报告）", "source_page": "", "source_quote": "4.2.4 标注“设计：地勘报告后替换”，目前尚未进场详勘。"},
        ],
        "files": [
            {"id": "f_plan", "folder_cat": "立项与规划批复", "filename": "2018规(朝)测字0024号_测量成果.pdf", "ext": ".pdf", "size_bytes": 428100, "page_count": 4, "status": "active", "note": "已应用 3 项指标"},
            {"id": "f_req1", "folder_cat": "方案设计提资", "filename": "项目建设需求书_v1.pdf", "ext": ".pdf", "size_bytes": 612400, "page_count": 12, "status": "active", "note": "已应用 2 项指标"},
            {"id": "f_minutes", "folder_cat": "专家评审纪要", "filename": "专家评审修订纪要-202511.pdf", "ext": ".pdf", "size_bytes": 384200, "page_count": 5, "status": "active", "note": "待确认差异 3 项"},
            {"id": "f_geo_miss", "folder_cat": "地勘与专项评估", "filename": "正式工程地质勘察报告（待补）", "ext": ".pdf", "size_bytes": 0, "page_count": 0, "status": "missing", "note": "缺失 · 影响 4.2.4 与 5.2.7.4"},
        ],
        "file_intake_diffs": [
            {"id": "diff_plan_1", "file_id": "f_plan", "slot_key": "site_area", "slot_label": "总用地面积", "old_val": "24000", "old_file": "2018规(朝)测字0024号_测量成果.pdf", "new_val": "24000", "unit": "m²", "page": "P1", "quote": "将台乡1016-031地块，A331基础教育用地，面积2.4公顷(24000m²)。", "diff_kind": "UNCHANGED", "decision": "keep"},
            {"id": "diff_min_1", "file_id": "f_minutes", "slot_key": "eng_cost", "slot_label": "工程费用", "old_val": "19669.96", "old_file": "投资估算初版.xlsx P9", "new_val": "20491.64", "unit": "万元", "page": "P2", "quote": "补计绿建三星增量、抗震阻尼器及地源热泵监测后，工程费用调增至20491.64万元。", "diff_kind": "CONFLICT", "decision": "pending"},
            {"id": "diff_min_2", "file_id": "f_minutes", "slot_key": "duration_months", "slot_label": "建设工期", "old_val": "23", "old_file": "项目建设需求书_v1.pdf P9", "new_val": "28", "unit": "个月", "page": "P3", "quote": "考虑古树保护、文勘及寒暑假施工窗口，建设工期调整为28个月（2025年9月—2027年12月）。", "diff_kind": "CONFLICT", "decision": "pending"},
            {"id": "diff_min_3", "file_id": "f_minutes", "slot_key": "air_defense_parking", "slot_label": "人防停车位", "old_val": "43", "old_file": "人防测算初稿.pdf P43", "new_val": "45", "unit": "个", "page": "P3", "quote": "结合地下一层柱网优化，平战结合人防停车位最终核定为45个。", "diff_kind": "CONFLICT", "decision": "pending"},
        ],
        "blocks": [
            {
                "id": "blk_ch01_1", "chapter_id": "ch01", "seq": 1, "title": "1.1 项目概况与规模投资", "stage": "ready", "owner": "ai", "locked": 0,
                "html_content": "<p><strong>1.1 项目概况与规模投资：</strong>朝阳区将台乡亮马J新建学校项目（1016-031地块）总用地 <span class=\"slot-chip\" data-slot-key=\"site_area\">24,000 m²</span>，新建 <span class=\"slot-chip\" data-slot-key=\"class_count\">24 班</span> 完全中学（<span class=\"slot-chip\" data-slot-key=\"total_students\">1,080 人</span>），总建筑面积 <span class=\"slot-chip\" data-slot-key=\"total_area\">27,428 m²</span>（地上 <span class=\"slot-chip\" data-slot-key=\"above_ground_area\">19,200 m²</span>、地下 <span class=\"slot-chip\" data-slot-key=\"underground_area\">8,228 m²</span>），建设工期 <span class=\"slot-chip\" data-slot-key=\"duration_months\">23 个月</span>，估算总投资 <span class=\"slot-chip\" data-slot-key=\"total_investment\">22,652.79 万元</span>。<span class=\"cite-pill\" data-ref-id=\"304-2023\">发改投资规〔2023〕304号</span></p>",
                "raw_summary_html": "<p><strong>1.1 概况摘要：</strong>24班完全中学（1,080学位），总建面27,428m²，估算总投资22,652.79万元。</p>",
                "slot_keys": ["site_area", "class_count", "total_students", "total_area", "above_ground_area", "underground_area", "duration_months", "total_investment"],
                "ref_ids": ["304-2023", "GB50099"],
            },
            {
                "id": "blk_ch01_2", "chapter_id": "ch01", "seq": 2, "title": "1.4 研究过程与指标总表", "stage": "ready", "owner": "ai", "locked": 0,
                "html_content": "<p><strong>1.4 研究过程与指标总表：</strong>针对2.4公顷紧凑用地采用“地上+地下”立体复合开发，容积率 <span class=\"slot-chip\" data-slot-key=\"far\">0.8</span>，地下一层配置平战结合人防车库（面积 <span class=\"slot-chip\" data-slot-key=\"civil_defense_area\">1,728 m²</span>，车位 <span class=\"slot-chip\" data-slot-key=\"air_defense_parking\">43 个</span>）与半地下风雨操场。</p>",
                "raw_summary_html": "<p><strong>1.4 摘要：</strong>地上地下复合开发，容积率0.8，人防1,728m²。</p>",
                "slot_keys": ["far", "civil_defense_area", "air_defense_parking"],
                "ref_ids": ["304-2023", "RF-106"],
            },
            {
                "id": "blk_ch02_1", "chapter_id": "ch02", "seq": 1, "title": "2.1 项目建设背景与必要性", "stage": "ready", "owner": "ai", "locked": 0,
                "html_content": "<p><strong>2.1–2.3 建设背景与必要性：</strong>2024年朝阳区初三毕业生1.18万人，中考外流率40.08%，五环内将台片区优质高中学位缺口突出；引入清华附中建设 <span class=\"slot-chip\" data-slot-key=\"class_count\">24 班</span> 完全中学（<span class=\"slot-chip\" data-slot-key=\"total_students\">1,080 人</span>），契合首都教育强国与朝阳区产居融合发展规划。<span class=\"cite-pill\" data-ref-id=\"304-2023\">发改投资规〔2023〕304号</span></p>",
                "raw_summary_html": "<p><strong>2.1 摘要：</strong>缓解将台片区高中学位紧缺，引入清华附中优质教育资源。</p>",
                "slot_keys": ["class_count", "total_students"],
                "ref_ids": ["304-2023"],
            },
            {
                "id": "blk_ch03_1", "chapter_id": "ch03", "seq": 1, "title": "3.2 需求分析与产出方案", "stage": "ready", "owner": "ai", "locked": 0,
                "html_content": "<p><strong>3.2 需求与产出方案：</strong>项目周边1000m范围内25个居住区服务人口88,871人，无现状高中；新建 <span class=\"slot-chip\" data-slot-key=\"class_count\">24 班</span> 完全中学，提供 <span class=\"slot-chip\" data-slot-key=\"total_students\">1,080 人</span> 学位、教职工编制 <span class=\"slot-chip\" data-slot-key=\"staff_count\">84 人</span>，配建人防 <span class=\"slot-chip\" data-slot-key=\"civil_defense_area\">1,728 m²</span>（<span class=\"slot-chip\" data-slot-key=\"air_defense_parking\">43 个</span> 车位）。<span class=\"cite-pill\" data-ref-id=\"RF-106\">京人防发〔2020〕106号</span></p>",
                "raw_summary_html": "<p><strong>3.2 摘要：</strong>服务周边8.89万人，提供1,080个高初中学位与84名教职工编制。</p>",
                "slot_keys": ["class_count", "total_students", "staff_count", "civil_defense_area", "air_defense_parking"],
                "ref_ids": ["GB50099", "RF-106"],
            },
            {
                "id": "blk_ch04_1", "chapter_id": "ch04", "seq": 1, "title": "4.1.4 用地规模合理性", "stage": "ready", "owner": "ai", "locked": 0,
                "html_content": "<p><strong>4.1.4 用地规模合理性：</strong>规划总用地 <span class=\"slot-chip\" data-slot-key=\"site_area\">24,000 m²</span>（生均用地 <span class=\"slot-chip\" data-slot-key=\"land_per_student\">22.22 m²/人</span>，生均地上建面 <span class=\"slot-chip\" data-slot-key=\"area_per_student\">17.78 m²/人</span>），通过地下 <span class=\"slot-chip\" data-slot-key=\"underground_area\">8,228 m²</span> 复合利用弥补紧凑用地缺口。<span class=\"cite-pill\" data-ref-id=\"GB50099\">GB 50099-2011 §4.2.3</span></p>",
                "raw_summary_html": "<p><strong>4.1.4 摘要：</strong>总用地24,000m²，生均22.22m²/人，地下空间立体集约利用。</p>",
                "slot_keys": ["site_area", "land_per_student", "area_per_student", "underground_area"],
                "ref_ids": ["GB50099"],
            },
            {
                "id": "blk_ch04_2", "chapter_id": "ch04", "seq": 2, "title": "4.2.4 工程地质条件（待补地勘留白）", "stage": "pending", "owner": "ai", "locked": 0,
                "html_content": "<p><strong>4.2.4 工程地质条件（资料不足 · 待补留白）：</strong>当前尚未取得《正式工程地质勘察报告》，地基承载力特征值 <span class=\"slot-chip\" data-slot-key=\"geotech_bearing\">待补充 (kPa)</span> 资料不足，暂不编造地基承载力与地下水埋深结论，待补传正式地勘报告后一键扩写定稿。</p>",
                "raw_summary_html": "<p><strong>4.2.4 留白：</strong>缺正式工程地质勘察报告，地基承载力特征值待补充。</p>",
                "slot_keys": ["geotech_bearing"],
                "ref_ids": [],
                "blank_meta": {"missing_slot": "geotech_bearing", "required_file": "正式工程地质勘察报告.pdf", "impact_clauses": 2, "reason": "原稿标注待地勘报告后替换，防编造工程地质参数"},
            },
            {
                "id": "blk_ch05_1", "chapter_id": "ch05", "seq": 1, "title": "5.2.1 总体布局与高密度立体校园", "stage": "ready", "owner": "ai", "locked": 0,
                "html_content": "<p><strong>5.2.1 总体布局与“高密度立体校园”：</strong>本项目拟建 <span class=\"slot-chip\" data-slot-key=\"class_count\">24 班</span>（<span class=\"slot-chip\" data-slot-key=\"total_students\">1,080 人</span>）完全中学，总用地 <span class=\"slot-chip\" data-slot-key=\"site_area\">24,000 m²</span>，总建筑面积 <span class=\"slot-chip\" data-slot-key=\"total_area\">27,428 m²</span>（地上 <span class=\"slot-chip\" data-slot-key=\"above_ground_area\">19,200 m²</span>、地下 <span class=\"slot-chip\" data-slot-key=\"underground_area\">8,228 m²</span>）。教学楼与实验楼均为地上4层、地下1层（总高17.9m ≤ <span class=\"slot-chip\" data-slot-key=\"building_height\">18 m</span>），完全满足 <span class=\"cite-pill\" data-ref-id=\"GB50099\">GB 50099-2011 §4.3.2</span> 中学主要教学用房不应设在五层以上规定。</p>",
                "raw_summary_html": "<p><strong>5.2.1 摘要：</strong>24班完全中学，地上4层总高17.9m≤18m，满足GB 50099-2011 §4.3.2。</p>",
                "slot_keys": ["class_count", "total_students", "site_area", "total_area", "above_ground_area", "underground_area", "building_height"],
                "ref_ids": ["GB50099"],
            },
            {
                "id": "blk_ch05_2", "chapter_id": "ch05", "seq": 2, "title": "5.2.2 空间组织与清华文脉（人工润色锁定）", "stage": "ready", "owner": "human", "locked": 1,
                "html_content": "<p><strong>5.2.2 空间组织与清华文脉：</strong>面向 <span class=\"slot-chip\" data-slot-key=\"class_count\">24 班</span> 办学规模与地上 <span class=\"slot-chip\" data-slot-key=\"above_ground_area\">19,200 m²</span> 集约指标，采用“向地下要空间、向空中要绿化”的立体校园理念：北侧静区布置1#实验楼与2#教学楼并通过连廊构成教学综合体；南侧动区将风雨操场置入半地下、屋面叠加田径场；西侧围绕两棵260年清代古树打造“杏坛”文化展示区，延续清华红砖折板立面语言。</p>",
                "raw_summary_html": "<p><strong>5.2.2 摘要（🔒 人工已锁定）：</strong>北静南动立体校园，保护260年清代古树，延续清华红砖文脉。</p>",
                "slot_keys": ["class_count", "above_ground_area"],
                "ref_ids": ["GB50099"],
            },
            {
                "id": "blk_ch05_3", "chapter_id": "ch05", "seq": 3, "title": "5.2.4 结构抗震减震与绿建三星", "stage": "ready", "owner": "ai", "locked": 0,
                "html_content": "<p><strong>5.2.4 结构抗震减震与绿建三星：</strong>抗震设防8度，依据 <span class=\"cite-pill\" data-ref-id=\"GWY-744\">国务院令第744号 第16条</span> 与 <span class=\"cite-pill\" data-ref-id=\"GB55002\">GB 55002-2021</span> 采用金属剪切型阻尼器与屈曲约束支撑；单体预制装配率≥40% <span class=\"cite-pill\" data-ref-id=\"BJ-16\">京政办发〔2022〕16号</span>；全校执行绿色建筑三星标准 <span class=\"cite-pill\" data-ref-id=\"BJ-GREEN\">北京市建筑绿色发展条例</span>（外墙A级保温，绿色建材≥70%）。</p>",
                "raw_summary_html": "<p><strong>5.2.4 摘要：</strong>8度抗震减震（阻尼器+BRB），预制率≥40%，绿建三星（绿色建材≥70%）。</p>",
                "slot_keys": [],
                "ref_ids": ["GWY-744", "GB55002", "BJ-16", "BJ-GREEN"],
            },
            {
                "id": "blk_ch05_4", "chapter_id": "ch05", "seq": 4, "title": "5.2.5–5.2.7 给排水海绵与复合新能源", "stage": "ready", "owner": "ai", "locked": 0,
                "html_content": "<p><strong>5.2.5–5.2.7 给排水海绵与复合新能源：</strong>给排水系统按 <span class=\"cite-pill\" data-ref-id=\"GB55020\">GB 55020-2021</span> 全面配置一级节水器具，地下设612m³消防水池 <span class=\"cite-pill\" data-ref-id=\"GB55037\">GB 55037-2022</span> 及两座雨水调蓄池（360m³+485m³），年径流控制率达85% <span class=\"cite-pill\" data-ref-id=\"DB11-685\">DB11/685-2021 §4.2.3</span>；冷热源采用“2台地源热泵（180孔×150m）+3台空气源热泵”复合系统（冬季配电负荷 <span class=\"slot-chip\" data-slot-key=\"hvac_load_kw\">502 kW</span>），可再生能源供热装机占比100%，满足 <span class=\"cite-pill\" data-ref-id=\"BJ-1309\">京发改〔2023〕1309号</span> 30%市级资金补助条件（可申报补助约 <span class=\"slot-chip\" data-slot-key=\"renewable_subsidy\">384 万元</span>）。</p>",
                "raw_summary_html": "<p><strong>5.2.5–5.2.7 摘要：</strong>海绵年径流控制85%；100%可再生能源地源+空气源热泵，符合30%补助条件。</p>",
                "slot_keys": ["hvac_load_kw", "renewable_subsidy"],
                "ref_ids": ["GB55020", "GB55037", "DB11-685", "BJ-1309"],
            },
            {
                "id": "blk_ch05_5", "chapter_id": "ch05", "seq": 5, "title": "5.2.7.4 岩土热响应与地基校核（待补留白）", "stage": "pending", "owner": "ai", "locked": 0,
                "html_content": "<p><strong>5.2.7.4 岩土热响应与地基承载力校核（资料不足 · 待补留白）：</strong>当前地基承载力特征值 <span class=\"slot-chip\" data-slot-key=\"geotech_bearing\">待补充 (kPa)</span> 及岩土热响应测试报告资料不足，暂不编造静热储量与最终孔深结论，待补传地勘报告后解锁扩写。</p>",
                "raw_summary_html": "<p><strong>5.2.7.4 留白：</strong>待补正式地勘与岩土热响应测试。</p>",
                "slot_keys": ["geotech_bearing"],
                "ref_ids": ["BJ-1309"],
                "blank_meta": {"missing_slot": "geotech_bearing", "required_file": "正式工程地质勘察报告及岩土热响应测试.pdf", "impact_clauses": 1, "reason": "缺失地基承载力与岩土热物性参数"},
            },
            {
                "id": "blk_ch06_1", "chapter_id": "ch06", "seq": 1, "title": "6.1 运营组织与安全保障", "stage": "ready", "owner": "ai", "locked": 0,
                "html_content": "<p><strong>6.1–6.3 运营与安全保障：</strong>由清华附中会同朝阳区教委自主运营，核定教职工编制 <span class=\"slot-chip\" data-slot-key=\"staff_count\">84 人</span>；地下设612m³消防水池与七氟丙烷气体灭火系统。<span class=\"cite-pill\" data-ref-id=\"GB55037\">GB 55037-2022</span></p>",
                "raw_summary_html": "<p><strong>6.1 摘要：</strong>清华附中与区教委协同运营，定员84人。</p>",
                "slot_keys": ["staff_count"],
                "ref_ids": ["GB55037"],
            },
            {
                "id": "blk_ch07_1", "chapter_id": "ch07", "seq": 1, "title": "7.1 投资估算与资金筹措", "stage": "ready", "owner": "ai", "locked": 0,
                "html_content": "<p><strong>7.1 投资估算与资金筹措：</strong>项目估算总投资 <span class=\"slot-chip\" data-slot-key=\"total_investment\">22,652.79 万元</span>，其中工程费用 <span class=\"slot-chip\" data-slot-key=\"eng_cost\">19,669.96 万元</span>、工程建设其他费 <span class=\"slot-chip\" data-slot-key=\"other_cost\">1,904.13 万元</span>、基本预备费（5%）<span class=\"slot-chip\" data-slot-key=\"contingency_cost\">1,078.7 万元</span>。资金由市区财政统筹安排，并可依据 <span class=\"cite-pill\" data-ref-id=\"BJ-1309\">京发改〔2023〕1309号</span> 申报新能源供热30%市级专项补助约 <span class=\"slot-chip\" data-slot-key=\"renewable_subsidy\">384 万元</span>。</p>",
                "raw_summary_html": "<p><strong>7.1 摘要：</strong>总投资22,652.79万元（5%预备费零误差），可申报新能源30%补助约384万元。</p>",
                "slot_keys": ["total_investment", "eng_cost", "other_cost", "contingency_cost", "renewable_subsidy"],
                "ref_ids": ["BJ-1309", "304-2023"],
            },
            {
                "id": "blk_ch08_1", "chapter_id": "ch08", "seq": 1, "title": "8.1 绿色建筑能耗与环境影响分析", "stage": "ready", "owner": "ai", "locked": 0,
                "html_content": "<p><strong>8.1–8.3 绿建能耗与环境影响：</strong>全面执行绿色建筑三星标准 <span class=\"cite-pill\" data-ref-id=\"BJ-GREEN\">北京市建筑绿色发展条例</span>，年电耗153.58万kWh，综合能耗188.75 tce，海绵城市年径流控制率85% <span class=\"cite-pill\" data-ref-id=\"DB11-685\">DB11/685-2021</span>。</p>",
                "raw_summary_html": "<p><strong>8.1 摘要：</strong>绿建三星，综合能耗188.75 tce，年径流控制率85%。</p>",
                "slot_keys": [],
                "ref_ids": ["BJ-GREEN", "DB11-685"],
            },
            {
                "id": "blk_ch09_1", "chapter_id": "ch09", "seq": 1, "title": "9.1 项目主要风险与防控措施", "stage": "ready", "owner": "ai", "locked": 0,
                "html_content": "<p><strong>9.1–9.4 风险管控方案：</strong>针对总投资 <span class=\"slot-chip\" data-slot-key=\"total_investment\">22,652.79 万元</span> 与建设工期 <span class=\"slot-chip\" data-slot-key=\"duration_months\">23 个月</span>，实行限额设计控造价（设计阶段占比85%），前置推进260年古树保护评审与古庙遗址文勘手续。<span class=\"cite-pill\" data-ref-id=\"304-2023\">发改投资规〔2023〕304号</span></p>",
                "raw_summary_html": "<p><strong>9.1 摘要：</strong>限额设计控投资，前置古树与文勘审批。</p>",
                "slot_keys": ["total_investment", "duration_months"],
                "ref_ids": ["304-2023"],
            },
            {
                "id": "blk_ch10_1", "chapter_id": "ch10", "seq": 1, "title": "10.1 研究结论与报批建议", "stage": "ready", "owner": "ai", "locked": 0,
                "html_content": "<p><strong>10.1–10.2 研究结论与建议：</strong>朝阳区将台乡亮马J新建学校项目（<span class=\"slot-chip\" data-slot-key=\"class_count\">24 班</span> / <span class=\"slot-chip\" data-slot-key=\"total_area\">27,428 m²</span> / 总投资 <span class=\"slot-chip\" data-slot-key=\"total_investment\">22,652.79 万元</span>）建设必要、方案合理、财务可行；建议尽快完成正式工程地质勘察与岩土热响应测试，推动下阶段立项报批。<span class=\"cite-pill\" data-ref-id=\"304-2023\">发改投资规〔2023〕304号</span></p>",
                "raw_summary_html": "<p><strong>10.1 摘要：</strong>项目必要且可行，建议尽快补齐正式地勘与热响应测试。</p>",
                "slot_keys": ["class_count", "total_area", "total_investment"],
                "ref_ids": ["304-2023"],
            },
        ],
        "interface_contracts": [
            {
                "id": "ifc_hvac_elec_1",
                "from_discipline": "暖通专业",
                "from_chapter": "ch05",
                "to_discipline": "电气专业",
                "to_chapter": "ch05",
                "param_key": "hvac_load_kw",
                "old_val": "414 kW",
                "new_val": "502 kW",
                "impact_note": "5.2.7 暖通地源热泵机房冬季配电负荷由 414kW 调增至 502kW（+88kW），待 5.2.8 电气专业复核 4000kVA 变压器余量并签认。",
                "status": "pending",
            }
        ],
    }


SCHEMA_VERSION_META = 2
SCHEMA_VERSION_PROJECT = 3

SECURITY_MODES: Tuple[str, ...] = ("cloud_sanitized", "private_vpc", "air_gapped")
SECURITY_MODE_LEVEL: Dict[str, int] = {
    "cloud_sanitized": 0,
    "private_vpc": 1,
    "air_gapped": 2,
}


class VersionConflictError(Exception):
    """Raised when optimistic lock base_version does not match current DB version."""

    def __init__(
        self,
        entity_type: str,
        entity_id: str,
        base_version: int,
        current_version: int,
        server_record: Dict[str, Any],
    ):
        super().__init__(
            f"Version conflict on {entity_type} '{entity_id}': expected v{base_version}, current v{current_version}"
        )
        self.entity_type = entity_type
        self.entity_id = entity_id
        self.base_version = int(base_version)
        self.current_version = int(current_version)
        self.server_record = server_record


class SecurityFloorViolationError(ValueError):
    """Raised when attempting to set a project security_mode weaker than system floor."""

    def __init__(self, requested_mode: str, system_floor: str):
        super().__init__(
            f"安全模式 '{requested_mode}' 低于系统安全地板 '{system_floor}'，不允许降级"
        )
        self.requested_mode = requested_mode
        self.system_floor = system_floor


def normalize_security_mode(mode: Any) -> str:
    val = str(mode or "").strip().lower()
    if val not in SECURITY_MODE_LEVEL:
        raise ValueError(f"Unsupported security_mode: {mode!r} (expected one of {', '.join(SECURITY_MODES)})")
    return val


def resolve_effective_security_mode(system_mode: str, project_mode: Optional[str] = None) -> str:
    sys_m = str(system_mode or "cloud_sanitized").strip().lower()
    if sys_m not in SECURITY_MODE_LEVEL:
        sys_m = "cloud_sanitized"
    proj_m = str(project_mode or "cloud_sanitized").strip().lower()
    if proj_m not in SECURITY_MODE_LEVEL:
        proj_m = "cloud_sanitized"
    return proj_m if SECURITY_MODE_LEVEL[proj_m] >= SECURITY_MODE_LEVEL[sys_m] else sys_m


_META_TABLES_DDL: Tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS projects (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        pack_id TEXT NOT NULL DEFAULT 'edu-school',
        location TEXT DEFAULT '北京市朝阳区',
        stage_summary TEXT DEFAULT '',
        export_settings_json TEXT DEFAULT '{}',
        security_mode TEXT NOT NULL DEFAULT 'cloud_sanitized',
        pack_version TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        is_demo INTEGER NOT NULL DEFAULT 0
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS system_settings (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS outbound_audit_logs (
        id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL DEFAULT '',
        security_mode TEXT NOT NULL,
        channel TEXT NOT NULL,
        blocked INTEGER NOT NULL DEFAULT 0,
        raw_query_hash TEXT NOT NULL,
        sanitized_query TEXT NOT NULL DEFAULT '',
        redacted_entities_json TEXT NOT NULL DEFAULT '[]',
        stripped_count INTEGER NOT NULL DEFAULT 0,
        reason TEXT NOT NULL DEFAULT '',
        actor TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS norm_watch_status (
        norm_id TEXT PRIMARY KEY,
        pack_id TEXT NOT NULL DEFAULT '',
        code TEXT NOT NULL,
        title TEXT NOT NULL DEFAULT '',
        volatility TEXT NOT NULL DEFAULT 'hard',
        status TEXT NOT NULL DEFAULT 'in_use_unverified',
        superseded_by TEXT NOT NULL DEFAULT '',
        verified_at TEXT NOT NULL DEFAULT '',
        verified_source TEXT NOT NULL DEFAULT '',
        staleness_days INTEGER NOT NULL DEFAULT 90,
        last_checked_at TEXT NOT NULL DEFAULT ''
    )
    """,
)

_META_ALTER_COLUMNS: Tuple[Tuple[str, str, str], ...] = (
    ("projects", "export_settings_json", "TEXT DEFAULT '{}'"),
    ("projects", "security_mode", "TEXT NOT NULL DEFAULT 'cloud_sanitized'"),
    ("projects", "pack_version", "TEXT NOT NULL DEFAULT ''"),
    ("outbound_audit_logs", "stripped_count", "INTEGER NOT NULL DEFAULT 0"),
    ("outbound_audit_logs", "reason", "TEXT NOT NULL DEFAULT ''"),
)

_META_INDEXES_DDL: Tuple[str, ...] = (
    "CREATE INDEX IF NOT EXISTS idx_audit_proj_time ON outbound_audit_logs(project_id, created_at)",
)

_PROJECT_TABLES_DDL: Tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS project_files (
        id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL,
        folder_cat TEXT NOT NULL DEFAULT '方案设计提资',
        filename TEXT NOT NULL,
        stored_path TEXT DEFAULT '',
        ext TEXT DEFAULT '',
        size_bytes INTEGER DEFAULT 0,
        page_count INTEGER DEFAULT 0,
        sha256 TEXT DEFAULT '',
        status TEXT NOT NULL DEFAULT 'active',
        note TEXT DEFAULT '',
        uploaded_at TEXT NOT NULL,
        extracted_text_json TEXT DEFAULT '[]',
        target_scope_json TEXT DEFAULT '{"mode":"all","chapters":[],"subsections":[]}'
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS file_intake_diffs (
        id TEXT PRIMARY KEY,
        file_id TEXT NOT NULL,
        slot_key TEXT NOT NULL,
        slot_label TEXT NOT NULL,
        old_val TEXT,
        old_file TEXT DEFAULT '',
        new_val TEXT,
        unit TEXT DEFAULT '',
        page TEXT DEFAULT '',
        quote TEXT DEFAULT '',
        diff_kind TEXT NOT NULL DEFAULT 'CONFLICT',
        decision TEXT NOT NULL DEFAULT 'pending',
        decided_at TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS project_slots (
        slot_key TEXT PRIMARY KEY,
        group_name TEXT NOT NULL DEFAULT '基础参数',
        label TEXT NOT NULL,
        value TEXT,
        num_value REAL,
        unit TEXT DEFAULT '',
        status TEXT NOT NULL DEFAULT 'missing',
        owner TEXT NOT NULL DEFAULT 'ai',
        locked INTEGER NOT NULL DEFAULT 0,
        source_file TEXT DEFAULT '',
        source_page TEXT DEFAULT '',
        source_quote TEXT DEFAULT '',
        formula TEXT DEFAULT '',
        version INTEGER NOT NULL DEFAULT 1,
        value_type TEXT NOT NULL DEFAULT 'number',
        meta_json TEXT NOT NULL DEFAULT '{}',
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS document_blocks (
        id TEXT PRIMARY KEY,
        chapter_id TEXT NOT NULL,
        seq INTEGER NOT NULL DEFAULT 1,
        title TEXT NOT NULL,
        stage TEXT NOT NULL DEFAULT 'pending',
        owner TEXT NOT NULL DEFAULT 'ai',
        locked INTEGER NOT NULL DEFAULT 0,
        locked_at TEXT DEFAULT '',
        locked_by TEXT DEFAULT '',
        lock_reason TEXT DEFAULT '',
        html_content TEXT NOT NULL DEFAULT '',
        ai_baseline_html TEXT DEFAULT '',
        raw_summary_html TEXT DEFAULT '',
        is_collapsed INTEGER NOT NULL DEFAULT 0,
        slot_keys_json TEXT DEFAULT '[]',
        ref_ids_json TEXT DEFAULT '[]',
        blank_meta_json TEXT,
        verdict_json TEXT,
        suggestion_json TEXT,
        version INTEGER NOT NULL DEFAULT 1,
        claim_status TEXT NOT NULL DEFAULT 'clean',
        source_kind TEXT NOT NULL DEFAULT 'ai_reasoned',
        source_file_id TEXT DEFAULT '',
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS ref_sources (
        id TEXT PRIMARY KEY,
        ref_type TEXT NOT NULL DEFAULT 'standard',
        code TEXT NOT NULL,
        title TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'current',
        superseded_by TEXT DEFAULT '',
        publisher TEXT DEFAULT '',
        pub_date TEXT DEFAULT '',
        url TEXT DEFAULT '',
        adopted INTEGER NOT NULL DEFAULT 0,
        clauses_json TEXT DEFAULT '[]',
        summary TEXT DEFAULT '',
        full_text TEXT DEFAULT '',
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE VIRTUAL TABLE IF NOT EXISTS ref_sources_fts USING fts5(
        id UNINDEXED,
        code,
        title,
        summary,
        full_text,
        search_tokens
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS interface_contracts (
        id TEXT PRIMARY KEY,
        from_discipline TEXT NOT NULL,
        from_chapter TEXT NOT NULL,
        to_discipline TEXT NOT NULL,
        to_chapter TEXT NOT NULL,
        param_key TEXT NOT NULL,
        old_val TEXT DEFAULT '',
        new_val TEXT DEFAULT '',
        impact_note TEXT DEFAULT '',
        status TEXT NOT NULL DEFAULT 'pending',
        signed_by TEXT DEFAULT '',
        signed_at TEXT DEFAULT '',
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS review_rubrics (
        id TEXT PRIMARY KEY,
        category TEXT NOT NULL DEFAULT '专家审校',
        question TEXT NOT NULL,
        scope_chapters TEXT DEFAULT 'all',
        status TEXT NOT NULL DEFAULT 'pending',
        finding_detail TEXT DEFAULT '',
        suggested_patch_block_id TEXT DEFAULT '',
        suggested_patch_html TEXT DEFAULT '',
        is_team_pinned INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS lint_findings (
        id TEXT PRIMARY KEY,
        rule_id TEXT NOT NULL,
        severity TEXT NOT NULL DEFAULT 'error',
        chapter_id TEXT DEFAULT '',
        block_id TEXT DEFAULT '',
        title TEXT NOT NULL,
        detail TEXT DEFAULT '',
        matched_text TEXT DEFAULT '',
        fix_action TEXT DEFAULT '',
        auto_fixable INTEGER NOT NULL DEFAULT 0,
        status TEXT NOT NULL DEFAULT 'open',
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS wave_jobs (
        id TEXT PRIMARY KEY,
        status TEXT NOT NULL DEFAULT 'idle',
        current_wave INTEGER NOT NULL DEFAULT 0,
        chapters_json TEXT DEFAULT '[]',
        logs_json TEXT DEFAULT '[]',
        started_at TEXT,
        finished_at TEXT,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS decisions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        action TEXT NOT NULL,
        entity_type TEXT DEFAULT '',
        entity_id TEXT DEFAULT '',
        detail_json TEXT DEFAULT '{}',
        actor TEXT DEFAULT 'human',
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS chat_messages (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        role TEXT NOT NULL,
        content TEXT NOT NULL,
        chapter_id TEXT DEFAULT '',
        block_id TEXT DEFAULT '',
        meta_json TEXT DEFAULT '{}',
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS blind_reviews (
        id TEXT PRIMARY KEY,
        chapter_id TEXT DEFAULT '',
        model TEXT DEFAULT 'deepseek-reasoner',
        summary TEXT DEFAULT '',
        items_json TEXT DEFAULT '[]',
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS project_snapshots (
        id TEXT PRIMARY KEY,
        label TEXT NOT NULL,
        trigger_type TEXT NOT NULL DEFAULT 'manual',
        summary_json TEXT DEFAULT '{}',
        payload_json TEXT NOT NULL,
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS block_lock_logs (
        id TEXT PRIMARY KEY,
        block_id TEXT NOT NULL,
        chapter_id TEXT NOT NULL,
        block_title TEXT DEFAULT '',
        action TEXT NOT NULL,
        actor TEXT DEFAULT 'human',
        reason TEXT DEFAULT '',
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS project_schemes (
        id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL,
        name TEXT NOT NULL,
        description TEXT DEFAULT '',
        overrides_json TEXT NOT NULL DEFAULT '{}',
        is_recommended INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS imported_docx_comments (
        id TEXT PRIMARY KEY,
        filename TEXT NOT NULL,
        author TEXT NOT NULL DEFAULT '',
        chapter_id TEXT NOT NULL DEFAULT '',
        block_id TEXT NOT NULL DEFAULT '',
        block_title TEXT NOT NULL DEFAULT '',
        target_excerpt TEXT NOT NULL DEFAULT '',
        comment_text TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'pending',
        suggestion_id TEXT NOT NULL DEFAULT '',
        ai_fallback_reason TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS block_discussions (
        id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL DEFAULT '',
        chapter_id TEXT NOT NULL DEFAULT '',
        block_id TEXT NOT NULL DEFAULT '',
        anchor_text TEXT NOT NULL DEFAULT '',
        resolved INTEGER NOT NULL DEFAULT 0,
        comments_json TEXT NOT NULL DEFAULT '[]',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS semantic_table_rows (
        table_name TEXT NOT NULL,
        row_pk TEXT NOT NULL,
        seq INTEGER NOT NULL DEFAULT 0,
        row_json TEXT NOT NULL DEFAULT '{}',
        formulas_json TEXT NOT NULL DEFAULT '{}',
        source_ref TEXT NOT NULL DEFAULT '',
        is_subtotal INTEGER NOT NULL DEFAULT 0,
        version INTEGER NOT NULL DEFAULT 1,
        updated_at TEXT NOT NULL,
        PRIMARY KEY (table_name, row_pk)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS claim_bindings (
        id TEXT PRIMARY KEY,
        block_id TEXT NOT NULL,
        chapter_id TEXT NOT NULL,
        assertion_ids_json TEXT NOT NULL DEFAULT '[]',
        watched_keys_json TEXT NOT NULL DEFAULT '[]',
        status TEXT NOT NULL DEFAULT 'clean',
        last_eval_json TEXT NOT NULL DEFAULT '{}',
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS assertion_states (
        assertion_id TEXT PRIMARY KEY,
        expr TEXT NOT NULL,
        severity TEXT NOT NULL DEFAULT 'error',
        std_ref TEXT NOT NULL DEFAULT '',
        passed INTEGER,
        message TEXT NOT NULL DEFAULT '',
        details_json TEXT NOT NULL DEFAULT '{}',
        evaluated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS requirements (
        id TEXT PRIMARY KEY,
        source_type TEXT NOT NULL DEFAULT 'docx_comment',
        source_ref TEXT NOT NULL DEFAULT '',
        author TEXT NOT NULL DEFAULT '',
        chapter_id TEXT NOT NULL DEFAULT '',
        block_id TEXT NOT NULL DEFAULT '',
        content TEXT NOT NULL,
        priority TEXT NOT NULL DEFAULT 'normal',
        status TEXT NOT NULL DEFAULT 'open',
        resolution_note TEXT NOT NULL DEFAULT '',
        linked_suggestion_id TEXT NOT NULL DEFAULT '',
        version INTEGER NOT NULL DEFAULT 1,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS unmapped_notes (
        id TEXT PRIMARY KEY,
        source_file TEXT NOT NULL DEFAULT '',
        source_page TEXT NOT NULL DEFAULT '',
        chapter_id TEXT NOT NULL DEFAULT '',
        block_id TEXT NOT NULL DEFAULT '',
        summary TEXT NOT NULL,
        raw_quote TEXT NOT NULL DEFAULT '',
        tags_json TEXT NOT NULL DEFAULT '[]',
        promote_candidate INTEGER NOT NULL DEFAULT 0,
        status TEXT NOT NULL DEFAULT 'active',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS export_snapshots (
        export_id TEXT PRIMARY KEY,
        export_mode TEXT NOT NULL DEFAULT 'clean',
        state_snapshot_id TEXT NOT NULL DEFAULT '',
        filename TEXT NOT NULL DEFAULT '',
        blocks_json TEXT NOT NULL DEFAULT '[]',
        tables_json TEXT NOT NULL DEFAULT '[]',
        slots_digest_json TEXT NOT NULL DEFAULT '{}',
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS soft_locks (
        block_id TEXT PRIMARY KEY,
        chapter_id TEXT NOT NULL DEFAULT '',
        holder_id TEXT NOT NULL,
        holder_name TEXT NOT NULL DEFAULT '',
        acquired_at TEXT NOT NULL,
        expires_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS argument_spines (
        id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL DEFAULT '',
        pack_id TEXT NOT NULL DEFAULT '',
        version INTEGER NOT NULL DEFAULT 1,
        model TEXT NOT NULL DEFAULT '',
        spine_json TEXT NOT NULL DEFAULT '{}',
        takeaways_json TEXT NOT NULL DEFAULT '{}',
        input_hash TEXT NOT NULL DEFAULT '',
        source_slots_hash TEXT NOT NULL DEFAULT '',
        edited_by TEXT NOT NULL DEFAULT 'ai',
        status TEXT NOT NULL DEFAULT 'draft',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS excel_header_mappings (
        header_fingerprint TEXT PRIMARY KEY,
        table_name TEXT NOT NULL,
        mapping_json TEXT NOT NULL,
        confirmed_by TEXT NOT NULL DEFAULT 'auto',
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS media_assets (
        id TEXT PRIMARY KEY,
        source_file_id TEXT DEFAULT '',
        asset_kind TEXT NOT NULL DEFAULT 'drawing',
        fig_no TEXT DEFAULT '',
        caption TEXT DEFAULT '',
        target_chapter TEXT DEFAULT 'ch05',
        mime_type TEXT NOT NULL DEFAULT 'image/png',
        rel_path TEXT NOT NULL,
        width INTEGER NOT NULL DEFAULT 0,
        height INTEGER NOT NULL DEFAULT 0,
        size_bytes INTEGER NOT NULL DEFAULT 0,
        sha256 TEXT DEFAULT '',
        created_at TEXT NOT NULL
    )
    """,
)

_PROJECT_ALTER_COLUMNS: Tuple[Tuple[str, str, str], ...] = (
    ("project_files", "target_scope_json", """TEXT DEFAULT '{"mode":"all","chapters":[],"subsections":[]}'"""),
    ("project_slots", "version", "INTEGER NOT NULL DEFAULT 1"),
    ("project_slots", "value_type", "TEXT NOT NULL DEFAULT 'number'"),
    ("project_slots", "meta_json", "TEXT NOT NULL DEFAULT '{}'"),
    ("document_blocks", "ai_baseline_html", "TEXT DEFAULT ''"),
    ("document_blocks", "locked_at", "TEXT DEFAULT ''"),
    ("document_blocks", "locked_by", "TEXT DEFAULT ''"),
    ("document_blocks", "lock_reason", "TEXT DEFAULT ''"),
    ("document_blocks", "version", "INTEGER NOT NULL DEFAULT 1"),
    ("document_blocks", "claim_status", "TEXT NOT NULL DEFAULT 'clean'"),
    ("document_blocks", "source_kind", "TEXT NOT NULL DEFAULT 'ai_reasoned'"),
    ("document_blocks", "source_file_id", "TEXT DEFAULT ''"),
)

_PROJECT_INDEXES_DDL: Tuple[str, ...] = (
    "CREATE INDEX IF NOT EXISTS idx_blocks_ch_seq ON document_blocks(chapter_id, seq)",
    "CREATE INDEX IF NOT EXISTS idx_diffs_file_decision ON file_intake_diffs(file_id, decision)",
    "CREATE INDEX IF NOT EXISTS idx_lint_ch_status ON lint_findings(chapter_id, status, severity)",
    "CREATE INDEX IF NOT EXISTS idx_ifc_status ON interface_contracts(status, to_chapter)",
    "CREATE INDEX IF NOT EXISTS idx_claim_blk_status ON claim_bindings(block_id, status)",
    "CREATE INDEX IF NOT EXISTS idx_req_ch_status ON requirements(chapter_id, status)",
    "CREATE INDEX IF NOT EXISTS idx_unmapped_ch ON unmapped_notes(chapter_id, status)",
    "CREATE INDEX IF NOT EXISTS idx_softlocks_exp ON soft_locks(expires_at)",
    "CREATE INDEX IF NOT EXISTS idx_media_ch ON media_assets(target_chapter, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_media_sha ON media_assets(sha256)",
)


_PROCESS_DB_LOCKS: Dict[str, threading.RLock] = {}
_PROCESS_LOCKS_GUARD = threading.Lock()
_WAL_INITIALIZED: set = set()
_META_SCHEMA_MIGRATED: set = set()
_BLOCK_SCHEMA_MIGRATED: set = set()
_PACK_SLOTS_SYNCED: set = set()

_TEXT_SLOT_KEYS: Set[str] = {
    "project_unit_name",
    "project_unit_nature",
    "project_name",
    "location",
    "site_location",
    "school_type",
    "green_star",
    "seismic_category",
    "renewable_energy_type",
    "land_nature",
    "funding_source",
    "construction_nature",
    "hospital_level",
    "park_industry_type",
    "owner_unit",
    "design_unit",
    "remarks",
    "note",
}

DEFAULT_TARGET_SCOPE: Dict[str, Any] = {"mode": "all", "chapters": [], "subsections": []}

# Deterministic chapter -> bound slot keys map per industry pack (used by Upload target_scope filtering)
PACK_CHAPTER_SLOTS: Dict[str, Dict[str, List[str]]] = {
    "edu-school": {
        "ch01": ["project_unit_name", "project_unit_nature", "class_count", "students_per_class", "total_students", "site_area", "total_area", "total_investment", "duration_months"],
        "ch02": ["class_count", "students_per_class", "total_students", "staff_count"],
        "ch03": ["class_count", "students_per_class", "primary_classes", "middle_classes", "total_students", "staff_count", "above_ground_area", "underground_area", "total_area", "land_per_student", "area_per_student", "civil_defense_area", "air_defense_area"],
        "ch04": ["site_area", "far", "building_density", "green_rate", "geotech_bearing", "soil_bearing_capacity", "seismic_intensity", "seismic_category", "building_height"],
        "ch05": ["above_ground_area", "underground_area", "total_area", "building_floors", "building_height", "building_density", "green_rate", "far", "civil_defense_area", "air_defense_area", "air_defense_parking", "parking_spaces", "hvac_load_kw", "seismic_intensity", "seismic_category", "green_star", "duration_months", "construction_period_months"],
        "ch06": ["staff_count", "total_students", "duration_months"],
        "ch07": ["eng_cost", "construction_cost", "other_cost", "contingency_cost", "total_investment", "renewable_energy_cost", "renewable_subsidy"],
        "ch08": ["green_star", "green_rate", "renewable_energy_cost", "renewable_subsidy", "hvac_load_kw"],
        "ch09": ["geotech_bearing", "seismic_intensity", "duration_months", "total_investment"],
        "ch10": ["class_count", "total_students", "site_area", "total_area", "total_investment", "duration_months"],
    },
    "hospital": {
        "ch01": ["project_unit_name", "project_unit_nature", "bed_count", "outpatient_daily", "site_area", "total_area", "total_investment", "duration_months"],
        "ch02": ["bed_count", "outpatient_daily"],
        "ch03": ["bed_count", "outpatient_daily", "above_ground_area", "underground_area", "total_area", "area_per_bed", "civil_defense_area"],
        "ch04": ["site_area", "far", "building_density", "green_rate", "geotech_bearing", "seismic_intensity", "seismic_category", "building_height"],
        "ch05": ["above_ground_area", "underground_area", "total_area", "building_floors", "building_height", "civil_defense_area", "parking_spaces", "seismic_intensity", "seismic_category", "green_star", "duration_months"],
        "ch06": ["bed_count", "outpatient_daily", "annual_medical_revenue", "annual_operating_cost", "duration_months"],
        "ch07": ["eng_cost", "medical_equip_cost", "other_cost", "contingency_cost", "total_investment", "annual_medical_revenue", "annual_operating_cost"],
        "ch08": ["green_star", "green_rate", "outpatient_daily"],
        "ch09": ["geotech_bearing", "seismic_intensity", "duration_months", "total_investment"],
        "ch10": ["bed_count", "total_area", "total_investment", "duration_months"],
    },
    "industrial-park": {
        "ch01": ["project_unit_name", "project_unit_nature", "site_area_mu", "site_area", "total_area", "leasable_area", "total_investment", "dscr", "duration_months"],
        "ch02": ["site_area_mu", "leasable_area", "occupancy_rate_pct"],
        "ch03": ["site_area_mu", "site_area", "above_ground_area", "underground_area", "total_area", "factory_area", "rd_office_area", "support_area", "leasable_area", "admin_land_ratio_pct", "far"],
        "ch04": ["site_area_mu", "site_area", "admin_land_ratio_pct", "far", "building_density", "green_rate", "geotech_bearing", "seismic_intensity", "building_height"],
        "ch05": ["above_ground_area", "underground_area", "total_area", "factory_area", "rd_office_area", "support_area", "building_floors", "building_height", "parking_spaces", "seismic_intensity", "green_star", "duration_months"],
        "ch06": ["leasable_area", "occupancy_rate_pct", "annual_rent_revenue", "annual_service_revenue", "annual_operating_cost"],
        "ch07": ["eng_cost", "infra_cost", "other_cost", "contingency_cost", "total_investment", "investment_intensity", "special_bond_amount", "bond_interest_rate_pct", "bond_term_years", "annual_rent_revenue", "annual_service_revenue", "annual_operating_cost", "occupancy_rate_pct", "dscr"],
        "ch08": ["green_star", "green_rate", "investment_intensity"],
        "ch09": ["geotech_bearing", "occupancy_rate_pct", "dscr", "duration_months", "total_investment"],
        "ch10": ["site_area_mu", "total_area", "total_investment", "investment_intensity", "dscr", "duration_months"],
    },
}


def normalize_target_scope(raw: Any) -> Dict[str, Any]:
    """Normalize upload target_scope payload into {mode: 'all'|'scoped', chapters: [...], subsections: [...]}."""
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return {"mode": "all", "chapters": [], "subsections": []}
        try:
            raw = json.loads(s)
        except Exception:
            return {"mode": "all", "chapters": [], "subsections": []}
    if not isinstance(raw, dict):
        return {"mode": "all", "chapters": [], "subsections": []}
    chapters = [str(c).strip() for c in (raw.get("chapters") or []) if str(c).strip()]
    subsections = [str(s).strip() for s in (raw.get("subsections") or []) if str(s).strip()]
    mode = str(raw.get("mode") or ("scoped" if (chapters or subsections) else "all")).strip().lower()
    if mode not in {"all", "scoped"}:
        mode = "scoped" if (chapters or subsections) else "all"
    if mode == "scoped" and not chapters and not subsections:
        mode = "all"
    return {"mode": mode, "chapters": list(dict.fromkeys(chapters)), "subsections": list(dict.fromkeys(subsections))}


class WorkbenchDB:
    """Thread-safe SQLite manager for meta workbench.db and per-project 报告上下文.db."""

    def __init__(self, config: WorkbenchConfig):
        self.config = config
        self._rev_lock = threading.Lock()
        self._project_revs: Dict[str, int] = {}
        self._db_path_to_pid: Dict[str, str] = {}
        self.config.ensure_dirs()
        self._init_meta_db()

    def get_project_rev(self, project_id: str) -> int:
        with self._rev_lock:
            return self._project_revs.get(str(project_id), 0)

    def bump_project_rev(self, project_id: str) -> int:
        pid = str(project_id)
        with self._rev_lock:
            nxt = self._project_revs.get(pid, 0) + 1
            self._project_revs[pid] = nxt
            return nxt

    def _get_lock(self, db_path: Path) -> threading.RLock:
        key = str(db_path.resolve())
        with _PROCESS_LOCKS_GUARD:
            lock = _PROCESS_DB_LOCKS.get(key)
            if lock is None:
                lock = threading.RLock()
                _PROCESS_DB_LOCKS[key] = lock
            return lock

    @staticmethod
    def _backup_before_v2(conn: sqlite3.Connection, db_path: Path) -> Optional[Path]:
        """Create a consistent SQLite online backup (<db>.pre_v2.bak) before upgrading legacy v0/v1 DBs."""
        if not db_path.exists() or db_path.stat().st_size <= 0:
            return None
        existing_tables = [
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        ]
        if not existing_tables:
            return None
        bak_path = db_path.with_name(f"{db_path.name}.pre_v2.bak")
        if bak_path.exists():
            return bak_path
        tmp_bak = db_path.with_name(f".{db_path.name}.pre_v2.{uuid.uuid4().hex[:8]}.bak")
        bak_conn = sqlite3.connect(str(tmp_bak))
        try:
            conn.backup(bak_conn)
        except Exception:
            bak_conn.close()
            try:
                tmp_bak.unlink(missing_ok=True)
            except Exception:
                pass
            raise
        bak_conn.close()
        os.replace(tmp_bak, bak_path)
        return bak_path

    @staticmethod
    def _run_schema_migration_tx(
        conn: sqlite3.Connection,
        tables_ddl: Tuple[str, ...],
        alter_columns: Tuple[Tuple[str, str, str], ...],
        indexes_ddl: Tuple[str, ...],
        target_version: int,
    ) -> None:
        """Apply DDL, idempotent column upgrades, indexes, and PRAGMA user_version in one atomic transaction."""
        old_iso = conn.isolation_level
        conn.isolation_level = None
        try:
            conn.execute("BEGIN IMMEDIATE")
            try:
                for stmt in tables_ddl:
                    conn.execute(stmt)
                cols_cache: Dict[str, Set[str]] = {}
                for tbl, col_name, col_def in alter_columns:
                    if tbl not in cols_cache:
                        cols_cache[tbl] = {r[1] for r in conn.execute(f"PRAGMA table_info({tbl})").fetchall()}
                    if cols_cache[tbl] and col_name not in cols_cache[tbl]:
                        conn.execute(f"ALTER TABLE {tbl} ADD COLUMN {col_name} {col_def}")
                        cols_cache[tbl].add(col_name)
                for idx_stmt in indexes_ddl:
                    conn.execute(idx_stmt)
                conn.execute(f"PRAGMA user_version = {int(target_version)}")
                conn.execute("COMMIT")
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
        finally:
            conn.isolation_level = old_iso

    def _migrate_meta_db(self, conn: sqlite3.Connection, db_path: Path, db_key: str) -> None:
        if db_key in _META_SCHEMA_MIGRATED:
            return
        current_ver = int(conn.execute("PRAGMA user_version").fetchone()[0])
        if current_ver >= SCHEMA_VERSION_META:
            _META_SCHEMA_MIGRATED.add(db_key)
            return
        self._backup_before_v2(conn, db_path)
        self._run_schema_migration_tx(
            conn,
            _META_TABLES_DDL,
            _META_ALTER_COLUMNS,
            _META_INDEXES_DDL,
            SCHEMA_VERSION_META,
        )
        _META_SCHEMA_MIGRATED.add(db_key)

    def _migrate_project_db(self, conn: sqlite3.Connection, db_path: Path, db_key: str) -> None:
        if db_key in _BLOCK_SCHEMA_MIGRATED:
            return
        current_ver = int(conn.execute("PRAGMA user_version").fetchone()[0])
        if current_ver >= SCHEMA_VERSION_PROJECT:
            tables = {
                r[0]
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            blk_cols = {r[1] for r in conn.execute("PRAGMA table_info(document_blocks)").fetchall()}
            file_cols = {r[1] for r in conn.execute("PRAGMA table_info(project_files)").fetchall()}
            if (
                {"block_lock_logs", "soft_locks", "claim_bindings", "project_schemes", "media_assets"}.issubset(tables)
                and {"locked_at", "lock_reason", "version", "claim_status", "source_kind", "source_file_id"}.issubset(blk_cols)
                and "target_scope_json" in file_cols
            ):
                _BLOCK_SCHEMA_MIGRATED.add(db_key)
                return
        if current_ver < SCHEMA_VERSION_PROJECT:
            self._backup_before_v2(conn, db_path)
        self._run_schema_migration_tx(
            conn,
            _PROJECT_TABLES_DDL,
            _PROJECT_ALTER_COLUMNS,
            _PROJECT_INDEXES_DDL,
            SCHEMA_VERSION_PROJECT,
        )
        _BLOCK_SCHEMA_MIGRATED.add(db_key)

    @contextmanager
    def _connect(self, db_path: Path, readonly: bool = False):
        db_path.parent.mkdir(parents=True, exist_ok=True)
        key = str(db_path.resolve())
        is_meta = db_path.name == "workbench.db"
        migrated_set = _META_SCHEMA_MIGRATED if is_meta else _BLOCK_SCHEMA_MIGRATED

        # Fast lock-free concurrent WAL reader path once WAL & v2 schema are initialized
        if (
            readonly
            and db_path.exists()
            and key in _WAL_INITIALIZED
            and key in migrated_set
        ):
            conn = sqlite3.connect(str(db_path), timeout=5.0, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            try:
                conn.execute("PRAGMA busy_timeout=30000")
                conn.execute("PRAGMA query_only=ON")
                yield conn
            finally:
                conn.close()
            return

        lock = self._get_lock(db_path)
        with lock:
            existed_before_open = db_path.exists()
            if not existed_before_open:
                _WAL_INITIALIZED.discard(key)
                migrated_set.discard(key)
            conn = sqlite3.connect(str(db_path), timeout=30.0, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            try:
                if key not in _WAL_INITIALIZED or not existed_before_open:
                    conn.execute("PRAGMA journal_mode=WAL")
                    _WAL_INITIALIZED.add(key)
                conn.execute("PRAGMA synchronous=NORMAL")
                conn.execute("PRAGMA busy_timeout=30000")
                conn.execute("PRAGMA foreign_keys=ON")
                if is_meta:
                    self._migrate_meta_db(conn, db_path, key)
                else:
                    self._migrate_project_db(conn, db_path, key)
                if readonly:
                    conn.execute("PRAGMA query_only=ON")
                yield conn
                if not readonly:
                    conn.commit()
                    pid_for_db = self._db_path_to_pid.get(key)
                    if pid_for_db:
                        self.bump_project_rev(pid_for_db)
            except Exception:
                if not readonly and conn.in_transaction:
                    conn.rollback()
                raise
            finally:
                conn.close()

    def project_dir(self, project_id: str) -> Path:
        safe_id = re.sub(r"[^A-Za-z0-9_\-\u4e00-\u9fff]", "_", project_id)
        return self.config.projects_dir / safe_id

    def project_db_path(self, project_id: str) -> Path:
        p = self.project_dir(project_id) / "报告上下文.db"
        self._db_path_to_pid[str(p.resolve())] = str(project_id)
        return p

    def project_uploads_dir(self, project_id: str) -> Path:
        p = self.project_dir(project_id) / "uploads"
        p.mkdir(parents=True, exist_ok=True)
        return p

    def shared_jsonl_dir(self, pack_id: str = "edu-school", create: bool = False) -> Path:
        safe_pack = re.sub(r"[^A-Za-z0-9_\-]", "_", str(pack_id or "edu-school").strip()) or "edu-school"
        p = self.config.data_dir / "shared_standards" / safe_pack
        if create:
            p.mkdir(parents=True, exist_ok=True)
        return p

    def project_jsonl_dir(self, project_id: str, create: bool = False) -> Path:
        p = self.project_dir(project_id) / "jsonl_standards"
        if create:
            p.mkdir(parents=True, exist_ok=True)
        return p

    def project_media_dir(self, project_id: str, create: bool = False) -> Path:
        p = self.project_dir(project_id) / "media"
        if create:
            p.mkdir(parents=True, exist_ok=True)
        return p

    def upsert_media_asset(self, project_id: str, asset: Dict[str, Any]) -> Dict[str, Any]:
        db_path = self.project_db_path(project_id)
        sha = str(asset.get("sha256") or "").strip()
        aid = str(asset.get("id") or (f"img_{sha[:10]}" if sha else make_id("img")))
        now = utc_now()
        with self._get_lock(db_path):
            with self._connect(db_path) as conn:
                if sha:
                    existing = conn.execute("SELECT * FROM media_assets WHERE sha256 = ? LIMIT 1", (sha,)).fetchone()
                    if existing:
                        aid = str(existing["id"])
                        cap = str(asset.get("caption") or existing["caption"] or "")
                        fig_no = str(asset.get("fig_no") or existing["fig_no"] or "")
                        tch = str(asset.get("target_chapter") or existing["target_chapter"] or "ch05")
                        conn.execute(
                            "UPDATE media_assets SET caption = ?, fig_no = ?, target_chapter = ? WHERE id = ?",
                            (cap, fig_no, tch, aid),
                        )
                        row = conn.execute("SELECT * FROM media_assets WHERE id = ?", (aid,)).fetchone()
                        return dict(row) if row else {"id": aid}
                conn.execute(
                    """
                    INSERT INTO media_assets (
                        id, source_file_id, asset_kind, fig_no, caption, target_chapter,
                        mime_type, rel_path, width, height, size_bytes, sha256, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET
                        caption=excluded.caption,
                        fig_no=excluded.fig_no,
                        target_chapter=excluded.target_chapter,
                        asset_kind=excluded.asset_kind
                    """,
                    (
                        aid,
                        str(asset.get("source_file_id") or ""),
                        str(asset.get("asset_kind") or "drawing"),
                        str(asset.get("fig_no") or ""),
                        str(asset.get("caption") or ""),
                        str(asset.get("target_chapter") or "ch05"),
                        str(asset.get("mime_type") or "image/png"),
                        str(asset.get("rel_path") or ""),
                        int(asset.get("width") or 0),
                        int(asset.get("height") or 0),
                        int(asset.get("size_bytes") or 0),
                        sha,
                        str(asset.get("created_at") or now),
                    ),
                )
                row = conn.execute("SELECT * FROM media_assets WHERE id = ?", (aid,)).fetchone()
                return dict(row) if row else {"id": aid}

    def list_media_assets(self, project_id: str, chapter_id: Optional[str] = None) -> List[Dict[str, Any]]:
        db_path = self.project_db_path(project_id)
        if not db_path.exists():
            return []
        with self._connect(db_path, readonly=True) as conn:
            if chapter_id:
                rows = conn.execute(
                    "SELECT * FROM media_assets WHERE target_chapter = ? ORDER BY fig_no ASC, created_at ASC, id ASC",
                    (chapter_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM media_assets ORDER BY target_chapter ASC, fig_no ASC, created_at ASC, id ASC"
                ).fetchall()
            return [dict(r) for r in rows]

    def get_media_asset(self, project_id: str, asset_id: str) -> Optional[Dict[str, Any]]:
        db_path = self.project_db_path(project_id)
        if not db_path.exists():
            return None
        with self._connect(db_path, readonly=True) as conn:
            row = conn.execute("SELECT * FROM media_assets WHERE id = ?", (asset_id,)).fetchone()
            return dict(row) if row else None

    def update_media_asset(self, project_id: str, asset_id: str, updates: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        existing = self.get_media_asset(project_id, asset_id)
        if not existing:
            return None
        cap = str(updates.get("caption", existing.get("caption") or ""))
        fig_no = str(updates.get("fig_no", existing.get("fig_no") or ""))
        tch = str(updates.get("target_chapter", existing.get("target_chapter") or "ch05"))
        kind = str(updates.get("asset_kind", existing.get("asset_kind") or "drawing"))
        with self._connect(self.project_db_path(project_id)) as conn:
            conn.execute(
                "UPDATE media_assets SET caption = ?, fig_no = ?, target_chapter = ?, asset_kind = ? WHERE id = ?",
                (cap, fig_no, tch, kind, asset_id),
            )
        return self.get_media_asset(project_id, asset_id)

    def delete_media_asset(self, project_id: str, asset_id: str) -> Optional[Dict[str, Any]]:
        existing = self.get_media_asset(project_id, asset_id)
        if not existing:
            return None
        with self._connect(self.project_db_path(project_id)) as conn:
            conn.execute("DELETE FROM media_assets WHERE id = ?", (asset_id,))
        rel = str(existing.get("rel_path") or "")
        if rel:
            try:
                mdir = self.project_media_dir(project_id, create=False).resolve()
                fpath = (mdir / rel).resolve()
                if str(fpath).startswith(str(mdir)) and fpath.is_file():
                    fpath.unlink(missing_ok=True)
            except Exception:
                pass
        return existing

    def get_project_scoped_jsonl_dirs(
        self,
        project_id: str,
        pack_id: Optional[str] = None,
    ) -> List[Tuple[str, Path]]:
        """Return existing user JSONL directories in ascending precedence: global shared -> project override."""
        eff_pack = pack_id
        if not eff_pack:
            proj = self.get_project(project_id)
            eff_pack = (proj.get("pack_id") if proj else None) or "edu-school"
        out: List[Tuple[str, Path]] = []
        sdir = self.shared_jsonl_dir(eff_pack, create=False)
        if sdir.exists() and sdir.is_dir():
            out.append(("global", sdir))
        pdir = self.project_jsonl_dir(project_id, create=False)
        if pdir.exists() and pdir.is_dir():
            out.append(("project", pdir))
        return out

    def get_project_jsonl_dirs(self, project_id: str, pack_id: Optional[str] = None) -> List[Path]:
        return [p for _scope, p in self.get_project_scoped_jsonl_dirs(project_id, pack_id=pack_id)]

    # ==================== SCHEMA INITIALIZATION ====================

    def _init_meta_db(self) -> None:
        with self._connect(self.config.meta_db_path):
            pass

    def init_project_db(self, project_id: str) -> None:
        db_path = self.project_db_path(project_id)
        with self._connect(db_path):
            pass

    # ==================== PACK LOADING ====================

    def _read_yaml(self, path: Path) -> Any:
        if not path.exists():
            return None
        try:
            with path.open("r", encoding="utf-8") as f:
                return yaml.safe_load(f)
        except Exception:
            return None

    def _read_json(self, path: Path) -> Any:
        if not path.exists():
            return None
        try:
            with path.open("r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return None

    def list_packs(self) -> List[Dict[str, Any]]:
        """Discover all available industry packs & thin vertical plugins via pack_registry (SSOT)."""
        from . import pack_registry

        return pack_registry.list_packs(self.config)

    def load_pack(self, pack_id: str = "edu-school") -> Dict[str, Any]:
        """Load unified pack definition via pack_registry (compatible with v1 packs & v2.3 thin plugins)."""
        from . import pack_registry

        return pack_registry.load_pack_legacy_dict(pack_id, config=self.config)

    # ==================== PROJECT LIFECYCLE ====================

    def ensure_demo_seeded(self) -> Dict[str, Any]:
        projects = self.list_projects()
        for p in projects:
            if p.get("is_demo"):
                return p
        return self.seed_demo_project(project_id="liangma-demo")

    def list_projects(self) -> List[Dict[str, Any]]:
        system_floor = self.get_system_security_mode()
        with self._connect(self.config.meta_db_path, readonly=True) as conn:
            rows = conn.execute(
                "SELECT * FROM projects ORDER BY is_demo DESC, updated_at DESC"
            ).fetchall()
        result: List[Dict[str, Any]] = []
        for r in rows:
            p = dict(r)
            p["is_demo"] = bool(p["is_demo"])
            raw_sec = str(p.get("security_mode") or "cloud_sanitized")
            p["project_security_mode"] = raw_sec
            p["security_mode"] = resolve_effective_security_mode(system_floor, raw_sec)
            p["pack_version"] = str(p.get("pack_version") or "")
            try:
                p["stats"] = self.get_project_quick_stats(p["id"])
            except Exception:
                p["stats"] = {}
            result.append(p)
        return result

    def get_project(self, project_id: str) -> Optional[Dict[str, Any]]:
        system_floor = self.get_system_security_mode()
        with self._connect(self.config.meta_db_path, readonly=True) as conn:
            row = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
        if not row:
            return None
        p = dict(row)
        p["is_demo"] = bool(p["is_demo"])
        raw_sec = str(p.get("security_mode") or "cloud_sanitized")
        p["project_security_mode"] = raw_sec
        p["security_mode"] = resolve_effective_security_mode(system_floor, raw_sec)
        p["pack_version"] = str(p.get("pack_version") or "")
        self.ensure_pack_slots(project_id, pack_id=p.get("pack_id") or "edu-school")
        p["stats"] = self.get_project_quick_stats(project_id)
        return p

    def ensure_pack_slots(self, project_id: str, pack_id: Optional[str] = None) -> int:
        """Losslessly backfill any newly added pack default_slots onto existing projects without overwriting existing slots."""
        db_path = self.project_db_path(project_id)
        if not db_path.exists():
            return 0
        eff_pack = pack_id
        if not eff_pack:
            with self._connect(self.config.meta_db_path, readonly=True) as conn:
                row = conn.execute("SELECT pack_id FROM projects WHERE id = ?", (project_id,)).fetchone()
            eff_pack = str(row["pack_id"]) if row and row["pack_id"] else "edu-school"
        sync_key = (str(db_path.resolve()), eff_pack)
        if sync_key in _PACK_SLOTS_SYNCED:
            return 0

        pack_data = self.load_pack(eff_pack)
        default_slots = pack_data.get("default_slots") or []
        inserted = 0
        now = utc_now()
        with self._get_lock(db_path):
            if sync_key in _PACK_SLOTS_SYNCED:
                return 0
            with self._connect(db_path) as conn:
                existing_keys = {r[0] for r in conn.execute("SELECT slot_key FROM project_slots").fetchall()}
                for s in default_slots:
                    sk = str(s.get("slot_key") or "").strip()
                    if not sk or sk in existing_keys:
                        continue
                    cur = conn.execute(
                        """
                        INSERT OR IGNORE INTO project_slots (
                            slot_key, group_name, label, value, num_value, unit, status, owner,
                            locked, source_file, source_page, source_quote, formula, updated_at
                        ) VALUES (?, ?, ?, NULL, NULL, ?, 'missing', 'ai', 0, '', '', '', ?, ?)
                        """,
                        (
                            sk,
                            str(s.get("group_name") or "基础参数"),
                            str(s.get("label") or sk),
                            str(s.get("unit") or ""),
                            str(s.get("formula") or ""),
                            now,
                        ),
                    )
                    if cur.rowcount > 0:
                        inserted += 1
            _PACK_SLOTS_SYNCED.add(sync_key)
        return inserted

    def get_project_quick_stats(self, project_id: str) -> Dict[str, Any]:
        db_path = self.project_db_path(project_id)
        if not db_path.exists():
            return {}
        with self._connect(db_path, readonly=True) as conn:
            pending_blocks = conn.execute("SELECT COUNT(*) FROM document_blocks WHERE stage='pending'").fetchone()[0]
            pending_diffs = conn.execute("SELECT COUNT(*) FROM file_intake_diffs WHERE decision='pending' AND diff_kind != 'UNCHANGED'").fetchone()[0]
            open_lints = conn.execute("SELECT COUNT(*) FROM lint_findings WHERE status='open'").fetchone()[0]
            missing_slots = conn.execute(
                "SELECT COUNT(*) FROM project_slots WHERE status IN ('missing', 'waived') AND (formula IS NULL OR formula = '')"
            ).fetchone()[0]
            slot_rows = conn.execute(
                "SELECT slot_key, num_value, value FROM project_slots WHERE slot_key IN ('class_count','bed_count','site_area_mu','total_area','total_investment','dscr')"
            ).fetchall()
        slots_map = {r["slot_key"]: (format_slot_value(r["num_value"]) if r["num_value"] is not None else format_slot_value(r["value"])) for r in slot_rows}
        return {
            "pending_blocks": pending_blocks,
            "pending_diffs": pending_diffs,
            "missing_slots": missing_slots,
            "open_lints": open_lints,
            "class_count": slots_map.get("class_count"),
            "bed_count": slots_map.get("bed_count"),
            "site_area_mu": slots_map.get("site_area_mu"),
            "dscr": slots_map.get("dscr"),
            "total_area": slots_map.get("total_area"),
            "total_investment": slots_map.get("total_investment"),
        }

    def create_project(
        self,
        name: str,
        pack_id: str = "edu-school",
        location: str = "",
        project_id: Optional[str] = None,
        is_demo: bool = False,
        stage_summary: str = "新建空白项目 · 待导入提资文件",
        security_mode: Optional[str] = None,
    ) -> Dict[str, Any]:
        pid = project_id or make_id("proj")
        now = utc_now()
        system_floor = self.get_system_security_mode()
        if security_mode is not None:
            proj_sec = normalize_security_mode(security_mode)
            if SECURITY_MODE_LEVEL[proj_sec] < SECURITY_MODE_LEVEL[system_floor]:
                raise SecurityFloorViolationError(proj_sec, system_floor)
        else:
            proj_sec = system_floor

        pack_data = self.load_pack(pack_id)
        pack_version = str(pack_data.get("version") or "1.0.0")
        primary_slot = pack_data.get("vitals_primary_slot") or "class_count"

        # Prepare bulk rows in memory before touching disk
        slot_rows: List[Tuple[Any, ...]] = []
        for s in pack_data["default_slots"]:
            sk = str(s["slot_key"])
            vtype = str(s.get("value_type") or s.get("type") or ("text" if sk in _TEXT_SLOT_KEYS else "number"))
            def_val = s.get("default")
            if def_val is not None:
                num_v = parse_numeric(def_val)
                str_v = str(format_slot_value(def_val)) if num_v is not None else str(def_val)
                st_v = "confirmed"
                src_v = "行业包默认口径"
            else:
                num_v = None
                str_v = None
                st_v = "missing"
                src_v = ""
            meta_j = _to_json(s.get("meta") if isinstance(s.get("meta"), dict) else {})
            slot_rows.append(
                (
                    sk,
                    str(s.get("group_name") or "基础参数"),
                    str(s.get("label") or sk),
                    str_v,
                    num_v,
                    str(s.get("unit") or ""),
                    st_v,
                    "ai",
                    0,
                    src_v,
                    "",
                    "",
                    str(s.get("formula") or ""),
                    1,
                    vtype,
                    meta_j,
                    now,
                )
            )

        block_rows: List[Tuple[Any, ...]] = []
        for ch in pack_data["chapters"]:
            cid = ch["id"]
            html_content = sanitize_block_html(
                f"<p><strong>{ch['num']}.1 {ch['title']}（骨架留白）：</strong>尚未导入项目基础提资文件，相关工程规模与投资参数资料不足。请先在左侧上传立项/规划/方案提资文件完成差异裁决，或点击「AI 写本章」启动生成。</p>"
            )
            raw_summary_html = sanitize_block_html(f"<p><strong>{ch['num']}.1 {ch['title']}：</strong>待提资与生成。</p>")
            slot_keys = [primary_slot, "total_area", "total_investment"] if cid in ("ch01", "ch10") else []
            ref_ids = list(ch.get("required_clauses", []))
            blank_meta = {
                "missing_slot": primary_slot if cid in ("ch01", "ch03", "ch05") else "",
                "required_file": "立项规划与方案提资文件",
                "impact_clauses": len(ref_ids),
                "reason": "新建空白项目，尚无本项目实测提资数据",
            }
            block_rows.append(
                (
                    f"blk_{cid}_1",
                    cid,
                    1,
                    f"{ch['num']}.1 {ch['title']}（待提资与生成）",
                    "pending",
                    "ai",
                    0,
                    "",
                    "",
                    "",
                    html_content,
                    html_content,
                    raw_summary_html,
                    0,
                    _to_json(slot_keys),
                    _to_json(ref_ids),
                    _to_json(blank_meta),
                    None,
                    None,
                    1,
                    "clean",
                    now,
                )
            )

        rubric_rows: List[Tuple[Any, ...]] = []
        for r in pack_data["review_rubrics"]:
            if not r.get("is_team_pinned", 1):
                continue
            raw_scope = r.get("scope_chapters")
            if isinstance(raw_scope, (list, tuple)):
                scope_str = ",".join(str(x).strip() for x in raw_scope if str(x).strip()) or "all"
            else:
                scope_str = str(raw_scope or "all").strip() or "all"
            rubric_rows.append(
                (
                    str(r["id"]),
                    str(r.get("category") or "专家审校"),
                    str(r.get("question") or ""),
                    scope_str,
                    "pending",
                    "",
                    "",
                    "",
                    1,
                    now,
                    now,
                )
            )

        ref_rows: List[Tuple[Any, ...]] = []
        fts_rows: List[Tuple[Any, ...]] = []
        for ref in pack_data["standards_kb"]:
            rid = str(ref.get("id") or make_id("ref"))
            created = str(ref.get("created_at") or now)
            code = str(ref.get("code") or rid)
            title = str(ref.get("title") or code)
            summary = str(ref.get("summary") or "")
            clauses = ref.get("clauses") or []
            full_text = str(ref.get("full_text") or "")
            if not full_text:
                parts = [code, title, summary]
                for cl in clauses:
                    if isinstance(cl, dict):
                        parts.append(
                            f"{cl.get('clause_no', '')} {cl.get('title', '')} {cl.get('text', '')} {cl.get('commentary', '')}"
                        )
                full_text = "\n".join(p for p in parts if p)
            search_tokens = build_fts_tokens(f"{code} {title} {summary} {full_text}")
            ref_rows.append(
                (
                    rid,
                    str(ref.get("ref_type") or "standard"),
                    code,
                    title,
                    str(ref.get("status") or "current"),
                    str(ref.get("superseded_by") or ""),
                    str(ref.get("publisher") or ""),
                    str(ref.get("pub_date") or ""),
                    str(ref.get("url") or ""),
                    int(bool(ref.get("adopted", False))),
                    _to_json(clauses),
                    summary,
                    full_text,
                    created,
                )
            )
            fts_rows.append((rid, code, title, summary, full_text, search_tokens))

        # Build project DB atomically in a sibling temp dir on the same filesystem, then rename
        self.config.projects_dir.mkdir(parents=True, exist_ok=True)
        target_dir = self.project_dir(pid)
        tmp_dir = self.config.projects_dir / f".tmp_{target_dir.name}_{uuid.uuid4().hex[:8]}"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        tmp_db = tmp_dir / "报告上下文.db"
        try:
            conn = sqlite3.connect(str(tmp_db), timeout=30.0)
            try:
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA synchronous=NORMAL")
                conn.execute("PRAGMA foreign_keys=ON")
                self._run_schema_migration_tx(
                    conn,
                    _PROJECT_TABLES_DDL,
                    _PROJECT_ALTER_COLUMNS,
                    _PROJECT_INDEXES_DDL,
                    SCHEMA_VERSION_PROJECT,
                )
                old_iso = conn.isolation_level
                conn.isolation_level = None
                try:
                    conn.execute("BEGIN IMMEDIATE")
                    try:
                        if slot_rows:
                            conn.executemany(
                                """
                                INSERT OR REPLACE INTO project_slots (
                                    slot_key, group_name, label, value, num_value, unit, status, owner,
                                    locked, source_file, source_page, source_quote, formula,
                                    version, value_type, meta_json, updated_at
                                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                                """,
                                slot_rows,
                            )
                        if block_rows:
                            conn.executemany(
                                """
                                INSERT OR REPLACE INTO document_blocks (
                                    id, chapter_id, seq, title, stage, owner, locked, locked_at, locked_by, lock_reason,
                                    html_content, ai_baseline_html, raw_summary_html, is_collapsed,
                                    slot_keys_json, ref_ids_json, blank_meta_json, verdict_json, suggestion_json,
                                    version, claim_status, updated_at
                                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                                """,
                                block_rows,
                            )
                        if rubric_rows:
                            conn.executemany(
                                """
                                INSERT OR REPLACE INTO review_rubrics (
                                    id, category, question, scope_chapters, status, finding_detail,
                                    suggested_patch_block_id, suggested_patch_html, is_team_pinned, created_at, updated_at
                                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                                """,
                                rubric_rows,
                            )
                        if ref_rows:
                            conn.executemany(
                                """
                                INSERT OR REPLACE INTO ref_sources (
                                    id, ref_type, code, title, status, superseded_by, publisher,
                                    pub_date, url, adopted, clauses_json, summary, full_text, created_at
                                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                                """,
                                ref_rows,
                            )
                            conn.executemany(
                                "INSERT INTO ref_sources_fts (id, code, title, summary, full_text, search_tokens) VALUES (?, ?, ?, ?, ?, ?)",
                                fts_rows,
                            )
                        conn.execute(
                            """
                            INSERT INTO decisions (action, entity_type, entity_id, detail_json, actor, created_at)
                            VALUES (?, ?, ?, ?, ?, ?)
                            """,
                            ("create_project", "project", pid, _to_json({"name": name, "pack_id": pack_id}), "human", now),
                        )
                        conn.execute("COMMIT")
                    except Exception:
                        if conn.in_transaction:
                            conn.execute("ROLLBACK")
                        raise
                finally:
                    conn.isolation_level = old_iso
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            finally:
                conn.close()

            final_db_path = self.project_db_path(pid)
            final_key = str(final_db_path.resolve())
            _WAL_INITIALIZED.discard(final_key)
            _BLOCK_SCHEMA_MIGRATED.discard(final_key)
            for sk_pair in [k for k in _PACK_SLOTS_SYNCED if k[0] == final_key]:
                _PACK_SLOTS_SYNCED.discard(sk_pair)
            if target_dir.exists():
                shutil.rmtree(target_dir)
            os.replace(tmp_dir, target_dir)
            _WAL_INITIALIZED.add(final_key)
            _BLOCK_SCHEMA_MIGRATED.add(final_key)
            _PACK_SLOTS_SYNCED.add((final_key, pack_id))
        except Exception:
            shutil.rmtree(tmp_dir, ignore_errors=True)
            raise

        # Register in meta workbench.db only AFTER project DB is atomically in place
        with self._connect(self.config.meta_db_path) as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO projects (
                    id, name, pack_id, location, stage_summary, security_mode, pack_version,
                    created_at, updated_at, is_demo
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (pid, name, pack_id, location, stage_summary, proj_sec, pack_version, now, now, 1 if is_demo else 0),
            )
        return self.get_project(pid) or {"id": pid, "name": name}

    def delete_project(self, project_id: str) -> bool:
        with self._connect(self.config.meta_db_path) as conn:
            cur = conn.execute("DELETE FROM projects WHERE id = ?", (project_id,))
            deleted = cur.rowcount > 0
        db_key = str(self.project_db_path(project_id).resolve())
        _WAL_INITIALIZED.discard(db_key)
        _BLOCK_SCHEMA_MIGRATED.discard(db_key)
        for sk_pair in [k for k in _PACK_SLOTS_SYNCED if k[0] == db_key]:
            _PACK_SLOTS_SYNCED.discard(sk_pair)
        self._db_path_to_pid.pop(db_key, None)
        self.bump_project_rev(project_id)
        pdir = self.project_dir(project_id)
        if pdir.exists():
            shutil.rmtree(pdir, ignore_errors=True)
        with _PROCESS_LOCKS_GUARD:
            _PROCESS_DB_LOCKS.pop(db_key, None)
        return deleted

    def touch_project(self, project_id: str, stage_summary: Optional[str] = None) -> None:
        now = utc_now()
        with self._connect(self.config.meta_db_path) as conn:
            if stage_summary is not None:
                conn.execute(
                    "UPDATE projects SET updated_at = ?, stage_summary = ? WHERE id = ?",
                    (now, stage_summary, project_id),
                )
            else:
                conn.execute("UPDATE projects SET updated_at = ? WHERE id = ?", (now, project_id))
        self.bump_project_rev(project_id)

    # ==================== EXPORT COVER & TYPOGRAPHY SETTINGS ====================

    @staticmethod
    def _normalize_export_settings(raw: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        src = raw if isinstance(raw, dict) else {}
        preset = str(src.get("typography_preset") or "gov_fangsong").strip()
        if preset not in {"gov_fangsong", "modern_yahei"}:
            preset = "gov_fangsong"
        exp_mode = str(src.get("default_export_mode") or "clean").strip().lower()
        if exp_mode not in {"clean", "review"}:
            exp_mode = "clean"
        raw_roster = src.get("staff_roster")
        staff_roster: List[Dict[str, str]] = []
        if isinstance(raw_roster, list):
            for item in raw_roster[:30]:
                if not isinstance(item, dict):
                    continue
                role = str(item.get("role") or "").strip()
                name = str(item.get("name") or "").strip()
                title = str(item.get("title") or "").strip()
                cert_no = str(item.get("cert_no") or "").strip()
                if any((role, name, title, cert_no)):
                    staff_roster.append({"role": role, "name": name, "title": title, "cert_no": cert_no})
        return {
            "author_org": str(src.get("author_org") or "").strip(),
            "client_org": str(src.get("client_org") or "").strip(),
            "project_code": str(src.get("project_code") or "").strip(),
            "report_date": str(src.get("report_date") or "").strip(),
            "qualification_grade": str(src.get("qualification_grade") or "").strip(),
            "typography_preset": preset,
            "default_export_mode": exp_mode,
            "staff_roster": staff_roster,
        }

    def get_export_settings(self, project_id: str) -> Dict[str, str]:
        with self._connect(self.config.meta_db_path, readonly=True) as conn:
            row = conn.execute(
                "SELECT export_settings_json FROM projects WHERE id = ?", (project_id,)
            ).fetchone()
        raw = _from_json(row["export_settings_json"], {}) if row else {}
        return self._normalize_export_settings(raw)

    def update_export_settings(self, project_id: str, settings: Dict[str, Any]) -> Dict[str, str]:
        current = self.get_export_settings(project_id)
        merged = dict(current)
        for k in (
            "author_org",
            "client_org",
            "project_code",
            "report_date",
            "qualification_grade",
            "typography_preset",
            "default_export_mode",
        ):
            if k in settings and settings[k] is not None:
                merged[k] = str(settings[k]).strip()
        if "staff_roster" in settings and isinstance(settings["staff_roster"], list):
            merged["staff_roster"] = settings["staff_roster"]
        normalized = self._normalize_export_settings(merged)
        now = utc_now()
        with self._connect(self.config.meta_db_path) as conn:
            conn.execute(
                "UPDATE projects SET export_settings_json = ?, updated_at = ? WHERE id = ?",
                (_to_json(normalized), now, project_id),
            )
        try:
            self.log_decision(project_id, "update_export_settings", "project", project_id, normalized, actor="human")
        except Exception:
            pass
        return normalized

    def seed_demo_project(
        self,
        project_id: str = "liangma-demo",
        name: Optional[str] = None,
        is_demo: bool = True,
    ) -> Dict[str, Any]:
        """Seed or reset a full Liangma-J demo project from packs/edu-school/liangma_demo.json (+ fallback)."""
        pack_data = self.load_pack("edu-school")
        fallback_demo = _default_liangma_demo()
        demo = pack_data.get("liangma_demo")
        if not isinstance(demo, dict) or not demo:
            demo = fallback_demo

        proj_meta = demo.get("project") if isinstance(demo.get("project"), dict) else fallback_demo["project"]
        proj_name = name or proj_meta.get("name") or "朝阳区将台乡亮马J新建学校项目（示范）"
        location = proj_meta.get("location") or "北京市朝阳区将台乡1016-031地块"
        stage_summary = proj_meta.get("stage_summary") or "可研报批审查稿（待核3处评审差异·1处地勘留白）"

        # Clean existing project DB if resetting
        _demo_key = str(self.project_db_path(project_id).resolve())
        _WAL_INITIALIZED.discard(_demo_key)
        _BLOCK_SCHEMA_MIGRATED.discard(_demo_key)
        pdir = self.project_dir(project_id)
        if pdir.exists():
            shutil.rmtree(pdir, ignore_errors=True)

        now = utc_now()
        sys_sec = self.get_system_security_mode()
        pack_raw = pack_data.get("pack") if isinstance(pack_data.get("pack"), dict) else {}
        pack_ver = str(pack_raw.get("version") or pack_raw.get("pack_version") or "1.0.0")
        with self._connect(self.config.meta_db_path) as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO projects (
                    id, name, pack_id, location, stage_summary, security_mode, pack_version,
                    created_at, updated_at, is_demo
                ) VALUES (?, ?, 'edu-school', ?, ?, ?, ?, ?, ?, ?)
                """,
                (project_id, proj_name, location, stage_summary, sys_sec, pack_ver, now, now, 1 if is_demo else 0),
            )
        self.init_project_db(project_id)

        # 1. Base slot schema first
        for s in DEFAULT_SLOT_SCHEMA:
            self.upsert_slot(
                project_id,
                s["slot_key"],
                group_name=s["group_name"],
                label=s["label"],
                value=None,
                unit=s["unit"],
                status="missing",
                owner="ai",
                locked=0,
                formula=s.get("formula", ""),
            )

        # Overlay demo slots (supports both list and dict formats from liangma_demo.json)
        demo_slots = demo.get("slots") or fallback_demo["slots"]
        if isinstance(demo_slots, dict):
            for sk, sv in demo_slots.items():
                if isinstance(sv, dict):
                    val = sv.get("value", sv.get("val"))
                    self.upsert_slot(
                        project_id,
                        sk,
                        group_name=sv.get("group_name") or "核心参数",
                        label=sv.get("label") or sk,
                        value=val,
                        unit=sv.get("unit") or "",
                        status=sv.get("status") or ("missing" if val is None else "confirmed"),
                        owner=sv.get("owner") or ("human" if sv.get("locked") else "ai"),
                        locked=1 if sv.get("locked") else 0,
                        source_file=sv.get("source_file") or sv.get("src") or "",
                        source_page=sv.get("source_page") or "",
                        source_quote=sv.get("source_quote") or sv.get("quote") or "",
                        formula=sv.get("formula") or "",
                    )
        elif isinstance(demo_slots, list):
            for sv in demo_slots:
                if not isinstance(sv, dict) or not sv.get("slot_key"):
                    continue
                val = sv.get("value", sv.get("val"))
                self.upsert_slot(
                    project_id,
                    sv["slot_key"],
                    group_name=sv.get("group_name") or "核心参数",
                    label=sv.get("label") or sv["slot_key"],
                    value=val,
                    unit=sv.get("unit") or "",
                    status=sv.get("status") or ("missing" if val is None else "confirmed"),
                    owner=sv.get("owner") or ("human" if sv.get("locked") else "ai"),
                    locked=1 if sv.get("locked") else 0,
                    source_file=sv.get("source_file") or sv.get("src") or "",
                    source_page=sv.get("source_page") or "",
                    source_quote=sv.get("source_quote") or sv.get("quote") or "",
                    formula=sv.get("formula") or "",
                )
        # Ensure project_unit_name, project_unit_nature, hvac_load_kw and renewable_energy_cost exist for Liangma-J demo
        for key_fallback in ("project_unit_name", "project_unit_nature", "hvac_load_kw", "renewable_energy_cost"):
            cur = self.get_slot(project_id, key_fallback)
            if not cur or cur.get("value") is None:
                fb = next((x for x in fallback_demo["slots"] if x["slot_key"] == key_fallback), None)
                if fb:
                    self.upsert_slot(project_id, **{k: v for k, v in fb.items()})

        # 2. Seed refs from standards_kb.json in a single transaction
        self.bulk_upsert_refs(project_id, pack_data["standards_kb"])

        # 3. Seed files and diffs
        files_src = demo.get("files") or fallback_demo["files"]
        diffs_src = list(demo.get("file_intake_diffs") or [])
        if isinstance(files_src, list):
            for fl in files_src:
                if not isinstance(fl, dict):
                    continue
                fid = str(fl.get("id") or make_id("file"))
                fname = str(fl.get("filename") or fl.get("name") or "未命名文件.pdf")
                ext = str(fl.get("ext") or Path(fname).suffix or ".pdf")
                self.insert_file(
                    project_id,
                    {
                        "id": fid,
                        "folder_cat": str(fl.get("folder_cat") or fl.get("folder") or "方案设计提资"),
                        "filename": fname,
                        "stored_path": str(fl.get("stored_path") or ""),
                        "ext": ext,
                        "size_bytes": int(fl.get("size_bytes") or 0),
                        "page_count": int(fl.get("page_count") or 1),
                        "sha256": str(fl.get("sha256") or ""),
                        "status": str(fl.get("status") or "active"),
                        "note": str(fl.get("note") or ""),
                        "extracted_text": fl.get("extracted_text") or [],
                    },
                )
                # Nested extracts compatibility
                for ex in fl.get("extracts") or []:
                    if isinstance(ex, dict):
                        kind = str(ex.get("diff_kind") or ex.get("kind") or "CONFLICT").upper()
                        if kind == "SAME":
                            kind = "UNCHANGED"
                        elif kind == "FILL":
                            kind = "FILL_BLANK"
                        diffs_src.append(
                            {
                                "id": str(ex.get("id") or make_id("diff")),
                                "file_id": fid,
                                "slot_key": str(ex.get("slot_key") or ex.get("key") or ""),
                                "slot_label": str(ex.get("slot_label") or ex.get("label") or ""),
                                "old_val": None if ex.get("old_val", ex.get("oldVal")) is None else str(ex.get("old_val", ex.get("oldVal"))),
                                "old_file": str(ex.get("old_file") or ex.get("oldSrc") or ""),
                                "new_val": None if ex.get("new_val", ex.get("newVal")) is None else str(ex.get("new_val", ex.get("newVal"))),
                                "unit": str(ex.get("unit") or ""),
                                "page": str(ex.get("page") or ""),
                                "quote": str(ex.get("quote") or ""),
                                "diff_kind": kind,
                                "decision": str(ex.get("decision") or ("keep" if kind == "UNCHANGED" else "pending")),
                            }
                        )
        if not diffs_src:
            diffs_src = fallback_demo["file_intake_diffs"]
        for d in diffs_src:
            if isinstance(d, dict) and d.get("file_id") and d.get("slot_key"):
                self.insert_file_diff(project_id, d)

        # 4. Seed blocks (supports flat demo['blocks'] OR nested demo['chapters'][i]['blocks'])
        blocks_src: List[Dict[str, Any]] = []
        if isinstance(demo.get("blocks"), list) and demo["blocks"]:
            blocks_src = demo["blocks"]
        elif isinstance(demo.get("chapters"), list):
            for ch in demo["chapters"]:
                if isinstance(ch, dict) and isinstance(ch.get("blocks"), list):
                    for idx, b in enumerate(ch["blocks"], start=1):
                        if isinstance(b, dict):
                            bc = dict(b)
                            bc.setdefault("chapter_id", ch.get("id", "ch01"))
                            bc.setdefault("seq", idx)
                            blocks_src.append(bc)
        if not blocks_src:
            blocks_src = fallback_demo["blocks"]

        # Normalize blocks and ensure every chapter ch01..ch10 has at least 1 block
        covered_chapters = set()
        for idx, b in enumerate(blocks_src, start=1):
            if not isinstance(b, dict):
                continue
            cid = str(b.get("chapter_id") or "ch01")
            covered_chapters.add(cid)
            stage = str(b.get("stage") or "ready")
            if stage in {"full", "core"}:
                stage = "ready"
            elif stage == "skel":
                stage = "pending"
            self.upsert_block(
                project_id,
                {
                    "id": str(b.get("id") or f"blk_{cid}_{idx}"),
                    "chapter_id": cid,
                    "seq": int(b.get("seq") or idx),
                    "title": str(b.get("title") or f"{cid} 段落 {idx}"),
                    "stage": stage,
                    "owner": str(b.get("owner") or ("human" if b.get("locked") else "ai")),
                    "locked": 1 if b.get("locked") else 0,
                    "html_content": str(b.get("html_content") or ""),
                    "raw_summary_html": str(b.get("raw_summary_html") or ""),
                    "is_collapsed": 1 if b.get("is_collapsed") else 0,
                    "slot_keys": list(b.get("slot_keys") or []),
                    "ref_ids": list(b.get("ref_ids") or []),
                    "blank_meta": b.get("blank_meta"),
                    "verdict": b.get("verdict"),
                    "suggestion": b.get("suggestion"),
                },
            )
        for ch in pack_data["chapters"]:
            if ch["id"] not in covered_chapters:
                fb_blks = [x for x in fallback_demo["blocks"] if x["chapter_id"] == ch["id"]]
                for fb in fb_blks:
                    self.upsert_block(project_id, fb)

        # 5. Seed interface contracts
        ifcs = demo.get("interface_contracts") or fallback_demo["interface_contracts"]
        for ifc in ifcs:
            if isinstance(ifc, dict):
                self.upsert_interface(project_id, ifc)

        # 6. Seed review rubrics from pack + demo
        rubs = demo.get("review_rubrics") or pack_data["review_rubrics"]
        for r in rubs:
            if isinstance(r, dict):
                self.upsert_rubric(project_id, r)
        # Make sure team-pinned pack rubrics are also present
        existing_q = {r["question"] for r in self.list_rubrics(project_id)}
        for r in pack_data["review_rubrics"]:
            if r.get("is_team_pinned") and r["question"] not in existing_q:
                self.upsert_rubric(project_id, r)

        # 7. Seed demo lint items & initial chat messages if provided in liangma_demo.json
        if isinstance(demo.get("lint_demo_items"), list) and demo["lint_demo_items"]:
            self.replace_lint_findings(project_id, demo["lint_demo_items"])
        if isinstance(demo.get("initial_chat_messages"), list):
            for msg in demo["initial_chat_messages"]:
                if isinstance(msg, dict) and msg.get("content"):
                    self.append_chat_message(
                        project_id,
                        role=str(msg.get("role") or "assistant"),
                        content=str(msg["content"]),
                        chapter_id=str(msg.get("chapter_id") or "ch05"),
                    )

        # 8. Run deterministic recalc so all derived slots & chips are 100% consistent!
        from . import calc as calc_mod

        calc_mod.recalc_project(self, project_id, create_suggestions_for_locked=False)
        self.log_decision(project_id, "seed_demo", "project", project_id, {"name": proj_name}, actor="system")
        return self.get_project(project_id) or {"id": project_id, "name": proj_name}

    # ==================== SLOTS ====================

    def _row_to_slot(self, row: sqlite3.Row) -> Dict[str, Any]:
        d = dict(row)
        num = d.pop("num_value", None)
        if d["status"] in {"missing", "waived"} and d["value"] is None and num is None:
            val: Any = None
        elif num is not None:
            val = format_slot_value(num)
        else:
            val = format_slot_value(d["value"])
        d["value"] = val
        d["locked"] = bool(d["locked"])
        d["version"] = int(d.get("version") or 1)
        default_vtype = "text" if str(d.get("slot_key") or "") in _TEXT_SLOT_KEYS else "number"
        vtype = str(d.get("value_type") or default_vtype)
        d["value_type"] = vtype
        d["meta"] = _from_json(d.pop("meta_json", "{}"), {})
        raw_src = str(d.get("source_file") or "")
        if "calc.py" in raw_src:
            raw_src = re.sub(r"calc\.py\s*(?:确定性计算|自动计算|确定性汇总)?", "系统公式自动核算", raw_src).strip()
        if "资料不足（缺失传播）" in raw_src:
            raw_src = raw_src.replace("资料不足（缺失传播）", "待补充基础参数")
        d["source_file"] = raw_src
        d["group"] = d.get("group_name") or "基础参数"
        d["type"] = "text" if (str(d.get("slot_key") or "") in _TEXT_SLOT_KEYS or vtype == "text") else (
            "number" if vtype in {"number", "int"} else vtype
        )
        d["waived"] = d.get("status") == "waived"
        d["required"] = not bool(d.get("formula"))
        return d

    def list_slots(self, project_id: str) -> List[Dict[str, Any]]:
        self.ensure_pack_slots(project_id)
        with self._connect(self.project_db_path(project_id), readonly=True) as conn:
            rows = conn.execute("SELECT * FROM project_slots ORDER BY rowid ASC").fetchall()
        return [self._row_to_slot(r) for r in rows]

    def get_slot(self, project_id: str, slot_key: str) -> Optional[Dict[str, Any]]:
        with self._connect(self.project_db_path(project_id), readonly=True) as conn:
            row = conn.execute("SELECT * FROM project_slots WHERE slot_key = ?", (slot_key,)).fetchone()
        return self._row_to_slot(row) if row else None

    def upsert_slot(self, project_id: str, slot_key: str, **fields: Any) -> Dict[str, Any]:
        db_path = self.project_db_path(project_id)
        with self._get_lock(db_path):
            existing = self.get_slot(project_id, slot_key)
            base_version = fields.get("base_version")
            if base_version is not None:
                expected_ver = int(base_version)
                current_ver = int(existing.get("version") or 1) if existing else 0
                if existing and current_ver != expected_ver:
                    raise VersionConflictError("slot", slot_key, expected_ver, current_ver, existing)
            now = utc_now()
            group_name = fields.get("group_name", existing["group_name"] if existing else "基础参数")
            label = fields.get("label", existing["label"] if existing else slot_key)
            unit = fields.get("unit", existing["unit"] if existing else "")
            has_val = "value" in fields
            val = fields["value"] if has_val else (existing["value"] if existing else None)
            num_val = parse_numeric(val)
            str_val = None if val is None else (str(format_slot_value(val)) if num_val is not None else str(val))
            status = fields.get("status")
            if status is None:
                if val is None:
                    status = "missing"
                elif existing and existing["status"] == "derived" and not has_val:
                    status = "derived"
                else:
                    status = "confirmed"
            owner = fields.get("owner", existing["owner"] if existing else "ai")
            locked = int(bool(fields.get("locked", existing["locked"] if existing else False)))
            source_file = fields.get("source_file", existing["source_file"] if existing else "")
            source_page = fields.get("source_page", existing["source_page"] if existing else "")
            source_quote = fields.get("source_quote", existing["source_quote"] if existing else "")
            formula = fields.get("formula", existing["formula"] if existing else "")
            default_vtype = "text" if slot_key in _TEXT_SLOT_KEYS else "number"
            value_type = str(fields.get("value_type", existing.get("value_type", default_vtype) if existing else default_vtype))
            meta_obj = fields.get("meta", existing.get("meta", {}) if existing else {})
            meta_json = _to_json(meta_obj if isinstance(meta_obj, dict) else {})

            with self._connect(db_path) as conn:
                conn.execute(
                    """
                    INSERT INTO project_slots (
                        slot_key, group_name, label, value, num_value, unit, status, owner,
                        locked, source_file, source_page, source_quote, formula,
                        version, value_type, meta_json, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?)
                    ON CONFLICT(slot_key) DO UPDATE SET
                        group_name=excluded.group_name,
                        label=excluded.label,
                        value=excluded.value,
                        num_value=excluded.num_value,
                        unit=excluded.unit,
                        status=excluded.status,
                        owner=excluded.owner,
                        locked=excluded.locked,
                        source_file=excluded.source_file,
                        source_page=excluded.source_page,
                        source_quote=excluded.source_quote,
                        formula=excluded.formula,
                        version=COALESCE(project_slots.version, 1) + 1,
                        value_type=excluded.value_type,
                        meta_json=excluded.meta_json,
                        updated_at=excluded.updated_at
                    """,
                    (
                        slot_key, group_name, label, str_val, num_val, unit, status, owner,
                        locked, source_file, source_page, source_quote, formula,
                        value_type, meta_json, now,
                    ),
                )
            saved = self.get_slot(project_id, slot_key) or {"slot_key": slot_key}
        if fields.get("_touch", True):
            self.touch_project(project_id)
        return saved

    def bulk_upsert_derived_slots(self, project_id: str, updates: List[Dict[str, Any]]) -> None:
        """Persist derived slot values in a single SQLite transaction (<10ms)."""
        if not updates:
            return
        db_path = self.project_db_path(project_id)
        now = utc_now()
        with self._connect(db_path) as conn:
            for item in updates:
                sk = item["slot_key"]
                val = item.get("value")
                num_val = parse_numeric(val)
                str_val = None if val is None else (str(format_slot_value(val)) if num_val is not None else str(val))
                status = item.get("status") or ("derived" if val is not None else "missing")
                src = item.get("source_file") or ("系统公式自动核算" if val is not None else "待补充基础参数")
                existing = conn.execute(
                    "SELECT group_name, label, unit, locked, formula, status, value FROM project_slots WHERE slot_key = ?",
                    (sk,),
                ).fetchone()
                if existing:
                    changed = (existing["value"] != str_val) or (existing["status"] != status)
                    conn.execute(
                        """
                        UPDATE project_slots
                        SET value=?, num_value=?, status=?, owner='ai', source_file=?,
                            version=CASE WHEN ? THEN COALESCE(version, 1) + 1 ELSE COALESCE(version, 1) END,
                            updated_at=?
                        WHERE slot_key=?
                        """,
                        (str_val, num_val, status, src, 1 if changed else 0, now, sk),
                    )
                else:
                    vtype = "text" if sk in _TEXT_SLOT_KEYS else "number"
                    conn.execute(
                        """
                        INSERT INTO project_slots (
                            slot_key, group_name, label, value, num_value, unit, status, owner,
                            locked, source_file, source_page, source_quote, formula,
                            version, value_type, meta_json, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, 'ai', 0, ?, '', '', '', 1, ?, '{}', ?)
                        """,
                        (sk, item.get("group_name", "派生指标"), item.get("label", sk), str_val, num_val, item.get("unit", ""), status, src, vtype, now),
                    )

    def bulk_update_block_html(self, project_id: str, updates: List[Tuple[str, str]]) -> None:
        """Batch-update unlocked block html_content after chip refresh in a single SQLite transaction."""
        if not updates:
            return
        db_path = self.project_db_path(project_id)
        now = utc_now()
        with self._connect(db_path) as conn:
            for bid, new_html in updates:
                conn.execute(
                    """
                    UPDATE document_blocks
                    SET html_content=?,
                        version=CASE WHEN html_content != ? THEN COALESCE(version, 1) + 1 ELSE COALESCE(version, 1) END,
                        updated_at=?
                    WHERE id=?
                    """,
                    (new_html, new_html, now, bid),
                )

    def freeze_all_slots(self, project_id: str) -> int:
        now = utc_now()
        with self._connect(self.project_db_path(project_id)) as conn:
            cur = conn.execute(
                "UPDATE project_slots SET locked = 1, updated_at = ? WHERE value IS NOT NULL AND status != 'missing'",
                (now,),
            )
            return cur.rowcount

    def unfreeze_all_slots(self, project_id: str) -> int:
        now = utc_now()
        with self._connect(self.project_db_path(project_id)) as conn:
            cur = conn.execute(
                "UPDATE project_slots SET locked = 0, updated_at = ? WHERE locked = 1",
                (now,),
            )
            return cur.rowcount

    # ==================== CHAPTERS & BLOCKS ====================

    def _row_to_block(self, row: sqlite3.Row) -> Dict[str, Any]:
        d = dict(row)
        d["locked"] = bool(d["locked"])
        d["locked_at"] = str(d.get("locked_at") or "")
        d["locked_by"] = str(d.get("locked_by") or "")
        d["lock_reason"] = str(d.get("lock_reason") or "")
        d["is_collapsed"] = bool(d["is_collapsed"])
        d["version"] = int(d.get("version") or 1)
        d["claim_status"] = str(d.get("claim_status") or "clean")
        d["source_kind"] = str(d.get("source_kind") or "ai_reasoned")
        d["source_file_id"] = str(d.get("source_file_id") or "")
        d["slot_keys"] = _from_json(d.pop("slot_keys_json", "[]"), [])
        d["ref_ids"] = _from_json(d.pop("ref_ids_json", "[]"), [])
        d["blank_meta"] = _from_json(d.pop("blank_meta_json", None), None)
        d["verdict"] = _from_json(d.pop("verdict_json", None), None)
        d["suggestion"] = _from_json(d.pop("suggestion_json", None), None)
        return d

    def list_chapters(self, project_id: str) -> List[Dict[str, Any]]:
        proj = self.get_project(project_id)
        pack_id = proj["pack_id"] if proj else "edu-school"
        pack_data = self.load_pack(pack_id)
        db_path = self.project_db_path(project_id)
        by_ch: Dict[str, List[Dict[str, Any]]] = {}
        if db_path.exists():
            with self._connect(db_path, readonly=True) as conn:
                try:
                    rows = conn.execute(
                        """
                        SELECT
                            b.id,
                            b.chapter_id,
                            b.seq,
                            b.title,
                            b.stage,
                            b.locked,
                            b.claim_status,
                            CASE
                                WHEN b.suggestion_json IS NOT NULL
                                     AND TRIM(b.suggestion_json) NOT IN ('', 'null', '{}', '[]', '""')
                                THEN 1 ELSE 0
                            END AS has_suggestion,
                            CASE
                                WHEN EXISTS (
                                    SELECT 1 FROM claim_bindings cb
                                    WHERE cb.block_id = b.id AND cb.status = 'claim_invalidated'
                                ) THEN 1 ELSE 0
                            END AS has_invalid_binding
                        FROM document_blocks b
                        ORDER BY b.chapter_id ASC, b.seq ASC, b.id ASC
                        """
                    ).fetchall()
                except sqlite3.OperationalError:
                    rows = conn.execute(
                        """
                        SELECT
                            b.id,
                            b.chapter_id,
                            b.seq,
                            b.title,
                            b.stage,
                            b.locked,
                            b.claim_status,
                            CASE
                                WHEN b.suggestion_json IS NOT NULL
                                     AND TRIM(b.suggestion_json) NOT IN ('', 'null', '{}', '[]', '""')
                                THEN 1 ELSE 0
                            END AS has_suggestion,
                            0 AS has_invalid_binding
                        FROM document_blocks b
                        ORDER BY b.chapter_id ASC, b.seq ASC, b.id ASC
                        """
                    ).fetchall()
            for r in rows:
                claim_st = str(r["claim_status"] or "clean")
                is_claim_invalid = (claim_st == "claim_invalidated") or bool(r["has_invalid_binding"])
                by_ch.setdefault(str(r["chapter_id"]), []).append(
                    {
                        "id": str(r["id"]),
                        "title": str(r["title"] or ""),
                        "stage": str(r["stage"] or "pending"),
                        "locked": bool(r["locked"]),
                        "is_claim_invalid": is_claim_invalid,
                        "has_suggestion": bool(r["has_suggestion"]),
                    }
                )
        result: List[Dict[str, Any]] = []
        for ch in pack_data["chapters"]:
            cid = ch["id"]
            cblks = by_ch.get(cid, [])
            pending = sum(
                1
                for b in cblks
                if b["stage"] == "pending" or b["has_suggestion"] or b["is_claim_invalid"]
            )
            invalidated = sum(1 for b in cblks if b["is_claim_invalid"])
            ready = sum(1 for b in cblks if b["stage"] == "ready")
            locked = sum(1 for b in cblks if b["locked"])
            status = "pending" if (pending > 0 or not cblks) else "ready"
            sections = [
                {
                    "id": b["id"],
                    "title": b["title"],
                    "stage": b["stage"],
                    "locked": b["locked"],
                    "is_claim_invalid": b["is_claim_invalid"],
                }
                for b in cblks
            ]
            result.append(
                {
                    "id": cid,
                    "num": ch["num"],
                    "title": ch["title"],
                    "wave": ch["wave"],
                    "stage_label": ch["stage_label"],
                    "required_clauses": ch.get("required_clauses", []),
                    "total_blocks": len(cblks),
                    "pending_blocks": pending,
                    "invalidated_blocks": invalidated,
                    "ready_blocks": ready,
                    "locked_blocks": locked,
                    "status": status,
                    "sections": sections,
                }
            )
        return result

    def get_chapter_blocks(self, project_id: str, chapter_id: str) -> List[Dict[str, Any]]:
        with self._connect(self.project_db_path(project_id), readonly=True) as conn:
            rows = conn.execute(
                "SELECT * FROM document_blocks WHERE chapter_id = ? ORDER BY seq ASC, id ASC",
                (chapter_id,),
            ).fetchall()
        return [self._row_to_block(r) for r in rows]

    def get_all_blocks(self, project_id: str) -> List[Dict[str, Any]]:
        with self._connect(self.project_db_path(project_id), readonly=True) as conn:
            rows = conn.execute(
                "SELECT * FROM document_blocks ORDER BY chapter_id ASC, seq ASC, id ASC"
            ).fetchall()
        return [self._row_to_block(r) for r in rows]

    def get_block(self, project_id: str, block_id: str) -> Optional[Dict[str, Any]]:
        with self._connect(self.project_db_path(project_id), readonly=True) as conn:
            row = conn.execute("SELECT * FROM document_blocks WHERE id = ?", (block_id,)).fetchone()
        return self._row_to_block(row) if row else None

    def upsert_block(self, project_id: str, block: Dict[str, Any]) -> Dict[str, Any]:
        db_path = self.project_db_path(project_id)
        bid = str(block.get("id") or make_id("blk"))
        with self._get_lock(db_path):
            existing = self.get_block(project_id, bid)
            base_version = block.get("base_version")
            if base_version is not None:
                expected_ver = int(base_version)
                current_ver = int(existing.get("version") or 1) if existing else 0
                if existing and current_ver != expected_ver:
                    raise VersionConflictError("block", bid, expected_ver, current_ver, existing)
            now = utc_now()
            chapter_id = str(block.get("chapter_id", existing["chapter_id"] if existing else "ch01"))
            if "seq" in block and block["seq"] is not None:
                seq = int(block["seq"])
            elif existing:
                seq = existing["seq"]
            else:
                existing_ch = self.get_chapter_blocks(project_id, chapter_id)
                seq = (max((b["seq"] for b in existing_ch), default=0)) + 1

            title = str(block.get("title", existing["title"] if existing else f"{chapter_id} 段落 {seq}"))
            stage = str(block.get("stage", existing["stage"] if existing else "pending"))
            if stage not in {"pending", "ready"}:
                stage = "ready" if stage in {"full", "core"} else "pending"
            owner = str(block.get("owner", existing["owner"] if existing else "ai"))
            prev_locked = bool(existing["locked"]) if existing else False
            locked = int(bool(block.get("locked", prev_locked)))
            if locked:
                if "locked_at" in block:
                    locked_at = str(block.get("locked_at") or "")
                elif not prev_locked or not (existing or {}).get("locked_at"):
                    locked_at = now
                else:
                    locked_at = str((existing or {}).get("locked_at") or "")
                locked_by = str(block.get("locked_by", (existing or {}).get("locked_by") or ("human" if owner == "human" else "human")))
                lock_reason = str(block.get("lock_reason", (existing or {}).get("lock_reason") or ""))
            else:
                locked_at = ""
                locked_by = ""
                lock_reason = ""
            html_content = sanitize_block_html(block.get("html_content", existing["html_content"] if existing else ""))
            raw_summary_html = sanitize_block_html(block.get("raw_summary_html", existing["raw_summary_html"] if existing else ""))
            is_collapsed = int(bool(block.get("is_collapsed", existing["is_collapsed"] if existing else False)))

            # Expert Edit Rate baseline tracking:
            # - AI writes/re-writes record ai_baseline_html
            # - Human edits preserve existing ai_baseline_html (snapshotting pre-edit AI html if migrating an older DB)
            existing_baseline = str((existing or {}).get("ai_baseline_html") or "")
            if "ai_baseline_html" in block and block["ai_baseline_html"] is not None:
                ai_baseline_html = sanitize_block_html(block["ai_baseline_html"])
            elif block.get("set_ai_baseline") or (owner == "ai" and ("html_content" in block or not existing)):
                ai_baseline_html = html_content
            else:
                if existing_baseline:
                    ai_baseline_html = existing_baseline
                elif existing and existing.get("owner") == "ai" and existing.get("html_content"):
                    ai_baseline_html = sanitize_block_html(existing["html_content"])
                else:
                    ai_baseline_html = ""

            slot_keys = block.get("slot_keys", existing["slot_keys"] if existing else [])
            # Also auto-extract data-slot-key attributes from html_content so tracking never misses a chip
            found_keys = re.findall(r'data-slot-key=["\']([a-zA-Z0-9_]+)["\']', html_content)
            merged_keys = list(dict.fromkeys(list(slot_keys) + found_keys))

            ref_ids = block.get("ref_ids", existing["ref_ids"] if existing else [])
            found_refs = re.findall(r'data-ref-id=["\']([^"\']+)["\']', html_content)
            merged_refs = list(dict.fromkeys(list(ref_ids) + found_refs))

            blank_meta = block["blank_meta"] if "blank_meta" in block else (existing["blank_meta"] if existing else None)
            verdict = block["verdict"] if "verdict" in block else (existing["verdict"] if existing else None)
            suggestion = _sanitize_suggestion_obj(
                block["suggestion"] if "suggestion" in block else (existing["suggestion"] if existing else None)
            )
            claim_status = str(block.get("claim_status", (existing or {}).get("claim_status") or "clean"))
            source_kind = str(block.get("source_kind", (existing or {}).get("source_kind") or "ai_reasoned"))
            if source_kind not in {"input", "standard", "reusable", "ai_reasoned"}:
                source_kind = "ai_reasoned"
            source_file_id = str(block.get("source_file_id", (existing or {}).get("source_file_id") or ""))

            with self._connect(db_path) as conn:
                conn.execute(
                    """
                    INSERT INTO document_blocks (
                        id, chapter_id, seq, title, stage, owner, locked, locked_at, locked_by, lock_reason,
                        html_content, ai_baseline_html,
                        raw_summary_html, is_collapsed, slot_keys_json, ref_ids_json,
                        blank_meta_json, verdict_json, suggestion_json,
                        version, claim_status, source_kind, source_file_id, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET
                        chapter_id=excluded.chapter_id,
                        seq=excluded.seq,
                        title=excluded.title,
                        stage=excluded.stage,
                        owner=excluded.owner,
                        locked=excluded.locked,
                        locked_at=excluded.locked_at,
                        locked_by=excluded.locked_by,
                        lock_reason=excluded.lock_reason,
                        html_content=excluded.html_content,
                        ai_baseline_html=excluded.ai_baseline_html,
                        raw_summary_html=excluded.raw_summary_html,
                        is_collapsed=excluded.is_collapsed,
                        slot_keys_json=excluded.slot_keys_json,
                        ref_ids_json=excluded.ref_ids_json,
                        blank_meta_json=excluded.blank_meta_json,
                        verdict_json=excluded.verdict_json,
                        suggestion_json=excluded.suggestion_json,
                        version=COALESCE(document_blocks.version, 1) + 1,
                        claim_status=excluded.claim_status,
                        source_kind=excluded.source_kind,
                        source_file_id=excluded.source_file_id,
                        updated_at=excluded.updated_at
                    """,
                    (
                        bid, chapter_id, seq, title, stage, owner, locked, locked_at, locked_by, lock_reason,
                        html_content, ai_baseline_html,
                        raw_summary_html, is_collapsed, _to_json(merged_keys), _to_json(merged_refs),
                        _to_json(blank_meta) if blank_meta is not None else None,
                        _to_json(verdict) if verdict is not None else None,
                        _to_json(suggestion) if suggestion is not None else None,
                        claim_status,
                        source_kind,
                        source_file_id,
                        now,
                    ),
                )
            saved = self.get_block(project_id, bid) or {"id": bid}
        # Touch meta_db OUTSIDE project_db lock to prevent lock-ordering deadlocks
        if block.get("_touch", True):
            self.touch_project(project_id)
        return saved

    def set_block_suggestion(self, project_id: str, block_id: str, suggestion: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        blk = self.get_block(project_id, block_id)
        if not blk:
            return None
        safe_suggestion = _sanitize_suggestion_obj(suggestion)
        now = utc_now()
        with self._connect(self.project_db_path(project_id)) as conn:
            conn.execute(
                "UPDATE document_blocks SET suggestion_json = ?, updated_at = ? WHERE id = ?",
                (_to_json(safe_suggestion) if safe_suggestion is not None else None, now, block_id),
            )
        return self.get_block(project_id, block_id)

    def accept_block_suggestion(self, project_id: str, block_id: str) -> Optional[Dict[str, Any]]:
        blk = self.get_block(project_id, block_id)
        if not blk or not blk.get("suggestion"):
            return blk
        sug = blk["suggestion"]
        # STRICT GUARD: only apply full replacement HTML, NEVER fall back to truncated plain-text new_excerpt!
        proposed = sug.get("proposed_html") or sug.get("new_html") or sug.get("full_replacement_html")
        new_html = proposed if (isinstance(proposed, str) and proposed.strip()) else blk["html_content"]
        updated = self.upsert_block(
            project_id,
            {
                "id": block_id,
                "owner": "human",
                "html_content": new_html,
                "stage": "ready",
                "blank_meta": None,
                "suggestion": None,
            },
        )
        # Sync linked imported Word comments & rubric lifecycle cleanly
        if sug.get("source") == "docx_comment" or sug.get("comment_id") or sug.get("comment_ids"):
            self.update_imported_comments_status(project_id, block_id=block_id, suggestion_id=str(sug.get("id") or ""), status="accepted")
        if sug.get("source") == "rubric" and sug.get("rubric_id"):
            rid = str(sug["rubric_id"])
            cur_rub = self.get_rubric(project_id, rid)
            if cur_rub:
                self.update_rubric(project_id, rid, status="ok")
        self.log_decision(project_id, "accept_suggestion", "block", block_id, {"suggestion_id": sug.get("id")}, actor="human")
        return updated

    def dismiss_block_suggestion(self, project_id: str, block_id: str) -> Optional[Dict[str, Any]]:
        blk = self.get_block(project_id, block_id)
        if not blk:
            return None
        sug = blk.get("suggestion") or {}
        updated = self.set_block_suggestion(project_id, block_id, None)
        if isinstance(sug, dict):
            if sug.get("source") == "docx_comment" or sug.get("comment_id") or sug.get("comment_ids"):
                self.update_imported_comments_status(project_id, block_id=block_id, suggestion_id=str(sug.get("id") or ""), status="dismissed")
            if sug.get("source") == "rubric" and sug.get("rubric_id"):
                rid = str(sug["rubric_id"])
                cur_rub = self.get_rubric(project_id, rid)
                if cur_rub and cur_rub.get("status") == "patch_ready":
                    self.update_rubric(project_id, rid, status="warn")
        self.log_decision(project_id, "dismiss_suggestion", "block", block_id, {}, actor="human")
        return updated

    def delete_block(self, project_id: str, block_id: str) -> Optional[Dict[str, Any]]:
        blk = self.get_block(project_id, block_id)
        if not blk:
            return None
        with self._connect(self.project_db_path(project_id)) as conn:
            conn.execute("DELETE FROM document_blocks WHERE id = ?", (block_id,))
        self.touch_project(project_id)
        self.log_decision(project_id, "delete_block", "block", block_id, {"chapter_id": blk["chapter_id"], "title": blk["title"]}, actor="human")
        return blk

    # ==================== FILES & DIFFS ====================

    def insert_file(self, project_id: str, file_rec: Dict[str, Any]) -> Dict[str, Any]:
        fid = str(file_rec.get("id") or make_id("file"))
        now = str(file_rec.get("uploaded_at") or utc_now())
        extracted = file_rec.get("extracted_text", [])
        scope = normalize_target_scope(file_rec.get("target_scope"))
        with self._connect(self.project_db_path(project_id)) as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO project_files (
                    id, project_id, folder_cat, filename, stored_path, ext,
                    size_bytes, page_count, sha256, status, note, uploaded_at,
                    extracted_text_json, target_scope_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    fid,
                    project_id,
                    str(file_rec.get("folder_cat") or "方案设计提资"),
                    str(file_rec.get("filename") or "未命名文件"),
                    str(file_rec.get("stored_path") or ""),
                    str(file_rec.get("ext") or ""),
                    int(file_rec.get("size_bytes") or 0),
                    int(file_rec.get("page_count") or 0),
                    str(file_rec.get("sha256") or ""),
                    str(file_rec.get("status") or "active"),
                    str(file_rec.get("note") or ""),
                    now,
                    _to_json(extracted),
                    _to_json(scope),
                ),
            )
        self.touch_project(project_id)
        return self.get_file(project_id, fid) or {"id": fid}

    def get_file(self, project_id: str, file_id: str) -> Optional[Dict[str, Any]]:
        with self._connect(self.project_db_path(project_id), readonly=True) as conn:
            row = conn.execute("SELECT * FROM project_files WHERE id = ?", (file_id,)).fetchone()
            if not row:
                return None
            diffs = conn.execute("SELECT decision, diff_kind FROM file_intake_diffs WHERE file_id = ?", (file_id,)).fetchall()
        d = dict(row)
        d.pop("extracted_text_json", None)
        d["target_scope"] = normalize_target_scope(d.pop("target_scope_json", None))
        d["diffs_count"] = len(diffs)
        d["pending_diffs_count"] = sum(1 for r in diffs if r["decision"] == "pending" and r["diff_kind"] != "UNCHANGED")
        return d

    def list_files(self, project_id: str) -> List[Dict[str, Any]]:
        with self._connect(self.project_db_path(project_id), readonly=True) as conn:
            rows = conn.execute("SELECT * FROM project_files ORDER BY uploaded_at DESC, rowid ASC").fetchall()
            diff_rows = conn.execute("SELECT file_id, decision, diff_kind FROM file_intake_diffs").fetchall()
        counts: Dict[str, Tuple[int, int]] = {}
        for dr in diff_rows:
            tot, pend = counts.get(dr["file_id"], (0, 0))
            tot += 1
            if dr["decision"] == "pending" and dr["diff_kind"] != "UNCHANGED":
                pend += 1
            counts[dr["file_id"]] = (tot, pend)
        out: List[Dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            d.pop("extracted_text_json", None)
            d["target_scope"] = normalize_target_scope(d.pop("target_scope_json", None))
            tot, pend = counts.get(d["id"], (0, 0))
            d["diffs_count"] = tot
            d["pending_diffs_count"] = pend
            out.append(d)
        return out

    def update_file_status(self, project_id: str, file_id: str, status: Optional[str] = None, note: Optional[str] = None) -> None:
        with self._connect(self.project_db_path(project_id)) as conn:
            if status is not None and note is not None:
                conn.execute("UPDATE project_files SET status = ?, note = ? WHERE id = ?", (status, note, file_id))
            elif status is not None:
                conn.execute("UPDATE project_files SET status = ? WHERE id = ?", (status, file_id))
            elif note is not None:
                conn.execute("UPDATE project_files SET note = ? WHERE id = ?", (note, file_id))

    def insert_file_diff(self, project_id: str, diff: Dict[str, Any]) -> Dict[str, Any]:
        did = str(diff.get("id") or make_id("diff"))
        with self._connect(self.project_db_path(project_id)) as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO file_intake_diffs (
                    id, file_id, slot_key, slot_label, old_val, old_file, new_val,
                    unit, page, quote, diff_kind, decision, decided_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    did,
                    str(diff["file_id"]),
                    str(diff["slot_key"]),
                    str(diff.get("slot_label") or diff["slot_key"]),
                    None if diff.get("old_val") is None else str(diff["old_val"]),
                    str(diff.get("old_file") or ""),
                    None if diff.get("new_val") is None else str(diff["new_val"]),
                    str(diff.get("unit") or ""),
                    str(diff.get("page") or ""),
                    str(diff.get("quote") or ""),
                    str(diff.get("diff_kind") or "CONFLICT"),
                    str(diff.get("decision") or "pending"),
                    diff.get("decided_at"),
                ),
            )
            row = conn.execute("SELECT * FROM file_intake_diffs WHERE id = ?", (did,)).fetchone()
        return dict(row) if row else {"id": did}

    def list_file_diffs(self, project_id: str, file_id: Optional[str] = None) -> List[Dict[str, Any]]:
        with self._connect(self.project_db_path(project_id), readonly=True) as conn:
            if file_id:
                rows = conn.execute(
                    "SELECT * FROM file_intake_diffs WHERE file_id = ? ORDER BY rowid ASC",
                    (file_id,),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM file_intake_diffs ORDER BY rowid ASC").fetchall()
        return [dict(r) for r in rows]

    def update_file_diff_decision(self, project_id: str, diff_id: str, decision: str) -> Optional[Dict[str, Any]]:
        now = utc_now()
        with self._connect(self.project_db_path(project_id)) as conn:
            conn.execute(
                "UPDATE file_intake_diffs SET decision = ?, decided_at = ? WHERE id = ?",
                (decision, now, diff_id),
            )
            row = conn.execute("SELECT * FROM file_intake_diffs WHERE id = ?", (diff_id,)).fetchone()
        return dict(row) if row else None

    def delete_file(self, project_id: str, file_id: str) -> Optional[Dict[str, Any]]:
        fl = self.get_file(project_id, file_id)
        if not fl:
            return None
        with self._connect(self.project_db_path(project_id)) as conn:
            conn.execute("DELETE FROM file_intake_diffs WHERE file_id = ?", (file_id,))
            conn.execute("DELETE FROM project_files WHERE id = ?", (file_id,))
        sp = str(fl.get("stored_path") or "").strip()
        if sp:
            try:
                p = Path(sp).resolve()
                up_root = self.project_uploads_dir(project_id).resolve()
                if p.is_file() and (up_root in p.parents):
                    p.unlink()
            except Exception:
                pass
        self.touch_project(project_id)
        self.log_decision(project_id, "delete_file", "file", file_id, {"filename": fl.get("filename", "")}, actor="human")
        return fl

    # ==================== REF SOURCES & FTS5 ====================

    def _row_to_ref(self, row: sqlite3.Row) -> Dict[str, Any]:
        d = dict(row)
        d["adopted"] = bool(d["adopted"])
        d["clauses"] = _from_json(d.pop("clauses_json", "[]"), [])
        return d

    def bulk_upsert_refs(self, project_id: str, refs: List[Dict[str, Any]]) -> int:
        """Insert/update many ref_sources + ref_sources_fts entries in a single transaction."""
        if not refs:
            return 0
        now = utc_now()
        with self._connect(self.project_db_path(project_id)) as conn:
            for ref in refs:
                rid = str(ref.get("id") or make_id("ref"))
                created = str(ref.get("created_at") or now)
                code = str(ref.get("code") or rid)
                title = str(ref.get("title") or code)
                summary = str(ref.get("summary") or "")
                clauses = ref.get("clauses") or []
                full_text = str(ref.get("full_text") or "")
                if not full_text:
                    parts = [code, title, summary]
                    for cl in clauses:
                        if isinstance(cl, dict):
                            parts.append(f"{cl.get('clause_no', '')} {cl.get('title', '')} {cl.get('text', '')} {cl.get('commentary', '')}")
                    full_text = "\n".join(p for p in parts if p)
                search_tokens = build_fts_tokens(f"{code} {title} {summary} {full_text}")
                conn.execute(
                    """
                    INSERT INTO ref_sources (
                        id, ref_type, code, title, status, superseded_by, publisher,
                        pub_date, url, adopted, clauses_json, summary, full_text, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET
                        ref_type=excluded.ref_type,
                        code=excluded.code,
                        title=excluded.title,
                        status=excluded.status,
                        superseded_by=excluded.superseded_by,
                        publisher=excluded.publisher,
                        pub_date=excluded.pub_date,
                        url=excluded.url,
                        adopted=excluded.adopted,
                        clauses_json=excluded.clauses_json,
                        summary=excluded.summary,
                        full_text=excluded.full_text
                    """,
                    (
                        rid,
                        str(ref.get("ref_type") or "standard"),
                        code,
                        title,
                        str(ref.get("status") or "current"),
                        str(ref.get("superseded_by") or ""),
                        str(ref.get("publisher") or ""),
                        str(ref.get("pub_date") or ""),
                        str(ref.get("url") or ""),
                        int(bool(ref.get("adopted", False))),
                        _to_json(clauses),
                        summary,
                        full_text,
                        created,
                    ),
                )
                conn.execute("DELETE FROM ref_sources_fts WHERE id = ?", (rid,))
                conn.execute(
                    "INSERT INTO ref_sources_fts (id, code, title, summary, full_text, search_tokens) VALUES (?, ?, ?, ?, ?, ?)",
                    (rid, code, title, summary, full_text, search_tokens),
                )
        return len(refs)

    def upsert_ref(self, project_id: str, ref: Dict[str, Any]) -> Dict[str, Any]:
        rid = str(ref.get("id") or make_id("ref"))
        now = str(ref.get("created_at") or utc_now())
        code = str(ref.get("code") or rid)
        title = str(ref.get("title") or code)
        summary = str(ref.get("summary") or "")
        clauses = ref.get("clauses") or []
        full_text = str(ref.get("full_text") or "")
        if not full_text:
            parts = [code, title, summary]
            for cl in clauses:
                if isinstance(cl, dict):
                    parts.append(f"{cl.get('clause_no', '')} {cl.get('title', '')} {cl.get('text', '')} {cl.get('commentary', '')}")
            full_text = "\n".join(p for p in parts if p)
        search_tokens = build_fts_tokens(f"{code} {title} {summary} {full_text}")

        with self._connect(self.project_db_path(project_id)) as conn:
            conn.execute(
                """
                INSERT INTO ref_sources (
                    id, ref_type, code, title, status, superseded_by, publisher,
                    pub_date, url, adopted, clauses_json, summary, full_text, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    ref_type=excluded.ref_type,
                    code=excluded.code,
                    title=excluded.title,
                    status=excluded.status,
                    superseded_by=excluded.superseded_by,
                    publisher=excluded.publisher,
                    pub_date=excluded.pub_date,
                    url=excluded.url,
                    adopted=excluded.adopted,
                    clauses_json=excluded.clauses_json,
                    summary=excluded.summary,
                    full_text=excluded.full_text
                """,
                (
                    rid,
                    str(ref.get("ref_type") or "standard"),
                    code,
                    title,
                    str(ref.get("status") or "current"),
                    str(ref.get("superseded_by") or ""),
                    str(ref.get("publisher") or ""),
                    str(ref.get("pub_date") or ""),
                    str(ref.get("url") or ""),
                    int(bool(ref.get("adopted", False))),
                    _to_json(clauses),
                    summary,
                    full_text,
                    now,
                ),
            )
            conn.execute("DELETE FROM ref_sources_fts WHERE id = ?", (rid,))
            conn.execute(
                "INSERT INTO ref_sources_fts (id, code, title, summary, full_text, search_tokens) VALUES (?, ?, ?, ?, ?, ?)",
                (rid, code, title, summary, full_text, search_tokens),
            )
            row = conn.execute("SELECT * FROM ref_sources WHERE id = ?", (rid,)).fetchone()
        return self._row_to_ref(row) if row else {"id": rid}

    def get_ref(self, project_id: str, ref_id: str) -> Optional[Dict[str, Any]]:
        with self._connect(self.project_db_path(project_id), readonly=True) as conn:
            row = conn.execute("SELECT * FROM ref_sources WHERE id = ?", (ref_id,)).fetchone()
        return self._row_to_ref(row) if row else None

    def list_refs(
        self,
        project_id: str,
        ref_type: Optional[str] = None,
        adopted_only: bool = False,
    ) -> List[Dict[str, Any]]:
        sql = "SELECT * FROM ref_sources WHERE 1=1"
        params: List[Any] = []
        if ref_type and ref_type != "all":
            sql += " AND ref_type = ?"
            params.append(ref_type)
        if adopted_only:
            sql += " AND adopted = 1"
        sql += " ORDER BY CASE ref_type WHEN 'uploaded' THEN 0 WHEN 'policy' THEN 1 WHEN 'standard' THEN 2 WHEN 'local' THEN 3 WHEN 'web' THEN 4 ELSE 5 END, adopted DESC, id ASC"
        with self._connect(self.project_db_path(project_id), readonly=True) as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._row_to_ref(r) for r in rows]

    def search_refs(
        self,
        project_id: str,
        query: str = "",
        ref_type: Optional[str] = None,
        adopted_only: bool = False,
        limit: int = 30,
    ) -> List[Dict[str, Any]]:
        from . import ref_engine

        return ref_engine.search_refs(
            self,
            project_id,
            query=query,
            ref_type=ref_type,
            adopted_only=adopted_only,
            limit=limit,
        )

    def set_ref_adopted(self, project_id: str, ref_id: str, adopted: bool) -> Optional[Dict[str, Any]]:
        with self._connect(self.project_db_path(project_id)) as conn:
            conn.execute("UPDATE ref_sources SET adopted = ? WHERE id = ?", (1 if adopted else 0, ref_id))
            row = conn.execute("SELECT * FROM ref_sources WHERE id = ?", (ref_id,)).fetchone()
        return self._row_to_ref(row) if row else None

    def delete_ref(self, project_id: str, ref_id: str) -> bool:
        with self._connect(self.project_db_path(project_id)) as conn:
            cur = conn.execute("DELETE FROM ref_sources WHERE id = ?", (str(ref_id),))
            conn.execute("DELETE FROM ref_sources_fts WHERE id = ?", (str(ref_id),))
            return cur.rowcount > 0

    # ==================== INTERFACES ====================

    def list_interfaces(self, project_id: str) -> List[Dict[str, Any]]:
        with self._connect(self.project_db_path(project_id), readonly=True) as conn:
            rows = conn.execute(
                "SELECT * FROM interface_contracts ORDER BY CASE status WHEN 'pending' THEN 0 ELSE 1 END, created_at DESC"
            ).fetchall()
        return [dict(r) for r in rows]

    def upsert_interface(self, project_id: str, ifc: Dict[str, Any]) -> Dict[str, Any]:
        iid = str(ifc.get("id") or make_id("ifc"))
        now = str(ifc.get("created_at") or utc_now())
        with self._connect(self.project_db_path(project_id)) as conn:
            conn.execute(
                """
                INSERT INTO interface_contracts (
                    id, from_discipline, from_chapter, to_discipline, to_chapter,
                    param_key, old_val, new_val, impact_note, status, signed_by, signed_at, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    old_val=excluded.old_val,
                    new_val=excluded.new_val,
                    impact_note=excluded.impact_note,
                    status=excluded.status,
                    signed_by=excluded.signed_by,
                    signed_at=excluded.signed_at
                """,
                (
                    iid,
                    str(ifc.get("from_discipline") or "暖通专业"),
                    str(ifc.get("from_chapter") or "ch05"),
                    str(ifc.get("to_discipline") or "电气专业"),
                    str(ifc.get("to_chapter") or "ch05"),
                    str(ifc.get("param_key") or ""),
                    str(ifc.get("old_val") or ""),
                    str(ifc.get("new_val") or ""),
                    str(ifc.get("impact_note") or ""),
                    str(ifc.get("status") or "pending"),
                    str(ifc.get("signed_by") or ""),
                    str(ifc.get("signed_at") or ""),
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM interface_contracts WHERE id = ?", (iid,)).fetchone()
        return dict(row) if row else {"id": iid}

    def sign_interface(self, project_id: str, interface_id: str, signed_by: str = "电气专业负责人", note: str = "") -> Optional[Dict[str, Any]]:
        now = utc_now()
        with self._connect(self.project_db_path(project_id)) as conn:
            row = conn.execute("SELECT * FROM interface_contracts WHERE id = ?", (interface_id,)).fetchone()
            if not row:
                return None
            impact_note = row["impact_note"]
            if note:
                impact_note = f"{impact_note} 【签认备注：{note}】"
            conn.execute(
                "UPDATE interface_contracts SET status='signed', signed_by=?, signed_at=?, impact_note=? WHERE id=?",
                (signed_by, now, impact_note, interface_id),
            )
            updated = conn.execute("SELECT * FROM interface_contracts WHERE id = ?", (interface_id,)).fetchone()
        self.log_decision(project_id, "sign_interface", "interface", interface_id, {"signed_by": signed_by}, actor="human")
        return dict(updated) if updated else None

    # ==================== REVIEW RUBRICS ====================

    def _row_to_rubric(self, row: sqlite3.Row) -> Dict[str, Any]:
        d = dict(row)
        d["is_team_pinned"] = bool(d["is_team_pinned"])
        return d

    def list_rubrics(self, project_id: str) -> List[Dict[str, Any]]:
        with self._connect(self.project_db_path(project_id), readonly=True) as conn:
            rows = conn.execute(
                "SELECT * FROM review_rubrics ORDER BY is_team_pinned DESC, created_at DESC"
            ).fetchall()
        return [self._row_to_rubric(r) for r in rows]

    def get_rubric(self, project_id: str, rubric_id: str) -> Optional[Dict[str, Any]]:
        with self._connect(self.project_db_path(project_id), readonly=True) as conn:
            row = conn.execute("SELECT * FROM review_rubrics WHERE id = ?", (rubric_id,)).fetchone()
        return self._row_to_rubric(row) if row else None

    def upsert_rubric(self, project_id: str, rubric: Dict[str, Any]) -> Dict[str, Any]:
        rid = str(rubric.get("id") or make_id("rub"))
        now = utc_now()
        created = str(rubric.get("created_at") or now)
        raw_scope = rubric.get("scope_chapters")
        if isinstance(raw_scope, (list, tuple)):
            scope_str = ",".join(str(x).strip() for x in raw_scope if str(x).strip()) or "all"
        else:
            scope_str = str(raw_scope or "all").strip() or "all"
        with self._connect(self.project_db_path(project_id)) as conn:
            conn.execute(
                """
                INSERT INTO review_rubrics (
                    id, category, question, scope_chapters, status, finding_detail,
                    suggested_patch_block_id, suggested_patch_html, is_team_pinned, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    category=excluded.category,
                    question=excluded.question,
                    scope_chapters=excluded.scope_chapters,
                    status=excluded.status,
                    finding_detail=excluded.finding_detail,
                    suggested_patch_block_id=excluded.suggested_patch_block_id,
                    suggested_patch_html=excluded.suggested_patch_html,
                    is_team_pinned=excluded.is_team_pinned,
                    updated_at=excluded.updated_at
                """,
                (
                    rid,
                    str(rubric.get("category") or "专家审校"),
                    str(rubric.get("question") or ""),
                    scope_str,
                    str(rubric.get("status") or "pending"),
                    str(rubric.get("finding_detail") or ""),
                    str(rubric.get("suggested_patch_block_id") or ""),
                    str(rubric.get("suggested_patch_html") or ""),
                    int(bool(rubric.get("is_team_pinned", False))),
                    created,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM review_rubrics WHERE id = ?", (rid,)).fetchone()
        return self._row_to_rubric(row) if row else {"id": rid}

    def update_rubric(self, project_id: str, rubric_id: str, **fields: Any) -> Optional[Dict[str, Any]]:
        existing = self.get_rubric(project_id, rubric_id)
        if not existing:
            return None
        merged = dict(existing)
        merged.update(fields)
        return self.upsert_rubric(project_id, merged)

    def delete_rubric(self, project_id: str, rubric_id: str) -> bool:
        with self._connect(self.project_db_path(project_id)) as conn:
            cur = conn.execute("DELETE FROM review_rubrics WHERE id = ?", (rubric_id,))
            deleted = cur.rowcount > 0
        if deleted:
            self.log_decision(project_id, "delete_rubric", "rubric", rubric_id, {}, actor="human")
        return deleted

    def sync_rubric_to_pack_yaml(self, project_id: str, rubric: Dict[str, Any], pinned: bool) -> bool:
        """Persist a team-pinned rubric item into packs/<pack_id>/review_rubric.yaml (atomic write)."""
        proj = self.get_project(project_id)
        pack_id = proj["pack_id"] if proj else "edu-school"
        pdir = self.config.writable_pack_dir(pack_id)
        yaml_path = pdir / "review_rubric.yaml"

        raw = self._read_yaml(yaml_path)
        if raw is None:
            # Read seed from pack's own review_rubric.yaml before falling back to pack-specific defaults
            seed_path = self.config.pack_dir(pack_id) / "review_rubric.yaml"
            if seed_path.exists() and seed_path.resolve() != yaml_path.resolve():
                raw = self._read_yaml(seed_path)
        wrap_key: Optional[str] = None
        if isinstance(raw, dict):
            for k in ("rubrics", "items", "review_rubrics"):
                if isinstance(raw.get(k), list):
                    wrap_key = k
                    items = list(raw[k])
                    break
            else:
                wrap_key = "rubrics"
                items = []
        elif isinstance(raw, list):
            items = list(raw)
        else:
            wrap_key = "rubrics"
            pack_defaults = (
                DEFAULT_INDUSTRIAL_PARK_RUBRICS
                if pack_id == "industrial-park"
                else (DEFAULT_HOSPITAL_RUBRICS if pack_id == "hospital" else DEFAULT_REVIEW_RUBRICS)
            )
            items = [dict(x) for x in pack_defaults]

        q_text = rubric["question"].strip()
        rid = rubric["id"]
        # Remove existing matching entry
        filtered = [
            it for it in items
            if not (isinstance(it, dict) and (it.get("id") == rid or str(it.get("question") or it.get("q") or "").strip() == q_text))
        ]
        if pinned:
            filtered.append(
                {
                    "id": rid,
                    "category": rubric.get("category") or "专家审校",
                    "question": q_text,
                    "scope_chapters": rubric.get("scope_chapters") or "all",
                    "is_team_pinned": True,
                }
            )
        out_obj: Any
        if wrap_key and isinstance(raw, dict):
            out_obj = dict(raw)
            out_obj[wrap_key] = filtered
        elif wrap_key:
            out_obj = {wrap_key: filtered}
        else:
            out_obj = filtered

        tmp_path = yaml_path.with_suffix(".yaml.tmp")
        with tmp_path.open("w", encoding="utf-8") as f:
            yaml.safe_dump(out_obj, f, allow_unicode=True, sort_keys=False)
        tmp_path.replace(yaml_path)
        return True

    # ==================== LINT FINDINGS ====================

    def replace_lint_findings(self, project_id: str, findings: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        now = utc_now()
        with self._connect(self.project_db_path(project_id)) as conn:
            conn.execute("DELETE FROM lint_findings")
            for f in findings:
                conn.execute(
                    """
                    INSERT INTO lint_findings (
                        id, rule_id, severity, chapter_id, block_id, title, detail,
                        matched_text, fix_action, auto_fixable, status, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(f.get("id") or make_id("lint")),
                        str(f.get("rule_id") or "V1"),
                        str(f.get("severity") or "error"),
                        str(f.get("chapter_id") or ""),
                        str(f.get("block_id") or ""),
                        str(f.get("title") or ""),
                        str(f.get("detail") or ""),
                        str(f.get("matched_text") or ""),
                        str(f.get("fix_action") or ""),
                        int(bool(f.get("auto_fixable", False))),
                        str(f.get("status") or "open"),
                        now,
                    ),
                )
            rows = conn.execute("SELECT * FROM lint_findings ORDER BY rule_id ASC, rowid ASC").fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["auto_fixable"] = bool(d["auto_fixable"])
            out.append(d)
        return out

    def list_lint_findings(self, project_id: str) -> List[Dict[str, Any]]:
        with self._connect(self.project_db_path(project_id), readonly=True) as conn:
            rows = conn.execute("SELECT * FROM lint_findings ORDER BY rule_id ASC, rowid ASC").fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["auto_fixable"] = bool(d["auto_fixable"])
            out.append(d)
        return out

    # ==================== WAVE JOBS, BLIND REVIEWS, CHAT, DECISIONS ====================

    def create_wave_job(self, project_id: str, chapters_state: List[Dict[str, Any]]) -> Dict[str, Any]:
        jid = make_id("wave")
        now = utc_now()
        with self._connect(self.project_db_path(project_id)) as conn:
            conn.execute(
                """
                INSERT INTO wave_jobs (id, status, current_wave, chapters_json, logs_json, started_at, finished_at, updated_at)
                VALUES (?, 'running', 1, ?, ?, ?, NULL, ?)
                """,
                (jid, _to_json(chapters_state), _to_json([f"[{now}] 启动 Wave 1→2→3 编排任务"]), now, now),
            )
        return self.get_latest_wave_job(project_id) or {"id": jid}

    def update_wave_job(self, project_id: str, job_id: str, **fields: Any) -> Optional[Dict[str, Any]]:
        now = utc_now()
        with self._connect(self.project_db_path(project_id)) as conn:
            row = conn.execute("SELECT * FROM wave_jobs WHERE id = ?", (job_id,)).fetchone()
            if not row:
                return None
            status = fields.get("status", row["status"])
            current_wave = fields.get("current_wave", row["current_wave"])
            chapters_json = _to_json(fields["chapters"]) if "chapters" in fields else row["chapters_json"]
            logs = _from_json(row["logs_json"], [])
            if "append_log" in fields and fields["append_log"]:
                logs.append(str(fields["append_log"]))
            if "logs" in fields and isinstance(fields["logs"], list):
                logs = fields["logs"]
            finished_at = fields.get("finished_at", row["finished_at"])
            conn.execute(
                """
                UPDATE wave_jobs
                SET status=?, current_wave=?, chapters_json=?, logs_json=?, finished_at=?, updated_at=?
                WHERE id=?
                """,
                (status, current_wave, chapters_json, _to_json(logs), finished_at, now, job_id),
            )
            updated = conn.execute("SELECT * FROM wave_jobs WHERE id = ?", (job_id,)).fetchone()
        if not updated:
            return None
        d = dict(updated)
        d["chapters"] = _from_json(d.pop("chapters_json", "[]"), [])
        d["logs"] = _from_json(d.pop("logs_json", "[]"), [])
        return d

    def get_latest_wave_job(self, project_id: str) -> Optional[Dict[str, Any]]:
        with self._connect(self.project_db_path(project_id), readonly=True) as conn:
            row = conn.execute("SELECT * FROM wave_jobs ORDER BY updated_at DESC, rowid DESC LIMIT 1").fetchone()
        if not row:
            return None
        d = dict(row)
        d["chapters"] = _from_json(d.pop("chapters_json", "[]"), [])
        d["logs"] = _from_json(d.pop("logs_json", "[]"), [])
        return d

    def has_running_wave_job(self, project_id: str) -> Optional[Dict[str, Any]]:
        db_path = self.project_db_path(project_id)
        if not db_path.exists():
            return None
        with self._connect(db_path, readonly=True) as conn:
            row = conn.execute(
                "SELECT * FROM wave_jobs WHERE status = 'running' ORDER BY updated_at DESC, rowid DESC LIMIT 1"
            ).fetchone()
        if not row:
            return None
        d = dict(row)
        d["chapters"] = _from_json(d.pop("chapters_json", "[]"), [])
        d["logs"] = _from_json(d.pop("logs_json", "[]"), [])
        return d

    def mark_interrupted_wave_jobs(self) -> int:
        """Mark any leftover wave_jobs with status='running' across all projects as 'interrupted' on startup."""
        with self._connect(self.config.meta_db_path, readonly=True) as conn:
            pids = [str(r["id"]) for r in conn.execute("SELECT id FROM projects").fetchall()]
        now = utc_now()
        interrupted_count = 0
        for pid in pids:
            db_path = self.project_db_path(pid)
            if not db_path.exists():
                continue
            try:
                with self._connect(db_path) as conn:
                    rows = conn.execute("SELECT id, logs_json FROM wave_jobs WHERE status = 'running'").fetchall()
                    for row in rows:
                        logs = _from_json(row["logs_json"], [])
                        if not isinstance(logs, list):
                            logs = []
                        logs.append(f"[{now}] 服务重启，未完成的波次生成任务已标记为中断（interrupted）")
                        conn.execute(
                            """
                            UPDATE wave_jobs
                            SET status = 'interrupted', logs_json = ?, finished_at = ?, updated_at = ?
                            WHERE id = ?
                            """,
                            (_to_json(logs), now, now, row["id"]),
                        )
                        interrupted_count += 1
            except Exception:
                continue
        return interrupted_count

    def save_blind_review(self, project_id: str, review: Dict[str, Any]) -> Dict[str, Any]:
        rid = str(review.get("id") or make_id("br"))
        now = utc_now()
        with self._connect(self.project_db_path(project_id)) as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO blind_reviews (id, chapter_id, model, summary, items_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    rid,
                    str(review.get("chapter_id") or ""),
                    str(review.get("model") or "deepseek-reasoner"),
                    str(review.get("summary") or ""),
                    _to_json(review.get("items") or []),
                    now,
                ),
            )
        return self.get_latest_blind_review(project_id) or review

    def get_latest_blind_review(self, project_id: str) -> Optional[Dict[str, Any]]:
        with self._connect(self.project_db_path(project_id), readonly=True) as conn:
            row = conn.execute("SELECT * FROM blind_reviews ORDER BY created_at DESC, rowid DESC LIMIT 1").fetchone()
        if not row:
            return None
        d = dict(row)
        d["items"] = _from_json(d.pop("items_json", "[]"), [])
        return d

    def append_chat_message(
        self,
        project_id: str,
        role: str,
        content: str,
        chapter_id: str = "",
        block_id: str = "",
        meta: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        now = utc_now()
        with self._connect(self.project_db_path(project_id)) as conn:
            cur = conn.execute(
                """
                INSERT INTO chat_messages (role, content, chapter_id, block_id, meta_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (role, content, chapter_id or "", block_id or "", _to_json(meta or {}), now),
            )
            mid = cur.lastrowid
        return {"id": mid, "role": role, "content": content, "chapter_id": chapter_id, "block_id": block_id, "meta": meta or {}, "created_at": now}

    def list_chat_messages(self, project_id: str, limit: int = 50) -> List[Dict[str, Any]]:
        with self._connect(self.project_db_path(project_id), readonly=True) as conn:
            rows = conn.execute(
                "SELECT * FROM chat_messages ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        out = []
        for r in reversed(rows):
            d = dict(r)
            d["meta"] = _from_json(d.pop("meta_json", "{}"), {})
            out.append(d)
        return out

    def log_decision(
        self,
        project_id: str,
        action: str,
        entity_type: str,
        entity_id: str,
        detail: Dict[str, Any],
        actor: str = "human",
    ) -> None:
        now = utc_now()
        with self._connect(self.project_db_path(project_id)) as conn:
            conn.execute(
                """
                INSERT INTO decisions (action, entity_type, entity_id, detail_json, actor, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (action, entity_type, entity_id, _to_json(detail), actor, now),
            )

    def list_decisions(self, project_id: str, limit: int = 50) -> List[Dict[str, Any]]:
        with self._connect(self.project_db_path(project_id), readonly=True) as conn:
            rows = conn.execute("SELECT * FROM decisions ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["detail"] = _from_json(d.pop("detail_json", "{}"), {})
            out.append(d)
        return out

    # ==================== VERSION SNAPSHOTS, DIFF & ROLLBACK ====================

    @staticmethod
    def _strip_plain_len(html: str) -> int:
        txt = re.sub(r"<[^>]+>", "", html or "")
        txt = re.sub(r"\s+", "", txt)
        return len(txt)

    @staticmethod
    def _html_to_diff_lines(html_str: str) -> List[str]:
        """Convert block HTML into clean plain-text prose lines for unified_diff comparison."""
        if not html_str:
            return []
        s = re.sub(r"(?i)<br\s*/?>", "\n", str(html_str))
        s = re.sub(r"(?i)</(?:p|div|li|tr|h[1-6]|blockquote|pre|section|article|dt|dd)>", "\n", s)
        s = re.sub(r"(?i)</(?:td|th)>", " | ", s)
        s = re.sub(r"<[^>]+>", "", s)
        s = html_lib.unescape(s)
        lines: List[str] = []
        for raw_ln in s.splitlines():
            clean = re.sub(r"[ \t\r\f\v\u00a0\ufeff]+", " ", raw_ln).strip()
            clean = re.sub(r"\s*\|\s*$", "", clean).strip()
            if not clean:
                continue
            if len(clean) > 100:
                # Split long prose paragraphs on Chinese/English sentence boundaries so single-sentence edits diff cleanly
                parts = re.split(r"(?<=[。！？；])\s*", clean)
                for p in parts:
                    p_clean = p.strip()
                    if p_clean:
                        lines.append(p_clean)
            else:
                lines.append(clean)
        return lines

    @classmethod
    def _build_block_text_diff(cls, snap_html: str, cur_html: str, status: str) -> Dict[str, List[str]]:
        snap_lines = cls._html_to_diff_lines(snap_html)
        cur_lines = cls._html_to_diff_lines(cur_html)
        max_lines = 60
        max_diff = 120

        if status == "added":
            added = cur_lines[:max_lines]
            diff_lines = [f"+{ln}" for ln in added]
            if len(cur_lines) > max_lines:
                diff_lines.append(f"...（其余 {len(cur_lines) - max_lines} 行已省略）")
            return {"removed_lines": [], "added_lines": added, "diff_lines": diff_lines}

        if status == "removed":
            removed = snap_lines[:max_lines]
            diff_lines = [f"-{ln}" for ln in removed]
            if len(snap_lines) > max_lines:
                diff_lines.append(f"...（其余 {len(snap_lines) - max_lines} 行已省略）")
            return {"removed_lines": removed, "added_lines": [], "diff_lines": diff_lines}

        raw_diff = list(difflib.unified_diff(snap_lines, cur_lines, lineterm="", n=1))
        # Skip the first two unified_diff file header lines ('--- ', '+++ ')
        body_diff = [ln for ln in raw_diff if not ln.startswith("--- ") and not ln.startswith("+++ ") and ln not in {"---", "+++"}]
        removed_lines = [ln[1:] for ln in body_diff if ln.startswith("-")][:max_lines]
        added_lines = [ln[1:] for ln in body_diff if ln.startswith("+")][:max_lines]
        diff_lines = body_diff[:max_diff]
        if len(body_diff) > max_diff:
            diff_lines.append(f"...（其余 {len(body_diff) - max_diff} 行差异已省略）")
        if not diff_lines and (snap_html or "") != (cur_html or ""):
            diff_lines = ["~ 正文格式/标记属性已更新（纯文本内容无行级增删）"]
        return {
            "removed_lines": removed_lines,
            "added_lines": added_lines,
            "diff_lines": diff_lines,
        }

    def create_snapshot(
        self,
        project_id: str,
        label: str = "",
        trigger_type: str = "manual",
        vitals: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Capture a full atomic version snapshot of slots, document_blocks, interface_contracts & vitals."""
        trig = str(trigger_type or "manual").strip()
        if trig not in {"manual", "auto_wave", "auto_diff", "pre_restore"}:
            trig = "manual"
        now = utc_now()
        sid = make_id("snap")
        clean_label = str(label or "").strip()
        if not clean_label:
            prefix = {
                "manual": "手动快照",
                "auto_wave": "波次生成自动快照",
                "auto_diff": "提资采纳前自动备份",
                "pre_restore": "回滚前自动备份",
            }.get(trig, "版本快照")
            clean_label = f"{prefix} {now[11:19]}"

        slots = self.list_slots(project_id)
        blocks = self.get_all_blocks(project_id)
        interfaces = self.list_interfaces(project_id)
        schemes = self.list_schemes(project_id)

        if vitals is None:
            proj = self.get_project(project_id)
            pack_id = (proj.get("pack_id") if proj else None) or "edu-school"
            smap = {s["slot_key"]: s for s in slots}
            def _sv(k: str) -> Any:
                s = smap.get(k)
                return None if (not s or s.get("status") == "missing") else s.get("value")
            if pack_id == "industrial-park":
                ps = f"{_sv('site_area_mu')} 亩" if _sv("site_area_mu") is not None else "待补 亩"
            elif pack_id == "hospital":
                ps = f"{_sv('bed_count')} 床" if _sv("bed_count") is not None else "待补 床"
            else:
                ps = f"{_sv('class_count')} 班" if _sv("class_count") is not None else "待补 班"
            vitals_obj: Dict[str, Any] = {
                "pack_id": pack_id,
                "primary_scale_label": ps,
                "total_area": _sv("total_area"),
                "total_investment": _sv("total_investment"),
                "dscr": _sv("dscr"),
            }
        else:
            vitals_obj = dict(vitals)

        total_chars = sum(self._strip_plain_len(b.get("html_content") or "") for b in blocks)
        summary = {
            "slot_count": len(slots),
            "confirmed_slots": sum(1 for s in slots if s.get("status") in {"confirmed", "derived"}),
            "block_count": len(blocks),
            "ready_blocks": sum(1 for b in blocks if b.get("stage") == "ready"),
            "locked_blocks": sum(1 for b in blocks if b.get("locked")),
            "total_chars": total_chars,
            "interface_count": len(interfaces),
            "scheme_count": len(schemes),
            "primary_scale_label": vitals_obj.get("primary_scale_label") or "",
            "total_investment": vitals_obj.get("total_investment"),
        }
        payload = {
            "slots": slots,
            "blocks": blocks,
            "interfaces": interfaces,
            "schemes": schemes,
            "vitals": vitals_obj,
        }

        with self._connect(self.project_db_path(project_id)) as conn:
            conn.execute(
                """
                INSERT INTO project_snapshots (id, label, trigger_type, summary_json, payload_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (sid, clean_label, trig, _to_json(summary), _to_json(payload), now),
            )
        return {
            "id": sid,
            "label": clean_label,
            "trigger_type": trig,
            "summary": summary,
            "created_at": now,
        }

    def list_snapshots(self, project_id: str, limit: int = 50) -> List[Dict[str, Any]]:
        with self._connect(self.project_db_path(project_id), readonly=True) as conn:
            rows = conn.execute(
                "SELECT id, label, trigger_type, summary_json, created_at FROM project_snapshots ORDER BY created_at DESC, rowid DESC LIMIT ?",
                (limit,),
            ).fetchall()
        out: List[Dict[str, Any]] = []
        for r in rows:
            out.append(
                {
                    "id": r["id"],
                    "label": r["label"],
                    "trigger_type": r["trigger_type"],
                    "summary": _from_json(r["summary_json"], {}),
                    "created_at": r["created_at"],
                }
            )
        return out

    def get_snapshot(self, project_id: str, snapshot_id: str, include_payload: bool = True) -> Optional[Dict[str, Any]]:
        with self._connect(self.project_db_path(project_id), readonly=True) as conn:
            row = conn.execute(
                "SELECT * FROM project_snapshots WHERE id = ?", (snapshot_id,)
            ).fetchone()
        if not row:
            return None
        res: Dict[str, Any] = {
            "id": row["id"],
            "label": row["label"],
            "trigger_type": row["trigger_type"],
            "summary": _from_json(row["summary_json"], {}),
            "created_at": row["created_at"],
        }
        if include_payload:
            res["payload"] = _from_json(row["payload_json"], {})
        return res

    def diff_snapshot(self, project_id: str, snapshot_id: str) -> Dict[str, Any]:
        """Compare a stored snapshot against the live project slots and document blocks."""
        snap = self.get_snapshot(project_id, snapshot_id, include_payload=True)
        if not snap:
            raise KeyError(f"Snapshot not found: {snapshot_id}")
        payload = snap.get("payload") or {}
        snap_slots = {s["slot_key"]: s for s in (payload.get("slots") or []) if isinstance(s, dict) and s.get("slot_key")}
        cur_slots = {s["slot_key"]: s for s in self.list_slots(project_id)}

        slot_diffs: List[Dict[str, Any]] = []
        for sk in sorted(set(snap_slots.keys()) | set(cur_slots.keys())):
            ss = snap_slots.get(sk)
            cs = cur_slots.get(sk)
            s_val = None if (not ss or ss.get("status") == "missing") else ss.get("value")
            c_val = None if (not cs or cs.get("status") == "missing") else cs.get("value")
            if s_val != c_val:
                ref_s = cs or ss or {}
                slot_diffs.append(
                    {
                        "slot_key": sk,
                        "label": ref_s.get("label") or sk,
                        "unit": ref_s.get("unit") or "",
                        "snap_val": s_val,
                        "current_val": c_val,
                    }
                )

        snap_blocks = {b["id"]: b for b in (payload.get("blocks") or []) if isinstance(b, dict) and b.get("id")}
        cur_blocks = {b["id"]: b for b in self.get_all_blocks(project_id)}

        block_diffs: List[Dict[str, Any]] = []
        added_cnt = 0
        removed_cnt = 0
        modified_cnt = 0
        for bid in sorted(set(snap_blocks.keys()) | set(cur_blocks.keys())):
            sb = snap_blocks.get(bid)
            cb = cur_blocks.get(bid)
            if sb is None and cb is not None:
                added_cnt += 1
                tdiff = self._build_block_text_diff("", cb.get("html_content") or "", "added")
                block_diffs.append(
                    {
                        "block_id": bid,
                        "chapter_id": cb.get("chapter_id") or "",
                        "title": cb.get("title") or bid,
                        "status": "added",
                        "snap_chars": 0,
                        "current_chars": self._strip_plain_len(cb.get("html_content") or ""),
                        "removed_lines": tdiff["removed_lines"],
                        "added_lines": tdiff["added_lines"],
                        "diff_lines": tdiff["diff_lines"],
                    }
                )
            elif sb is not None and cb is None:
                removed_cnt += 1
                tdiff = self._build_block_text_diff(sb.get("html_content") or "", "", "removed")
                block_diffs.append(
                    {
                        "block_id": bid,
                        "chapter_id": sb.get("chapter_id") or "",
                        "title": sb.get("title") or bid,
                        "status": "removed",
                        "snap_chars": self._strip_plain_len(sb.get("html_content") or ""),
                        "current_chars": 0,
                        "removed_lines": tdiff["removed_lines"],
                        "added_lines": tdiff["added_lines"],
                        "diff_lines": tdiff["diff_lines"],
                    }
                )
            elif sb is not None and cb is not None:
                changed = (
                    (sb.get("html_content") or "") != (cb.get("html_content") or "")
                    or (sb.get("title") or "") != (cb.get("title") or "")
                    or bool(sb.get("locked")) != bool(cb.get("locked"))
                    or (sb.get("stage") or "") != (cb.get("stage") or "")
                )
                if changed:
                    modified_cnt += 1
                    tdiff = self._build_block_text_diff(
                        sb.get("html_content") or "",
                        cb.get("html_content") or "",
                        "modified",
                    )
                    if not tdiff["diff_lines"]:
                        meta_notes: List[str] = []
                        if (sb.get("title") or "") != (cb.get("title") or ""):
                            meta_notes.append(f"标题：{sb.get('title') or ''} -> {cb.get('title') or ''}")
                        if bool(sb.get("locked")) != bool(cb.get("locked")):
                            meta_notes.append(f"锁定：{'已锁' if sb.get('locked') else '未锁'} -> {'已锁' if cb.get('locked') else '未锁'}")
                        if (sb.get("stage") or "") != (cb.get("stage") or ""):
                            meta_notes.append(f"阶段：{sb.get('stage') or ''} -> {cb.get('stage') or ''}")
                        if meta_notes:
                            tdiff["diff_lines"] = [f"~ {'；'.join(meta_notes)}"]
                    block_diffs.append(
                        {
                            "block_id": bid,
                            "chapter_id": cb.get("chapter_id") or sb.get("chapter_id") or "",
                            "title": cb.get("title") or sb.get("title") or bid,
                            "status": "modified",
                            "snap_chars": self._strip_plain_len(sb.get("html_content") or ""),
                            "current_chars": self._strip_plain_len(cb.get("html_content") or ""),
                            "removed_lines": tdiff["removed_lines"],
                            "added_lines": tdiff["added_lines"],
                            "diff_lines": tdiff["diff_lines"],
                        }
                    )

        block_diffs.sort(key=lambda x: (x["chapter_id"], x["block_id"]))
        snap_meta = {k: v for k, v in snap.items() if k != "payload"}
        return {
            "snapshot": snap_meta,
            "slot_diffs": slot_diffs,
            "block_diffs": block_diffs,
            "summary": {
                "slot_diff_count": len(slot_diffs),
                "block_diff_count": len(block_diffs),
                "added_blocks": added_cnt,
                "removed_blocks": removed_cnt,
                "modified_blocks": modified_cnt,
            },
        }

    def restore_snapshot(
        self,
        project_id: str,
        snapshot_id: str,
        current_vitals: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Auto-save a `pre_restore` safety snapshot, then atomically restore slots, blocks & interfaces."""
        snap = self.get_snapshot(project_id, snapshot_id, include_payload=True)
        if not snap:
            raise KeyError(f"Snapshot not found: {snapshot_id}")

        safety = self.create_snapshot(
            project_id,
            label=f"回滚前自动备份（恢复至 {snap['label']}）",
            trigger_type="pre_restore",
            vitals=current_vitals if current_vitals is not None else self.compute_basic_vitals(project_id),
        )

        payload = snap.get("payload") or {}
        slots = payload.get("slots") or []
        blocks = payload.get("blocks") or []
        interfaces = payload.get("interfaces") or []
        now = utc_now()
        db_path = self.project_db_path(project_id)

        with self._get_lock(db_path):
            with self._connect(db_path) as conn:
                conn.execute("DELETE FROM project_slots")
                for s in slots:
                    val = s.get("value")
                    num_val = parse_numeric(val)
                    val_str = None if val is None else str(val)
                    conn.execute(
                        """
                        INSERT INTO project_slots (
                            slot_key, group_name, label, value, num_value, unit, status, owner, locked,
                            source_file, source_page, source_quote, formula, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            str(s["slot_key"]),
                            str(s.get("group_name") or "基础参数"),
                            str(s.get("label") or s["slot_key"]),
                            val_str,
                            num_val,
                            str(s.get("unit") or ""),
                            str(s.get("status") or ("missing" if val is None else "confirmed")),
                            str(s.get("owner") or "ai"),
                            1 if s.get("locked") else 0,
                            str(s.get("source_file") or ""),
                            str(s.get("source_page") or ""),
                            str(s.get("source_quote") or ""),
                            str(s.get("formula") or ""),
                            str(s.get("updated_at") or now),
                        ),
                    )

                conn.execute("DELETE FROM document_blocks")
                for b in blocks:
                    conn.execute(
                        """
                        INSERT INTO document_blocks (
                            id, chapter_id, seq, title, stage, owner, locked, locked_at, locked_by, lock_reason,
                            html_content, ai_baseline_html,
                            raw_summary_html, is_collapsed, slot_keys_json, ref_ids_json,
                            blank_meta_json, verdict_json, suggestion_json, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            str(b["id"]),
                            str(b.get("chapter_id") or "ch01"),
                            int(b.get("seq") or 1),
                            str(b.get("title") or ""),
                            str(b.get("stage") or "pending"),
                            str(b.get("owner") or "ai"),
                            1 if b.get("locked") else 0,
                            str(b.get("locked_at") or ""),
                            str(b.get("locked_by") or ""),
                            str(b.get("lock_reason") or ""),
                            str(b.get("html_content") or ""),
                            str(b.get("ai_baseline_html") or ""),
                            str(b.get("raw_summary_html") or ""),
                            1 if b.get("is_collapsed") else 0,
                            _to_json(b.get("slot_keys") or []),
                            _to_json(b.get("ref_ids") or []),
                            _to_json(b["blank_meta"]) if b.get("blank_meta") is not None else None,
                            _to_json(b["verdict"]) if b.get("verdict") is not None else None,
                            _to_json(b["suggestion"]) if b.get("suggestion") is not None else None,
                            str(b.get("updated_at") or now),
                        ),
                    )

                conn.execute("DELETE FROM interface_contracts")
                for ifc in interfaces:
                    conn.execute(
                        """
                        INSERT INTO interface_contracts (
                            id, from_discipline, from_chapter, to_discipline, to_chapter,
                            param_key, old_val, new_val, impact_note, status, signed_by, signed_at, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            str(ifc["id"]),
                            str(ifc.get("from_discipline") or ""),
                            str(ifc.get("from_chapter") or "ch05"),
                            str(ifc.get("to_discipline") or ""),
                            str(ifc.get("to_chapter") or "ch05"),
                            str(ifc.get("param_key") or ""),
                            str(ifc.get("old_val") or ""),
                            str(ifc.get("new_val") or ""),
                            str(ifc.get("impact_note") or ""),
                            str(ifc.get("status") or "pending"),
                            str(ifc.get("signed_by") or ""),
                            str(ifc.get("signed_at") or ""),
                            str(ifc.get("created_at") or now),
                        ),
                    )

                if "schemes" in payload:
                    saved_schemes = payload.get("schemes") or []
                    conn.execute("DELETE FROM project_schemes")
                    for sc in saved_schemes:
                        conn.execute(
                            """
                            INSERT INTO project_schemes (
                                id, project_id, name, description, overrides_json, is_recommended, created_at, updated_at
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                str(sc["id"]),
                                str(sc.get("project_id") or project_id),
                                str(sc.get("name") or ""),
                                str(sc.get("description") or ""),
                                _to_json(sc.get("overrides") if isinstance(sc.get("overrides"), dict) else {}),
                                1 if sc.get("is_recommended") else 0,
                                str(sc.get("created_at") or now),
                                str(sc.get("updated_at") or now),
                            ),
                        )

        self.touch_project(project_id)
        self.log_decision(
            project_id,
            "restore_snapshot",
            "snapshot",
            snapshot_id,
            {"label": snap["label"], "safety_snapshot_id": safety["id"]},
            actor="human",
        )
        snap_meta = {k: v for k, v in snap.items() if k != "payload"}
        return {
            "restored_snapshot_id": snapshot_id,
            "safety_snapshot_id": safety["id"],
            "snapshot": snap_meta,
            "safety_snapshot": safety,
        }

    # ==================== v0.7.0 SCOPED UPLOAD & LOCK AUDIT HELPERS ====================

    @staticmethod
    def _norm_chapter_id(raw: str) -> str:
        s = str(raw or "").strip().lower()
        m = re.match(r"^(?:ch)?0?(\d{1,2})$", s)
        if m:
            return f"ch{int(m.group(1)):02d}"
        m2 = re.search(r"第\s*(\d{1,2})\s*章", s)
        if m2:
            return f"ch{int(m2.group(1)):02d}"
        return s

    def get_scope_options(self, project_id: str) -> Dict[str, Any]:
        """Return chapter/subsection tree & chapter-bound slot keys for scoped upload selector."""
        proj = self.get_project(project_id)
        pack_id = (proj.get("pack_id") if proj else None) or "edu-school"
        chapters = self.list_chapters(project_id)
        blocks = self.get_all_blocks(project_id)
        slots = self.list_slots(project_id)
        existing_slot_keys = {s["slot_key"] for s in slots}
        from . import pack_registry

        pack_map = pack_registry.get_chapter_slot_map(pack_id, config=self.config)

        by_ch: Dict[str, List[Dict[str, Any]]] = {}
        for b in blocks:
            by_ch.setdefault(b["chapter_id"], []).append(b)

        ch_options: List[Dict[str, Any]] = []
        for ch in chapters:
            cid = ch["id"]
            cblks = by_ch.get(cid, [])
            bound_keys: List[str] = []
            seen_k: Set[str] = set()
            for k in pack_map.get(cid, []):
                if k not in seen_k and (not existing_slot_keys or k in existing_slot_keys):
                    seen_k.add(k)
                    bound_keys.append(k)
            for b in cblks:
                for k in b.get("slot_keys") or []:
                    if k and k not in seen_k:
                        seen_k.add(k)
                        bound_keys.append(k)
                bm = b.get("blank_meta")
                if isinstance(bm, dict) and bm.get("missing_slot"):
                    mk = str(bm["missing_slot"]).strip()
                    if mk and mk not in seen_k:
                        seen_k.add(mk)
                        bound_keys.append(mk)
            if not bound_keys:
                bound_keys = list(pack_map.get(cid, []))
            ch_options.append(
                {
                    "chapter_id": cid,
                    "seq": ch["num"],
                    "title": ch["title"],
                    "label": f"第{ch['num']}章 {ch['title']}",
                    "subsections": [
                        {
                            "id": b["id"],
                            "title": b["title"],
                            "stage": b["stage"],
                            "locked": bool(b["locked"]),
                            "slot_keys": list(b.get("slot_keys") or []),
                        }
                        for b in cblks
                    ],
                    "slot_keys": bound_keys,
                    "slot_count": len(bound_keys),
                }
            )
        return {
            "project_id": project_id,
            "pack_id": pack_id,
            "total_slots": len(slots),
            "chapters": ch_options,
        }

    def resolve_scope_slot_keys(self, project_id: str, target_scope: Any) -> Set[str]:
        """Resolve normalized target_scope into exact allowed slot_keys (hard extraction guard)."""
        scope = normalize_target_scope(target_scope)
        proj = self.get_project(project_id)
        pack_id = (proj.get("pack_id") if proj else None) or "edu-school"
        from . import pack_registry

        pack_map = pack_registry.get_chapter_slot_map(pack_id, config=self.config)
        all_slots = self.list_slots(project_id)

        alias_groups: List[Tuple[str, ...]] = [
            ("geotech_bearing", "soil_bearing_capacity"),
            ("civil_defense_area", "air_defense_area"),
            ("duration_months", "construction_period_months", "construction_period"),
            ("eng_cost", "construction_cost"),
            ("total_investment", "total_inv"),
            ("contingency_cost", "reserve_cost"),
        ]

        if scope["mode"] != "scoped":
            allowed_all: Set[str] = {s["slot_key"] for s in all_slots}
            for ks in pack_map.values():
                allowed_all.update(ks)
            for grp in alias_groups:
                if any(k in allowed_all for k in grp):
                    allowed_all.update(grp)
            return allowed_all

        blocks = self.get_all_blocks(project_id)
        by_ch: Dict[str, List[Dict[str, Any]]] = {}
        for b in blocks:
            by_ch.setdefault(b["chapter_id"], []).append(b)

        allowed: Set[str] = set()
        for raw_cid in scope.get("chapters") or []:
            cid = self._norm_chapter_id(raw_cid)
            allowed.update(pack_map.get(cid, []))
            for b in by_ch.get(cid, []):
                for k in b.get("slot_keys") or []:
                    if k:
                        allowed.add(str(k))
                bm = b.get("blank_meta")
                if isinstance(bm, dict) and bm.get("missing_slot"):
                    allowed.add(str(bm["missing_slot"]).strip())

        for raw_sub in scope.get("subsections") or []:
            sub_ref = str(raw_sub).strip()
            if not sub_ref:
                continue
            matched_blks = [
                b
                for b in blocks
                if b["id"] == sub_ref or str(b.get("title") or "").strip().startswith(sub_ref)
            ]
            if matched_blks:
                for b in matched_blks:
                    b_keys = [str(k) for k in (b.get("slot_keys") or []) if k]
                    bm = b.get("blank_meta")
                    if isinstance(bm, dict) and bm.get("missing_slot"):
                        b_keys.append(str(bm["missing_slot"]).strip())
                    if b_keys:
                        allowed.update(b_keys)
                    else:
                        allowed.update(pack_map.get(b["chapter_id"], []))
            else:
                m_sec = re.match(r"^(10|[1-9])\.\d+", sub_ref)
                if m_sec:
                    cid = f"ch{int(m_sec.group(1)):02d}"
                    allowed.update(pack_map.get(cid, []))

        for grp in alias_groups:
            if any(k in allowed for k in grp):
                allowed.update(grp)
        return allowed

    def log_block_lock(
        self,
        project_id: str,
        block_id: str,
        chapter_id: str,
        block_title: str,
        action: str,
        actor: str = "human",
        reason: str = "",
    ) -> Dict[str, Any]:
        """Append an audit record to block_lock_logs and return it."""
        lid = make_id("lck")
        now = utc_now()
        act = "lock" if str(action).lower() in {"lock", "locked", "true", "1"} else "unlock"
        entry = {
            "id": lid,
            "block_id": str(block_id),
            "chapter_id": str(chapter_id),
            "block_title": str(block_title or ""),
            "action": act,
            "actor": str(actor or "human"),
            "reason": str(reason or ""),
            "created_at": now,
        }
        with self._connect(self.project_db_path(project_id)) as conn:
            conn.execute(
                """
                INSERT INTO block_lock_logs (
                    id, block_id, chapter_id, block_title, action, actor, reason, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    entry["id"],
                    entry["block_id"],
                    entry["chapter_id"],
                    entry["block_title"],
                    entry["action"],
                    entry["actor"],
                    entry["reason"],
                    entry["created_at"],
                ),
            )
        return entry

    def list_lock_audit(self, project_id: str, limit: int = 50) -> List[Dict[str, Any]]:
        """List newest-first lock/unlock audit trail from block_lock_logs."""
        lim = max(1, min(200, int(limit or 50)))
        with self._connect(self.project_db_path(project_id), readonly=True) as conn:
            rows = conn.execute(
                "SELECT * FROM block_lock_logs ORDER BY created_at DESC, rowid DESC LIMIT ?",
                (lim,),
            ).fetchall()
        return [dict(r) for r in rows]

    def batch_lock_chapter(
        self,
        project_id: str,
        chapter_id: str,
        action: str,
        reason: str = "",
        actor: str = "human",
    ) -> Dict[str, Any]:
        """Batch lock/unlock all blocks (or only ready blocks) in a chapter with full lock audit logs."""
        act = str(action or "lock_ready").strip().lower()
        if act not in {"lock_ready", "lock_all", "unlock_all"}:
            raise ValueError(f"Unsupported batch lock action: {action}")

        blocks = self.get_chapter_blocks(project_id, chapter_id)
        now = utc_now()
        updated_count = 0
        audit_entries: List[Dict[str, Any]] = []

        default_reasons = {
            "lock_ready": "章节已就绪段落批量定稿锁定",
            "lock_all": "整章批量锁定防改写",
            "unlock_all": "整章批量解锁以允许AI协作更新",
        }
        eff_reason = str(reason or "").strip() or default_reasons[act]

        for b in blocks:
            should_change = False
            new_locked = bool(b["locked"])
            if act == "lock_ready":
                if b.get("stage") == "ready" and not b["locked"]:
                    should_change = True
                    new_locked = True
            elif act == "lock_all":
                if not b["locked"]:
                    should_change = True
                    new_locked = True
            elif act == "unlock_all":
                if b["locked"]:
                    should_change = True
                    new_locked = False

            if not should_change:
                continue

            upd: Dict[str, Any] = {
                "id": b["id"],
                "locked": new_locked,
                "owner": "human" if new_locked else b.get("owner", "ai"),
                "locked_at": now if new_locked else "",
                "locked_by": str(actor or "human") if new_locked else "",
                "lock_reason": eff_reason if new_locked else "",
                "_touch": False,
            }
            self.upsert_block(project_id, upd)
            entry = self.log_block_lock(
                project_id,
                b["id"],
                chapter_id,
                b.get("title") or b["id"],
                "lock" if new_locked else "unlock",
                actor=str(actor or "human"),
                reason=eff_reason,
            )
            audit_entries.append(entry)
            updated_count += 1

        if updated_count > 0:
            self.touch_project(project_id)
        self.log_decision(
            project_id,
            f"batch_{act}",
            "chapter",
            chapter_id,
            {"action": act, "updated_count": updated_count, "reason": eff_reason},
            actor=str(actor or "human"),
        )
        refreshed = self.get_chapter_blocks(project_id, chapter_id)
        return {
            "chapter_id": chapter_id,
            "action": act,
            "updated_count": updated_count,
            "locked_block_ids": [b["id"] for b in refreshed if b["locked"]],
            "locked_count": sum(1 for b in refreshed if b["locked"]),
            "total_blocks": len(refreshed),
            "blocks": refreshed,
            "audit_entries": audit_entries,
        }

    # ==================== v0.8.0 PROJECT WHAT-IF SCHEMES ====================

    @staticmethod
    def _row_to_scheme(row: sqlite3.Row) -> Dict[str, Any]:
        d = dict(row)
        raw_ov = _from_json(d.pop("overrides_json", "{}"), {})
        d["overrides"] = raw_ov if isinstance(raw_ov, dict) else {}
        d["is_recommended"] = bool(d.get("is_recommended"))
        return d

    def list_schemes(self, project_id: str) -> List[Dict[str, Any]]:
        with self._connect(self.project_db_path(project_id), readonly=True) as conn:
            rows = conn.execute(
                "SELECT * FROM project_schemes ORDER BY created_at ASC, rowid ASC"
            ).fetchall()
        return [self._row_to_scheme(r) for r in rows]

    def get_scheme(self, project_id: str, scheme_id: str) -> Optional[Dict[str, Any]]:
        with self._connect(self.project_db_path(project_id), readonly=True) as conn:
            row = conn.execute(
                "SELECT * FROM project_schemes WHERE id = ?", (scheme_id,)
            ).fetchone()
        return self._row_to_scheme(row) if row else None

    def create_scheme(
        self,
        project_id: str,
        name: str,
        description: str = "",
        overrides: Optional[Dict[str, Any]] = None,
        is_recommended: bool = False,
        scheme_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        sid = str(scheme_id or make_id("sch"))
        now = utc_now()
        clean_ov = {str(k).strip(): v for k, v in (overrides or {}).items() if str(k).strip() and v is not None and str(v).strip() != ""}
        db_path = self.project_db_path(project_id)
        with self._get_lock(db_path):
            with self._connect(db_path) as conn:
                if is_recommended:
                    conn.execute("UPDATE project_schemes SET is_recommended = 0")
                conn.execute(
                    """
                    INSERT INTO project_schemes (
                        id, project_id, name, description, overrides_json, is_recommended, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        sid,
                        project_id,
                        str(name).strip(),
                        str(description or "").strip(),
                        _to_json(clean_ov),
                        1 if is_recommended else 0,
                        now,
                        now,
                    ),
                )
        self.touch_project(project_id)
        self.log_decision(project_id, "create_scheme", "scheme", sid, {"name": name, "overrides": clean_ov}, actor="human")
        return self.get_scheme(project_id, sid) or {"id": sid, "name": name, "overrides": clean_ov}

    def update_scheme(self, project_id: str, scheme_id: str, **fields: Any) -> Optional[Dict[str, Any]]:
        existing = self.get_scheme(project_id, scheme_id)
        if not existing:
            return None
        now = utc_now()
        name = str(fields.get("name") if fields.get("name") is not None else existing["name"]).strip() or existing["name"]
        desc = str(fields.get("description") if fields.get("description") is not None else existing.get("description", "")).strip()
        if "overrides" in fields and isinstance(fields["overrides"], dict):
            ov = {str(k).strip(): v for k, v in fields["overrides"].items() if str(k).strip() and v is not None and str(v).strip() != ""}
        else:
            ov = existing["overrides"]
        is_rec = bool(fields["is_recommended"]) if "is_recommended" in fields else bool(existing["is_recommended"])
        db_path = self.project_db_path(project_id)
        with self._get_lock(db_path):
            with self._connect(db_path) as conn:
                if is_rec:
                    conn.execute("UPDATE project_schemes SET is_recommended = 0 WHERE id != ?", (scheme_id,))
                conn.execute(
                    """
                    UPDATE project_schemes
                    SET name = ?, description = ?, overrides_json = ?, is_recommended = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (name, desc, _to_json(ov), 1 if is_rec else 0, now, scheme_id),
                )
        self.touch_project(project_id)
        self.log_decision(project_id, "update_scheme", "scheme", scheme_id, {"name": name, "is_recommended": is_rec}, actor="human")
        return self.get_scheme(project_id, scheme_id)

    def delete_scheme(self, project_id: str, scheme_id: str) -> bool:
        with self._connect(self.project_db_path(project_id)) as conn:
            cur = conn.execute("DELETE FROM project_schemes WHERE id = ?", (scheme_id,))
            deleted = cur.rowcount > 0
        if deleted:
            self.touch_project(project_id)
            self.log_decision(project_id, "delete_scheme", "scheme", scheme_id, {}, actor="human")
        return deleted

    # ==================== v0.8.2 PERSISTED IMPORTED WORD COMMENTS ====================

    def insert_imported_comment(self, project_id: str, item: Dict[str, Any]) -> Dict[str, Any]:
        cid = str(item.get("id") or make_id("imp_cmt"))
        now = str(item.get("created_at") or utc_now())
        db_path = self.project_db_path(project_id)
        with self._get_lock(db_path):
            with self._connect(db_path) as conn:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO imported_docx_comments (
                        id, filename, author, chapter_id, block_id, block_title,
                        target_excerpt, comment_text, status, suggestion_id, ai_fallback_reason, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        cid,
                        str(item.get("filename") or ""),
                        str(item.get("author") or "审校专家"),
                        str(item.get("chapter_id") or ""),
                        str(item.get("block_id") or ""),
                        str(item.get("block_title") or ""),
                        str(item.get("target_excerpt") or item.get("anchor_text") or "")[:400],
                        str(item.get("comment_text") or ""),
                        str(item.get("status") or "pending"),
                        str(item.get("suggestion_id") or ""),
                        str(item.get("ai_fallback_reason") or ""),
                        now,
                    ),
                )
                row = conn.execute("SELECT * FROM imported_docx_comments WHERE id = ?", (cid,)).fetchone()
        return dict(row) if row else {"id": cid}

    def list_imported_comments(self, project_id: str, limit: int = 100) -> List[Dict[str, Any]]:
        with self._connect(self.project_db_path(project_id), readonly=True) as conn:
            rows = conn.execute(
                "SELECT * FROM imported_docx_comments ORDER BY created_at DESC, rowid DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    def update_imported_comments_status(
        self,
        project_id: str,
        block_id: str = "",
        suggestion_id: str = "",
        status: str = "accepted",
    ) -> int:
        if not block_id and not suggestion_id:
            return 0
        db_path = self.project_db_path(project_id)
        with self._get_lock(db_path):
            with self._connect(db_path) as conn:
                if suggestion_id and block_id:
                    cur = conn.execute(
                        "UPDATE imported_docx_comments SET status = ? WHERE (suggestion_id = ? OR block_id = ?) AND status = 'pending'",
                        (status, suggestion_id, block_id),
                    )
                elif suggestion_id:
                    cur = conn.execute(
                        "UPDATE imported_docx_comments SET status = ? WHERE suggestion_id = ? AND status = 'pending'",
                        (status, suggestion_id),
                    )
                else:
                    cur = conn.execute(
                        "UPDATE imported_docx_comments SET status = ? WHERE block_id = ? AND status = 'pending'",
                        (status, block_id),
                    )
                return int(cur.rowcount)

    # ==================== v0.9.0 PLATE INLINE DISCUSSIONS (COMMENTS) ====================

    @staticmethod
    def _row_to_discussion(row: sqlite3.Row, project_id: str) -> Dict[str, Any]:
        d = dict(row)
        raw_cmts = _from_json(d.pop("comments_json", "[]"), [])
        d["project_id"] = d.get("project_id") or project_id
        d["resolved"] = bool(d.get("resolved"))
        d["comments"] = raw_cmts if isinstance(raw_cmts, list) else []
        return d

    @staticmethod
    def _normalize_discussion_comment(item: Any) -> Optional[Dict[str, Any]]:
        now = utc_now()
        if isinstance(item, str):
            txt = item.strip()
            if not txt:
                return None
            return {
                "id": make_id("cmt"),
                "author": "专家审校",
                "text": txt,
                "content": txt,
                "created_at": now,
                "createdAt": now,
            }
        if isinstance(item, dict):
            txt = str(item.get("text") if item.get("text") is not None else (item.get("content") or "")).strip()
            if not txt:
                return None
            ts = str(item.get("created_at") or item.get("createdAt") or now)
            author = str(item.get("author") or item.get("userName") or "专家审校").strip() or "专家审校"
            cid = str(item.get("id") or make_id("cmt")).strip() or make_id("cmt")
            return {
                **item,
                "id": cid,
                "author": author,
                "text": txt,
                "content": txt,
                "created_at": ts,
                "createdAt": ts,
            }
        return None

    def list_discussions(self, project_id: str, chapter_id: Optional[str] = None) -> List[Dict[str, Any]]:
        with self._connect(self.project_db_path(project_id), readonly=True) as conn:
            if chapter_id:
                rows = conn.execute(
                    "SELECT * FROM block_discussions WHERE chapter_id = ? ORDER BY created_at ASC, rowid ASC",
                    (str(chapter_id),),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM block_discussions ORDER BY created_at ASC, rowid ASC"
                ).fetchall()
        return [self._row_to_discussion(r, project_id) for r in rows]

    def get_discussion(self, project_id: str, discussion_id: str) -> Optional[Dict[str, Any]]:
        with self._connect(self.project_db_path(project_id), readonly=True) as conn:
            row = conn.execute(
                "SELECT * FROM block_discussions WHERE id = ?",
                (str(discussion_id),),
            ).fetchone()
        return self._row_to_discussion(row, project_id) if row else None

    def create_discussion(self, project_id: str, data: Dict[str, Any]) -> Dict[str, Any]:
        did = str(data.get("id") or make_id("disc")).strip() or make_id("disc")
        now = utc_now()
        chapter_id = str(data.get("chapter_id") or data.get("chapterId") or "").strip()
        block_id = str(data.get("block_id") or data.get("blockId") or "").strip()
        anchor_text = str(data.get("anchor_text") or data.get("anchorText") or "")[:600]
        resolved = bool(data.get("resolved", False))
        raw_comments = data.get("comments") if isinstance(data.get("comments"), list) else []
        norm_comments = [c for c in (self._normalize_discussion_comment(x) for x in raw_comments) if c is not None]

        db_path = self.project_db_path(project_id)
        with self._get_lock(db_path):
            with self._connect(db_path) as conn:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO block_discussions (
                        id, project_id, chapter_id, block_id, anchor_text,
                        resolved, comments_json, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        did,
                        project_id,
                        chapter_id,
                        block_id,
                        anchor_text,
                        1 if resolved else 0,
                        _to_json(norm_comments),
                        now,
                        now,
                    ),
                )
        self.touch_project(project_id)
        self.log_decision(
            project_id,
            "create_discussion",
            "discussion",
            did,
            {"chapter_id": chapter_id, "block_id": block_id, "comments_count": len(norm_comments)},
            actor="human",
        )
        return self.get_discussion(project_id, did) or {
            "id": did,
            "project_id": project_id,
            "chapter_id": chapter_id,
            "block_id": block_id,
            "anchor_text": anchor_text,
            "resolved": resolved,
            "comments": norm_comments,
            "created_at": now,
            "updated_at": now,
        }

    def update_discussion(self, project_id: str, discussion_id: str, data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        existing = self.get_discussion(project_id, discussion_id)
        if not existing:
            return None
        now = utc_now()
        resolved = bool(data["resolved"]) if "resolved" in data else bool(existing["resolved"])
        anchor_text = (
            str(data.get("anchor_text") if "anchor_text" in data else existing.get("anchor_text", ""))[:600]
        )
        if "comments" in data and isinstance(data["comments"], list):
            comments = [c for c in (self._normalize_discussion_comment(x) for x in data["comments"]) if c is not None]
        else:
            comments = list(existing.get("comments") or [])
        if "append_comment" in data and data["append_comment"] is not None:
            new_c = self._normalize_discussion_comment(data["append_comment"])
            if new_c is not None:
                comments.append(new_c)

        db_path = self.project_db_path(project_id)
        with self._get_lock(db_path):
            with self._connect(db_path) as conn:
                conn.execute(
                    """
                    UPDATE block_discussions
                    SET anchor_text = ?, resolved = ?, comments_json = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (anchor_text, 1 if resolved else 0, _to_json(comments), now, str(discussion_id)),
                )
        self.touch_project(project_id)
        self.log_decision(
            project_id,
            "update_discussion",
            "discussion",
            str(discussion_id),
            {"resolved": resolved, "comments_count": len(comments)},
            actor="human",
        )
        return self.get_discussion(project_id, discussion_id)

    def delete_discussion(self, project_id: str, discussion_id: str) -> bool:
        db_path = self.project_db_path(project_id)
        with self._get_lock(db_path):
            with self._connect(db_path) as conn:
                cur = conn.execute("DELETE FROM block_discussions WHERE id = ?", (str(discussion_id),))
                deleted = cur.rowcount > 0
        if deleted:
            self.touch_project(project_id)
            self.log_decision(project_id, "delete_discussion", "discussion", str(discussion_id), {}, actor="human")
        return deleted

    # ==================== SOFT PRESENCE LOCKS (5-MIN TTL) ====================

    def list_active_soft_locks(
        self,
        project_id: str,
        chapter_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        db_path = self.project_db_path(project_id)
        if not db_path.exists():
            return []
        now = utc_now()
        with self._connect(db_path, readonly=True) as conn:
            if chapter_id:
                rows = conn.execute(
                    "SELECT * FROM soft_locks WHERE expires_at > ? AND chapter_id = ? ORDER BY acquired_at ASC",
                    (now, str(chapter_id)),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM soft_locks WHERE expires_at > ? ORDER BY acquired_at ASC",
                    (now,),
                ).fetchall()
        return [dict(r) for r in rows]

    def acquire_soft_lock(
        self,
        project_id: str,
        block_id: str,
        holder_id: str,
        holder_name: str = "",
        chapter_id: str = "",
        ttl_seconds: int = 300,
    ) -> Dict[str, Any]:
        bid = str(block_id or "").strip()
        hid = str(holder_id or "").strip()
        if not bid or not hid:
            raise ValueError("block_id and holder_id are required")
        hname = str(holder_name or "").strip() or hid
        ttl = max(1, min(int(ttl_seconds or 300), 3600))
        now_dt = datetime.now(timezone.utc)
        now = now_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        expires_at = (now_dt + timedelta(seconds=ttl)).strftime("%Y-%m-%dT%H:%M:%SZ")

        db_path = self.project_db_path(project_id)
        with self._get_lock(db_path):
            with self._connect(db_path) as conn:
                conn.execute("DELETE FROM soft_locks WHERE expires_at <= ?", (now,))
                ch = str(chapter_id or "").strip()
                if not ch:
                    blk_row = conn.execute("SELECT chapter_id FROM document_blocks WHERE id = ?", (bid,)).fetchone()
                    if blk_row:
                        ch = str(blk_row["chapter_id"] or "")
                existing = conn.execute("SELECT * FROM soft_locks WHERE block_id = ?", (bid,)).fetchone()
                if existing and str(existing["holder_id"]) != hid and str(existing["expires_at"]) > now:
                    lock_obj = dict(existing)
                    acquired = False
                    held_by_other = True
                else:
                    acquired_at = str(existing["acquired_at"]) if (existing and str(existing["holder_id"]) == hid) else now
                    conn.execute(
                        """
                        INSERT INTO soft_locks (block_id, chapter_id, holder_id, holder_name, acquired_at, expires_at)
                        VALUES (?, ?, ?, ?, ?, ?)
                        ON CONFLICT(block_id) DO UPDATE SET
                            chapter_id=excluded.chapter_id,
                            holder_id=excluded.holder_id,
                            holder_name=excluded.holder_name,
                            acquired_at=excluded.acquired_at,
                            expires_at=excluded.expires_at
                        """,
                        (bid, ch, hid, hname, acquired_at, expires_at),
                    )
                    lock_obj = {
                        "block_id": bid,
                        "chapter_id": ch,
                        "holder_id": hid,
                        "holder_name": hname,
                        "acquired_at": acquired_at,
                        "expires_at": expires_at,
                    }
                    acquired = True
                    held_by_other = False
                active_rows = conn.execute(
                    "SELECT * FROM soft_locks WHERE expires_at > ? ORDER BY acquired_at ASC",
                    (now,),
                ).fetchall()
                active_locks = [dict(r) for r in active_rows]
        return {
            "lock": lock_obj,
            "acquired": acquired,
            "held_by_other": held_by_other,
            "active_locks": active_locks,
        }

    def release_soft_lock(
        self,
        project_id: str,
        block_id: str,
        holder_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        bid = str(block_id or "").strip()
        hid = str(holder_id or "").strip() if holder_id is not None else ""
        now = utc_now()
        db_path = self.project_db_path(project_id)
        with self._get_lock(db_path):
            with self._connect(db_path) as conn:
                conn.execute("DELETE FROM soft_locks WHERE expires_at <= ?", (now,))
                if hid:
                    cur = conn.execute(
                        "DELETE FROM soft_locks WHERE block_id = ? AND holder_id = ?",
                        (bid, hid),
                    )
                else:
                    cur = conn.execute("DELETE FROM soft_locks WHERE block_id = ?", (bid,))
                released = cur.rowcount > 0
                active_rows = conn.execute(
                    "SELECT * FROM soft_locks WHERE expires_at > ? ORDER BY acquired_at ASC",
                    (now,),
                ).fetchall()
                active_locks = [dict(r) for r in active_rows]
        return {
            "released": released,
            "block_id": bid,
            "active_locks": active_locks,
        }

    # ==================== SECURITY MODE & OUTBOUND AUDIT (META DB) ====================

    def get_system_security_mode(self) -> str:
        with self._connect(self.config.meta_db_path, readonly=True) as conn:
            row = conn.execute(
                "SELECT value FROM system_settings WHERE key = 'security_mode'"
            ).fetchone()
        if row and str(row["value"] or "").strip().lower() in SECURITY_MODE_LEVEL:
            return str(row["value"]).strip().lower()
        env_val = str(os.environ.get("W1212_SECURITY_MODE") or "cloud_sanitized").strip().lower()
        return env_val if env_val in SECURITY_MODE_LEVEL else "cloud_sanitized"

    def set_system_security_mode(self, mode: str) -> str:
        norm = normalize_security_mode(mode)
        now = utc_now()
        with self._connect(self.config.meta_db_path) as conn:
            conn.execute(
                """
                INSERT INTO system_settings (key, value, updated_at)
                VALUES ('security_mode', ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value=excluded.value,
                    updated_at=excluded.updated_at
                """,
                (norm, now),
            )
        return norm

    def get_project_security_info(self, project_id: str) -> Dict[str, Any]:
        system_floor = self.get_system_security_mode()
        with self._connect(self.config.meta_db_path, readonly=True) as conn:
            row = conn.execute(
                "SELECT security_mode FROM projects WHERE id = ?",
                (str(project_id),),
            ).fetchone()
        raw_proj = str(row["security_mode"] or "cloud_sanitized").strip().lower() if row else "cloud_sanitized"
        if raw_proj not in SECURITY_MODE_LEVEL:
            raw_proj = "cloud_sanitized"
        effective = resolve_effective_security_mode(system_floor, raw_proj)
        return {
            "security_mode": effective,
            "project_mode": raw_proj,
            "system_floor": system_floor,
        }

    def get_project_security_mode(self, project_id: str) -> str:
        return self.get_project_security_info(project_id)["security_mode"]

    def set_project_security_mode(self, project_id: str, mode: str) -> str:
        norm = normalize_security_mode(mode)
        system_floor = self.get_system_security_mode()
        if SECURITY_MODE_LEVEL[norm] < SECURITY_MODE_LEVEL[system_floor]:
            raise SecurityFloorViolationError(norm, system_floor)
        now = utc_now()
        with self._connect(self.config.meta_db_path) as conn:
            cur = conn.execute(
                "UPDATE projects SET security_mode = ?, updated_at = ? WHERE id = ?",
                (norm, now, str(project_id)),
            )
            if cur.rowcount == 0:
                raise KeyError(f"Project not found: {project_id}")
        self.bump_project_rev(project_id)
        return norm

    @staticmethod
    def _row_to_outbound_audit(row: sqlite3.Row) -> Dict[str, Any]:
        d = dict(row)
        blocked = bool(d.get("blocked"))
        entities = _from_json(d.pop("redacted_entities_json", "[]"), [])
        stripped_count = int(d.get("stripped_count") or 0)
        if stripped_count == 0 and isinstance(entities, list) and entities:
            stripped_count = len(entities)
        return {
            "id": d["id"],
            "project_id": d["project_id"],
            "security_mode": d["security_mode"],
            "channel": d["channel"],
            "target_service": d["channel"],
            "blocked": blocked,
            "allowed": not blocked,
            "raw_query_hash": d["raw_query_hash"],
            "query_sha256": d["raw_query_hash"],
            "sanitized_query": d["sanitized_query"],
            "redacted_entities": entities,
            "stripped_categories": entities,
            "stripped_count": stripped_count,
            "reason": str(d.get("reason") or ""),
            "actor": str(d.get("actor") or ""),
            "created_at": d["created_at"],
        }

    def record_outbound_audit(self, entry: Dict[str, Any]) -> Dict[str, Any]:
        src = entry if isinstance(entry, dict) else {}
        aid = str(src.get("id") or make_id("aud"))
        project_id = str(src.get("project_id") or "")
        sec_mode = str(src.get("security_mode") or self.get_system_security_mode()).strip().lower()
        if sec_mode not in SECURITY_MODE_LEVEL:
            sec_mode = self.get_system_security_mode()
        channel = str(src.get("channel") or src.get("target_service") or "web_search").strip() or "web_search"
        if "blocked" in src:
            blocked_int = 1 if bool(src["blocked"]) else 0
        elif "allowed" in src:
            blocked_int = 0 if bool(src["allowed"]) else 1
        else:
            blocked_int = 0
        raw_hash = str(src.get("raw_query_hash") or src.get("query_sha256") or "")
        sanitized_query = str(src.get("sanitized_query") or "")
        raw_entities = src.get("redacted_entities")
        if raw_entities is None:
            raw_entities = src.get("stripped_categories")
        if raw_entities is None and isinstance(src.get("redacted_entities_json"), str):
            raw_entities = _from_json(src.get("redacted_entities_json"), [])
        if isinstance(raw_entities, (list, tuple)):
            entities_list = [str(x) for x in raw_entities]
        elif isinstance(raw_entities, dict):
            entities_list = raw_entities  # type: ignore[assignment]
        else:
            entities_list = []
        if src.get("stripped_count") is not None:
            stripped_count = int(src["stripped_count"])
        elif isinstance(entities_list, list):
            stripped_count = len(entities_list)
        elif isinstance(entities_list, dict):
            stripped_count = sum(int(v) for v in entities_list.values() if isinstance(v, (int, float)))
        else:
            stripped_count = 0
        reason = str(src.get("reason") or "")
        actor = str(src.get("actor") or "system")
        created_at = str(src.get("created_at") or src.get("timestamp") or utc_now())

        with self._connect(self.config.meta_db_path) as conn:
            conn.execute(
                """
                INSERT INTO outbound_audit_logs (
                    id, project_id, security_mode, channel, blocked,
                    raw_query_hash, sanitized_query, redacted_entities_json,
                    stripped_count, reason, actor, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    aid,
                    project_id,
                    sec_mode,
                    channel,
                    blocked_int,
                    raw_hash,
                    sanitized_query,
                    _to_json(entities_list),
                    stripped_count,
                    reason,
                    actor,
                    created_at,
                ),
            )
            row = conn.execute("SELECT * FROM outbound_audit_logs WHERE id = ?", (aid,)).fetchone()
        return self._row_to_outbound_audit(row) if row else {"id": aid}

    def list_outbound_audits(
        self,
        project_id: Optional[str] = None,
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        lim = max(1, min(int(limit or 50), 500))
        with self._connect(self.config.meta_db_path, readonly=True) as conn:
            if project_id:
                rows = conn.execute(
                    """
                    SELECT * FROM outbound_audit_logs
                    WHERE project_id = ?
                    ORDER BY created_at DESC, rowid DESC
                    LIMIT ?
                    """,
                    (str(project_id), lim),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM outbound_audit_logs
                    ORDER BY created_at DESC, rowid DESC
                    LIMIT ?
                    """,
                    (lim,),
                ).fetchall()
        return [self._row_to_outbound_audit(r) for r in rows]

    def count_outbound_audits(self, project_id: Optional[str] = None) -> int:
        with self._connect(self.config.meta_db_path, readonly=True) as conn:
            if project_id:
                row = conn.execute(
                    "SELECT COUNT(*) FROM outbound_audit_logs WHERE project_id = ?",
                    (str(project_id),),
                ).fetchone()
            else:
                row = conn.execute("SELECT COUNT(*) FROM outbound_audit_logs").fetchone()
        return int(row[0]) if row else 0

    # ==================== SEMANTIC TABLES, ASSERTIONS, CLAIM BINDINGS & NORM WATCH (M2) ====================

    def list_semantic_table_rows(
        self,
        project_id: str,
        table_name: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        db_path = self.project_db_path(project_id)
        if not db_path.exists():
            return []
        with self._connect(db_path, readonly=True) as conn:
            if table_name:
                rows = conn.execute(
                    "SELECT * FROM semantic_table_rows WHERE table_name = ? ORDER BY seq ASC, row_pk ASC",
                    (str(table_name),),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM semantic_table_rows ORDER BY table_name ASC, seq ASC, row_pk ASC"
                ).fetchall()
        out: List[Dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            d["row"] = _from_json(d.pop("row_json", "{}"), {})
            d["formulas"] = _from_json(d.pop("formulas_json", "{}"), {})
            d["is_subtotal"] = bool(d.get("is_subtotal"))
            d["version"] = int(d.get("version") or 1)
            out.append(d)
        return out

    def upsert_semantic_table_rows(
        self,
        project_id: str,
        table_name: str,
        rows: List[Dict[str, Any]],
    ) -> List[Dict[str, Any]]:
        now = utc_now()
        tname = str(table_name).strip()
        with self._connect(self.project_db_path(project_id)) as conn:
            for idx, item in enumerate(rows):
                if not isinstance(item, dict):
                    continue
                rpk = str(item.get("row_pk") or item.get("id") or f"r_{idx + 1}")
                seq = int(item.get("seq") if item.get("seq") is not None else idx)
                row_data = item.get("row") if isinstance(item.get("row"), dict) else {
                    k: v for k, v in item.items()
                    if k not in {"table_name", "row_pk", "seq", "formulas", "source_ref", "is_subtotal", "version", "updated_at"}
                }
                formulas_data = item.get("formulas") if isinstance(item.get("formulas"), dict) else {}
                src_ref = str(item.get("source_ref") or "")
                is_sub = 1 if bool(item.get("is_subtotal")) else 0
                conn.execute(
                    """
                    INSERT INTO semantic_table_rows (
                        table_name, row_pk, seq, row_json, formulas_json, source_ref, is_subtotal, version, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?)
                    ON CONFLICT(table_name, row_pk) DO UPDATE SET
                        seq=excluded.seq,
                        row_json=excluded.row_json,
                        formulas_json=excluded.formulas_json,
                        source_ref=excluded.source_ref,
                        is_subtotal=excluded.is_subtotal,
                        version=COALESCE(semantic_table_rows.version, 1) + 1,
                        updated_at=excluded.updated_at
                    """,
                    (tname, rpk, seq, _to_json(row_data), _to_json(formulas_data), src_ref, is_sub, now),
                )
        return self.list_semantic_table_rows(project_id, table_name=tname)

    def list_assertion_states(self, project_id: str) -> List[Dict[str, Any]]:
        db_path = self.project_db_path(project_id)
        if not db_path.exists():
            return []
        with self._connect(db_path, readonly=True) as conn:
            rows = conn.execute("SELECT * FROM assertion_states ORDER BY assertion_id ASC").fetchall()
        out: List[Dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            d["passed"] = None if d.get("passed") is None else bool(d["passed"])
            d["details"] = _from_json(d.pop("details_json", "{}"), {})
            out.append(d)
        return out

    def upsert_assertion_states(
        self,
        project_id: str,
        assertions: List[Dict[str, Any]],
    ) -> List[Dict[str, Any]]:
        if not assertions:
            return self.list_assertion_states(project_id)
        now = utc_now()
        with self._connect(self.project_db_path(project_id)) as conn:
            for a in assertions:
                if not isinstance(a, dict):
                    continue
                aid = str(a.get("assertion_id") or a.get("id") or "").strip()
                if not aid:
                    continue
                passed_raw = a.get("passed")
                passed_int = None if passed_raw is None else (1 if bool(passed_raw) else 0)
                details = {
                    "label": str(a.get("label") or aid),
                    "watched_keys": list(a.get("watched_keys") or []),
                    "values": dict(a.get("values") or {}),
                }
                conn.execute(
                    """
                    INSERT INTO assertion_states (
                        assertion_id, expr, severity, std_ref, passed, message, details_json, evaluated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(assertion_id) DO UPDATE SET
                        expr=excluded.expr,
                        severity=excluded.severity,
                        std_ref=excluded.std_ref,
                        passed=excluded.passed,
                        message=excluded.message,
                        details_json=excluded.details_json,
                        evaluated_at=excluded.evaluated_at
                    """,
                    (
                        aid,
                        str(a.get("expr") or ""),
                        str(a.get("severity") or "error"),
                        str(a.get("std_ref") or ""),
                        passed_int,
                        str(a.get("message") or ""),
                        _to_json(details),
                        now,
                    ),
                )
        return self.list_assertion_states(project_id)

    def list_claim_bindings(
        self,
        project_id: str,
        block_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        db_path = self.project_db_path(project_id)
        if not db_path.exists():
            return []
        with self._connect(db_path, readonly=True) as conn:
            if block_id:
                rows = conn.execute(
                    "SELECT * FROM claim_bindings WHERE block_id = ? ORDER BY updated_at DESC",
                    (str(block_id),),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM claim_bindings ORDER BY chapter_id ASC, block_id ASC").fetchall()
        out: List[Dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            d["assertion_ids"] = _from_json(d.pop("assertion_ids_json", "[]"), [])
            d["watched_keys"] = _from_json(d.pop("watched_keys_json", "[]"), [])
            d["last_eval"] = _from_json(d.pop("last_eval_json", "{}"), {})
            out.append(d)
        return out

    def upsert_claim_binding(
        self,
        project_id: str,
        binding: Dict[str, Any],
    ) -> Dict[str, Any]:
        cid = str(binding.get("id") or f"cb_{binding.get('block_id') or make_id('cb')}")
        now = utc_now()
        bid = str(binding.get("block_id") or "")
        ch_id = str(binding.get("chapter_id") or "")
        aids = list(binding.get("assertion_ids") or [])
        wkeys = list(binding.get("watched_keys") or [])
        status = str(binding.get("status") or "clean")
        last_eval = binding.get("last_eval") if isinstance(binding.get("last_eval"), dict) else {}
        with self._connect(self.project_db_path(project_id)) as conn:
            conn.execute(
                """
                INSERT INTO claim_bindings (
                    id, block_id, chapter_id, assertion_ids_json, watched_keys_json, status, last_eval_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    block_id=excluded.block_id,
                    chapter_id=excluded.chapter_id,
                    assertion_ids_json=excluded.assertion_ids_json,
                    watched_keys_json=excluded.watched_keys_json,
                    status=excluded.status,
                    last_eval_json=excluded.last_eval_json,
                    updated_at=excluded.updated_at
                """,
                (cid, bid, ch_id, _to_json(aids), _to_json(wkeys), status, _to_json(last_eval), now),
            )
        rows = self.list_claim_bindings(project_id, block_id=bid)
        return next((r for r in rows if r["id"] == cid), {"id": cid, "block_id": bid, "status": status})

    def set_block_claim_status(
        self,
        project_id: str,
        block_id: str,
        claim_status: str,
    ) -> Optional[Dict[str, Any]]:
        st = str(claim_status or "clean").strip()
        if st not in {"clean", "stale_numeric", "pending_suggestion", "claim_invalidated"}:
            st = "clean"
        now = utc_now()
        with self._connect(self.project_db_path(project_id)) as conn:
            conn.execute(
                "UPDATE document_blocks SET claim_status = ?, updated_at = ? WHERE id = ?",
                (st, now, str(block_id)),
            )
        return self.get_block(project_id, block_id)

    def list_requirements(
        self,
        project_id: str,
        status: Optional[str] = None,
        chapter_id: Optional[str] = None,
        priority: Optional[str] = None,
        source_type: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        db_path = self.project_db_path(project_id)
        if not db_path.exists():
            return []
        clauses: List[str] = []
        params: List[Any] = []
        if status:
            clauses.append("status = ?")
            params.append(str(status))
        if chapter_id:
            clauses.append("chapter_id = ?")
            params.append(str(chapter_id))
        if priority:
            clauses.append("priority = ?")
            params.append(str(priority))
        if source_type:
            clauses.append("source_type = ?")
            params.append(str(source_type))
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._connect(db_path, readonly=True) as conn:
            rows = conn.execute(
                f"SELECT * FROM requirements {where} ORDER BY created_at DESC, rowid DESC",
                tuple(params),
            ).fetchall()
        out: List[Dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            d["version"] = int(d.get("version") or 1)
            out.append(d)
        return out

    def get_requirement(self, project_id: str, req_id: str) -> Optional[Dict[str, Any]]:
        db_path = self.project_db_path(project_id)
        if not db_path.exists():
            return None
        with self._connect(db_path, readonly=True) as conn:
            row = conn.execute("SELECT * FROM requirements WHERE id = ?", (str(req_id),)).fetchone()
        if not row:
            return None
        d = dict(row)
        d["version"] = int(d.get("version") or 1)
        return d

    def create_requirement(self, project_id: str, data: Dict[str, Any]) -> Dict[str, Any]:
        content = str(data.get("content") or "").strip()
        if not content:
            raise ValueError("requirement content is required")
        src_type = str(data.get("source_type") or "manual").strip() or "manual"
        if src_type not in {"docx_comment", "review_memo", "manual", "blind_review", "excel_note"}:
            src_type = "manual"
        priority = str(data.get("priority") or "normal").strip().lower()
        if priority not in {"blocker", "high", "normal", "low"}:
            priority = "normal"
        status = str(data.get("status") or "open").strip().lower()
        if status not in {"open", "drafted", "resolved", "wontfix"}:
            status = "open"
        rid = str(data.get("id") or make_id("req")).strip()
        now = utc_now()
        db_path = self.project_db_path(project_id)
        with self._get_lock(db_path):
            with self._connect(db_path) as conn:
                conn.execute(
                    """
                    INSERT INTO requirements (
                        id, source_type, source_ref, author, chapter_id, block_id,
                        content, priority, status, resolution_note, linked_suggestion_id,
                        version, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                    """,
                    (
                        rid,
                        src_type,
                        str(data.get("source_ref") or ""),
                        str(data.get("author") or "审校专家"),
                        str(data.get("chapter_id") or ""),
                        str(data.get("block_id") or ""),
                        content,
                        priority,
                        status,
                        str(data.get("resolution_note") or ""),
                        str(data.get("linked_suggestion_id") or ""),
                        now,
                        now,
                    ),
                )
        self.touch_project(project_id)
        return self.get_requirement(project_id, rid) or {"id": rid}

    def update_requirement(
        self,
        project_id: str,
        req_id: str,
        data: Dict[str, Any],
    ) -> Optional[Dict[str, Any]]:
        db_path = self.project_db_path(project_id)
        with self._get_lock(db_path):
            existing = self.get_requirement(project_id, req_id)
            if not existing:
                return None
            base_version = data.get("base_version")
            if base_version is not None:
                expected_ver = int(base_version)
                current_ver = int(existing.get("version") or 1)
                if current_ver != expected_ver:
                    raise VersionConflictError("requirement", str(req_id), expected_ver, current_ver, existing)
            priority = str(data.get("priority", existing["priority"]) or "normal").strip().lower()
            if priority not in {"blocker", "high", "normal", "low"}:
                priority = existing["priority"]
            status = str(data.get("status", existing["status"]) or "open").strip().lower()
            if status not in {"open", "drafted", "resolved", "wontfix"}:
                status = existing["status"]
            content = str(data.get("content", existing["content"]) or "").strip() or existing["content"]
            now = utc_now()
            with self._connect(db_path) as conn:
                conn.execute(
                    """
                    UPDATE requirements SET
                        source_type = ?,
                        source_ref = ?,
                        author = ?,
                        chapter_id = ?,
                        block_id = ?,
                        content = ?,
                        priority = ?,
                        status = ?,
                        resolution_note = ?,
                        linked_suggestion_id = ?,
                        version = COALESCE(version, 1) + 1,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        str(data.get("source_type", existing["source_type"]) or existing["source_type"]),
                        str(data.get("source_ref", existing["source_ref"]) or ""),
                        str(data.get("author", existing["author"]) or ""),
                        str(data.get("chapter_id", existing["chapter_id"]) or ""),
                        str(data.get("block_id", existing["block_id"]) or ""),
                        content,
                        priority,
                        status,
                        str(data.get("resolution_note", existing["resolution_note"]) or ""),
                        str(data.get("linked_suggestion_id", existing["linked_suggestion_id"]) or ""),
                        now,
                        str(req_id),
                    ),
                )
        self.touch_project(project_id)
        return self.get_requirement(project_id, req_id)

    def delete_requirement(self, project_id: str, req_id: str) -> bool:
        db_path = self.project_db_path(project_id)
        with self._get_lock(db_path):
            with self._connect(db_path) as conn:
                cur = conn.execute("DELETE FROM requirements WHERE id = ?", (str(req_id),))
                deleted = cur.rowcount > 0
        if deleted:
            self.touch_project(project_id)
        return deleted

    def upsert_docx_comment_requirement(
        self,
        project_id: str,
        data: Dict[str, Any],
    ) -> Tuple[Dict[str, Any], bool]:
        """Idempotently insert a docx_comment requirement (returns (record, created_bool))."""
        content = str(data.get("content") or "").strip()
        if not content:
            raise ValueError("docx comment requirement content is required")
        source_ref = str(data.get("source_ref") or "").strip()
        chapter_id = str(data.get("chapter_id") or "").strip()
        block_id = str(data.get("block_id") or "").strip()
        author = str(data.get("author") or "审校专家").strip()
        db_path = self.project_db_path(project_id)
        with self._get_lock(db_path):
            with self._connect(db_path, readonly=True) as conn:
                row = conn.execute(
                    """
                    SELECT * FROM requirements
                    WHERE source_type = 'docx_comment'
                      AND chapter_id = ?
                      AND block_id = ?
                      AND content = ?
                      AND (source_ref = ? OR ? = '')
                    ORDER BY created_at ASC
                    LIMIT 1
                    """,
                    (chapter_id, block_id, content, source_ref, source_ref),
                ).fetchone()
            if row:
                d = dict(row)
                d["version"] = int(d.get("version") or 1)
                return d, False
        created = self.create_requirement(
            project_id,
            {
                "source_type": "docx_comment",
                "source_ref": source_ref,
                "author": author,
                "chapter_id": chapter_id,
                "block_id": block_id,
                "content": content,
                "priority": str(data.get("priority") or "normal"),
                "status": str(data.get("status") or "open"),
                "resolution_note": str(data.get("resolution_note") or ""),
                "linked_suggestion_id": str(data.get("linked_suggestion_id") or ""),
            },
        )
        return created, True

    # ==================== UNMAPPED NOTES (M4) ====================

    def _row_to_unmapped_note(self, row: sqlite3.Row) -> Dict[str, Any]:
        d = dict(row)
        d["tags"] = _from_json(d.pop("tags_json", "[]"), [])
        d["promote_candidate"] = bool(d.get("promote_candidate"))
        return d

    def list_unmapped_notes(
        self,
        project_id: str,
        status: Optional[str] = None,
        chapter_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        db_path = self.project_db_path(project_id)
        if not db_path.exists():
            return []
        clauses: List[str] = []
        params: List[Any] = []
        if status:
            clauses.append("status = ?")
            params.append(str(status))
        if chapter_id:
            clauses.append("chapter_id = ?")
            params.append(str(chapter_id))
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._connect(db_path, readonly=True) as conn:
            rows = conn.execute(
                f"SELECT * FROM unmapped_notes {where} ORDER BY created_at DESC, rowid DESC",
                tuple(params),
            ).fetchall()
        return [self._row_to_unmapped_note(r) for r in rows]

    def get_unmapped_note(self, project_id: str, note_id: str) -> Optional[Dict[str, Any]]:
        db_path = self.project_db_path(project_id)
        if not db_path.exists():
            return None
        with self._connect(db_path, readonly=True) as conn:
            row = conn.execute("SELECT * FROM unmapped_notes WHERE id = ?", (str(note_id),)).fetchone()
        return self._row_to_unmapped_note(row) if row else None

    def create_unmapped_note(self, project_id: str, data: Dict[str, Any]) -> Dict[str, Any]:
        summary = str(data.get("summary") or "").strip()
        if not summary:
            raise ValueError("unmapped note summary is required")
        nid = str(data.get("id") or make_id("note")).strip()
        tags = data.get("tags") if isinstance(data.get("tags"), list) else []
        tags_clean = [str(t).strip() for t in tags if str(t).strip()]
        status = str(data.get("status") or "active").strip().lower()
        if status not in {"active", "promoted", "archived"}:
            status = "active"
        now = utc_now()
        db_path = self.project_db_path(project_id)
        with self._get_lock(db_path):
            with self._connect(db_path) as conn:
                conn.execute(
                    """
                    INSERT INTO unmapped_notes (
                        id, source_file, source_page, chapter_id, block_id,
                        summary, raw_quote, tags_json, promote_candidate, status,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        nid,
                        str(data.get("source_file") or ""),
                        str(data.get("source_page") or ""),
                        str(data.get("chapter_id") or ""),
                        str(data.get("block_id") or ""),
                        summary,
                        str(data.get("raw_quote") or ""),
                        _to_json(tags_clean),
                        1 if bool(data.get("promote_candidate")) else 0,
                        status,
                        now,
                        now,
                    ),
                )
        self.touch_project(project_id)
        return self.get_unmapped_note(project_id, nid) or {"id": nid}

    def update_unmapped_note(
        self,
        project_id: str,
        note_id: str,
        data: Dict[str, Any],
    ) -> Optional[Dict[str, Any]]:
        db_path = self.project_db_path(project_id)
        with self._get_lock(db_path):
            existing = self.get_unmapped_note(project_id, note_id)
            if not existing:
                return None
            summary = str(data.get("summary", existing["summary"]) or "").strip() or existing["summary"]
            tags_raw = data.get("tags", existing.get("tags") or [])
            tags_clean = [str(t).strip() for t in (tags_raw if isinstance(tags_raw, list) else []) if str(t).strip()]
            promote_candidate = (
                (1 if bool(data["promote_candidate"]) else 0)
                if "promote_candidate" in data
                else (1 if existing.get("promote_candidate") else 0)
            )
            status = str(data.get("status", existing.get("status") or "active") or "active").strip().lower()
            if status not in {"active", "promoted", "archived"}:
                status = existing.get("status") or "active"
            now = utc_now()
            with self._connect(db_path) as conn:
                conn.execute(
                    """
                    UPDATE unmapped_notes SET
                        source_file = ?,
                        source_page = ?,
                        chapter_id = ?,
                        block_id = ?,
                        summary = ?,
                        raw_quote = ?,
                        tags_json = ?,
                        promote_candidate = ?,
                        status = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        str(data.get("source_file", existing.get("source_file") or "")),
                        str(data.get("source_page", existing.get("source_page") or "")),
                        str(data.get("chapter_id", existing.get("chapter_id") or "")),
                        str(data.get("block_id", existing.get("block_id") or "")),
                        summary,
                        str(data.get("raw_quote", existing.get("raw_quote") or "")),
                        _to_json(tags_clean),
                        promote_candidate,
                        status,
                        now,
                        str(note_id),
                    ),
                )
        self.touch_project(project_id)
        return self.get_unmapped_note(project_id, note_id)

    def delete_unmapped_note(self, project_id: str, note_id: str) -> bool:
        db_path = self.project_db_path(project_id)
        with self._get_lock(db_path):
            with self._connect(db_path) as conn:
                cur = conn.execute("DELETE FROM unmapped_notes WHERE id = ?", (str(note_id),))
                deleted = cur.rowcount > 0
        if deleted:
            self.touch_project(project_id)
        return deleted

    # ==================== ARGUMENT SPINES (M3) ====================

    def _row_to_argument_spine(self, row: sqlite3.Row) -> Dict[str, Any]:
        d = dict(row)
        spine_obj = _from_json(d.get("spine_json", "{}"), {})
        takeaways_obj = _from_json(d.get("takeaways_json", "{}"), {})
        d["version"] = int(d.get("version") or 1)
        d["spine"] = spine_obj if isinstance(spine_obj, dict) else {}
        d["spine_json"] = d["spine"]
        d["takeaways"] = takeaways_obj if isinstance(takeaways_obj, dict) else {}
        d["takeaways_json"] = d["takeaways"]
        return d

    def get_argument_spine(self, project_id: str) -> Optional[Dict[str, Any]]:
        db_path = self.project_db_path(project_id)
        if not db_path.exists():
            return None
        with self._connect(db_path, readonly=True) as conn:
            row = conn.execute(
                "SELECT * FROM argument_spines ORDER BY version DESC, updated_at DESC LIMIT 1"
            ).fetchone()
        return self._row_to_argument_spine(row) if row else None

    def upsert_argument_spine(
        self,
        project_id: str,
        data: Dict[str, Any],
        force: bool = False,
    ) -> Dict[str, Any]:
        db_path = self.project_db_path(project_id)
        proj = self.get_project(project_id) or {}
        incoming_edited_by = str(data.get("edited_by") or "ai").strip().lower()
        if incoming_edited_by not in {"ai", "human"}:
            incoming_edited_by = "ai"

        raw_spine = data.get("spine") if "spine" in data else data.get("spine_json")
        if isinstance(raw_spine, str):
            spine_obj = _from_json(raw_spine, {})
        elif isinstance(raw_spine, dict):
            spine_obj = raw_spine
        else:
            spine_obj = None

        raw_takeaways = data.get("takeaways") if "takeaways" in data else data.get("takeaways_json")
        if isinstance(raw_takeaways, str):
            takeaways_obj = _from_json(raw_takeaways, {})
        elif isinstance(raw_takeaways, dict):
            takeaways_obj = raw_takeaways
        else:
            takeaways_obj = None

        with self._get_lock(db_path):
            existing = self.get_argument_spine(project_id)
            now = utc_now()

            # Protect human-edited spine from accidental AI overwrite unless force=True
            if (
                existing
                and existing.get("edited_by") == "human"
                and incoming_edited_by != "human"
                and not force
            ):
                if takeaways_obj is not None:
                    merged_tk = dict(existing.get("takeaways") or {})
                    merged_tk.update(takeaways_obj)
                    with self._connect(db_path) as conn:
                        conn.execute(
                            "UPDATE argument_spines SET takeaways_json = ?, updated_at = ? WHERE id = ?",
                            (_to_json(merged_tk), now, existing["id"]),
                        )
                    saved = self.get_argument_spine(project_id) or existing
                else:
                    saved = existing
                saved["preserved_human_edit"] = True
                return saved

            sid = str(data.get("id") or (existing["id"] if existing else f"spine_{project_id}"))
            final_spine = spine_obj if spine_obj is not None else (existing.get("spine") if existing else {})
            if takeaways_obj is not None:
                merged_tk = dict(existing.get("takeaways") or {}) if existing else {}
                merged_tk.update(takeaways_obj)
            else:
                merged_tk = dict(existing.get("takeaways") or {}) if existing else {}
            pack_id = str(data.get("pack_id") or (existing.get("pack_id") if existing else "") or proj.get("pack_id") or "edu-school")
            model = str(data.get("model") or (existing.get("model") if existing else ""))
            input_hash = str(data.get("input_hash") or (existing.get("input_hash") if existing else ""))
            source_slots_hash = str(data.get("source_slots_hash") or (existing.get("source_slots_hash") if existing else ""))
            status = str(data.get("status") or ("confirmed" if incoming_edited_by == "human" else "draft")).strip().lower()
            if status not in {"draft", "confirmed", "stale"}:
                status = "draft"

            with self._connect(db_path) as conn:
                conn.execute(
                    """
                    INSERT INTO argument_spines (
                        id, project_id, pack_id, version, model, spine_json, takeaways_json,
                        input_hash, source_slots_hash, edited_by, status, created_at, updated_at
                    ) VALUES (?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET
                        pack_id = excluded.pack_id,
                        version = COALESCE(argument_spines.version, 1) + 1,
                        model = excluded.model,
                        spine_json = excluded.spine_json,
                        takeaways_json = excluded.takeaways_json,
                        input_hash = excluded.input_hash,
                        source_slots_hash = excluded.source_slots_hash,
                        edited_by = excluded.edited_by,
                        status = excluded.status,
                        updated_at = excluded.updated_at
                    """,
                    (
                        sid,
                        str(project_id),
                        pack_id,
                        model,
                        _to_json(final_spine),
                        _to_json(merged_tk),
                        input_hash,
                        source_slots_hash,
                        incoming_edited_by,
                        status,
                        now,
                        now,
                    ),
                )
        self.touch_project(project_id)
        return self.get_argument_spine(project_id) or {"id": sid, "spine": final_spine, "takeaways": merged_tk}

    def update_chapter_takeaways(
        self,
        project_id: str,
        chapter_id: str,
        takeaway_data: Any,
    ) -> Dict[str, Any]:
        """Store/update a chapter's 3-sentence takeaway baton without disturbing human-edited spine."""
        cid = str(chapter_id or "").strip()
        if not cid:
            raise ValueError("chapter_id is required")
        existing = self.get_argument_spine(project_id)
        if not existing:
            return self.upsert_argument_spine(
                project_id,
                {"spine": {}, "takeaways": {cid: takeaway_data}, "edited_by": "ai", "status": "draft"},
            )
        db_path = self.project_db_path(project_id)
        with self._get_lock(db_path):
            cur = self.get_argument_spine(project_id) or existing
            merged_tk = dict(cur.get("takeaways") or {})
            merged_tk[cid] = takeaway_data
            now = utc_now()
            with self._connect(db_path) as conn:
                conn.execute(
                    "UPDATE argument_spines SET takeaways_json = ?, updated_at = ? WHERE id = ?",
                    (_to_json(merged_tk), now, cur["id"]),
                )
        return self.get_argument_spine(project_id) or cur

    # ==================== EXPORT SNAPSHOTS (M4) ====================

    def _row_to_export_snapshot(self, row: sqlite3.Row) -> Dict[str, Any]:
        d = dict(row)
        d["blocks"] = _from_json(d.pop("blocks_json", "[]"), [])
        d["tables"] = _from_json(d.pop("tables_json", "[]"), [])
        d["slots_digest"] = _from_json(d.pop("slots_digest_json", "{}"), {})
        return d

    def create_export_snapshot(self, project_id: str, snapshot: Dict[str, Any]) -> Dict[str, Any]:
        eid = str(snapshot.get("export_id") or make_id("exp")).strip()
        now = utc_now()
        db_path = self.project_db_path(project_id)
        blocks = snapshot.get("blocks") if isinstance(snapshot.get("blocks"), list) else []
        tables = snapshot.get("tables") if isinstance(snapshot.get("tables"), list) else []
        slots_digest = snapshot.get("slots_digest") if isinstance(snapshot.get("slots_digest"), dict) else {}
        with self._get_lock(db_path):
            with self._connect(db_path) as conn:
                conn.execute(
                    """
                    INSERT INTO export_snapshots (
                        export_id, export_mode, state_snapshot_id, filename,
                        blocks_json, tables_json, slots_digest_json, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(export_id) DO UPDATE SET
                        export_mode = excluded.export_mode,
                        state_snapshot_id = excluded.state_snapshot_id,
                        filename = excluded.filename,
                        blocks_json = excluded.blocks_json,
                        tables_json = excluded.tables_json,
                        slots_digest_json = excluded.slots_digest_json,
                        created_at = excluded.created_at
                    """,
                    (
                        eid,
                        str(snapshot.get("export_mode") or "clean"),
                        str(snapshot.get("state_snapshot_id") or ""),
                        str(snapshot.get("filename") or ""),
                        _to_json(blocks),
                        _to_json(tables),
                        _to_json(slots_digest),
                        now,
                    ),
                )
        return self.get_export_snapshot(project_id, eid) or {"export_id": eid}

    def get_export_snapshot(self, project_id: str, export_id: str) -> Optional[Dict[str, Any]]:
        db_path = self.project_db_path(project_id)
        if not db_path.exists():
            return None
        with self._connect(db_path, readonly=True) as conn:
            row = conn.execute(
                "SELECT * FROM export_snapshots WHERE export_id = ?",
                (str(export_id),),
            ).fetchone()
        return self._row_to_export_snapshot(row) if row else None

    def get_latest_export_snapshot(self, project_id: str) -> Optional[Dict[str, Any]]:
        db_path = self.project_db_path(project_id)
        if not db_path.exists():
            return None
        with self._connect(db_path, readonly=True) as conn:
            row = conn.execute(
                "SELECT * FROM export_snapshots ORDER BY created_at DESC, rowid DESC LIMIT 1"
            ).fetchone()
        return self._row_to_export_snapshot(row) if row else None

    def list_export_snapshots(self, project_id: str, limit: int = 20) -> List[Dict[str, Any]]:
        db_path = self.project_db_path(project_id)
        if not db_path.exists():
            return []
        lim = max(1, min(int(limit or 20), 100))
        with self._connect(db_path, readonly=True) as conn:
            rows = conn.execute(
                "SELECT * FROM export_snapshots ORDER BY created_at DESC, rowid DESC LIMIT ?",
                (lim,),
            ).fetchall()
        return [self._row_to_export_snapshot(r) for r in rows]

    # ==================== EXCEL HEADER MAPPINGS (M4) ====================

    def get_excel_header_mapping(
        self,
        project_id: str,
        header_fingerprint: str,
    ) -> Optional[Dict[str, Any]]:
        db_path = self.project_db_path(project_id)
        if not db_path.exists():
            return None
        with self._connect(db_path, readonly=True) as conn:
            row = conn.execute(
                "SELECT * FROM excel_header_mappings WHERE header_fingerprint = ?",
                (str(header_fingerprint),),
            ).fetchone()
        if not row:
            return None
        d = dict(row)
        d["mapping"] = _from_json(d.pop("mapping_json", "{}"), {})
        return d

    def list_excel_header_mappings(self, project_id: str) -> List[Dict[str, Any]]:
        db_path = self.project_db_path(project_id)
        if not db_path.exists():
            return []
        with self._connect(db_path, readonly=True) as conn:
            rows = conn.execute(
                "SELECT * FROM excel_header_mappings ORDER BY updated_at DESC"
            ).fetchall()
        out: List[Dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            d["mapping"] = _from_json(d.pop("mapping_json", "{}"), {})
            out.append(d)
        return out

    def upsert_excel_header_mapping(
        self,
        project_id: str,
        header_fingerprint: str,
        table_name: str,
        mapping: Dict[str, Any],
        confirmed_by: str = "human",
    ) -> Dict[str, Any]:
        fp = str(header_fingerprint or "").strip()
        if not fp:
            raise ValueError("header_fingerprint is required")
        now = utc_now()
        db_path = self.project_db_path(project_id)
        with self._get_lock(db_path):
            with self._connect(db_path) as conn:
                conn.execute(
                    """
                    INSERT INTO excel_header_mappings (
                        header_fingerprint, table_name, mapping_json, confirmed_by, updated_at
                    ) VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(header_fingerprint) DO UPDATE SET
                        table_name = excluded.table_name,
                        mapping_json = excluded.mapping_json,
                        confirmed_by = excluded.confirmed_by,
                        updated_at = excluded.updated_at
                    """,
                    (fp, str(table_name or ""), _to_json(mapping or {}), str(confirmed_by or "human"), now),
                )
        return self.get_excel_header_mapping(project_id, fp) or {
            "header_fingerprint": fp,
            "table_name": str(table_name or ""),
            "mapping": mapping or {},
            "confirmed_by": str(confirmed_by or "human"),
        }

    def list_norm_watch_status(self, pack_id: Optional[str] = None) -> List[Dict[str, Any]]:
        with self._connect(self.config.meta_db_path, readonly=True) as conn:
            if pack_id:
                rows = conn.execute(
                    "SELECT * FROM norm_watch_status WHERE pack_id = ? ORDER BY norm_id ASC",
                    (str(pack_id),),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM norm_watch_status ORDER BY norm_id ASC").fetchall()
        return [dict(r) for r in rows]

    def upsert_norm_watch_status(self, entry: Dict[str, Any]) -> Dict[str, Any]:
        nid = str(entry.get("norm_id") or "").strip()
        if not nid:
            raise ValueError("norm_id is required")
        with self._connect(self.config.meta_db_path) as conn:
            conn.execute(
                """
                INSERT INTO norm_watch_status (
                    norm_id, pack_id, code, title, volatility, status, superseded_by,
                    verified_at, verified_source, staleness_days, last_checked_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(norm_id) DO UPDATE SET
                    pack_id=excluded.pack_id,
                    code=excluded.code,
                    title=excluded.title,
                    volatility=excluded.volatility,
                    status=excluded.status,
                    superseded_by=excluded.superseded_by,
                    verified_at=excluded.verified_at,
                    verified_source=excluded.verified_source,
                    staleness_days=excluded.staleness_days,
                    last_checked_at=excluded.last_checked_at
                """,
                (
                    nid,
                    str(entry.get("pack_id") or ""),
                    str(entry.get("code") or nid),
                    str(entry.get("title") or ""),
                    str(entry.get("volatility") or "soft"),
                    str(entry.get("status") or "in_use_unverified"),
                    str(entry.get("superseded_by") or ""),
                    str(entry.get("verified_at") or ""),
                    str(entry.get("verified_source") or ""),
                    int(entry.get("staleness_days") or 90),
                    str(entry.get("last_checked_at") or utc_now()),
                ),
            )
            row = conn.execute("SELECT * FROM norm_watch_status WHERE norm_id = ?", (nid,)).fetchone()
        return dict(row) if row else dict(entry)

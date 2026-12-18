"""Real government-approval .docx report builder, Customer Data Request (.docx/.md), and Review Brief (.md)."""
from __future__ import annotations

import copy
import hashlib
import html as html_lib
from html.parser import HTMLParser
import io
import json
import re
import zipfile
from datetime import datetime
from typing import Any, Dict, List, Optional, Set, Tuple

import docx
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.opc.constants import RELATIONSHIP_TYPE as DOCX_REL_TYPE
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor
from lxml import etree as lxml_etree

from . import __version__
from . import calc as calc_mod
from . import charts as charts_mod
from . import excel_exporter
from . import verify as verify_mod
from .db import WorkbenchDB, make_id, utc_now

_RAW_PLACEHOLDER_RE = re.compile(r"(XXXX|XXX|(?<![A-Za-z0-9])XX(?![A-Za-z0-9]))")


def _sanitize_export_text(text: str) -> str:
    """Unescape HTML entities and eliminate any raw XXXX placeholders."""
    if not text:
        return ""
    s = html_lib.unescape(text)
    s = _RAW_PLACEHOLDER_RE.sub("【资料待补·已列入提资单】", s)
    return s


def _normalize_inline_ws(text: str) -> str:
    return re.sub(r"[ \t\r\f\v]+", " ", text)


_CSS_HEX_COLOR_RE = re.compile(r"#([0-9a-fA-F]{3}|[0-9a-fA-F]{6})\b")
_CSS_RGB_COLOR_RE = re.compile(r"rgb\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})\s*\)", re.IGNORECASE)
_CSS_ALIGN_RE = re.compile(r"text-align\s*:\s*(left|center|right|justify)\b", re.IGNORECASE)
_CSS_FONT_SIZE_RE = re.compile(r"font-size\s*:\s*(\d+(?:\.\d+)?)\s*(pt|px)\b", re.IGNORECASE)
_SAFE_EXPORT_HREF_RE = re.compile(r"^(?:https?://|mailto:|tel:)", re.IGNORECASE)
_PAIRED_DANGEROUS_BLOCK_RE = re.compile(
    r"<(script|style|iframe|object|embed|svg)\b[^>]*>[\s\S]*?(?:</\1\s*>|$)",
    re.IGNORECASE,
)
_MALFORMED_EXPORT_TAG_RE = re.compile(
    r"<(?:script|style|iframe|object|embed|svg|img)\b[^>]*?(?:>|$)|<[a-zA-Z][^>]*\bon[a-z]+\s*=[^>]*$",
    re.IGNORECASE,
)


def _parse_css_bg_hex(style_str: str) -> Optional[str]:
    """Safely parse CSS background-color / background into 6-char uppercase hex (ignoring url/transparent)."""
    if not style_str:
        return None
    m_prop = re.search(r"(?:^|;)\s*background(?:-color)?\s*:\s*([^;]+)", style_str, flags=re.IGNORECASE)
    if not m_prop:
        return None
    val = m_prop.group(1).strip()
    if not val or "url(" in val.lower() or "transparent" in val.lower():
        return None
    m_hex = _CSS_HEX_COLOR_RE.search(val)
    if m_hex:
        hx = m_hex.group(1)
        if len(hx) == 3:
            hx = "".join(c * 2 for c in hx)
        return hx.upper()
    m_rgb = _CSS_RGB_COLOR_RE.search(val)
    if m_rgb:
        try:
            r, g, b = (max(0, min(255, int(m_rgb.group(i)))) for i in (1, 2, 3))
            return f"{r:02X}{g:02X}{b:02X}"
        except ValueError:
            return None
    return None


def _safe_export_href(raw_href: str) -> Optional[str]:
    if not raw_href:
        return None
    cleaned = re.sub(r"[\x00-\x20\x7f]+", "", raw_href).strip()
    if _SAFE_EXPORT_HREF_RE.match(cleaned):
        return raw_href.strip()
    return None


def _parse_css_color(style_str: str) -> Optional[Tuple[int, int, int]]:
    """Safely parse CSS color (#RGB, #RRGGBB, or rgb(r,g,b)) without ever raising."""
    if not style_str:
        return None
    m_prop = re.search(r"(?:^|;)\s*color\s*:\s*([^;]+)", style_str, flags=re.IGNORECASE)
    if not m_prop:
        return None
    val = m_prop.group(1).strip()
    m_hex = _CSS_HEX_COLOR_RE.search(val)
    if m_hex:
        hx = m_hex.group(1)
        if len(hx) == 3:
            hx = "".join(c * 2 for c in hx)
        try:
            return int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16)
        except ValueError:
            return None
    m_rgb = _CSS_RGB_COLOR_RE.search(val)
    if m_rgb:
        try:
            r, g, b = (max(0, min(255, int(m_rgb.group(i)))) for i in (1, 2, 3))
            return r, g, b
        except ValueError:
            return None
    return None


def _parse_css_font_size_pt(style_str: str) -> Optional[float]:
    """Safely parse CSS font-size (pt or px) clamped to safe Word bounds [7, 28] pt."""
    if not style_str:
        return None
    m = _CSS_FONT_SIZE_RE.search(style_str)
    if not m:
        return None
    try:
        raw = float(m.group(1))
        unit = m.group(2).lower()
        pt = raw * 0.75 if unit == "px" else raw
        return round(max(7.0, min(28.0, pt)), 1)
    except ValueError:
        return None


def _parse_css_align(attr_map: Dict[str, str]) -> Optional[str]:
    da = (attr_map.get("data-align") or attr_map.get("align") or "").strip().lower()
    if da in {"left", "center", "right", "justify"}:
        return da
    style_s = attr_map.get("style") or ""
    m = _CSS_ALIGN_RE.search(style_s)
    if m:
        return m.group(1).lower()
    return None


class _RichHTMLDocParser(HTMLParser):
    """Parse block HTML into structured paragraphs, headings, lists, callouts, toggles, math & merged tables."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.nodes: List[Dict[str, Any]] = []
        self._skip_depth: int = 0
        self._skip_tag_stack: List[str] = []

        # Inline run buffer for current paragraph / heading / list item / toggle summary
        self._runs: List[Tuple[str, Dict[str, Any]]] = []
        self._container_type: Optional[str] = None  # "paragraph" | "heading" | "list_item" | "toggle_summary"
        self._container_align: Optional[str] = None
        self._heading_level: int = 3

        # Structural block nesting (blockquote / callout / toggle details)
        self._blockquote_depth: int = 0
        self._callout_stack: List[str] = []  # icon label per callout level
        self._div_stack: List[str] = []  # "callout" | "plain"
        self._details_depth: int = 0

        # Inline style stacks
        self._bold_depth: int = 0
        self._italic_depth: int = 0
        self._underline_depth: int = 0
        self._strike_depth: int = 0
        self._sup_depth: int = 0
        self._sub_depth: int = 0
        self._code_depth: int = 0
        self._math_depth: int = 0
        self._span_stack: List[Dict[str, Any]] = []
        self._href_stack: List[Optional[str]] = []

        # List nesting stack: list of {"ordered": bool, "count": int, "todo": bool}
        self._list_stack: List[Dict[str, Any]] = []
        self._li_checked: Optional[bool] = None

        # Table parsing state (supports true 2D colspan + rowspan occupancy grid + rich cell runs)
        self._in_table: bool = False
        self._in_thead: bool = False
        self._in_caption: bool = False
        self._caption_buf: List[str] = []
        self._in_row: bool = False
        self._in_cell: bool = False
        self._cell_is_th: bool = False
        self._cell_colspan: int = 1
        self._cell_rowspan: int = 1
        self._cell_buf: List[str] = []
        self._cell_runs: List[Tuple[str, Dict[str, Any]]] = []
        self._current_row: List[Tuple[str, List[Tuple[str, Dict[str, Any]]], bool, int, int]] = []
        self._header_rows: List[List[Tuple[str, List[Tuple[str, Dict[str, Any]]], bool, int, int]]] = []
        self._body_rows: List[List[Tuple[str, List[Tuple[str, Dict[str, Any]]], bool, int, int]]] = []
        # Figure / image parsing state (v1.2.0 media_assets)
        self._in_figure: bool = False
        self._in_figcaption: bool = False
        self._fig_asset_id: str = ""
        self._fig_src: str = ""
        self._fig_caption_buf: List[str] = []

    def _current_style(self) -> Dict[str, Any]:
        is_chip = any(sp.get("kind") == "chip" for sp in self._span_stack)
        is_cite = any(sp.get("kind") == "cite" for sp in self._span_stack)
        is_blank = any(sp.get("kind") == "blank" for sp in self._span_stack)
        is_math = self._math_depth > 0 or any(sp.get("kind") == "math" for sp in self._span_stack)
        color_rgb: Optional[Tuple[int, int, int]] = None
        font_size_pt: Optional[float] = None
        bg_hex: Optional[str] = None
        for sp in reversed(self._span_stack):
            if color_rgb is None and sp.get("color"):
                color_rgb = sp["color"]
            if font_size_pt is None and sp.get("font_size_pt"):
                font_size_pt = sp["font_size_pt"]
            if bg_hex is None and sp.get("bg_hex"):
                bg_hex = sp["bg_hex"]
        active_href: Optional[str] = None
        for h in reversed(self._href_stack):
            if h:
                active_href = h
                break
        st: Dict[str, Any] = {
            "bold": self._bold_depth > 0 or is_chip or is_blank,
            "italic": self._italic_depth > 0 or is_math,
            "underline": self._underline_depth > 0,
            "strike": self._strike_depth > 0,
            "superscript": self._sup_depth > 0,
            "subscript": self._sub_depth > 0,
            "code": self._code_depth > 0,
            "math": is_math,
            "chip": is_chip,
            "cite": is_cite,
            "blank": is_blank,
        }
        if color_rgb is not None:
            st["color_rgb"] = color_rgb
        if font_size_pt is not None:
            st["font_size_pt"] = font_size_pt
        if bg_hex is not None:
            st["bg_hex"] = bg_hex
        if active_href is not None:
            st["href"] = active_href
        return st

    def _append_run(self, text: str, style_override: Optional[Dict[str, Any]] = None) -> None:
        if not text:
            return
        if self._in_figcaption:
            self._fig_caption_buf.append(text)
            return
        if self._in_caption:
            self._caption_buf.append(text)
            return
        if self._in_cell:
            cleaned = _sanitize_export_text(text)
            self._cell_buf.append(cleaned)
            style = style_override if style_override is not None else self._current_style()
            if self._cell_runs and self._cell_runs[-1][1] == style:
                prev_t, prev_s = self._cell_runs[-1]
                self._cell_runs[-1] = (prev_t + cleaned, prev_s)
            else:
                self._cell_runs.append((cleaned, style))
            return
        if self._in_table:
            # Ignore stray whitespace between table structural tags
            return
        cleaned = _sanitize_export_text(text)
        style = style_override if style_override is not None else self._current_style()
        if self._runs and self._runs[-1][1] == style:
            prev_t, prev_s = self._runs[-1]
            self._runs[-1] = (prev_t + cleaned, prev_s)
        else:
            self._runs.append((cleaned, style))

    def _compact_runs(self, runs: List[Tuple[str, Dict[str, Any]]]) -> List[Tuple[str, Dict[str, Any]]]:
        out: List[Tuple[str, Dict[str, Any]]] = []
        for txt, st in runs:
            norm = _normalize_inline_ws(txt.replace("\n", " "))
            if norm:
                out.append((norm, st))
        if not out:
            return []
        # Strip leading/trailing whitespace on boundary runs
        first_t, first_s = out[0]
        out[0] = (first_t.lstrip(), first_s)
        last_t, last_s = out[-1]
        out[-1] = (last_t.rstrip(), last_s)
        return [(t, s) for t, s in out if t]

    def _flush_inline(self) -> None:
        if not self._runs:
            self._container_type = None
            self._container_align = None
            return
        ctype = self._container_type or "paragraph"
        align = self._container_align
        if ctype == "heading":
            compacted = self._compact_runs(self._runs)
            text = "".join(t for t, _ in compacted).strip()
            if text:
                self.nodes.append({"type": "heading", "level": self._heading_level, "text": text, "align": align})
        elif ctype == "toggle_summary":
            compacted = self._compact_runs(self._runs)
            text = "".join(t for t, _ in compacted).strip()
            if text:
                self.nodes.append({"type": "toggle_summary", "text": text})
        elif ctype == "list_item":
            compacted = self._compact_runs(self._runs)
            if compacted:
                top_list = self._list_stack[-1] if self._list_stack else {"ordered": False, "count": 1, "todo": False}
                is_todo = (self._li_checked is not None) or bool(top_list.get("todo"))
                self.nodes.append(
                    {
                        "type": "list_item",
                        "ordered": bool(top_list["ordered"]),
                        "index": int(top_list["count"]),
                        "todo": is_todo,
                        "checked": bool(self._li_checked) if self._li_checked is not None else False,
                        "runs": compacted,
                        "align": align,
                    }
                )
            self._li_checked = None
        else:
            box_kind = (
                "callout"
                if self._callout_stack
                else ("blockquote" if self._blockquote_depth > 0 else None)
            )
            callout_icon = self._callout_stack[-1] if self._callout_stack else ""
            # Loose text outside tags may contain explicit newlines; split cleanly into paragraphs
            if self._container_type is None and not box_kind and self._details_depth == 0:
                joined = "".join(t for t, _ in self._runs)
                if "\n" in joined and all(not any(st.values()) for _, st in self._runs):
                    for line in joined.splitlines():
                        ln = _normalize_inline_ws(line).strip()
                        if ln:
                            self.nodes.append({"type": "paragraph", "runs": [(ln, {})], "align": align})
                    self._runs = []
                    self._container_type = None
                    self._container_align = None
                    return
            compacted = self._compact_runs(self._runs)
            if compacted:
                node_obj: Dict[str, Any] = {"type": "paragraph", "runs": compacted, "align": align}
                if box_kind:
                    node_obj["box"] = box_kind
                    if callout_icon:
                        node_obj["callout_icon"] = callout_icon
                if self._details_depth > 0:
                    node_obj["indent_level"] = self._details_depth
                self.nodes.append(node_obj)
        self._runs = []
        self._container_type = None
        self._container_align = None

    def _flush_cell(self) -> None:
        if not self._in_cell:
            return
        raw = "".join(self._cell_buf)
        raw = _sanitize_export_text(raw)
        lines = [re.sub(r"\s+", " ", ln).strip() for ln in raw.splitlines()]
        cell_text = "\n".join(ln for ln in lines if ln)
        compacted_runs = self._compact_runs(self._cell_runs)
        self._current_row.append((cell_text, compacted_runs, self._cell_is_th, self._cell_colspan, self._cell_rowspan))
        self._cell_buf = []
        self._cell_runs = []
        self._cell_colspan = 1
        self._cell_rowspan = 1
        self._in_cell = False
        # Guard against unclosed inline tags leaking across cells
        self._bold_depth = 0
        self._italic_depth = 0
        self._underline_depth = 0
        self._strike_depth = 0
        self._sup_depth = 0
        self._sub_depth = 0
        self._code_depth = 0
        self._span_stack = []
        self._href_stack = []

    def _flush_row(self) -> None:
        if self._in_cell:
            self._flush_cell()
        if not self._in_row:
            return
        if self._current_row:
            all_th = all(c[2] for c in self._current_row)
            has_content = any(c[0].strip() for c in self._current_row) or any(c[3] > 1 or c[4] > 1 for c in self._current_row)
            if has_content:
                if self._in_thead or (not self._header_rows and not self._body_rows and all_th):
                    self._header_rows.append(list(self._current_row))
                else:
                    self._body_rows.append(list(self._current_row))
        self._current_row = []
        self._in_row = False

    def _flush_table(self) -> None:
        if self._in_row:
            self._flush_row()
        if not self._in_table:
            return

        raw_rows = list(self._header_rows) + list(self._body_rows)
        header_row_count = len(self._header_rows) if self._header_rows else (1 if raw_rows else 0)

        if raw_rows:
            # Build exact 2D occupancy grid supporting arbitrary colspan & rowspan merges + rich cell runs
            grid: Dict[Tuple[int, int], str] = {}
            grid_runs: Dict[Tuple[int, int], List[Tuple[str, Dict[str, Any]]]] = {}
            occupied: set = set()
            raw_merges: List[Tuple[int, int, int, int]] = []
            max_col_seen = 0
            max_row_seen = len(raw_rows)

            for r_idx, r_cells in enumerate(raw_rows):
                c_idx = 0
                for text, c_runs, _is_th, cs, rs in r_cells:
                    while (r_idx, c_idx) in occupied:
                        c_idx += 1
                    cs_clamped = max(1, min(cs, 16))
                    rs_clamped = max(1, min(rs, 32))
                    grid[(r_idx, c_idx)] = text
                    grid_runs[(r_idx, c_idx)] = c_runs
                    for rr in range(r_idx, r_idx + rs_clamped):
                        for cc in range(c_idx, c_idx + cs_clamped):
                            occupied.add((rr, cc))
                            if (rr, cc) != (r_idx, c_idx):
                                grid.setdefault((rr, cc), "")
                                grid_runs.setdefault((rr, cc), [])
                    if cs_clamped > 1 or rs_clamped > 1:
                        raw_merges.append((r_idx, c_idx, r_idx + rs_clamped - 1, c_idx + cs_clamped - 1))
                    if c_idx + cs_clamped > max_col_seen:
                        max_col_seen = c_idx + cs_clamped
                    if r_idx + rs_clamped > max_row_seen:
                        max_row_seen = r_idx + rs_clamped
                    c_idx += cs_clamped

            if max_col_seen > 0 and max_row_seen > 0:
                cap_text = _normalize_inline_ws(_sanitize_export_text("".join(self._caption_buf))).strip()
                if cap_text:
                    self.nodes.append({"type": "paragraph", "runs": [(cap_text, {"bold": True})], "align": "center"})
                matrix = [
                    [grid.get((r, c), "") for c in range(max_col_seen)]
                    for r in range(max_row_seen)
                ]
                runs_matrix = [
                    [grid_runs.get((r, c), []) for c in range(max_col_seen)]
                    for r in range(max_row_seen)
                ]
                clamped_merges = [
                    (r0, c0, min(r1, max_row_seen - 1), min(c1, max_col_seen - 1))
                    for (r0, c0, r1, c1) in raw_merges
                    if r0 < max_row_seen and c0 < max_col_seen
                ]
                self.nodes.append(
                    {
                        "type": "table",
                        "headers": matrix[0],
                        "rows": matrix[1:],
                        "merges": clamped_merges,
                        "header_row_count": max(1, min(header_row_count, max_row_seen)),
                        "cell_runs_matrix": runs_matrix,
                    }
                )

        self._in_table = False
        self._in_thead = False
        self._in_caption = False
        self._caption_buf = []
        self._header_rows = []
        self._body_rows = []
        self._current_row = []

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        t = tag.lower()
        if self._skip_depth > 0:
            if t not in {"br", "hr", "img", "input", "meta", "link", "col"}:
                self._skip_depth += 1
                self._skip_tag_stack.append(t)
            return
        if t in {"script", "style"}:
            self._skip_depth = 1
            self._skip_tag_stack.append(t)
            return

        attr_map = {k.lower(): (v or "") for k, v in attrs}
        cls = attr_map.get("class", "").lower()

        if t == "figure":
            self._flush_inline()
            self._in_figure = True
            self._in_figcaption = False
            self._fig_asset_id = (attr_map.get("data-asset-id") or "").strip()
            self._fig_src = ""
            self._fig_caption_buf = []
            return
        if t == "figcaption" and self._in_figure:
            self._in_figcaption = True
            return
        if t == "img":
            src_u = (attr_map.get("src") or "").strip()
            alt_u = (attr_map.get("alt") or "").strip()
            aid_u = (attr_map.get("data-asset-id") or "").strip()
            if not aid_u and src_u:
                m_aid = re.search(r"/media/([A-Za-z0-9_\-]+)/raw", src_u)
                if m_aid:
                    aid_u = m_aid.group(1)
            if self._in_figure:
                if aid_u:
                    self._fig_asset_id = aid_u
                self._fig_src = src_u
                if alt_u and not self._fig_caption_buf:
                    self._fig_caption_buf.append(alt_u)
            else:
                self._flush_inline()
                if aid_u or src_u:
                    self.nodes.append({"type": "figure", "asset_id": aid_u, "src": src_u, "caption": alt_u})
            return

        if t == "table":
            self._flush_inline()
            if self._in_table:
                self._flush_table()
            self._in_table = True
            self._in_thead = False
            self._header_rows = []
            self._body_rows = []
            self._current_row = []
            return

        if self._in_table:
            if t == "caption":
                self._in_caption = True
                self._caption_buf = []
            elif t == "thead":
                self._in_thead = True
            elif t == "tbody" or t == "tfoot":
                self._in_thead = False
            elif t == "tr":
                if self._in_row:
                    self._flush_row()
                self._in_row = True
                self._current_row = []
            elif t in {"td", "th"}:
                if not self._in_row:
                    self._in_row = True
                    self._current_row = []
                if self._in_cell:
                    self._flush_cell()
                self._in_cell = True
                self._cell_is_th = t == "th"
                try:
                    cs = int(attr_map.get("colspan") or 1)
                except ValueError:
                    cs = 1
                try:
                    rs = int(attr_map.get("rowspan") or 1)
                except ValueError:
                    rs = 1
                self._cell_colspan = max(1, min(cs, 16))
                self._cell_rowspan = max(1, min(rs, 32))
                self._cell_buf = []
                self._cell_runs = []
            elif self._in_cell:
                if t == "br":
                    self._append_run("\n", style_override={})
                elif t in {"strong", "b"}:
                    self._bold_depth += 1
                elif t in {"em", "i"}:
                    self._italic_depth += 1
                elif t == "u":
                    self._underline_depth += 1
                elif t in {"s", "del", "strike"}:
                    self._strike_depth += 1
                elif t == "sup":
                    self._sup_depth += 1
                elif t == "sub":
                    self._sub_depth += 1
                elif t == "code":
                    self._code_depth += 1
                elif t == "a":
                    self._href_stack.append(_safe_export_href(attr_map.get("href") or ""))
                elif t in {"span", "mark", "font"}:
                    if "plate-math" in cls or attr_map.get("data-tex"):
                        tex = (attr_map.get("data-tex") or "").strip()
                        if tex:
                            st = self._current_style()
                            st["math"] = True
                            st["italic"] = True
                            self._append_run(tex, style_override=st)
                            self._skip_depth = 1
                            self._skip_tag_stack.append(t)
                            return
                    style_s = attr_map.get("style") or ""
                    sp_info: Dict[str, Any] = {"kind": ""}
                    if "slot-chip" in cls:
                        sp_info["kind"] = "chip"
                    elif "cite-pill" in cls:
                        sp_info["kind"] = "cite"
                    elif "blank-inline" in cls or attr_map.get("data-blank"):
                        sp_info["kind"] = "blank"
                    col_rgb = _parse_css_color(style_s)
                    if col_rgb is not None:
                        sp_info["color"] = col_rgb
                    bg_h = _parse_css_bg_hex(style_s) or ("FEF08A" if t == "mark" else None)
                    if bg_h:
                        sp_info["bg_hex"] = bg_h
                    fs_pt = _parse_css_font_size_pt(style_s)
                    if fs_pt is not None:
                        sp_info["font_size_pt"] = fs_pt
                    self._span_stack.append(sp_info)
            return

        # Plate block equation: <div class="plate-equation" data-tex="...">
        if t == "div" and ("plate-equation" in cls or "plate-math" in cls or "data-plate-equation" in attr_map or (attr_map.get("data-tex") and "equation" in cls)):
            self._flush_inline()
            tex = (attr_map.get("data-tex") or "").strip()
            if tex:
                self.nodes.append(
                    {
                        "type": "equation",
                        "text": _sanitize_export_text(tex),
                        "align": _parse_css_align(attr_map) or "center",
                    }
                )
                self._skip_depth = 1
                self._skip_tag_stack.append(t)
                return
            self._div_stack.append("plain")
            self._container_type = "paragraph"
            self._container_align = _parse_css_align(attr_map) or "center"
            self._math_depth += 1
            return

        # Plate callout: <div class="plate-callout"> or [data-plate-callout]
        if t == "div" and ("plate-callout" in cls or "data-plate-callout" in attr_map):
            self._flush_inline()
            icon = (attr_map.get("data-icon") or attr_map.get("data-callout-icon") or "").strip()
            self._div_stack.append("callout")
            self._callout_stack.append(icon)
            return

        if t in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            self._flush_inline()
            self._container_type = "heading"
            self._container_align = _parse_css_align(attr_map)
            self._heading_level = 3 if t in {"h1", "h2", "h3"} else 4
        elif t == "blockquote":
            self._flush_inline()
            self._blockquote_depth += 1
            self._container_type = "paragraph"
            self._container_align = _parse_css_align(attr_map)
        elif t == "details":
            self._flush_inline()
            self._details_depth += 1
        elif t == "summary":
            self._flush_inline()
            self._container_type = "toggle_summary"
        elif t == "p":
            self._flush_inline()
            self._container_type = "paragraph"
            self._container_align = _parse_css_align(attr_map)
        elif t in {"div", "section", "article", "header", "footer"}:
            self._flush_inline()
            if t == "div":
                self._div_stack.append("plain")
            al = _parse_css_align(attr_map)
            if al:
                self._container_align = al
        elif t == "hr":
            self._flush_inline()
            self.nodes.append({"type": "hr"})
        elif t == "ul":
            self._flush_inline()
            is_todo_ul = ("plate-todo-list" in cls) or ("todo" in cls) or ("task-list" in cls)
            self._list_stack.append({"ordered": False, "count": 0, "todo": is_todo_ul})
        elif t == "ol":
            self._flush_inline()
            self._list_stack.append({"ordered": True, "count": 0, "todo": False})
        elif t == "li":
            self._flush_inline()
            if not self._list_stack:
                self._list_stack.append({"ordered": False, "count": 0, "todo": False})
            self._list_stack[-1]["count"] += 1
            self._container_type = "list_item"
            self._container_align = _parse_css_align(attr_map)
            dc = attr_map.get("data-checked")
            if dc is not None and dc != "":
                self._li_checked = dc.strip().lower() in {"true", "1", "yes", "checked"}
            elif self._list_stack[-1].get("todo"):
                self._li_checked = False
            else:
                self._li_checked = None
        elif t == "input":
            if (attr_map.get("type") or "").strip().lower() == "checkbox":
                is_chk = ("checked" in attr_map) and (attr_map["checked"].strip().lower() != "false")
                self._li_checked = is_chk
        elif t == "a":
            self._href_stack.append(_safe_export_href(attr_map.get("href") or ""))
        elif t in {"strong", "b"}:
            self._bold_depth += 1
        elif t in {"em", "i"}:
            self._italic_depth += 1
        elif t == "u":
            self._underline_depth += 1
        elif t in {"s", "del", "strike"}:
            self._strike_depth += 1
        elif t == "sup":
            self._sup_depth += 1
        elif t == "sub":
            self._sub_depth += 1
        elif t == "code":
            self._code_depth += 1
        elif t in {"span", "mark", "font"}:
            # Inline Plate Math: <span class="plate-math" data-tex="..."> (avoid KaTeX duplicate inner DOM)
            if "plate-math" in cls or "data-plate-math" in attr_map:
                tex = (attr_map.get("data-tex") or "").strip()
                if tex:
                    st = self._current_style()
                    st["math"] = True
                    st["italic"] = True
                    self._append_run(tex, style_override=st)
                    self._skip_depth = 1
                    self._skip_tag_stack.append(t)
                    return
                self._span_stack.append({"kind": "math"})
                return
            style_s = attr_map.get("style") or ""
            sp_info: Dict[str, Any] = {"kind": ""}
            if "slot-chip" in cls:
                sp_info["kind"] = "chip"
            elif "cite-pill" in cls:
                sp_info["kind"] = "cite"
            elif "blank-inline" in cls or attr_map.get("data-blank"):
                sp_info["kind"] = "blank"
            col_rgb = _parse_css_color(style_s)
            if col_rgb is not None:
                sp_info["color"] = col_rgb
            bg_h = _parse_css_bg_hex(style_s) or ("FEF08A" if t == "mark" else None)
            if bg_h:
                sp_info["bg_hex"] = bg_h
            fs_pt = _parse_css_font_size_pt(style_s)
            if fs_pt is not None:
                sp_info["font_size_pt"] = fs_pt
            self._span_stack.append(sp_info)
        elif t == "br":
            if self._container_type == "paragraph":
                saved_align = self._container_align
                self._flush_inline()
                self._container_type = "paragraph"
                self._container_align = saved_align
            else:
                self._append_run(" ")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if self._skip_depth > 0:
            self._skip_depth -= 1
            if self._skip_tag_stack:
                self._skip_tag_stack.pop()
            return

        if t == "figcaption" and self._in_figure:
            self._in_figcaption = False
            return
        if t == "figure" and self._in_figure:
            cap_txt = "".join(self._fig_caption_buf).strip()
            if self._fig_asset_id or self._fig_src:
                self.nodes.append(
                    {
                        "type": "figure",
                        "asset_id": self._fig_asset_id,
                        "src": self._fig_src,
                        "caption": _sanitize_export_text(cap_txt),
                    }
                )
            self._in_figure = False
            self._in_figcaption = False
            self._fig_asset_id = ""
            self._fig_src = ""
            self._fig_caption_buf = []
            return

        if t == "table":
            self._flush_table()
            return

        if self._in_table:
            if t == "caption":
                self._in_caption = False
            elif t == "thead":
                self._in_thead = False
            elif t == "tr":
                self._flush_row()
            elif t in {"td", "th"}:
                self._flush_cell()
            elif self._in_cell:
                if t in {"p", "div", "li"}:
                    self._append_run("\n", style_override={})
                elif t in {"strong", "b"} and self._bold_depth > 0:
                    self._bold_depth -= 1
                elif t in {"em", "i"} and self._italic_depth > 0:
                    self._italic_depth -= 1
                elif t == "u" and self._underline_depth > 0:
                    self._underline_depth -= 1
                elif t in {"s", "del", "strike"} and self._strike_depth > 0:
                    self._strike_depth -= 1
                elif t == "sup" and self._sup_depth > 0:
                    self._sup_depth -= 1
                elif t == "sub" and self._sub_depth > 0:
                    self._sub_depth -= 1
                elif t == "code" and self._code_depth > 0:
                    self._code_depth -= 1
                elif t == "a" and self._href_stack:
                    self._href_stack.pop()
                elif t in {"span", "mark", "font"} and self._span_stack:
                    self._span_stack.pop()
            return

        if t == "blockquote":
            self._flush_inline()
            if self._blockquote_depth > 0:
                self._blockquote_depth -= 1
        elif t == "details":
            self._flush_inline()
            if self._details_depth > 0:
                self._details_depth -= 1
        elif t == "summary":
            self._flush_inline()
        elif t == "div":
            self._flush_inline()
            if self._math_depth > 0:
                self._math_depth -= 1
            if self._div_stack:
                kind = self._div_stack.pop()
                if kind == "callout" and self._callout_stack:
                    self._callout_stack.pop()
        elif t in {"h1", "h2", "h3", "h4", "h5", "h6", "p", "li", "section", "article"}:
            self._flush_inline()
        elif t in {"ul", "ol"}:
            self._flush_inline()
            if self._list_stack:
                self._list_stack.pop()
        elif t in {"strong", "b"}:
            if self._bold_depth > 0:
                self._bold_depth -= 1
        elif t in {"em", "i"}:
            if self._italic_depth > 0:
                self._italic_depth -= 1
        elif t == "u":
            if self._underline_depth > 0:
                self._underline_depth -= 1
        elif t in {"s", "del", "strike"}:
            if self._strike_depth > 0:
                self._strike_depth -= 1
        elif t == "sup":
            if self._sup_depth > 0:
                self._sup_depth -= 1
        elif t == "sub":
            if self._sub_depth > 0:
                self._sub_depth -= 1
        elif t == "code":
            if self._code_depth > 0:
                self._code_depth -= 1
        elif t == "a":
            if self._href_stack:
                self._href_stack.pop()
        elif t in {"span", "mark", "font"}:
            if self._span_stack:
                self._span_stack.pop()

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0 or not data:
            return
        self._append_run(data)

    def finalize(self) -> List[Dict[str, Any]]:
        if self._in_table:
            self._flush_table()
        self._flush_inline()
        return self.nodes


def _parse_block_html_to_nodes(html_str: str, slots_map: Dict[str, Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Render live slot-chip values and parse block HTML into structured Word nodes."""
    rendered, _ = calc_mod.render_slot_chips_in_html(html_str or "", slots_map)
    # Strip paired/unclosed dangerous blocks (including inner text) BEFORE standalone/malformed tags
    cleaned = _PAIRED_DANGEROUS_BLOCK_RE.sub("", rendered)
    cleaned = _MALFORMED_EXPORT_TAG_RE.sub("", cleaned)
    parser = _RichHTMLDocParser()
    parser.feed(cleaned)
    parser.close()
    return parser.finalize()


def _apply_paragraph_align(paragraph: Any, align: Optional[str]) -> bool:
    if not align:
        return False
    a = align.lower()
    if a == "center":
        paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
        return True
    if a == "right":
        paragraph.alignment = WD_ALIGN_PARAGRAPH.RIGHT
        return True
    if a == "justify":
        paragraph.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
        return True
    if a == "left":
        paragraph.alignment = WD_ALIGN_PARAGRAPH.LEFT
        return True
    return False


def _style_box_paragraph(paragraph: Any, box_kind: str) -> None:
    """Apply subtle left-accent border and background shading for blockquote & Plate Callout."""
    fill_hex = "F2F6FA" if box_kind == "callout" else "F8FAFC"
    border_hex = "294654" if box_kind == "callout" else "94A3B8"
    pPr = paragraph._p.get_or_add_pPr()
    pBdr = OxmlElement("w:pBdr")
    left = OxmlElement("w:left")
    left.set(qn("w:val"), "single")
    left.set(qn("w:sz"), "18")
    left.set(qn("w:space"), "8")
    left.set(qn("w:color"), border_hex)
    pBdr.append(left)
    pPr.append(pBdr)
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill_hex)
    pPr.append(shd)


def _set_run_shading(run: Any, fill_hex: str) -> None:
    rpr = run._r.get_or_add_rPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill_hex)
    rpr.append(shd)


def _add_hyperlink_run(
    paragraph: Any,
    text: str,
    href: str,
    st: Dict[str, Any],
    default_size_pt: Optional[float] = None,
    default_bold: bool = False,
    force_white: bool = False,
) -> None:
    """Append a real OOXML <w:hyperlink> with external HYPERLINK relationship to paragraph."""
    try:
        r_id = paragraph.part.relate_to(href, DOCX_REL_TYPE.HYPERLINK, is_external=True)
    except Exception:
        r = paragraph.add_run(f"{text} ({href})")
        r.underline = True
        r.font.color.rgb = RGBColor(0xFF, 0xFF, 0xFF) if force_white else RGBColor(0x1D, 0x4E, 0xD8)
        if default_size_pt:
            r.font.size = Pt(default_size_pt)
        return

    hl = OxmlElement("w:hyperlink")
    hl.set(qn("r:id"), r_id)
    w_r = OxmlElement("w:r")
    rpr = OxmlElement("w:rPr")

    if st.get("bold") or default_bold:
        rpr.append(OxmlElement("w:b"))
    if st.get("italic"):
        rpr.append(OxmlElement("w:i"))
    u_el = OxmlElement("w:u")
    u_el.set(qn("w:val"), "single")
    rpr.append(u_el)
    if st.get("strike"):
        rpr.append(OxmlElement("w:strike"))

    col_el = OxmlElement("w:color")
    col_el.set(qn("w:val"), "FFFFFF" if force_white else "1D4ED8")
    rpr.append(col_el)

    sz_pt = float(st["font_size_pt"]) if st.get("font_size_pt") else default_size_pt
    if sz_pt:
        sz_half = str(int(round(sz_pt * 2)))
        sz_el = OxmlElement("w:sz")
        sz_el.set(qn("w:val"), sz_half)
        rpr.append(sz_el)
        szcs_el = OxmlElement("w:szCs")
        szcs_el.set(qn("w:val"), sz_half)
        rpr.append(szcs_el)

    if st.get("bg_hex"):
        shd = OxmlElement("w:shd")
        shd.set(qn("w:val"), "clear")
        shd.set(qn("w:color"), "auto")
        shd.set(qn("w:fill"), str(st["bg_hex"]))
        rpr.append(shd)

    w_r.append(rpr)
    w_t = OxmlElement("w:t")
    w_t.set(qn("xml:space"), "preserve")
    w_t.text = text
    w_r.append(w_t)
    hl.append(w_r)
    paragraph._p.append(hl)


def _apply_styled_runs(
    paragraph: Any,
    runs: List[Tuple[str, Dict[str, Any]]],
    *,
    default_size_pt: Optional[float] = None,
    default_bold: bool = False,
    default_color_rgb: Optional[Tuple[int, int, int]] = None,
    force_white: bool = False,
) -> None:
    for txt, st in runs:
        if not txt:
            continue
        if st.get("href"):
            _add_hyperlink_run(
                paragraph,
                txt,
                str(st["href"]),
                st,
                default_size_pt=default_size_pt,
                default_bold=default_bold,
                force_white=force_white,
            )
            continue
        r = paragraph.add_run(txt)
        if st.get("bold") or default_bold:
            r.bold = True
        if st.get("italic"):
            r.italic = True
        if st.get("underline"):
            r.underline = True
        if st.get("strike"):
            r.font.strike = True
        if st.get("superscript"):
            r.font.superscript = True
        if st.get("subscript"):
            r.font.subscript = True
        if st.get("code"):
            r.font.name = "Consolas"
            if not force_white:
                r.font.color.rgb = RGBColor(0x1E, 0x3A, 0x5F)
        elif st.get("math"):
            r.font.name = "Cambria Math"
            r.italic = True
            if not force_white:
                r.font.color.rgb = RGBColor(0x1D, 0x35, 0x57)
        if force_white:
            r.font.color.rgb = RGBColor(0xFF, 0xFF, 0xFF)
        elif st.get("chip"):
            r.font.color.rgb = RGBColor(0x29, 0x46, 0x54)
        elif st.get("blank"):
            r.font.color.rgb = RGBColor(0x9E, 0x3D, 0x1C)
        elif st.get("cite"):
            r.font.color.rgb = RGBColor(0x48, 0x50, 0x56)
        elif st.get("color_rgb") and not st.get("code") and not st.get("math"):
            cr, cg, cb = st["color_rgb"]
            r.font.color.rgb = RGBColor(cr, cg, cb)
        elif default_color_rgb is not None:
            r.font.color.rgb = RGBColor(*default_color_rgb)
        if st.get("bg_hex"):
            _set_run_shading(r, str(st["bg_hex"]))
        if st.get("font_size_pt"):
            r.font.size = Pt(float(st["font_size_pt"]))
        elif default_size_pt is not None:
            r.font.size = Pt(default_size_pt)


def _embed_media_asset_figure(
    doc: Any,
    asset: Dict[str, Any],
    media_dir: Optional[Path],
    caption_override: str = "",
    head_font_ea: str = "黑体",
    max_width_cm: float = 15.0,
) -> bool:
    """Embed a local project media_assets image cleanly into Word with centered caption."""
    if not media_dir or not isinstance(asset, dict):
        return False
    rel = str(asset.get("rel_path") or "").strip()
    if not rel:
        return False
    try:
        base_dir = media_dir.resolve()
        fpath = (base_dir / rel).resolve()
        if not str(fpath).startswith(str(base_dir)) or not fpath.is_file():
            return False
        img_bytes = fpath.read_bytes()
        if not img_bytes:
            return False
        p_img = doc.add_paragraph()
        p_img.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p_img.paragraph_format.first_line_indent = Cm(0)
        p_img.paragraph_format.space_before = Pt(6)
        p_img.paragraph_format.space_after = Pt(2)
        run = p_img.add_run()
        run.add_picture(io.BytesIO(img_bytes), width=Cm(max_width_cm))
        fig_no = str(asset.get("fig_no") or "").strip()
        cap_raw = str(caption_override or asset.get("caption") or "").strip()
        label = f"{fig_no} {cap_raw}".strip() if (fig_no and fig_no not in cap_raw) else (cap_raw or fig_no or "工程附图")
        p_cap = doc.add_paragraph()
        p_cap.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p_cap.paragraph_format.first_line_indent = Cm(0)
        p_cap.paragraph_format.space_before = Pt(2)
        p_cap.paragraph_format.space_after = Pt(8)
        r_cap = p_cap.add_run(label)
        r_cap.bold = True
        r_cap.font.size = Pt(9.5)
        r_cap.font.color.rgb = RGBColor(0x29, 0x46, 0x54)
        _set_run_east_asia_font(r_cap, head_font_ea)
        return True
    except Exception:
        return False


def _render_html_block_to_docx(
    doc: Any,
    html_str: str,
    slots_map: Dict[str, Dict[str, Any]],
    chapter_num: Optional[int] = None,
    table_counter: Optional[Dict[int, int]] = None,
    block_title: str = "",
    media_map: Optional[Dict[str, Dict[str, Any]]] = None,
    media_dir: Optional[Path] = None,
) -> None:
    """Render structured HTML (paragraphs, subheadings, lists, callouts, toggles, math, merged tables, SlotChips) into Word."""
    nodes = _parse_block_html_to_nodes(html_str, slots_map)
    last_was_table_caption = False
    for idx, node in enumerate(nodes):
        ntype = node["type"]
        if ntype == "heading":
            lvl = min(max(int(node.get("level", 3)), 3), 4)
            hp = doc.add_heading(node["text"], level=lvl)
            _apply_paragraph_align(hp, node.get("align"))
            last_was_table_caption = False
        elif ntype == "toggle_summary":
            p_sum = doc.add_paragraph()
            p_sum.paragraph_format.first_line_indent = Cm(0)
            p_sum.paragraph_format.space_before = Pt(4)
            p_sum.paragraph_format.space_after = Pt(2)
            r_sum = p_sum.add_run(f"▸ {node['text']}")
            r_sum.bold = True
            r_sum.font.color.rgb = RGBColor(0x29, 0x46, 0x54)
            _set_run_east_asia_font(r_sum, "黑体")
            last_was_table_caption = False
        elif ntype == "equation":
            p_eq = doc.add_paragraph()
            _apply_paragraph_align(p_eq, node.get("align") or "center")
            p_eq.paragraph_format.first_line_indent = Cm(0)
            p_eq.paragraph_format.space_before = Pt(5)
            p_eq.paragraph_format.space_after = Pt(5)
            r_eq = p_eq.add_run(str(node.get("text") or ""))
            r_eq.italic = True
            r_eq.font.name = "Cambria Math"
            r_eq.font.color.rgb = RGBColor(0x1D, 0x35, 0x57)
            last_was_table_caption = False
        elif ntype == "hr":
            p_hr = doc.add_paragraph()
            p_hr.paragraph_format.first_line_indent = Cm(0)
            p_hr.paragraph_format.space_before = Pt(4)
            p_hr.paragraph_format.space_after = Pt(6)
            pPr = p_hr._p.get_or_add_pPr()
            pBdr = OxmlElement("w:pBdr")
            bottom = OxmlElement("w:bottom")
            bottom.set(qn("w:val"), "single")
            bottom.set(qn("w:sz"), "6")
            bottom.set(qn("w:space"), "1")
            bottom.set(qn("w:color"), "CBD5E1")
            pBdr.append(bottom)
            pPr.append(pBdr)
            last_was_table_caption = False
        elif ntype == "figure":
            aid = str(node.get("asset_id") or "")
            cap = str(node.get("caption") or "")
            asset_obj = (media_map or {}).get(aid) if aid else None
            if asset_obj and _embed_media_asset_figure(doc, asset_obj, media_dir, caption_override=cap):
                pass
            elif cap:
                p_ph = doc.add_paragraph(f"【图件占位：{cap}】")
                p_ph.alignment = WD_ALIGN_PARAGRAPH.CENTER
                p_ph.paragraph_format.first_line_indent = Cm(0)
            last_was_table_caption = False
        elif ntype == "table":
            headers = node.get("headers") or []
            rows = node.get("rows") or []
            merges = node.get("merges") or []
            hdr_cnt = int(node.get("header_row_count") or 1)
            cell_runs_matrix = node.get("cell_runs_matrix")
            if headers:
                if chapter_num is not None and table_counter is not None:
                    table_counter[chapter_num] = table_counter.get(chapter_num, 0) + 1
                    tno = f"表 {chapter_num}-{table_counter[chapter_num]}"
                    if not last_was_table_caption:
                        cap_title = re.sub(r"^\d+(?:\.\d+)*\s*", "", block_title or "").strip() or "指标明细"
                        p_cap = doc.add_paragraph()
                        p_cap.alignment = WD_ALIGN_PARAGRAPH.CENTER
                        p_cap.paragraph_format.space_before = Pt(6)
                        p_cap.paragraph_format.space_after = Pt(3)
                        r_cap = p_cap.add_run(f"{tno} {cap_title}")
                        r_cap.bold = True
                        r_cap.font.size = Pt(10)
                        _set_run_east_asia_font(r_cap, "黑体")
                _add_styled_table(
                    doc,
                    headers,
                    rows,
                    merges=merges,
                    header_row_count=hdr_cnt,
                    cell_runs_matrix=cell_runs_matrix,
                )
                sp = doc.add_paragraph("")
                sp.paragraph_format.space_after = Pt(4)
            last_was_table_caption = False
        elif ntype == "list_item":
            if node.get("todo"):
                p = doc.add_paragraph()
                p.paragraph_format.left_indent = Cm(0.74)
                p.paragraph_format.first_line_indent = Cm(0)
                chk_mark = "☑ " if node.get("checked") else "☐ "
                r_chk = p.add_run(chk_mark)
                r_chk.bold = True
                r_chk.font.color.rgb = RGBColor(0x29, 0x46, 0x54)
            else:
                style_name = "List Number" if node.get("ordered") else "List Bullet"
                try:
                    p = doc.add_paragraph(style=style_name)
                except Exception:
                    p = doc.add_paragraph()
                    prefix = f"{node.get('index', 1)}. " if node.get("ordered") else "• "
                    p.add_run(prefix)
            _apply_styled_runs(p, node.get("runs") or [])
            _apply_paragraph_align(p, node.get("align"))
            p.paragraph_format.space_after = Pt(3)
            p.paragraph_format.line_spacing = 1.4
            last_was_table_caption = False
        else:
            runs = node.get("runs") or []
            plain_p = "".join(t for t, _ in runs).strip()
            next_is_table = (idx + 1 < len(nodes) and nodes[idx + 1].get("type") == "table")
            is_caption = next_is_table and (
                plain_p.startswith("表")
                or (len(runs) == 1 and bool(runs[0][1].get("bold")) and len(plain_p) <= 60)
            )
            box_kind = node.get("box")
            indent_lvl = int(node.get("indent_level") or 0)
            p = doc.add_paragraph()
            if box_kind == "callout" and node.get("callout_icon"):
                r_ic = p.add_run(f"{node['callout_icon']} ")
                r_ic.bold = True
            _apply_styled_runs(p, runs)
            if is_caption:
                p.alignment = WD_ALIGN_PARAGRAPH.CENTER
                p.paragraph_format.space_before = Pt(6)
                p.paragraph_format.space_after = Pt(3)
                last_was_table_caption = True
            elif box_kind:
                _apply_paragraph_align(p, node.get("align"))
                p.paragraph_format.left_indent = Cm(0.74)
                p.paragraph_format.first_line_indent = Cm(0)
                p.paragraph_format.space_before = Pt(4)
                p.paragraph_format.space_after = Pt(5)
                p.paragraph_format.line_spacing = 1.4
                _style_box_paragraph(p, box_kind)
                last_was_table_caption = False
            elif indent_lvl > 0:
                _apply_paragraph_align(p, node.get("align"))
                p.paragraph_format.left_indent = Cm(0.74 * indent_lvl)
                p.paragraph_format.first_line_indent = Cm(0)
                p.paragraph_format.space_after = Pt(4)
                p.paragraph_format.line_spacing = 1.45
                last_was_table_caption = False
            else:
                has_explicit_align = _apply_paragraph_align(p, node.get("align"))
                if has_explicit_align and node.get("align") in {"center", "right"}:
                    p.paragraph_format.first_line_indent = Cm(0)
                else:
                    # CIECC submission body paragraph: 2-char Chinese first-line indent + 1.5 line spacing
                    p.paragraph_format.first_line_indent = Cm(0.74)
                p.paragraph_format.space_after = Pt(6)
                p.paragraph_format.line_spacing = 1.5
                last_was_table_caption = False


def _clean_text_for_export(html_str: str, slots_map: Dict[str, Dict[str, Any]]) -> str:
    rendered, _ = calc_mod.render_slot_chips_in_html(html_str or "", slots_map)
    txt = re.sub(r"</(?:p|div|li|tr|h[1-6])>", "\n", rendered, flags=re.IGNORECASE)
    txt = re.sub(r"<br\s*/?>", "\n", txt, flags=re.IGNORECASE)
    txt = re.sub(r"<td[^>]*>", " | ", txt, flags=re.IGNORECASE)
    txt = re.sub(r"<[^>]+>", "", txt)
    txt = _sanitize_export_text(txt)
    lines = [re.sub(r"\s+", " ", ln).strip(" |") for ln in txt.splitlines()]
    return "\n".join(ln for ln in lines if ln)


def _set_cell_shading(cell: Any, fill_hex: str) -> None:
    tcPr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill_hex)
    tcPr.append(shd)


def _set_style_east_asia_font(style: Any, east_asia: str, latin: str = "SimSun") -> None:
    style.font.name = latin
    rpr = style.element.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = OxmlElement("w:rFonts")
        rpr.append(rfonts)
    rfonts.set(qn("w:eastAsia"), east_asia)


def _set_run_east_asia_font(run: Any, east_asia: str) -> None:
    rpr = run._r.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = OxmlElement("w:rFonts")
        rpr.append(rfonts)
    rfonts.set(qn("w:eastAsia"), east_asia)


def _add_ooxml_field(paragraph: Any, instr_text: str, placeholder: str = "1", font_size_pt: float = 9.0) -> None:
    """Insert a native OOXML Word field (e.g. PAGE, NUMPAGES, TOC)."""
    r_begin = paragraph.add_run()
    r_begin.font.size = Pt(font_size_pt)
    fld_begin = OxmlElement("w:fldChar")
    fld_begin.set(qn("w:fldCharType"), "begin")
    r_begin._r.append(fld_begin)

    r_instr = paragraph.add_run()
    r_instr.font.size = Pt(font_size_pt)
    instr = OxmlElement("w:instrText")
    instr.set(qn("xml:space"), "preserve")
    instr.text = f" {instr_text} "
    r_instr._r.append(instr)

    r_sep = paragraph.add_run()
    r_sep.font.size = Pt(font_size_pt)
    fld_sep = OxmlElement("w:fldChar")
    fld_sep.set(qn("w:fldCharType"), "separate")
    r_sep._r.append(fld_sep)

    r_val = paragraph.add_run(placeholder)
    r_val.font.size = Pt(font_size_pt)
    r_val.font.color.rgb = RGBColor(0x5A, 0x62, 0x6A)

    r_end = paragraph.add_run()
    r_end.font.size = Pt(font_size_pt)
    fld_end = OxmlElement("w:fldChar")
    fld_end.set(qn("w:fldCharType"), "end")
    r_end._r.append(fld_end)


def _enable_update_fields_on_open(doc: Any) -> None:
    settings_el = doc.settings.element
    if settings_el.find(qn("w:updateFields")) is None:
        uf = OxmlElement("w:updateFields")
        uf.set(qn("w:val"), "true")
        settings_el.append(uf)


def _configure_doc_styles(doc: Any, typography_preset: str = "gov_fangsong") -> None:
    for section in doc.sections:
        section.top_margin = Cm(2.54)
        section.bottom_margin = Cm(2.54)
        section.left_margin = Cm(2.8)
        section.right_margin = Cm(2.6)
        section.different_first_page_header_footer = True

    is_modern = typography_preset == "modern_yahei"
    body_ea = "微软雅黑" if is_modern else "仿宋_GB2312"
    body_ascii = "Microsoft YaHei" if is_modern else "SimSun"
    head_ea = "微软雅黑" if is_modern else "黑体"
    head_ascii = "Microsoft YaHei" if is_modern else "SimHei"

    style = doc.styles["Normal"]
    style.font.size = Pt(10.5 if is_modern else 11)
    _set_style_east_asia_font(style, body_ea, body_ascii)

    heading_specs = [
        ("Heading 1", 16, RGBColor(0x14, 0x15, 0x15), 14, 8),
        ("Heading 2", 13.5, RGBColor(0x29, 0x46, 0x54), 10, 5),
        ("Heading 3", 12, RGBColor(0x29, 0x46, 0x54), 8, 4),
        ("Heading 4", 11, RGBColor(0x3B, 0x45, 0x4C), 6, 3),
    ]
    for sname, pt_sz, color, sb, sa in heading_specs:
        if sname in doc.styles:
            hs = doc.styles[sname]
            hs.font.size = Pt(pt_sz)
            hs.font.bold = True
            hs.font.color.rgb = color
            hs.paragraph_format.space_before = Pt(sb)
            hs.paragraph_format.space_after = Pt(sa)
            _set_style_east_asia_font(hs, head_ea, head_ascii)

    _enable_update_fields_on_open(doc)


def _configure_headers_footers(
    doc: Any,
    project_name: str,
    export_settings: Optional[Dict[str, str]] = None,
) -> None:
    """Add CIECC-grade running page header (project name + custom code/org) and footer (第 X 页 / 共 Y 页)."""
    es = export_settings or {}
    is_modern = es.get("typography_preset") == "modern_yahei"
    hdr_font = "微软雅黑" if is_modern else "仿宋_GB2312"
    proj_code = (es.get("project_code") or "").strip()
    author_org = (es.get("author_org") or "").strip()
    header_parts = [project_name]
    if proj_code:
        header_parts.append(f"编号：{proj_code}")
    header_parts.append(author_org if author_org else "可行性研究报告（报批审查稿）")
    header_text = " · ".join(header_parts)

    for section in doc.sections:
        header = section.header
        hp = header.paragraphs[0] if header.paragraphs else header.add_paragraph()
        hp.alignment = WD_ALIGN_PARAGRAPH.RIGHT
        hr = hp.add_run(header_text)
        hr.font.size = Pt(9)
        hr.font.color.rgb = RGBColor(0x6E, 0x76, 0x7E)
        _set_run_east_asia_font(hr, hdr_font)
        # Subtle bottom border on header paragraph
        pPr = hp._p.get_or_add_pPr()
        pBdr = OxmlElement("w:pBdr")
        bottom = OxmlElement("w:bottom")
        bottom.set(qn("w:val"), "single")
        bottom.set(qn("w:sz"), "4")
        bottom.set(qn("w:space"), "4")
        bottom.set(qn("w:color"), "C8D1D7")
        pBdr.append(bottom)
        pPr.append(pBdr)

        footer = section.footer
        fp = footer.paragraphs[0] if footer.paragraphs else footer.add_paragraph()
        fp.alignment = WD_ALIGN_PARAGRAPH.CENTER
        r1 = fp.add_run("第 ")
        r1.font.size = Pt(9)
        r1.font.color.rgb = RGBColor(0x5A, 0x62, 0x6A)
        _add_ooxml_field(fp, "PAGE", placeholder="1", font_size_pt=9.0)
        r2 = fp.add_run(" 页 / 共 ")
        r2.font.size = Pt(9)
        r2.font.color.rgb = RGBColor(0x5A, 0x62, 0x6A)
        _add_ooxml_field(fp, "NUMPAGES", placeholder="10", font_size_pt=9.0)
        r3 = fp.add_run(" 页")
        r3.font.size = Pt(9)
        r3.font.color.rgb = RGBColor(0x5A, 0x62, 0x6A)


def _add_toc_page(
    doc: Any,
    chapters: List[Dict[str, Any]],
    std_tables: List[Dict[str, Any]],
    charts_list: Optional[List[Dict[str, Any]]] = None,
) -> None:
    """Add Word native TOC page (OOXML TOC field + readable chapter/schedule overview)."""
    p_toc_title = doc.add_paragraph()
    p_toc_title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_toc_title.paragraph_format.space_before = Pt(6)
    p_toc_title.paragraph_format.space_after = Pt(12)
    r_title = p_toc_title.add_run("目  录")
    r_title.bold = True
    r_title.font.size = Pt(16)
    _set_run_east_asia_font(r_title, "黑体")

    p_fld = doc.add_paragraph()
    p_fld.paragraph_format.space_after = Pt(8)
    _add_ooxml_field(
        p_fld,
        'TOC \\o "1-3" \\h \\z \\u',
        placeholder="（在 Word 中右键“更新域”可自动刷新全部章节页码）",
        font_size_pt=9.5,
    )

    # Visual chapter directory so non-Word viewers also see a crisp structured TOC
    for ch in chapters:
        p_item = doc.add_paragraph()
        p_item.paragraph_format.space_after = Pt(4)
        p_item.paragraph_format.left_indent = Cm(0.4)
        r_ch = p_item.add_run(f"第{ch['num']}章  {ch['title']}")
        r_ch.bold = True
        r_ch.font.size = Pt(11)
        _set_run_east_asia_font(r_ch, "黑体")

    for extra_ch in ("第11章  附表", "第12章  附图", "第13章  附件"):
        p_item = doc.add_paragraph()
        p_item.paragraph_format.space_after = Pt(4)
        p_item.paragraph_format.left_indent = Cm(0.4)
        r_ch = p_item.add_run(extra_ch)
        r_ch.bold = True
        r_ch.font.size = Pt(11)
        _set_run_east_asia_font(r_ch, "黑体")

    p_app = doc.add_paragraph()
    p_app.paragraph_format.space_before = Pt(8)
    p_app.paragraph_format.space_after = Pt(4)
    p_app.paragraph_format.left_indent = Cm(0.4)
    r_app = p_app.add_run("专业附表清单：")
    r_app.bold = True
    r_app.font.size = Pt(10.5)
    r_app.font.color.rgb = RGBColor(0x29, 0x46, 0x54)
    _set_run_east_asia_font(r_app, "黑体")
    for tbl in std_tables:
        pt = doc.add_paragraph()
        pt.paragraph_format.space_after = Pt(2)
        pt.paragraph_format.left_indent = Cm(1.0)
        rt = pt.add_run(f"• {tbl['table_no']}  {tbl['title']}")
        rt.font.size = Pt(10)
        _set_run_east_asia_font(rt, "仿宋")

    if charts_list:
        p_fg = doc.add_paragraph()
        p_fg.paragraph_format.space_before = Pt(6)
        p_fg.paragraph_format.space_after = Pt(4)
        p_fg.paragraph_format.left_indent = Cm(0.4)
        r_fg = p_fg.add_run("工程与财务统计图清单（高清自动绘制）：")
        r_fg.bold = True
        r_fg.font.size = Pt(10.5)
        r_fg.font.color.rgb = RGBColor(0x29, 0x46, 0x54)
        _set_run_east_asia_font(r_fg, "黑体")
        for ch_obj in charts_list:
            pf = doc.add_paragraph()
            pf.paragraph_format.space_after = Pt(2)
            pf.paragraph_format.left_indent = Cm(1.0)
            rf = pf.add_run(f"• {ch_obj['fig_no']}  {ch_obj['title']}")
            rf.font.size = Pt(10)
            _set_run_east_asia_font(rf, "仿宋")

    doc.add_page_break()


def _render_chart_figure(doc: Any, chart_obj: Dict[str, Any]) -> None:
    """Embed a high-DPI publication PNG chart directly into Word with centered CIECC figure caption."""
    png_bytes = chart_obj.get("png_bytes")
    if not png_bytes:
        return
    p_img = doc.add_paragraph()
    p_img.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_img.paragraph_format.space_before = Pt(8)
    p_img.paragraph_format.space_after = Pt(3)
    p_img.paragraph_format.first_line_indent = Cm(0)
    run_img = p_img.add_run()
    run_img.add_picture(io.BytesIO(png_bytes), width=Cm(15.0))

    p_cap = doc.add_paragraph()
    p_cap.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_cap.paragraph_format.space_before = Pt(2)
    p_cap.paragraph_format.space_after = Pt(10)
    p_cap.paragraph_format.first_line_indent = Cm(0)
    r_cap = p_cap.add_run(f"{chart_obj['fig_no']}  {chart_obj['title']}")
    r_cap.bold = True
    r_cap.font.size = Pt(10.0)
    r_cap.font.color.rgb = RGBColor(0x29, 0x46, 0x54)
    _set_run_east_asia_font(r_cap, "黑体")


def _render_standard_schedule(doc: Any, schedule: Dict[str, Any]) -> None:
    """Embed one deterministic CIECC schedule (T1..T4) with auto-numbered caption & footnote."""
    p_cap = doc.add_paragraph()
    p_cap.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_cap.paragraph_format.space_before = Pt(8)
    p_cap.paragraph_format.space_after = Pt(4)
    r_cap = p_cap.add_run(f"{schedule['table_no']} {schedule['title']}")
    r_cap.bold = True
    r_cap.font.size = Pt(10.5)
    _set_run_east_asia_font(r_cap, "黑体")

    _add_styled_table(doc, schedule["headers"], schedule["rows"])

    if schedule.get("notes"):
        p_note = doc.add_paragraph()
        p_note.paragraph_format.space_before = Pt(3)
        p_note.paragraph_format.space_after = Pt(8)
        r_note = p_note.add_run(str(schedule["notes"]))
        r_note.font.size = Pt(9)
        r_note.font.color.rgb = RGBColor(0x5A, 0x62, 0x6A)
        _set_run_east_asia_font(r_note, "仿宋")


def _populate_table_cell(
    cell: Any,
    plain_text: str,
    cell_runs: Optional[List[Tuple[str, Dict[str, Any]]]],
    *,
    is_hdr: bool,
    bg_hex: str,
) -> None:
    """Populate a Word table cell preserving rich inline runs (bold/italic/underline/color/hyperlink/SlotChip)."""
    _set_cell_shading(cell, bg_hex)
    if cell_runs:
        cell.text = ""
        p0 = cell.paragraphs[0]
        _apply_styled_runs(
            p0,
            cell_runs,
            default_size_pt=9.5,
            default_bold=is_hdr,
            force_white=is_hdr,
        )
    else:
        cell.text = _sanitize_export_text(str(plain_text))
        for p in cell.paragraphs:
            for r in p.runs:
                r.font.size = Pt(9.5)
                if is_hdr:
                    r.bold = True
                    r.font.color.rgb = RGBColor(0xFF, 0xFF, 0xFF)


def _add_styled_table(
    doc: Any,
    headers: List[str],
    rows: List[List[str]],
    merges: Optional[List[Tuple[int, int, int, int]]] = None,
    header_row_count: int = 1,
    cell_runs_matrix: Optional[List[List[List[Tuple[str, Dict[str, Any]]]]]] = None,
) -> Any:
    ncols = max([len(headers)] + [len(r) for r in rows]) if (headers or rows) else 0
    if ncols <= 0:
        return None
    total_rows = 1 + len(rows)
    hdr_cnt = max(1, min(int(header_row_count or 1), total_rows))
    norm_headers = [str(h) for h in headers] + [""] * (ncols - len(headers))
    all_matrix = [norm_headers] + [list(rdata) + [""] * (ncols - len(rdata)) for rdata in rows]

    table = doc.add_table(rows=total_rows, cols=ncols)
    table.style = "Table Grid"
    table.alignment = WD_TABLE_ALIGNMENT.CENTER

    def _get_cell_runs(r_i: int, c_i: int) -> Optional[List[Tuple[str, Dict[str, Any]]]]:
        if not cell_runs_matrix or r_i >= len(cell_runs_matrix):
            return None
        row_r = cell_runs_matrix[r_i]
        if c_i >= len(row_r):
            return None
        return row_r[c_i] or None

    for r_idx in range(total_rows):
        is_hdr = r_idx < hdr_cnt
        bg = "294654" if is_hdr else ("F5F7F9" if (r_idx - hdr_cnt) % 2 == 1 else "FFFFFF")
        rcells = table.rows[r_idx].cells
        for c_idx in range(ncols):
            _populate_table_cell(
                rcells[c_idx],
                str(all_matrix[r_idx][c_idx]),
                _get_cell_runs(r_idx, c_idx),
                is_hdr=is_hdr,
                bg_hex=bg,
            )

    if merges:
        for r0, c0, r1, c1 in merges:
            if not (0 <= r0 <= r1 < total_rows and 0 <= c0 <= c1 < ncols):
                continue
            if r0 == r1 and c0 == c1:
                continue
            origin_txt = str(all_matrix[r0][c0])
            origin_runs = _get_cell_runs(r0, c0)
            is_hdr = r0 < hdr_cnt
            bg = "294654" if is_hdr else ("F5F7F9" if (r0 - hdr_cnt) % 2 == 1 else "FFFFFF")
            try:
                merged_cell = table.cell(r0, c0).merge(table.cell(r1, c1))
                _populate_table_cell(
                    merged_cell,
                    origin_txt,
                    origin_runs,
                    is_hdr=is_hdr,
                    bg_hex=bg,
                )
            except Exception:
                continue
    return table


def _fmt_val(slot: Dict[str, Any]) -> str:
    if slot.get("value") is None or slot.get("status") == "missing":
        return "待补充"
    v = slot["value"]
    if isinstance(v, float):
        s = f"{v:,.2f}".rstrip("0").rstrip(".") if abs(v) >= 1000 else f"{v:.2f}".rstrip("0").rstrip(".")
    elif isinstance(v, int):
        s = f"{v:,}" if abs(v) >= 1000 else str(v)
    else:
        s = str(v)
    return s


_SKELETON_PROMPT_MARKERS: Tuple[str, ...] = (
    "尚未导入项目基础提资文件",
    "点击「AI 写本章」启动生成",
    "请先在左侧上传立项",
    "完成差异裁决，或点击",
    "（骨架留白）",
)

_EXPORT_BARE_CH_RE = re.compile(r"(?<![A-Za-z0-9_/\-])ch0?([1-9]|10)(?![A-Za-z0-9_/\-])", re.IGNORECASE)
_EXPORT_HTML_SPLIT_RE = re.compile(r"(<[^>]+>)")


def _purify_export_prose_html(html_str: str) -> str:
    """Purify legacy developer jargon and bare internal chapter IDs in HTML text nodes only (tags untouched)."""
    if not html_str:
        return ""
    parts = _EXPORT_HTML_SPLIT_RE.split(html_str)
    out: List[str] = []
    for idx, seg in enumerate(parts):
        if idx % 2 == 1 or not seg:
            out.append(seg)
            continue
        t = seg
        t = re.sub(r"(?:由|经|依据)?\s*确定性计算引擎\s*calc\.py\s*(?:自动生成|确定性核算|核算|计算)?", "依据项目核定参数汇总", t)
        t = re.sub(r"calc\.py\s*(?:确定性计算|确定性汇总|自动计算|0\s*误差自动核算|0误差自动核算|核算)?", "系统自动核算", t)
        t = re.sub(r"[，,、；;\s]*0\s*LLM\s*(?:算术|计算)?误差", "", t, flags=re.IGNORECASE)
        t = re.sub(r"[；;，,\s]*无量纲指标不附带多余单位后缀", "", t)
        t = t.replace("唯一真相源", "项目基准参数").replace("单一真相源", "项目基准参数")
        t = t.replace("SlotChip", "参数标签").replace("槽位", "参数")
        t = re.sub(r"\bWriting Harness\b", "编制平台", t, flags=re.IGNORECASE)
        t = _EXPORT_BARE_CH_RE.sub(lambda m: f"第{int(m.group(1))}章", t)
        out.append(t)
    return "".join(out)


def _is_skeleton_prompt_block(blk: Dict[str, Any]) -> bool:
    """Return True if a block is an undrafted initial skeleton containing UI workflow instructions."""
    html_s = str(blk.get("html_content") or "")
    title_s = str(blk.get("title") or "")
    if any(mk in html_s for mk in ("尚未导入项目基础提资文件", "点击「AI 写本章」启动生成", "请先在左侧上传立项")):
        return True
    if blk.get("stage") != "ready" and ("（待提资与生成）" in title_s or "（骨架留白）" in html_s):
        return True
    return False


def _strip_internal_clean_html(html_str: str) -> str:
    """For export_mode='clean', strip internal draft callout boxes, system UI instructions, and dev jargon."""
    if not html_str:
        return ""
    s = html_str
    # Remove internal draft/blank callout divs
    s = re.sub(
        r'<div\b[^>]*class=["\'][^"\']*(?:blank-card|todo-banner|internal-note|draft-callout)[^"\']*["\'][^>]*>.*?</div>',
        "",
        s,
        flags=re.IGNORECASE | re.DOTALL,
    )
    # Remove any <p>...</p> paragraphs containing software UI instructions (e.g. undrafted chapter skeletons)
    s = re.sub(
        r"<p\b[^>]*>(?:(?!</p>).)*(?:尚未导入项目基础提资文件|点击「AI\s*写本章」启动生成|请先在左侧上传立项|上传立项/规划/方案提资文件完成差异裁决)(?:(?!</p>).)*</p>",
        "",
        s,
        flags=re.IGNORECASE | re.DOTALL,
    )
    # Remove noisy draft parenthetical markers inside paragraphs
    for tok in (
        "（资料不足 · 待补留白）",
        "（资料不足·待补留白）",
        "（骨架留白）",
        "（待提资与生成）",
        "（待补地勘留白）",
        "（待补留白）",
        "[人工定稿锁定]",
    ):
        s = s.replace(tok, "")
    return _purify_export_prose_html(s)


def _add_internal_review_callout(doc: Any, blk: Dict[str, Any]) -> None:
    """Render an orange-tinted internal review gap callout box (review mode only)."""
    bm = blk.get("blank_meta") or {}
    if not isinstance(bm, dict):
        bm = {}
    missing_slot = bm.get("missing_slot") or "待补资料"
    req_file = bm.get("required_file") or "请核对客户补充提资单"
    reason = bm.get("reason") or "当前段落处于待补资料留白状态"
    tbl = doc.add_table(rows=1, cols=1)
    tbl.style = "Table Grid"
    tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    cell = tbl.rows[0].cells[0]
    _set_cell_shading(cell, "FFF4E5")
    p = cell.paragraphs[0]
    p.paragraph_format.space_before = Pt(4)
    p.paragraph_format.space_after = Pt(4)
    r_hd = p.add_run("【内部校审留白提示】")
    r_hd.bold = True
    r_hd.font.size = Pt(9.5)
    r_hd.font.color.rgb = RGBColor(0xB4, 0x53, 0x09)
    _set_run_east_asia_font(r_hd, "黑体")
    r_bd = p.add_run(f"缺失参数：{missing_slot} ｜ 需补充原件：《{req_file}》 ｜ 说明：{reason}")
    r_bd.font.size = Pt(9.5)
    r_bd.font.color.rgb = RGBColor(0x7C, 0x2D, 0x12)
    _set_run_east_asia_font(r_bd, "仿宋_GB2312")
    sp = doc.add_paragraph("")
    sp.paragraph_format.space_after = Pt(2)


def _add_table_figure_index_page(
    doc: Any,
    std_tables: List[Dict[str, Any]],
    extra_tables: List[Tuple[str, str]],
    charts_list: Optional[List[Dict[str, Any]]] = None,
) -> None:
    """Add formal 《表目录与图目录》 page right after the TOC."""
    p_hd = doc.add_paragraph()
    p_hd.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_hd.paragraph_format.space_before = Pt(6)
    p_hd.paragraph_format.space_after = Pt(10)
    r_hd = p_hd.add_run("表目录与图目录")
    r_hd.bold = True
    r_hd.font.size = Pt(15)
    _set_run_east_asia_font(r_hd, "黑体")

    p_t = doc.add_paragraph()
    p_t.paragraph_format.space_before = Pt(4)
    p_t.paragraph_format.space_after = Pt(4)
    r_t = p_t.add_run("一、表目录")
    r_t.bold = True
    r_t.font.size = Pt(11.5)
    r_t.font.color.rgb = RGBColor(0x29, 0x46, 0x54)
    _set_run_east_asia_font(r_t, "黑体")

    t_rows: List[List[str]] = []
    for st in std_tables:
        t_rows.append([str(st.get("table_no") or ""), str(st.get("title") or ""), str(st.get("chapter_id") or "").upper()])
    for tno, ttitle in extra_tables:
        t_rows.append([tno, ttitle, "正文附表"])
    if t_rows:
        _add_styled_table(doc, ["表号", "表格名称", "所在位置"], t_rows)

    p_f = doc.add_paragraph()
    p_f.paragraph_format.space_before = Pt(10)
    p_f.paragraph_format.space_after = Pt(4)
    r_f = p_f.add_run("二、图目录")
    r_f.bold = True
    r_f.font.size = Pt(11.5)
    r_f.font.color.rgb = RGBColor(0x29, 0x46, 0x54)
    _set_run_east_asia_font(r_f, "黑体")

    f_rows = [
        [str(c.get("fig_no") or ""), str(c.get("title") or ""), "高清矢量/PNG 附图"]
        for c in (charts_list or [])
    ]
    if f_rows:
        _add_styled_table(doc, ["图号", "插图名称", "图表类型"], f_rows)
    else:
        doc.add_paragraph("（当前项目暂无生成插图）")

    doc.add_page_break()


def _add_quality_audit_trail_appendix(
    doc: Any,
    db: WorkbenchDB,
    project_id: str,
    files: List[Dict[str, Any]],
) -> None:
    """Review-mode appendix: 《编制与三级校审质量追溯表》 covering diffs, handoffs, and lock logs."""
    doc.add_page_break()
    doc.add_heading("附表五：编制与三级校审质量追溯表（内部校审版专附）", level=1)

    files_map = {f["id"]: f["filename"] for f in files}
    diffs = [d for d in db.list_file_diffs(project_id) if d.get("diff_kind") != "UNCHANGED"]
    interfaces = db.list_interfaces(project_id)
    lock_logs = db.list_lock_audit(project_id, limit=80)

    # (a) File intake diffs
    doc.add_heading("1. 提资文件差异裁决追溯记录", level=2)
    if diffs:
        d_rows = [
            [
                files_map.get(d["file_id"], d["file_id"]),
                f"{d.get('slot_label') or d['slot_key']} ({d['slot_key']})",
                f"{d.get('old_val') or '缺失'} → {d.get('new_val') or '—'} {d.get('unit') or ''}".strip(),
                d.get("diff_kind") or "",
                {"adopt": "已采纳", "keep": "保留原值", "ask_client": "待甲方拍板", "pending": "待裁决"}.get(d.get("decision") or "", d.get("decision") or ""),
                d.get("decided_at") or "—",
            ]
            for d in diffs
        ]
        _add_styled_table(doc, ["来源文件", "参数指标", "口径变动", "差异类型", "裁决结论", "裁决时间"], d_rows)
    else:
        doc.add_paragraph("当前项目暂无提资差异裁决记录。")

    # (b) Cross-discipline interface handoffs
    doc.add_heading("2. 跨专业接口条件签认台账", level=2)
    if interfaces:
        i_rows = [
            [
                f"{ifc.get('from_discipline', '')} → {ifc.get('to_discipline', '')}",
                ifc.get("param_key") or "",
                f"{ifc.get('old_val') or '—'} → {ifc.get('new_val') or '—'}",
                "已签认" if ifc.get("status") == "signed" else "待签认",
                ifc.get("signed_by") or "—",
                ifc.get("impact_note") or "",
            ]
            for ifc in interfaces
        ]
        _add_styled_table(doc, ["专业传递", "接口参数", "变动幅度", "签认状态", "签认人", "影响说明"], i_rows)
    else:
        doc.add_paragraph("当前项目暂无跨专业接口条件变更记录。")

    # (c) Human lock audit log
    doc.add_heading("3. 人工定稿锁定与解锁审计日志", level=2)
    if lock_logs:
        l_rows = [
            [
                lg.get("chapter_id") or "",
                lg.get("block_title") or lg.get("block_id") or "",
                "锁定定稿" if lg.get("action") == "lock" else "解锁协作",
                lg.get("actor") or "human",
                lg.get("reason") or "—",
                lg.get("created_at") or "",
            ]
            for lg in lock_logs
        ]
        _add_styled_table(doc, ["章节", "段落标题", "操作类型", "操作人", "锁定/解锁理由", "操作时间"], l_rows)
    else:
        doc.add_paragraph("当前项目暂无段落锁定审计日志。")


_XML_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
_PKG_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
_XML_SPACE_ATTR = "{http://www.w3.org/XML/1998/namespace}space"
_COMMENTS_CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.comments+xml"
_COMMENTS_REL_TYPE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/comments"
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}")


def _clean_xml_text(text: Any) -> str:
    return _XML_CTRL_RE.sub("", str(text or ""))


def _make_ooxml_text_run(text: str, rpr_template: Any = None) -> Any:
    run = OxmlElement("w:r")
    if rpr_template is not None:
        run.append(copy.deepcopy(rpr_template))
    t = OxmlElement("w:t")
    t.set(_XML_SPACE_ATTR, "preserve")
    t.text = _clean_xml_text(text)
    run.append(t)
    return run


def _anchor_ooxml_comment_to_paragraph(paragraph: Any, comment_id: str, anchor_text: str = "") -> None:
    """Insert valid OOXML w:commentRangeStart / w:commentRangeEnd / w:commentReference into paragraph."""
    p_elem = paragraph._p
    c_start = OxmlElement("w:commentRangeStart")
    c_start.set(qn("w:id"), comment_id)
    c_end = OxmlElement("w:commentRangeEnd")
    c_end.set(qn("w:id"), comment_id)
    c_ref_run = OxmlElement("w:r")
    c_ref = OxmlElement("w:commentReference")
    c_ref.set(qn("w:id"), comment_id)
    c_ref_run.append(c_ref)

    needle = _clean_xml_text(anchor_text).strip()
    if len(needle) >= 2:
        for idx, child in enumerate(list(p_elem)):
            if child.tag != qn("w:r"):
                continue
            if (
                child.find(qn("w:drawing")) is not None
                or child.find(qn("w:fldChar")) is not None
                or child.find(qn("w:commentReference")) is not None
                or child.find(qn("w:object")) is not None
            ):
                continue
            t_nodes = [n for n in child if n.tag == qn("w:t")]
            if len(t_nodes) != 1:
                continue
            r_text = t_nodes[0].text or ""
            pos = r_text.find(needle)
            if pos < 0:
                continue
            rpr = child.find(qn("w:rPr"))
            before = r_text[:pos]
            mid = r_text[pos : pos + len(needle)]
            after = r_text[pos + len(needle) :]
            new_nodes: List[Any] = []
            if before:
                new_nodes.append(_make_ooxml_text_run(before, rpr))
            new_nodes.append(c_start)
            new_nodes.append(_make_ooxml_text_run(mid, rpr))
            new_nodes.append(c_end)
            new_nodes.append(c_ref_run)
            if after:
                new_nodes.append(_make_ooxml_text_run(after, rpr))
            p_elem.remove(child)
            for offset, node in enumerate(new_nodes):
                p_elem.insert(idx + offset, node)
            return

    # Fallback: wrap all content runs in the paragraph while preserving w:pPr at index 0
    start_idx = 1 if (len(p_elem) > 0 and p_elem[0].tag == qn("w:pPr")) else 0
    p_elem.insert(start_idx, c_start)
    p_elem.append(c_end)
    p_elem.append(c_ref_run)


def _select_anchor_paragraph(block_paras: List[Any], fallback_para: Any, anchor_text: str) -> Any:
    needle = re.sub(r"\s+", " ", str(anchor_text or "")).strip()
    if needle and block_paras:
        needle_low = needle.lower()
        for p in block_paras:
            p_txt = re.sub(r"\s+", " ", p.text or "").strip().lower()
            if needle_low in p_txt:
                return p
        short_needle = needle_low[:16]
        if len(short_needle) >= 4:
            for p in block_paras:
                p_txt = re.sub(r"\s+", " ", p.text or "").strip().lower()
                if short_needle in p_txt:
                    return p
    for p in block_paras:
        if (p.text or "").strip():
            return p
    return fallback_para


def _format_discussion_for_word(disc: Dict[str, Any], comment_id: str) -> Dict[str, Any]:
    raw_cmts = disc.get("comments") if isinstance(disc.get("comments"), list) else []
    valid_cmts = [c for c in raw_cmts if isinstance(c, dict)]
    resolved = bool(disc.get("resolved"))
    first_c = valid_cmts[0] if valid_cmts else {}

    author = _clean_xml_text(first_c.get("author") or "专家审校").strip() or "专家审校"
    raw_date = str(first_c.get("created_at") or first_c.get("createdAt") or disc.get("created_at") or "").strip()
    date_str = raw_date if _ISO_DATE_RE.match(raw_date) else utc_now()
    prefix = "[已解决] " if resolved else ""

    lines: List[str] = []
    if valid_cmts:
        first_txt = _clean_xml_text(first_c.get("text") if first_c.get("text") is not None else first_c.get("content")).strip()
        lines.append(f"{prefix}{first_txt or '（行内批注）'}")
        for reply in valid_cmts[1:]:
            r_author = _clean_xml_text(reply.get("author") or "审校人").strip() or "审校人"
            r_txt = _clean_xml_text(reply.get("text") if reply.get("text") is not None else reply.get("content")).strip()
            if r_txt:
                lines.append(f"↳ {r_author}：{r_txt}")
    else:
        lines.append(f"{prefix}（行内批注）")

    return {
        "id": str(comment_id),
        "author": author,
        "initials": author[:2] or "审",
        "date": date_str,
        "lines": lines,
        "anchor_text": _clean_xml_text(disc.get("anchor_text") or "").strip(),
        "resolved": resolved,
        "discussion_id": str(disc.get("id") or ""),
    }


def _build_comments_xml_bytes(comments_records: List[Dict[str, Any]]) -> bytes:
    root = lxml_etree.Element(f"{{{_W_NS}}}comments", nsmap={"w": _W_NS, "r": _R_NS})
    for rec in comments_records:
        c_el = lxml_etree.SubElement(
            root,
            f"{{{_W_NS}}}comment",
            {
                f"{{{_W_NS}}}id": str(rec["id"]),
                f"{{{_W_NS}}}author": _clean_xml_text(rec.get("author") or "专家审校"),
                f"{{{_W_NS}}}date": _clean_xml_text(rec.get("date") or utc_now()),
                f"{{{_W_NS}}}initials": _clean_xml_text(rec.get("initials") or "审"),
            },
        )
        for ln in rec.get("lines") or ["（行内批注）"]:
            p_el = lxml_etree.SubElement(c_el, f"{{{_W_NS}}}p")
            r_el = lxml_etree.SubElement(p_el, f"{{{_W_NS}}}r")
            t_el = lxml_etree.SubElement(r_el, f"{{{_W_NS}}}t")
            t_el.set(_XML_SPACE_ATTR, "preserve")
            t_el.text = _clean_xml_text(ln)
    return lxml_etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)


def _inject_word_comments_part(docx_bytes: bytes, comments_records: List[Dict[str, Any]]) -> bytes:
    """Add word/comments.xml and register it in [Content_Types].xml & word/_rels/document.xml.rels."""
    if not comments_records:
        return docx_bytes
    comments_xml = _build_comments_xml_bytes(comments_records)

    in_buf = io.BytesIO(docx_bytes)
    out_buf = io.BytesIO()
    with zipfile.ZipFile(in_buf, "r") as zin, zipfile.ZipFile(out_buf, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        has_doc_rels = "word/_rels/document.xml.rels" in set(zin.namelist())
        for info in zin.infolist():
            name = info.filename
            if name == "word/comments.xml":
                continue
            raw = zin.read(name)
            if name == "[Content_Types].xml":
                ct_root = lxml_etree.fromstring(raw)
                exists = any(
                    el.attrib.get("PartName") == "/word/comments.xml"
                    for el in ct_root.findall(f"{{{_CT_NS}}}Override")
                )
                if not exists:
                    lxml_etree.SubElement(
                        ct_root,
                        f"{{{_CT_NS}}}Override",
                        {
                            "PartName": "/word/comments.xml",
                            "ContentType": _COMMENTS_CONTENT_TYPE,
                        },
                    )
                raw = lxml_etree.tostring(ct_root, xml_declaration=True, encoding="UTF-8", standalone=True)
            elif name == "word/_rels/document.xml.rels":
                rel_root = lxml_etree.fromstring(raw)
                exists = any(
                    el.attrib.get("Type") == _COMMENTS_REL_TYPE
                    for el in rel_root.findall(f"{{{_PKG_REL_NS}}}Relationship")
                )
                if not exists:
                    max_rid = 0
                    for el in rel_root.findall(f"{{{_PKG_REL_NS}}}Relationship"):
                        m_rid = re.match(r"^rId(\d+)$", el.attrib.get("Id") or "")
                        if m_rid:
                            max_rid = max(max_rid, int(m_rid.group(1)))
                    lxml_etree.SubElement(
                        rel_root,
                        f"{{{_PKG_REL_NS}}}Relationship",
                        {
                            "Id": f"rId{max_rid + 1}",
                            "Type": _COMMENTS_REL_TYPE,
                            "Target": "comments.xml",
                        },
                    )
                raw = lxml_etree.tostring(rel_root, xml_declaration=True, encoding="UTF-8", standalone=True)
            zout.writestr(name, raw)

        if not has_doc_rels:
            rel_root = lxml_etree.Element(f"{{{_PKG_REL_NS}}}Relationships", nsmap={None: _PKG_REL_NS})
            lxml_etree.SubElement(
                rel_root,
                f"{{{_PKG_REL_NS}}}Relationship",
                {"Id": "rId1", "Type": _COMMENTS_REL_TYPE, "Target": "comments.xml"},
            )
            zout.writestr(
                "word/_rels/document.xml.rels",
                lxml_etree.tostring(rel_root, xml_declaration=True, encoding="UTF-8", standalone=True),
            )
        zout.writestr("word/comments.xml", comments_xml)

    return out_buf.getvalue()


def _resolve_staff_roster(
    export_settings: Dict[str, Any],
    proj: Dict[str, Any],
) -> List[Dict[str, str]]:
    """Extract sanitized staff_roster entries from export_settings (with raw export_settings_json fallback)."""
    raw_roster = export_settings.get("staff_roster")
    if not isinstance(raw_roster, list):
        raw_json = proj.get("export_settings_json")
        if isinstance(raw_json, str) and raw_json.strip():
            try:
                parsed = json.loads(raw_json)
                if isinstance(parsed, dict) and isinstance(parsed.get("staff_roster"), list):
                    raw_roster = parsed["staff_roster"]
            except Exception:
                raw_roster = []
    if not isinstance(raw_roster, list):
        return []
    cleaned: List[Dict[str, str]] = []
    for item in raw_roster:
        if not isinstance(item, dict):
            continue
        role = str(item.get("role") or "").strip()
        name = str(item.get("name") or "").strip()
        title = str(item.get("title") or "").strip()
        cert_no = str(item.get("cert_no") or "").strip()
        if any((role, name, title, cert_no)):
            cleaned.append(
                {
                    "role": role or "—",
                    "name": name or "—",
                    "title": title or "—",
                    "cert_no": cert_no or "—",
                }
            )
    return cleaned


def _add_staff_roster_page(
    doc: Any,
    staff_roster: List[Dict[str, str]],
    *,
    head_font_ea: str = "黑体",
    body_font_ea: str = "仿宋_GB2312",
    author_org: str = "",
) -> None:
    """Insert a formal centered 《编制人员名单》 sign-off page right after the cover page."""
    if not staff_roster:
        return
    p_hd = doc.add_paragraph()
    p_hd.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_hd.paragraph_format.space_before = Pt(10)
    p_hd.paragraph_format.space_after = Pt(12)
    r_hd = p_hd.add_run("编 制 人 员 名 单")
    r_hd.bold = True
    r_hd.font.size = Pt(16)
    _set_run_east_asia_font(r_hd, head_font_ea)

    if author_org:
        p_org = doc.add_paragraph()
        p_org.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p_org.paragraph_format.space_after = Pt(8)
        r_org = p_org.add_run(f"编制单位：{author_org}")
        r_org.font.size = Pt(11)
        r_org.font.color.rgb = RGBColor(0x48, 0x50, 0x56)
        _set_run_east_asia_font(r_org, body_font_ea)

    rows = [
        [r["role"], r["name"], r["title"], r["cert_no"]]
        for r in staff_roster
    ]
    _add_styled_table(doc, ["职责分工", "姓名", "职称", "执业资格证书号"], rows)
    doc.add_page_break()


def _add_approval_chapters_11_to_13(
    doc: Any,
    *,
    pack_id: str,
    slots_map: Dict[str, Dict[str, Any]],
    vitals: Dict[str, Any],
    proj: Dict[str, Any],
    export_settings: Dict[str, Any],
    charts_list: List[Dict[str, Any]],
    files: List[Dict[str, Any]],
    existing_body_html: str,
    head_font_ea: str = "黑体",
    media_assets: Optional[List[Dict[str, Any]]] = None,
    media_dir: Optional[Path] = None,
) -> None:
    """Append standard government-approval structural chapters 11 (附表), 12 (附图), 13 (附件)."""
    # ===== 第11章 附表 =====
    doc.add_page_break()
    doc.add_heading("第11章 附表", level=1)

    # 11.1 投资估算汇总表
    doc.add_heading("11.1 投资估算汇总表", level=2)
    eng_slot = slots_map.get("eng_cost") or {}
    other_slot = slots_map.get("other_cost") or {}
    cont_slot = slots_map.get("contingency_cost") or {}
    tot_slot = slots_map.get("total_investment") or {}
    tot_val = tot_slot.get("value") if isinstance(tot_slot.get("value"), (int, float)) else None

    def _inv_pct(slot_obj: Dict[str, Any]) -> str:
        val = slot_obj.get("value")
        if isinstance(val, (int, float)) and tot_val and tot_val > 0:
            return f"{(val / tot_val) * 100.0:.2f}%"
        return "—"

    inv_rows = [
        ["第一部分", "工程费用（建安工程及设备购置费）", _fmt_val(eng_slot), _inv_pct(eng_slot), "含主体建筑、安装及室外配套工程"],
        ["第二部分", "工程建设其他费用", _fmt_val(other_slot), _inv_pct(other_slot), "按现行国家及地方取费标准核算"],
        ["第三部分", "预备费（基本预备费）", _fmt_val(cont_slot), _inv_pct(cont_slot), "按第一、二部分费用之和计列"],
        ["合计", "项目估算总投资", _fmt_val(tot_slot), "100.00%" if tot_val else "—", f"资金模式：{'专项债 / 经营性' if str(proj.get('funding_mode') or export_settings.get('funding_mode') or '').strip().lower() in {'special_bond', '专项债'} else '政府直接投资'}"],
    ]
    _add_styled_table(doc, ["序号", "费用构成项目", "估算金额（万元）", "占总投资比例", "测算说明"], inv_rows)

    # 11.2 edu-school 定额附表（教学用房需求表、招标方案核准表、二类费取费标准表）
    if pack_id == "edu-school":
        try:
            construction_mode = str(
                proj.get("construction_mode")
                or export_settings.get("construction_mode")
                or (slots_map.get("construction_mode") or {}).get("value")
                or "new"
            ).strip()
            funding_mode = str(
                proj.get("funding_mode")
                or export_settings.get("funding_mode")
                or (slots_map.get("funding_mode") or {}).get("value")
                or "gov_direct"
            ).strip()
            if hasattr(calc_mod, "build_school_norm_tables"):
                norm_tables = calc_mod.build_school_norm_tables(
                    slots_map,
                    construction_mode=construction_mode,
                    funding_mode=funding_mode,
                )
                target_keys = ("room_area_norms", "bidding_approval", "other_cost_fees")
                sub_idx = 2
                for tkey in target_keys:
                    tbl = norm_tables.get(tkey)
                    if not isinstance(tbl, dict) or not tbl.get("html"):
                        continue
                    t_title = str(tbl.get("title") or tkey)
                    already_embedded = (
                        f'data-norm-table="{tkey}"' in existing_body_html
                        or f"data-norm-table='{tkey}'" in existing_body_html
                        or (t_title and t_title in existing_body_html)
                    )
                    doc.add_heading(f"11.{sub_idx} {t_title}", level=2)
                    if already_embedded:
                        p_ref = doc.add_paragraph(f"（本表已在正文对应章节中完整列示，详见正文 {tbl.get('table_no') or ''}《{t_title}》。）")
                        p_ref.paragraph_format.first_line_indent = Cm(0.74)
                    else:
                        _render_html_block_to_docx(doc, str(tbl["html"]), slots_map, block_title=t_title)
                    sub_idx += 1
        except Exception:
            pass

    # ===== 第12章 附图 =====
    doc.add_page_break()
    doc.add_heading("第12章 附图", level=1)
    p_fig_hd = doc.add_paragraph()
    p_fig_hd.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_fig_hd.paragraph_format.space_before = Pt(4)
    p_fig_hd.paragraph_format.space_after = Pt(4)
    r_fig_hd = p_fig_hd.add_run("附图清册")
    r_fig_hd.bold = True
    r_fig_hd.font.size = Pt(11)
    _set_run_east_asia_font(r_fig_hd, head_font_ea)

    fig_rows: List[List[str]] = []
    seq = 1
    for ch_obj in (charts_list or []):
        fig_rows.append(
            [
                str(seq),
                str(ch_obj.get("fig_no") or f"附图-{seq}"),
                str(ch_obj.get("title") or "工程与财务统计图"),
                "系统自动绘制工程统计图",
                "已生成并嵌入正文",
            ]
        )
        seq += 1

    assets_list = list(media_assets or [])
    for ma in assets_list:
        fig_no_a = str(ma.get("fig_no") or f"附图-{seq:02d}")
        fig_cap_a = str(ma.get("caption") or "工程示意图")
        kind_cn = {"drawing": "工程图纸", "diagram": "系统原理/流线图", "photo": "现状照片", "schematic": "分析示意图"}.get(
            str(ma.get("asset_kind") or "drawing"), "工程附图"
        )
        fig_rows.append([str(seq), fig_no_a, fig_cap_a, kind_cn, "已入库并自动装订"])
        seq += 1

    std_drawings = [
        ("附图-01", "项目区域位置图", ("区位", "位置图")),
        ("附图-02", "总平面布置图（含日照分析与消防车道）", ("总平面", "总图")),
        ("附图-03", "项目鸟瞰图及主要视角效果图", ("鸟瞰", "效果图", "透视")),
        ("附图-04", "主要建筑各层平面图", ("平面图", "首层", "标准层")),
        ("附图-05", "主要建筑立面图", ("立面图", "立面")),
        ("附图-06", "主要建筑剖面图", ("剖面图", "剖面")),
        ("附图-07", "室外管线综合及竖向设计示意图", ("管线", "竖向")),
    ]
    for fig_no, fig_name, kw_tuple in std_drawings:
        has_asset = any(any(kw in str(ma.get("caption") or "") for kw in kw_tuple) for ma in assets_list)
        if has_asset:
            continue
        matched_file = next(
            (
                str(f.get("filename") or "")
                for f in (files or [])
                if any(kw in str(f.get("filename") or "") for kw in kw_tuple)
            ),
            "",
        )
        status_str = f"已关联提资原件（{matched_file}）" if matched_file else "待设计院出图后装订"
        fig_rows.append([str(seq), fig_no, fig_name, "报批标准建筑/工程附图位", status_str])
        seq += 1
    _add_styled_table(doc, ["序号", "图号", "附图名称", "图纸类别", "编制 / 装订状态"], fig_rows)

    if assets_list and media_dir:
        for idx_a, ma in enumerate(assets_list, start=1):
            fig_no_a = str(ma.get("fig_no") or f"附图-{idx_a:02d}")
            cap_a = str(ma.get("caption") or "工程附图")
            doc.add_heading(f"{fig_no_a} {cap_a}", level=2)
            _embed_media_asset_figure(doc, ma, media_dir, caption_override=cap_a, head_font_ea=head_font_ea, max_width_cm=15.2)

    # ===== 第13章 附件 =====
    doc.add_page_break()
    doc.add_heading("第13章 附件", level=1)
    p_att_hd = doc.add_paragraph()
    p_att_hd.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_att_hd.paragraph_format.space_before = Pt(4)
    p_att_hd.paragraph_format.space_after = Pt(4)
    r_att_hd = p_att_hd.add_run("附件目录清册")
    r_att_hd.bold = True
    r_att_hd.font.size = Pt(11)
    _set_run_east_asia_font(r_att_hd, head_font_ea)

    att_rows: List[List[str]] = []
    status_label_map = {
        "parsed": "已解析入库",
        "uploaded": "已上传归档",
        "pending": "待解析核验",
        "error": "解析异常待核",
    }
    for idx, f in enumerate(files or [], start=1):
        pg = int(f.get("page_count") or 0)
        st_cn = status_label_map.get(str(f.get("status") or "").strip().lower(), str(f.get("status") or "已归档"))
        att_rows.append(
            [
                str(idx),
                str(f.get("filename") or f"附件{idx}"),
                str(f.get("folder_cat") or "报批支撑文件"),
                f"{pg} 页 / {st_cn}" if pg > 0 else st_cn,
            ]
        )
    if not att_rows:
        att_rows.append(["1", "立项批复、规划意见、地勘报告及资金落实证明等红头文件", "报批必备要件", "待上传原件后装订"])
    _add_styled_table(doc, ["序号", "附件名称", "资料类别", "页数 / 状态"], att_rows)


def build_report_docx(
    db: WorkbenchDB,
    project_id: str,
    export_mode: Optional[str] = None,
) -> Tuple[str, bytes]:
    """Generate a full government-approval .docx feasibility report (mode='clean' or 'review')."""
    proj = db.get_project(project_id)
    if not proj:
        raise KeyError(f"Project not found: {project_id}")

    # Ensure derived metrics are fresh before exporting
    recalc_res = calc_mod.recalc_project(db, project_id, create_suggestions_for_locked=False)
    slots = recalc_res["slots"]
    slots_map = {s["slot_key"]: s for s in slots}
    vitals = recalc_res["vitals"]
    sensitivity = recalc_res["sensitivity"]
    chapters = db.list_chapters(project_id)
    refs = db.list_refs(project_id, adopted_only=True)
    files = db.list_files(project_id)

    export_settings = db.get_export_settings(project_id)
    mode = str(export_mode or export_settings.get("default_export_mode") or "clean").strip().lower()
    if mode not in {"clean", "review"}:
        mode = "clean"
    typography_preset = export_settings.get("typography_preset") or "gov_fangsong"
    head_font_ea = "微软雅黑" if typography_preset == "modern_yahei" else "黑体"
    body_font_ea = "微软雅黑" if typography_preset == "modern_yahei" else "仿宋_GB2312"

    doc = docx.Document()
    _configure_doc_styles(doc, typography_preset=typography_preset)
    _configure_headers_footers(doc, proj["name"], export_settings=export_settings)

    pack_id = proj.get("pack_id") or "edu-school"
    std_tables = calc_mod.build_standard_tables(slots, vitals=vitals, refs=refs, pack_id=pack_id)
    std_tables_by_ch: Dict[str, List[Dict[str, Any]]] = {}
    for st in std_tables:
        std_tables_by_ch.setdefault(st["chapter_id"], []).append(st)

    # Pre-scan chapter blocks for embedded HTML tables (e.g. Scheme Comparison Table) to include in 《表目录》
    extra_index_tables: List[Tuple[str, str]] = []
    chapter_blocks_cache: Dict[str, List[Dict[str, Any]]] = {}
    for ch in chapters:
        ch_id = ch["id"]
        ch_num = int(ch["num"])
        blks = db.get_chapter_blocks(project_id, ch_id)
        chapter_blocks_cache[ch_id] = blks
        t_seq = len(std_tables_by_ch.get(ch_id, []))
        for blk in blks:
            html_c = blk.get("html_content") or ""
            if "<table" in html_c.lower():
                t_cnt = len(re.findall(r"<table\b", html_c, flags=re.IGNORECASE))
                clean_bt = re.sub(r"^\d+(?:\.\d+)*\s*", "", blk.get("title") or "").strip() or "正文附表"
                for ti in range(t_cnt):
                    t_seq += 1
                    lbl = clean_bt if t_cnt == 1 else f"{clean_bt}（{ti + 1}）"
                    extra_index_tables.append((f"表 {ch_num}-{t_seq}", lbl))

    try:
        charts_bundle = charts_mod.build_project_charts(db, project_id, include_png_bytes=True)
        charts_list = charts_bundle.get("charts") or []
    except Exception:
        charts_list = []
    charts_by_id = {c["id"]: c for c in charts_list}

    try:
        export_media_assets = db.list_media_assets(project_id) if hasattr(db, "list_media_assets") else []
        export_media_dir = db.project_media_dir(project_id, create=False) if hasattr(db, "project_media_dir") else None
    except Exception:
        export_media_assets = []
        export_media_dir = None
    export_media_map = {str(ma.get("id")): ma for ma in export_media_assets if ma.get("id")}

    # ===== COVER PAGE =====
    if export_settings.get("project_code"):
        p_code = doc.add_paragraph(f"项目编号：{export_settings['project_code']}")
        p_code.alignment = WD_ALIGN_PARAGRAPH.RIGHT
        p_code.runs[0].font.size = Pt(10.5)
        p_code.runs[0].font.color.rgb = RGBColor(0x48, 0x50, 0x56)
        _set_run_east_asia_font(p_code.runs[0], body_font_ea)
    for _ in range(2):
        doc.add_paragraph("")
    cover_tag_txt = (
        "政府投资项目可行性研究报告（内部校审版）"
        if mode == "review"
        else "政府投资项目可行性研究报告（送审清洁版）"
    )
    p_tag = doc.add_paragraph(cover_tag_txt)
    p_tag.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_tag.runs[0].font.size = Pt(12)
    p_tag.runs[0].font.color.rgb = RGBColor(0x64, 0x86, 0x95)
    _set_run_east_asia_font(p_tag.runs[0], head_font_ea)

    p_title = doc.add_paragraph(proj["name"])
    p_title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_title.runs[0].bold = True
    p_title.runs[0].font.size = Pt(22)
    _set_run_east_asia_font(p_title.runs[0], head_font_ea)

    sub_org = export_settings.get("author_org") or "1212zz-可研智写工作台（CIECC 报批版）"
    p_sub = doc.add_paragraph(f"严格对标《发改投资规〔2023〕304号》通用大纲 · {sub_org}")
    p_sub.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_sub.runs[0].font.size = Pt(11)
    p_sub.runs[0].font.color.rgb = RGBColor(0x48, 0x50, 0x56)
    _set_run_east_asia_font(p_sub.runs[0], body_font_ea)

    doc.add_paragraph("")
    if pack_id == "industrial-park":
        scale_row = [
            "园区用地与规模",
            f"{vitals.get('site_area_mu') or '待补'} 亩 / 可租赁面积 {vitals.get('leasable_area') or '待补'} m²",
        ]
    elif pack_id == "hospital":
        scale_row = [
            "医疗规模",
            f"{vitals.get('bed_count') or '待补'} 床 / 日门急诊 {vitals.get('outpatient_daily') or '待补'} 人次",
        ]
    else:
        scale_row = [
            "办学规模",
            f"{vitals.get('class_count') or '待补'} 班 / {vitals.get('total_students') or '待补'} 人",
        ]
    cover_rows = [
        ["项目名称", proj["name"]],
        ["建设地点", proj.get("location") or "—"],
    ]
    if export_settings.get("project_code"):
        cover_rows.append(["项目编号", export_settings["project_code"]])
    if export_settings.get("client_org"):
        cover_rows.append(["委托单位", export_settings["client_org"]])
    if export_settings.get("author_org"):
        cover_rows.append(["编制单位", export_settings["author_org"]])
    if export_settings.get("qualification_grade"):
        cover_rows.append(["工程咨询资信等级", export_settings["qualification_grade"]])
    cover_rows.extend([
        scale_row,
        ["总建筑面积", f"{vitals.get('total_area') or '待补'} m²（地上 {vitals.get('above_ground_area') or '待补'} m²，地下 {vitals.get('underground_area') or '待补'} m²）"],
        ["估算总投资", f"{vitals.get('total_investment') or '待补'} 万元"],
    ])
    if pack_id == "industrial-park" and vitals.get("dscr") is not None:
        cover_rows.append(["专项债覆盖倍数 (DSCR)", f"{vitals['dscr']:.2f} 倍（财预〔2020〕94号基准 ≥1.20 倍）"])
    display_date = export_settings.get("report_date") or datetime.now().strftime("%Y年%m月%d日")
    cover_rows.append(["编制日期", display_date])
    _add_styled_table(doc, ["项目要素", "当前生效唯一口径"], cover_rows)

    # Classic consulting cover signature block when custom org branding is set
    sig_lines: List[str] = []
    if export_settings.get("client_org"):
        sig_lines.append(f"委 托 单 位：{export_settings['client_org']}")
    if export_settings.get("author_org"):
        sig_lines.append(f"编 制 单 位：{export_settings['author_org']}")
    if export_settings.get("qualification_grade"):
        sig_lines.append(f"资 信 等 级：{export_settings['qualification_grade']}")
    if sig_lines:
        sig_lines.append(f"编 制 日 期：{display_date}")
        doc.add_paragraph("")
        for sl in sig_lines:
            ps = doc.add_paragraph(sl)
            ps.alignment = WD_ALIGN_PARAGRAPH.CENTER
            ps.paragraph_format.space_before = Pt(3)
            ps.paragraph_format.space_after = Pt(3)
            ps.runs[0].bold = True
            ps.runs[0].font.size = Pt(12)
            _set_run_east_asia_font(ps.runs[0], head_font_ea)
    doc.add_page_break()

    # ===== STAFF ROSTER SIGN-OFF PAGE (WHEN CONFIGURED) =====
    staff_roster = _resolve_staff_roster(export_settings, proj)
    if staff_roster:
        _add_staff_roster_page(
            doc,
            staff_roster,
            head_font_ea=head_font_ea,
            body_font_ea=body_font_ea,
            author_org=str(export_settings.get("author_org") or "").strip(),
        )

    # ===== WORD NATIVE TABLE OF CONTENTS + TABLE & FIGURE INDEX =====
    _add_toc_page(doc, chapters, std_tables, charts_list=charts_list)
    _add_table_figure_index_page(doc, std_tables, extra_index_tables, charts_list=charts_list)

    # ===== 10 CHAPTERS BODY (WITH EMBEDDED CIECC DETERMINISTIC SCHEDULES T1..T5) =====
    export_id = make_id("exp")
    exported_blocks_snap: List[Dict[str, Any]] = []
    exported_tables_snap: List[Dict[str, Any]] = [
        {
            "table_id": "cover_summary",
            "chapter_id": "cover",
            "title": "项目要素封面摘要表",
            "headers": ["项目要素", "当前生效唯一口径"],
            "rows": cover_rows,
        }
    ]
    table_counter: Dict[int, int] = {}
    all_discussions: List[Dict[str, Any]] = db.list_discussions(project_id) if mode == "review" else []
    discussions_by_block: Dict[str, List[Dict[str, Any]]] = {}
    for d in all_discussions:
        bid_key = str(d.get("block_id") or "").strip()
        if bid_key:
            discussions_by_block.setdefault(bid_key, []).append(d)
    attached_disc_ids: Set[str] = set()
    word_comments_records: List[Dict[str, Any]] = []
    chapter_heading_paras: Dict[str, Any] = {}

    for ch in chapters:
        ch_num = int(ch["num"])
        ch_id = ch["id"]
        h1_p = doc.add_heading(f"第{ch_num}章 {ch['title']}", level=1)
        chapter_heading_paras[ch_id] = h1_p

        # Embed deterministic schedules for this chapter (T1 in ch01, T2 in ch03, T3 & T4 in ch07)
        ch_schedules = std_tables_by_ch.get(ch_id, [])
        if ch_schedules:
            table_counter[ch_num] = len(ch_schedules)

        blocks = chapter_blocks_cache.get(ch_id) or db.get_chapter_blocks(project_id, ch_id)
        if not blocks:
            if mode == "review":
                p_empty = doc.add_paragraph("（本章尚无正文块，待提资后补充。）")
                p_empty.paragraph_format.first_line_indent = Cm(0.74)
        else:
            rendered_any_clean_block = False
            for blk in blocks:
                if mode == "clean" and _is_skeleton_prompt_block(blk):
                    continue
                rendered_any_clean_block = True
                title_clean = _RAW_PLACEHOLDER_RE.sub("【资料待补】", blk["title"])
                if mode == "review":
                    if blk.get("locked"):
                        title_clean = f"{title_clean} [人工定稿锁定]"
                else:
                    # Clean submission mode strips internal draft markers from headings
                    title_clean = re.sub(
                        r"(?:（(?:待补[^）]*留白|人工润色锁定|待提资与生成|骨架留白)）|\[人工定稿锁定\])",
                        "",
                        title_clean,
                    ).strip() or blk["title"]

                h2_p = doc.add_heading(title_clean, level=2)
                if mode == "review" and (blk.get("stage") == "pending" or blk.get("blank_meta")):
                    _add_internal_review_callout(doc, blk)

                para_start_idx = len(doc.paragraphs)
                raw_html = blk.get("html_content", "")
                eff_html = _strip_internal_clean_html(raw_html) if mode == "clean" else _purify_export_prose_html(raw_html)
                _render_html_block_to_docx(
                    doc,
                    eff_html,
                    slots_map,
                    chapter_num=ch_num,
                    table_counter=table_counter,
                    block_title=title_clean,
                    media_map=export_media_map,
                    media_dir=export_media_dir,
                )

                # Capture zero-intrusion export snapshot entry for anti-WPS external Word roundtrip
                rendered_paras = [p.text.strip() for p in doc.paragraphs[para_start_idx:] if p.text.strip()]
                rendered_text = "\n".join(rendered_paras)
                m_sec = re.match(r"^\s*(\d+(?:\.\d+)+)", title_clean)
                exported_blocks_snap.append(
                    {
                        "block_id": str(blk["id"]),
                        "chapter_id": ch_id,
                        "chapter_num": ch_num,
                        "title": str(blk.get("title") or ""),
                        "heading": title_clean,
                        "section_no": m_sec.group(1) if m_sec else "",
                        "locked": bool(blk.get("locked")),
                        "version": int(blk.get("version") or 1),
                        "text": rendered_text,
                        "text_hash": hashlib.sha256(rendered_text.encode("utf-8")).hexdigest()[:16],
                        "slot_keys": list(blk.get("slot_keys") or []),
                    }
                )

                if mode == "review":
                    blk_discs = discussions_by_block.get(str(blk["id"])) or []
                    if blk_discs:
                        blk_paras = doc.paragraphs[para_start_idx:]
                        for disc in blk_discs:
                            cid = str(len(word_comments_records))
                            rec = _format_discussion_for_word(disc, cid)
                            target_p = _select_anchor_paragraph(blk_paras, h2_p, rec["anchor_text"])
                            _anchor_ooxml_comment_to_paragraph(target_p, cid, anchor_text=rec["anchor_text"])
                            word_comments_records.append(rec)
                            attached_disc_ids.add(str(disc.get("id") or ""))
            if mode == "clean" and not rendered_any_clean_block:
                p_clean_gap = doc.add_paragraph("（本章尚待进一步编制完善。）")
                p_clean_gap.paragraph_format.first_line_indent = Cm(0.74)

        # Render deterministic schedules and embedded high-DPI PNG charts (C1 after T2, C2 after T3, C3 after T5)
        for sched in ch_schedules:
            _render_standard_schedule(doc, sched)
            exported_tables_snap.append(
                {
                    "table_id": str(sched.get("id") or f"sched_{ch_id}"),
                    "chapter_id": ch_id,
                    "title": str(sched.get("title") or ""),
                    "headers": list(sched.get("headers") or sched.get("columns") or []),
                    "rows": [list(r) for r in (sched.get("rows") or [])],
                    "slot_refs": list(sched.get("slot_refs") or []),
                }
            )
            if sched.get("id") == "T2" and "C1" in charts_by_id:
                _render_chart_figure(doc, charts_by_id["C1"])
            elif sched.get("id") == "T3" and "C2" in charts_by_id:
                _render_chart_figure(doc, charts_by_id["C2"])
            elif sched.get("id") == "T5" and "C3" in charts_by_id:
                _render_chart_figure(doc, charts_by_id["C3"])

    # Attach any orphan discussions (e.g., deleted block or chapter-level comment) so zero discussions are lost
    if mode == "review" and all_discussions:
        fallback_first = next(iter(chapter_heading_paras.values()), None)
        for disc in all_discussions:
            did = str(disc.get("id") or "")
            if did in attached_disc_ids:
                continue
            target_p = chapter_heading_paras.get(str(disc.get("chapter_id") or "")) or fallback_first
            if target_p is None:
                continue
            cid = str(len(word_comments_records))
            rec = _format_discussion_for_word(disc, cid)
            _anchor_ooxml_comment_to_paragraph(target_p, cid, anchor_text=rec["anchor_text"])
            word_comments_records.append(rec)
            attached_disc_ids.add(did)

    # ===== CHAPTERS 11-13: STANDARD APPROVAL SCHEDULES, DRAWINGS & ATTACHMENTS =====
    existing_body_html = "\n".join(
        str(blk.get("html_content") or "")
        for blks in chapter_blocks_cache.values()
        for blk in blks
    )
    _add_approval_chapters_11_to_13(
        doc,
        pack_id=pack_id,
        slots_map=slots_map,
        vitals=vitals,
        proj=proj,
        export_settings=export_settings,
        charts_list=charts_list,
        files=files,
        existing_body_html=existing_body_html,
        head_font_ea=head_font_ea,
        media_assets=export_media_assets,
        media_dir=export_media_dir,
    )

    # ===== APPENDIX: FULL SLOT REGISTRY & SENSITIVITY =====
    doc.add_page_break()
    doc.add_heading("附表一：项目核心技术经济参数汇总表", level=1)
    slot_rows: List[List[str]] = []
    slot_row_keys: List[str] = []
    for s in slots:
        src = f"{s.get('source_file', '')} {s.get('source_page', '')}".strip() or (s.get("formula") or "—")
        status_cn = {"confirmed": "已确认", "derived": "自动计算", "conflict": "待核差异", "missing": "待补充"}.get(s["status"], s["status"])
        unit_disp = calc_mod.clean_unit(s.get("unit")) or "—"
        slot_rows.append([s["group_name"], s["label"], _fmt_val(s), unit_disp, status_cn, src])
        slot_row_keys.append(str(s["slot_key"]))
    _add_styled_table(doc, ["分组", "指标名称", "当前值", "单位", "状态", "来源 / 计算公式"], slot_rows)
    exported_tables_snap.append(
        {
            "table_id": "appendix_slots",
            "chapter_id": "appendix",
            "title": "附表一：项目核心技术经济参数汇总表",
            "headers": ["分组", "指标名称", "当前值", "单位", "状态", "来源 / 计算公式"],
            "rows": slot_rows,
            "row_slot_keys": slot_row_keys,
        }
    )
    doc.add_paragraph("")

    if sensitivity:
        doc.add_heading("附表二：关键投资与规模指标 ±10% 敏感性分析表", level=1)
        sens_rows = [
            [
                r["factor"],
                r["change_pct"],
                str(r["factor_value"]),
                r["metric"],
                f"{r['metric_value']} {calc_mod.clean_unit(r.get('unit'))}".strip(),
                f"{r['delta']:+} ({r['delta_pct']})",
            ]
            for r in sensitivity
        ]
        _add_styled_table(doc, ["敏感因素", "变动幅度", "变动后取值", "影响指标", "重算结果", "变动量"], sens_rows)

    # ===== APPENDIX: CITATIONS & PDF VERIFICATION LIST =====
    doc.add_heading("附表三：编制依据与待核原 PDF 页码清单", level=1)
    ref_rows: List[List[str]] = []
    for r in refs:
        pages = ", ".join(
            str(cl.get("pdf_pages") or cl.get("clause_no") or "")
            for cl in (r.get("clauses") or [])
            if isinstance(cl, dict) and (cl.get("pdf_pages") or cl.get("clause_no"))
        ) or "全文"
        status_cn = "现行有效" if r.get("status") == "current" else f"已废止(→{r.get('superseded_by', '')})"
        ref_rows.append([r["code"], r["title"], r["ref_type"], status_cn, pages, r.get("publisher") or r.get("url") or "—"])
    if ref_rows:
        _add_styled_table(doc, ["标准/文号", "名称", "来源类型", "效力状态", "核验页码/条款", "发布单位/链接"], ref_rows)
    else:
        doc.add_paragraph("暂未采纳依据条目。")

    doc.add_heading("附表四：项目原始提资文件台账", level=2)
    file_rows = [
        [f["folder_cat"], f["filename"], str(f.get("page_count") or 0), f["status"], f.get("note") or "—"]
        for f in files
    ]
    if file_rows:
        _add_styled_table(doc, ["分类目录", "文件名称", "页数", "状态", "备注"], file_rows)

    if mode == "review":
        _add_quality_audit_trail_appendix(doc, db, project_id, files)

    # Zero-intrusion lightweight snapshot hint in standard core_properties.keywords (anti-WPS safe)
    try:
        existing_kw = (doc.core_properties.keywords or "").strip()
        hint_tok = f"w1212_export_id={export_id}"
        doc.core_properties.keywords = f"{existing_kw}; {hint_tok}".strip("; ") if existing_kw else hint_tok
    except Exception:
        pass

    buf = io.BytesIO()
    doc.save(buf)
    docx_bytes = buf.getvalue()
    if mode == "review" and word_comments_records:
        docx_bytes = _inject_word_comments_part(docx_bytes, word_comments_records)
    safe_proj = re.sub(r'[\\/:*?"<>|\s]+', "_", proj["name"])
    suffix = "_内部校审版" if mode == "review" else ""
    filename = f"{safe_proj}_可行性研究报告{suffix}.docx"

    # Persist export snapshot into SQLite v2 export_snapshots for external Word roundtrip diffing
    try:
        slots_digest = {
            str(s["slot_key"]): {
                "slot_key": str(s["slot_key"]),
                "label": str(s.get("label") or s["slot_key"]),
                "value": s.get("value"),
                "display": calc_mod.format_slot_display(s, str(s["slot_key"])),
                "unit": calc_mod.clean_unit(s.get("unit")),
                "status": str(s.get("status") or ""),
                "version": int(s.get("version") or 1),
            }
            for s in slots
        }
        if hasattr(db, "create_export_snapshot"):
            db.create_export_snapshot(
                project_id,
                {
                    "export_id": export_id,
                    "export_mode": mode,
                    "state_snapshot_id": "",
                    "filename": filename,
                    "blocks": exported_blocks_snap,
                    "tables": exported_tables_snap,
                    "slots_digest": slots_digest,
                },
            )
    except Exception:
        pass

    return filename, docx_bytes


def build_data_request(db: WorkbenchDB, project_id: str) -> Dict[str, Any]:
    """Build priority-sorted Customer Data Request (score = mandatory_clauses * 2 + impacted_chapters)."""
    proj = db.get_project(project_id)
    if not proj:
        raise KeyError(f"Project not found: {project_id}")

    slots = db.list_slots(project_id)
    blocks = db.get_all_blocks(project_id)
    diffs = db.list_file_diffs(project_id)
    interfaces = db.list_interfaces(project_id)
    files_map = {f["id"]: f["filename"] for f in db.list_files(project_id)}

    items: List[Dict[str, Any]] = []

    # 1. Pending blank blocks & missing slots
    missing_slots = {s["slot_key"]: s for s in slots if s["status"] == "missing" or s["value"] is None}
    slot_chapters: Dict[str, List[str]] = {}
    slot_clauses: Dict[str, int] = {}
    for b in blocks:
        b_keys = set(b.get("slot_keys") or [])
        bm = b.get("blank_meta") or {}
        if isinstance(bm, dict):
            for k in ("missing_slot", "missing_slot_key", "slot_key"):
                v = bm.get(k)
                if isinstance(v, str) and v.strip():
                    b_keys.add(v.strip())
            if isinstance(bm.get("missing_slots"), list):
                for v in bm["missing_slots"]:
                    if isinstance(v, str) and v.strip():
                        b_keys.add(v.strip())
        for sk in b_keys:
            if sk in missing_slots:
                slot_chapters.setdefault(sk, [])
                if b["chapter_id"] not in slot_chapters[sk]:
                    slot_chapters[sk].append(b["chapter_id"])
                raw_ic = bm.get("impact_clauses", 1) if isinstance(bm, dict) else 1
                ic_cnt = len(raw_ic) if isinstance(raw_ic, (list, tuple, set)) else int(raw_ic or 1)
                slot_clauses[sk] = max(slot_clauses.get(sk, 0), ic_cnt)

    for sk, s in missing_slots.items():
        if s.get("formula"):
            # Skip purely derived slots; focus customer request on source inputs
            continue
        chs = slot_chapters.get(sk, [])
        cl_cnt = slot_clauses.get(sk, 1 if chs else 0)
        score = cl_cnt * 2 + len(chs)
        items.append(
            {
                "kind": "缺失资料/参数",
                "slot_key": sk,
                "title": f"请补充《{s['label']}》及相关支撑原件",
                "detail": s.get("source_quote") or f"当前参数 {s['label']}({s['unit']}) 缺失，相关章节暂作诚实留白。",
                "impact_clauses": cl_cnt,
                "impact_chapters": chs,
                "priority_score": score,
            }
        )

    # 2. Unresolved or ask_client file diffs
    for d in diffs:
        if d["diff_kind"] == "UNCHANGED":
            continue
        if d["decision"] in {"pending", "ask_client"}:
            fname = files_map.get(d["file_id"], d["file_id"])
            chs = [b["chapter_id"] for b in blocks if d["slot_key"] in (b.get("slot_keys") or [])]
            chs = list(dict.fromkeys(chs))
            cl_cnt = 2 if d["slot_key"] in {"eng_cost", "above_ground_area", "class_count"} else 1
            items.append(
                {
                    "kind": "甲方拍板差异" if d["decision"] == "ask_client" else "待核文件差异",
                    "slot_key": d["slot_key"],
                    "title": f"请确认【{d['slot_label']}】口径：{d.get('old_val') or '缺失'} → {d['new_val']} {d['unit']}",
                    "detail": f"来源《{fname}》{d.get('page', '')}：「{d.get('quote', '')}」",
                    "impact_clauses": cl_cnt,
                    "impact_chapters": chs,
                    "priority_score": cl_cnt * 2 + len(chs),
                }
            )

    # 3. Pending cross-discipline interface contracts
    for ifc in interfaces:
        if ifc["status"] == "pending":
            chs = list(dict.fromkeys([ifc["from_chapter"], ifc["to_chapter"]]))
            items.append(
                {
                    "kind": "跨专业接口待签认",
                    "slot_key": ifc["param_key"],
                    "title": f"{ifc['from_discipline']} → {ifc['to_discipline']}（{ifc['old_val']} → {ifc['new_val']}）",
                    "detail": ifc["impact_note"],
                    "impact_clauses": 1,
                    "impact_chapters": chs,
                    "priority_score": 2 + len(chs),
                }
            )

    items.sort(key=lambda x: (-x["priority_score"], x["title"]))

    # Markdown rendering
    md_lines = [
        f"# 客户《补充提资与口径确认单》— {proj['name']}",
        "",
        f"> 生成时间：{datetime.now().strftime('%Y-%m-%d %H:%M')} | 排序规则：`影响强条数 × 2 + 影响章节数`",
        "",
        "| 优先级 | 类型 | 需补充或确认事项 | 影响章节 | 详细说明 |",
        "| :---: | :---: | :--- | :---: | :--- |",
    ]
    for idx, it in enumerate(items, start=1):
        chs_str = ", ".join(it["impact_chapters"]) or "全篇"
        md_lines.append(f"| P{idx} ({it['priority_score']}分) | {it['kind']} | {it['title']} | {chs_str} | {it['detail']} |")
    if not items:
        md_lines.append("| — | 已全部齐备 | 当前 0 项缺失资料与未决差异，可直接报批 | — | — |")
    markdown = "\n".join(md_lines) + "\n"

    # Real DOCX rendering
    doc = docx.Document()
    _configure_doc_styles(doc)
    doc.add_heading(f"补充提资与口径确认单 — {proj['name']}", level=1)
    doc.add_paragraph(f"生成日期：{datetime.now().strftime('%Y年%m月%d日')}    优先级排序公式：影响强条数 × 2 + 影响章节数")
    table_rows = [
        [
            f"P{idx} ({it['priority_score']})",
            it["kind"],
            it["title"],
            ", ".join(it["impact_chapters"]) or "全篇",
            it["detail"],
        ]
        for idx, it in enumerate(items, start=1)
    ] or [["—", "已齐备", "无待补充或待确认事项", "—", "所有参数与接口均已闭环"]]
    _add_styled_table(doc, ["优先级", "事项类型", "需补充/确认事项", "影响章节", "原件说明"], table_rows)
    buf = io.BytesIO()
    doc.save(buf)

    safe_proj = re.sub(r'[\\/:*?"<>|\s]+', "_", proj["name"])
    return {
        "filename_docx": f"{safe_proj}_客户补充提资单.docx",
        "filename_md": f"{safe_proj}_客户补充提资单.md",
        "items": items,
        "markdown": markdown,
        "docx_bytes": buf.getvalue(),
    }


def build_review_brief(db: WorkbenchDB, project_id: str) -> Dict[str, Any]:
    """Build risk-tiered Review Brief (.md) covering Blind Review -> V1-V10 -> Sensitivity Top 5 -> Rubrics."""
    proj = db.get_project(project_id)
    if not proj:
        raise KeyError(f"Project not found: {project_id}")

    lint_res = verify_mod.run_lint(db, project_id, persist=False)
    blind = db.get_latest_blind_review(project_id)
    rubrics = db.list_rubrics(project_id)
    interfaces = db.list_interfaces(project_id)
    slots_map = {s["slot_key"]: s for s in db.list_slots(project_id)}
    sensitivity = calc_mod.compute_sensitivity(slots_map, pack_id=proj.get("pack_id") or "edu-school")[:5]

    lines = [
        f"# 风险分级审校简报 — {proj['name']}",
        "",
        f"> 生成时间：{datetime.now().strftime('%Y-%m-%d %H:%M')} | V1–V10 状态：{'通过' if lint_res['summary']['pass'] else '存在待修硬伤'}（开放 {lint_res['summary']['open']} 项）",
        "",
        "## 一、强条独立盲审结论（DeepSeek Reasoner）",
    ]
    if blind and blind.get("items"):
        lines.append(f"- 复核模型：`{blind.get('model')}` | 总结：{blind.get('summary')}")
        for it in blind["items"]:
            lines.append(f"- **[{it.get('severity', 'info').upper()}] {it.get('clause_code', '')}**（{it.get('chapter_id', '')}）：{it.get('verdict', '')} — {it.get('detail', '')}")
    else:
        lines.append("- 尚未触发 DeepSeek Reasoner 独立盲审（可在右侧「双核复核」一键运行）。")

    lines.extend(["", "## 二、V1–V10 专项合规核查结果"])
    if lint_res["findings"]:
        for f in lint_res["findings"]:
            lines.append(f"- **[{f['rule_id']} / {f['severity']}]** ({f['chapter_id']}) {f['title']} — {f['detail']}")
    else:
        lines.append("- V1–V10 全部 10 项合规核查规则均已通过。")

    lines.extend(["", "## 三、关键数值与 ±10% 敏感性分析 Top 5"])
    if sensitivity:
        lines.append("| 敏感因素 | 变动 | 影响指标 | 重算值 | 变动幅度 |")
        lines.append("| :--- | :---: | :--- | :---: | :---: |")
        for s in sensitivity:
            lines.append(f"| {s['factor']} | {s['change_pct']} | {s['metric']} | {s['metric_value']} {s['unit']} | {s['delta_pct']} |")
    else:
        lines.append("- 关键投资/面积参数尚未补齐，暂无法计算敏感性。")

    lines.extend(["", "## 四、专家审校清单与跨专业接口签认"])
    for r in rubrics:
        pin = "★常驻" if r.get("is_team_pinned") else "本项目"
        lines.append(f"- **[{r['status'].upper()} | {pin}] {r['category']}**：{r['question']} {('— ' + r['finding_detail']) if r.get('finding_detail') else ''}")
    if interfaces:
        lines.append("")
        lines.append("### 跨专业接口条件单")
        for ifc in interfaces:
            lines.append(f"- **[{ifc['status']}] {ifc['from_discipline']} → {ifc['to_discipline']}**：{ifc['old_val']} → {ifc['new_val']}（{ifc['impact_note']}）")

    markdown = "\n".join(lines) + "\n"
    safe_proj = re.sub(r'[\\/:*?"<>|\s]+', "_", proj["name"])
    return {
        "filename_md": f"{safe_proj}_风险分级审校简报.md",
        "markdown": markdown,
        "sections": {
            "blind_review": blind,
            "lint_summary": lint_res["summary"],
            "sensitivity": sensitivity,
            "rubrics": rubrics,
            "interfaces": interfaces,
        },
    }


def build_archive_zip(
    db: WorkbenchDB,
    project_id: str,
    export_mode: Optional[str] = None,
) -> Tuple[str, bytes]:
    """Bundle a complete one-click delivery archive (.zip) containing:
    - 00_交付清单与元数据_manifest.json
    - 01_可行性研究报告_报批详稿.docx (with 3 embedded PNG charts, clean or review mode)
    - 02_投资估算与财务评价底稿_公式版.xlsx (7-sheet or 8-sheet with schemes live-formula Excel model)
    - 03_客户补充提资与确认单.docx
    - 04_风险分级审校简报.md
    - 05_图表原图/{图3-1_面积构成.png, 图7-1_投资构成.png, 图7-2_12年现金流.png}
    """
    proj = db.get_project(project_id)
    if not proj:
        raise KeyError(f"Project not found: {project_id}")

    pack_id = proj.get("pack_id") or "edu-school"
    es = db.get_export_settings(project_id)
    eff_mode = str(export_mode or es.get("default_export_mode") or "clean").strip().lower()
    if eff_mode not in {"clean", "review"}:
        eff_mode = "clean"
    _docx_name, docx_bytes = build_report_docx(db, project_id, export_mode=eff_mode)
    _xlsx_name, xlsx_bytes = excel_exporter.build_financial_xlsx(db, project_id)
    dr = build_data_request(db, project_id)
    rb = build_review_brief(db, project_id)
    charts_bundle = charts_mod.build_project_charts(db, project_id, include_png_bytes=True)
    charts_list = charts_bundle.get("charts") or []

    vitals = calc_mod.compute_vitals(db, project_id)
    slots = db.list_slots(project_id)
    refs = db.list_refs(project_id, adopted_only=True)
    std_tables = calc_mod.build_standard_tables(slots, vitals=vitals, refs=refs, pack_id=pack_id)

    chart_name_map = {
        "C1": "05_图表原图/图3-1_面积构成.png",
        "C2": "05_图表原图/图7-1_投资构成.png",
        "C3": "05_图表原图/图7-2_12年现金流.png",
    }
    chart_entries: List[Tuple[str, bytes]] = []
    for c in charts_list:
        cid = c.get("id", "")
        png_b = c.get("png_bytes")
        if cid in chart_name_map and png_b:
            chart_entries.append((chart_name_map[cid], png_b))

    archive_files = [
        {"path": "01_可行性研究报告_报批详稿.docx", "size_bytes": len(docx_bytes)},
        {"path": "02_投资估算与财务评价底稿_公式版.xlsx", "size_bytes": len(xlsx_bytes)},
        {"path": "03_客户补充提资与确认单.docx", "size_bytes": len(dr["docx_bytes"])},
        {"path": "04_风险分级审校简报.md", "size_bytes": len(rb["markdown"].encode("utf-8"))},
    ] + [{"path": p, "size_bytes": len(b)} for p, b in chart_entries]

    manifest = {
        "project_id": project_id,
        "name": proj["name"],
        "pack_id": pack_id,
        "location": proj.get("location") or "",
        "version": __version__,
        "export_mode": eff_mode,
        "generated_at": utc_now(),
        "vitals": vitals,
        "lint_summary": rb["sections"]["lint_summary"],
        "tables_count": len(std_tables),
        "charts_count": len(chart_entries),
        "files": archive_files,
    }
    manifest_bytes = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("00_交付清单与元数据_manifest.json", manifest_bytes)
        zf.writestr("01_可行性研究报告_报批详稿.docx", docx_bytes)
        zf.writestr("02_投资估算与财务评价底稿_公式版.xlsx", xlsx_bytes)
        zf.writestr("03_客户补充提资与确认单.docx", dr["docx_bytes"])
        zf.writestr("04_风险分级审校简报.md", rb["markdown"].encode("utf-8"))
        for cpath, cbytes in chart_entries:
            zf.writestr(cpath, cbytes)

    safe_proj = re.sub(r'[\\/:*?"<>|\s]+', "_", proj["name"])
    filename = f"{safe_proj}_报批交付归档包.zip"
    return filename, buf.getvalue()

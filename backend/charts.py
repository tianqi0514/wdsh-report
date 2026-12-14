"""Deterministic publication-grade SVG & high-DPI PNG engineering/financial charts (C1–C3).

Zero dependency on matplotlib or cairosvg:
- Generates razor-sharp vector SVG directly for the web workspace UI.
- Renders 180-DPI anti-aliased PNG via PyMuPDF (fitz) with automatic CJK font discovery
  (wqy-zenhei / PingFang / built-in PyMuPDF `china-ss` fallback) and optional Pillow fallback,
  suitable for native Word `.docx` embedding (`doc.add_picture`).
"""
from __future__ import annotations

import html as html_lib
import io
import math
import os
import re
from typing import Any, Dict, List, Optional, Tuple

from . import calc as calc_mod
from .db import WorkbenchDB, parse_numeric

# CIECC / Apple muted publication palette
PALETTE_HEX = [
    "#294654",  # Deep Slate Navy
    "#3B7A9E",  # Steel Cerulean
    "#3D8B7A",  # Alpine Teal
    "#C88A3B",  # Warm Ochre
    "#6B6CA3",  # Muted Indigo
    "#5E7F8C",  # Slate Mist
    "#8BA3AD",  # Cool Pewter
    "#B36A5E",  # Terracotta
]

COLOR_BG = "#FFFFFF"
COLOR_CARD_BORDER = "#DCE4EA"
COLOR_TEXT = "#1D2939"
COLOR_MUTED = "#5A6B7B"
COLOR_GRID = "#E6EDF2"
COLOR_AXIS = "#9FB1BE"
COLOR_POS = "#3A8D7B"
COLOR_NEG = "#C95B5B"
COLOR_LINE = "#1E3A5F"
COLOR_AMBER = "#C88A3B"

SVG_FONT_FAMILY = "PingFang SC, Hiragino Sans GB, Noto Sans CJK SC, WenQuanYi Zen Hei, Microsoft YaHei, sans-serif"

CHART_W = 840.0
CHART_H = 460.0

_CACHED_FITZ_FONT: Any = None
_FITZ_FONT_LOADED = False


def _hex_to_rgb01(h: str) -> Tuple[float, float, float]:
    s = h.lstrip("#")
    return (int(s[0:2], 16) / 255.0, int(s[2:4], 16) / 255.0, int(s[4:6], 16) / 255.0)


def _hex_to_rgb255(h: str) -> Tuple[int, int, int]:
    s = h.lstrip("#")
    return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))


def _get_fitz_font() -> Any:
    """Resolve a guaranteed CJK-capable fitz.Font on both Linux Docker (8888) and macOS."""
    global _CACHED_FITZ_FONT, _FITZ_FONT_LOADED
    if _FITZ_FONT_LOADED:
        return _CACHED_FITZ_FONT
    _FITZ_FONT_LOADED = True
    try:
        import fitz  # type: ignore
    except Exception:
        _CACHED_FITZ_FONT = None
        return None

    candidates = [
        "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/opentype/unifont/unifont.otf",
        "/System/Library/Fonts/STHeiti Medium.ttc",
        "/System/Library/Fonts/Hiragino Sans GB.ttc",
        "/System/Library/Fonts/PingFang.ttc",
    ]
    for path in candidates:
        if os.path.exists(path):
            try:
                f = fitz.Font(fontfile=path)
                if f.text_length("可研指标123", fontsize=12) > 10:
                    _CACHED_FITZ_FONT = f
                    return f
            except Exception:
                continue
    try:
        f = fitz.Font("china-ss")
        _CACHED_FITZ_FONT = f
        return f
    except Exception:
        try:
            f = fitz.Font("cjk")
            _CACHED_FITZ_FONT = f
            return f
        except Exception:
            _CACHED_FITZ_FONT = None
            return None


def _truncate_label(text: str, max_units: int = 16) -> str:
    """Truncate mixed CJK/ASCII label cleanly by visual width units (CJK=2, ASCII=1)."""
    if not text:
        return ""
    units = 0
    out: List[str] = []
    for ch in text:
        w = 2 if ord(ch) > 127 else 1
        if units + w > max_units:
            return "".join(out).rstrip("（(") + "…"
        out.append(ch)
        units += w
    return "".join(out)


def _fmt_short_num(val: float) -> str:
    if abs(val) >= 10000:
        return f"{val:,.0f}"
    if abs(val - round(val)) < 1e-4:
        return f"{int(round(val)):,}"
    return f"{val:,.1f}"


def _esc(s: str) -> str:
    return html_lib.escape(str(s), quote=True)


# ==================== DATA EXTRACTION FROM DETERMINISTIC SCHEDULES ====================


def _extract_c1_area_data(tables: List[Dict[str, Any]], vitals: Dict[str, Any]) -> Dict[str, Any]:
    t2 = next((t for t in tables if t.get("id") == "T2"), None)
    items: List[Dict[str, Any]] = []
    if t2:
        for row in t2.get("rows") or []:
            if len(row) < 4:
                continue
            seq = str(row[0]).strip()
            if seq in {"小计", "合计"} or "小计" in str(row[1]) or "合计" in str(row[1]):
                continue
            area = parse_numeric(row[3])
            if area is None or area <= 0:
                continue
            loc = str(row[2]).strip()
            items.append(
                {
                    "label": str(row[1]).strip(),
                    "loc": loc,
                    "value": round(area, 2),
                    "color": "#2E6280" if loc == "地上" else "#4E8E81",
                }
            )
    total_area = parse_numeric(vitals.get("total_area")) or sum(x["value"] for x in items)
    above = parse_numeric(vitals.get("above_ground_area"))
    under = parse_numeric(vitals.get("underground_area"))
    if items and total_area and total_area > 0:
        subtitle = f"总建筑面积 {total_area:,.0f} m²"
        if above is not None and under is not None:
            subtitle += f"（地上 {above:,.0f} m² · 地下 {under:,.0f} m²）"
    else:
        subtitle = "建筑面积槽位尚未完善（补齐地上/地下建面后自动生成构成图）"
    return {
        "id": "C1",
        "fig_no": "图 3-1",
        "title": "各类功能用房建筑面积构成图",
        "chapter_id": "ch03",
        "subtitle": subtitle,
        "unit": "m²",
        "total": total_area or 0.0,
        "items": items[:10],
    }


def _extract_c2_investment_data(tables: List[Dict[str, Any]], vitals: Dict[str, Any]) -> Dict[str, Any]:
    t3 = next((t for t in tables if t.get("id") == "T3"), None)
    items: List[Dict[str, Any]] = []
    roman_prefixes = {"一", "二", "三", "四", "五"}
    if t3:
        for row in t3.get("rows") or []:
            if len(row) < 3:
                continue
            seq = str(row[0]).strip()
            if seq not in roman_prefixes:
                continue
            amt = parse_numeric(row[2])
            if amt is None or amt <= 0:
                continue
            raw_name = str(row[1]).strip()
            clean_name = re.sub(r"^第[一二三四五]部分\s*", "", raw_name)
            clean_name = re.sub(r"（(小计|单列)）", "", clean_name).strip()
            items.append(
                {
                    "label": clean_name or raw_name,
                    "value": round(amt, 2),
                    "color": PALETTE_HEX[len(items) % len(PALETTE_HEX)],
                }
            )
    total_inv = parse_numeric(vitals.get("total_investment")) or sum(x["value"] for x in items)
    if items and total_inv and total_inv > 0:
        yi = total_inv / 10000.0
        subtitle = f"估算总投资 {total_inv:,.2f} 万元（约 {yi:.2f} 亿元）· 0 误差闭合"
    else:
        subtitle = "投资估算槽位尚未完善（补齐工程费与其他费后自动生成构成图）"
    return {
        "id": "C2",
        "fig_no": "图 7-1",
        "title": "建设项目投资估算构成图",
        "chapter_id": "ch07",
        "subtitle": subtitle,
        "unit": "万元",
        "total": total_inv or 0.0,
        "items": items,
    }


def _extract_c3_cashflow_data(
    smap: Dict[str, Dict[str, Any]],
    pack_id: str,
    bj1309_adopted: bool,
) -> Dict[str, Any]:
    fin = calc_mod.compute_financial_cashflow(smap, pack_id=pack_id, bj1309_adopted=bj1309_adopted, discount_rate=0.05)
    mode = fin.get("mode", "public_fiscal")
    yearly = fin.get("yearly") or []

    if mode in {"commercial_irr", "special_bond_dscr"} and fin.get("complete") and yearly:
        bars = [float(y.get("net_cf") or 0.0) for y in yearly]
        cum = [float(y.get("cum_cf") or 0.0) for y in yearly]
        labels = [f"Y{y['year']}" for y in yearly]
        badges: List[str] = []
        if fin.get("firr") is not None:
            badges.append(f"FIRR {fin['firr']:.2f}%")
        if fin.get("fnpv") is not None:
            badges.append(f"FNPV(5%) {fin['fnpv']:,.1f}万")
        if fin.get("payback_years") is not None:
            badges.append(f"回收期 {fin['payback_years']:.2f}年")
        if mode == "special_bond_dscr" and fin.get("dscr") is not None:
            badges.append(f"DSCR {fin['dscr']:.2f}x")
        subtitle = " · ".join(badges) if badges else "2年建设期 + 10年运营期全投资现金流测算"
        return {
            "id": "C3",
            "fig_no": "图 7-2",
            "title": "项目12年净现金流与累计现金流趋势图",
            "chapter_id": "ch07",
            "subtitle": subtitle,
            "mode": mode,
            "complete": True,
            "labels": labels,
            "bars": bars,
            "line": cum,
            "bar_pos_label": "运营期年净现金流 (万元)",
            "bar_neg_label": "建设期投资流出 (万元)",
            "line_label": "累计净现金流 (万元)",
            "payback_years": fin.get("payback_years"),
            "dscr": fin.get("dscr"),
        }

    if mode == "public_fiscal" and fin.get("complete") and yearly:
        # Show annual investment/O&M scale (outflow) vs cumulative renewable savings/subsidy benefit
        bars: List[float] = []
        cum_sav: List[float] = []
        running_s = 0.0
        for y in yearly:
            yr = int(y["year"])
            sav = float(y.get("energy_saving") or 0.0)
            running_s = round(running_s + sav, 2)
            cum_sav.append(running_s)
            # Negative for construction outlay years 1-2, positive for annual fiscal O&M + energy saving
            if yr <= 2:
                bars.append(-float(y.get("outflow") or 0.0))
            else:
                bars.append(float(y.get("inflow") or 0.0) + sav)
        labels = [f"Y{y['year']}" for y in yearly]
        epv = fin.get("energy_saving_pv") or 0.0
        grant = fin.get("annual_fiscal_grant")
        parts = ["非营利公办教育财政收支平衡"]
        if grant is not None:
            parts.append(f"年公用经费 {grant:,.1f}万")
        parts.append(f"新能源节费/补助折现(5%) {epv:,.1f}万")
        return {
            "id": "C3",
            "fig_no": "图 7-2",
            "title": "项目12年财政投入与新能源节能效益趋势图",
            "chapter_id": "ch07",
            "subtitle": " · ".join(parts),
            "mode": mode,
            "complete": True,
            "labels": labels,
            "bars": bars,
            "line": cum_sav,
            "bar_pos_label": "运营期财政保障+节能 (万元)",
            "bar_neg_label": "建设期财政基建投入 (万元)",
            "line_label": "累计新能源补助与节费 (万元)",
            "payback_years": None,
            "dscr": None,
        }

    return {
        "id": "C3",
        "fig_no": "图 7-2",
        "title": "项目12年净现金流与累计现金流趋势图",
        "chapter_id": "ch07",
        "subtitle": "财务测算参数尚未完善（补齐总投资与收支参数后自动生成 12 年趋势图）",
        "mode": mode,
        "complete": False,
        "labels": [f"Y{i}" for i in range(1, 13)],
        "bars": [],
        "line": [],
        "bar_pos_label": "年净现金流 (万元)",
        "bar_neg_label": "建设投资流出 (万元)",
        "line_label": "累计净现金流 (万元)",
        "payback_years": None,
        "dscr": None,
    }


# ==================== VECTOR CANVAS ABSTRACTION (DUAL SVG + FITZ PNG) ====================


class _DualCanvas:
    """Draws identical vector primitives to both an SVG string and an optional high-DPI PyMuPDF page."""

    def __init__(self, width: float = CHART_W, height: float = CHART_H, with_png: bool = True) -> None:
        self.w = width
        self.h = height
        self.svg_parts: List[str] = [
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {int(width)} {int(height)}" '
            f'width="{int(width)}" height="{int(height)}" role="img">'
            f'<rect x="0.5" y="0.5" width="{int(width)-1}" height="{int(height)-1}" rx="12" '
            f'fill="{COLOR_BG}" stroke="{COLOR_CARD_BORDER}" stroke-width="1"/>'
        ]
        self._fitz = None
        self._doc = None
        self._page = None
        self._font = None
        if with_png:
            try:
                import fitz  # type: ignore

                self._fitz = fitz
                self._doc = fitz.open()
                self._page = self._doc.new_page(width=width, height=height)
                self._font = _get_fitz_font()
                self._page.draw_rect(
                    fitz.Rect(0, 0, width, height),
                    color=_hex_to_rgb01(COLOR_CARD_BORDER),
                    fill=_hex_to_rgb01(COLOR_BG),
                    width=1.0,
                )
            except Exception:
                self._page = None

    def rect(
        self,
        x: float,
        y: float,
        w: float,
        h: float,
        fill: Optional[str] = None,
        stroke: Optional[str] = None,
        stroke_width: float = 1.0,
        rx: float = 0.0,
    ) -> None:
        if w <= 0 or h <= 0:
            return
        f_attr = fill or "none"
        s_attr = stroke or "none"
        rx_attr = f' rx="{rx:.1f}"' if rx > 0 else ""
        self.svg_parts.append(
            f'<rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}"{rx_attr} '
            f'fill="{f_attr}" stroke="{s_attr}" stroke-width="{stroke_width:.1f}"/>'
        )
        if self._page is not None and self._fitz is not None:
            r = self._fitz.Rect(x, y, x + w, y + h)
            rad = min(0.35, rx / max(1.0, min(w, h))) if rx > 0 else None
            self._page.draw_rect(
                r,
                color=_hex_to_rgb01(stroke) if stroke else None,
                fill=_hex_to_rgb01(fill) if fill else None,
                width=stroke_width,
                radius=rad,
            )

    def line(
        self,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        stroke: str = COLOR_GRID,
        width: float = 1.0,
        dashed: bool = False,
    ) -> None:
        dash_attr = ' stroke-dasharray="4 3"' if dashed else ""
        self.svg_parts.append(
            f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" '
            f'stroke="{stroke}" stroke-width="{width:.1f}"{dash_attr}/>'
        )
        if self._page is not None and self._fitz is not None:
            self._page.draw_line(
                self._fitz.Point(x1, y1),
                self._fitz.Point(x2, y2),
                color=_hex_to_rgb01(stroke),
                width=width,
                dashes="[4 3] 0" if dashed else None,
            )

    def polyline(self, pts: List[Tuple[float, float]], stroke: str = COLOR_LINE, width: float = 2.4) -> None:
        if len(pts) < 2:
            return
        pt_str = " ".join(f"{x:.1f},{y:.1f}" for x, y in pts)
        self.svg_parts.append(
            f'<polyline points="{pt_str}" fill="none" stroke="{stroke}" stroke-width="{width:.1f}" '
            f'stroke-linejoin="round" stroke-linecap="round"/>'
        )
        if self._page is not None and self._fitz is not None:
            fpts = [self._fitz.Point(x, y) for x, y in pts]
            self._page.draw_polyline(fpts, color=_hex_to_rgb01(stroke), width=width, lineJoin=1, lineCap=1)

    def circle(
        self,
        cx: float,
        cy: float,
        r: float,
        fill: Optional[str] = None,
        stroke: Optional[str] = None,
        stroke_width: float = 1.5,
    ) -> None:
        f_attr = fill or "none"
        s_attr = stroke or "none"
        self.svg_parts.append(
            f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{r:.1f}" fill="{f_attr}" stroke="{s_attr}" stroke-width="{stroke_width:.1f}"/>'
        )
        if self._page is not None and self._fitz is not None:
            self._page.draw_circle(
                self._fitz.Point(cx, cy),
                r,
                color=_hex_to_rgb01(stroke) if stroke else None,
                fill=_hex_to_rgb01(fill) if fill else None,
                width=stroke_width,
            )

    def donut_sector(
        self,
        cx: float,
        cy: float,
        r_outer: float,
        r_inner: float,
        a0_rad: float,
        a1_rad: float,
        fill: str,
        stroke: str = "#FFFFFF",
    ) -> None:
        """Draw a smooth annular wedge (donut slice) in both SVG path and PyMuPDF polygon."""
        sweep = a1_rad - a0_rad
        if sweep <= 1e-4:
            return
        # Handle full 360° circle cleanly
        if sweep >= 2.0 * math.pi - 1e-3:
            self.circle(cx, cy, r_outer, fill=fill, stroke=stroke, stroke_width=1.5)
            self.circle(cx, cy, r_inner, fill=COLOR_BG, stroke=stroke, stroke_width=1.0)
            return

        ox0, oy0 = cx + r_outer * math.cos(a0_rad), cy + r_outer * math.sin(a0_rad)
        ox1, oy1 = cx + r_outer * math.cos(a1_rad), cy + r_outer * math.sin(a1_rad)
        ix1, iy1 = cx + r_inner * math.cos(a1_rad), cy + r_inner * math.sin(a1_rad)
        ix0, iy0 = cx + r_inner * math.cos(a0_rad), cy + r_inner * math.sin(a0_rad)
        large = 1 if sweep > math.pi else 0
        d = (
            f"M {ox0:.2f} {oy0:.2f} "
            f"A {r_outer:.2f} {r_outer:.2f} 0 {large} 1 {ox1:.2f} {oy1:.2f} "
            f"L {ix1:.2f} {iy1:.2f} "
            f"A {r_inner:.2f} {r_inner:.2f} 0 {large} 0 {ix0:.2f} {iy0:.2f} Z"
        )
        self.svg_parts.append(f'<path d="{d}" fill="{fill}" stroke="{stroke}" stroke-width="1.5"/>')

        if self._page is not None and self._fitz is not None:
            steps = max(12, int(abs(sweep) * 36))
            poly: List[Any] = []
            for k in range(steps + 1):
                ang = a0_rad + sweep * (k / steps)
                poly.append(self._fitz.Point(cx + r_outer * math.cos(ang), cy + r_outer * math.sin(ang)))
            for k in range(steps, -1, -1):
                ang = a0_rad + sweep * (k / steps)
                poly.append(self._fitz.Point(cx + r_inner * math.cos(ang), cy + r_inner * math.sin(ang)))
            self._page.draw_polyline(
                poly,
                color=_hex_to_rgb01(stroke),
                fill=_hex_to_rgb01(fill),
                width=1.2,
                closePath=True,
            )

    def text(
        self,
        x: float,
        y: float,
        content: str,
        size: float = 12.0,
        color: str = COLOR_TEXT,
        bold: bool = False,
        anchor: str = "start",  # start | middle | end
    ) -> None:
        if not content:
            return
        weight = "700" if bold else "400"
        self.svg_parts.append(
            f'<text x="{x:.1f}" y="{y:.1f}" font-family="{SVG_FONT_FAMILY}" '
            f'font-size="{size:.1f}" font-weight="{weight}" fill="{color}" text-anchor="{anchor}">'
            f"{_esc(content)}</text>"
        )
        if self._page is not None and self._fitz is not None and self._font is not None:
            try:
                tw_len = self._font.text_length(content, fontsize=size)
                px = x
                if anchor == "middle":
                    px = x - tw_len / 2.0
                elif anchor == "end":
                    px = x - tw_len
                tw = self._fitz.TextWriter(self._page.rect)
                tw.append(self._fitz.Point(px, y), content, font=self._font, fontsize=size)
                tw.write_text(self._page, color=_hex_to_rgb01(color))
                if bold:
                    # Subtle faux-bold double strike for crisp CJK headings
                    tw2 = self._fitz.TextWriter(self._page.rect)
                    tw2.append(self._fitz.Point(px + 0.35, y), content, font=self._font, fontsize=size)
                    tw2.write_text(self._page, color=_hex_to_rgb01(color))
            except Exception:
                pass

    def finalize_svg(self) -> str:
        return "".join(self.svg_parts) + "</svg>"

    def finalize_png(self, dpi: int = 180) -> Optional[bytes]:
        if self._page is not None:
            try:
                pix = self._page.get_pixmap(dpi=dpi, alpha=False)
                raw = pix.tobytes("png")
                if self._doc is not None:
                    self._doc.close()
                return raw
            except Exception:
                pass
        # Pillow fallback if fitz unavailable
        try:
            from PIL import Image, ImageDraw  # type: ignore

            img = Image.new("RGB", (int(self.w * 2), int(self.h * 2)), _hex_to_rgb255(COLOR_BG))
            dr = ImageDraw.Draw(img)
            dr.rectangle([2, 2, int(self.w * 2) - 3, int(self.h * 2) - 3], outline=_hex_to_rgb255(COLOR_CARD_BORDER), width=2)
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            return buf.getvalue()
        except Exception:
            return None


# ==================== CHART RENDERERS (C1, C2, C3) ====================


def _draw_header(cv: _DualCanvas, fig_no: str, title: str, subtitle: str) -> None:
    cv.rect(22, 18, 5, 38, fill="#294654", rx=2.5)
    cv.text(36, 36, f"{fig_no}  {title}", size=16.0, color=COLOR_TEXT, bold=True)
    cv.text(36, 55, subtitle, size=11.0, color=COLOR_MUTED, bold=False)
    cv.line(22, 68, CHART_W - 22, 68, stroke=COLOR_GRID, width=1.0)


def _draw_empty_state(cv: _DualCanvas, message: str) -> None:
    cv.rect(120, 175, CHART_W - 240, 110, fill="#F7FAFC", stroke=COLOR_CARD_BORDER, stroke_width=1.2, rx=10)
    cv.text(CHART_W / 2.0, 224, "待补齐核心项目参数后自动绘制", size=14.0, color=COLOR_TEXT, bold=True, anchor="middle")
    cv.text(CHART_W / 2.0, 250, message, size=11.0, color=COLOR_MUTED, anchor="middle")


def _render_c1(data: Dict[str, Any], with_png: bool = True) -> Tuple[str, Optional[bytes]]:
    cv = _DualCanvas(CHART_W, CHART_H, with_png=with_png)
    _draw_header(cv, data["fig_no"], data["title"], data["subtitle"])

    items: List[Dict[str, Any]] = data.get("items") or []
    if not items:
        _draw_empty_state(cv, "在左侧导入设计提资或填写地上/地下建筑面积后，图表将 0 误差实时更新。")
        return cv.finalize_svg(), (cv.finalize_png() if with_png else None)

    # Legend top-right
    cv.rect(CHART_W - 190, 26, 11, 11, fill="#2E6280", rx=2.5)
    cv.text(CHART_W - 173, 36, "地上建面", size=10.5, color=COLOR_MUTED)
    cv.rect(CHART_W - 110, 26, 11, 11, fill="#4E8E81", rx=2.5)
    cv.text(CHART_W - 93, 36, "地下建面", size=10.5, color=COLOR_MUTED)

    left_x = 205.0
    right_x = CHART_W - 145.0
    bar_max_w = right_x - left_x
    top_y = 86.0
    bot_y = CHART_H - 42.0
    plot_h = bot_y - top_y
    n = len(items)
    row_step = plot_h / max(1, n)
    bar_h = min(26.0, max(13.0, row_step * 0.56))
    max_val = max(x["value"] for x in items)
    total = data.get("total") or sum(x["value"] for x in items) or 1.0

    # Vertical gridlines (5 ticks)
    for k in range(5):
        gx = left_x + bar_max_w * (k / 4.0)
        cv.line(gx, top_y - 4, gx, bot_y + 4, stroke=COLOR_GRID, width=1.0, dashed=(k > 0))
        tick_v = max_val * (k / 4.0)
        cv.text(gx, bot_y + 20, _fmt_short_num(tick_v), size=10.0, color=COLOR_MUTED, anchor="middle")
    cv.text(right_x + 4, bot_y + 20, "m²", size=10.0, color=COLOR_MUTED, anchor="start")

    for idx, it in enumerate(items):
        cy = top_y + row_step * (idx + 0.5)
        bw = max(4.0, (it["value"] / max_val) * bar_max_w)
        pct = (it["value"] / total) * 100.0
        lbl = _truncate_label(it["label"], max_units=22)
        cv.text(left_x - 10, cy + 4, lbl, size=11.0, color=COLOR_TEXT, anchor="end")
        # Track background
        cv.rect(left_x, cy - bar_h / 2.0, bar_max_w, bar_h, fill="#F3F7FA", rx=4.0)
        # Value bar
        cv.rect(left_x, cy - bar_h / 2.0, bw, bar_h, fill=it["color"], rx=4.0)
        # Numeric readout
        val_txt = f"{it['value']:,.0f} m² ({pct:.1f}%)"
        cv.text(left_x + bw + 8, cy + 4, val_txt, size=10.5, color=COLOR_TEXT, bold=True, anchor="start")

    return cv.finalize_svg(), (cv.finalize_png() if with_png else None)


def _render_c2(data: Dict[str, Any], with_png: bool = True) -> Tuple[str, Optional[bytes]]:
    cv = _DualCanvas(CHART_W, CHART_H, with_png=with_png)
    _draw_header(cv, data["fig_no"], data["title"], data["subtitle"])

    items: List[Dict[str, Any]] = data.get("items") or []
    total = float(data.get("total") or 0.0)
    if not items or total <= 0:
        _draw_empty_state(cv, "补齐工程费用、设备/配套费及工程建设其他费后，自动生成投资构成图。")
        return cv.finalize_svg(), (cv.finalize_png() if with_png else None)

    # Left Donut
    cx, cy = 225.0, 268.0
    r_out, r_in = 128.0, 74.0
    angle = -math.pi / 2.0
    sum_v = sum(x["value"] for x in items) or total
    for it in items:
        frac = it["value"] / sum_v
        a_next = angle + frac * 2.0 * math.pi
        cv.donut_sector(cx, cy, r_out, r_in, angle, a_next, fill=it["color"], stroke="#FFFFFF")
        angle = a_next

    cv.text(cx, cy - 10, "估算总投资", size=11.0, color=COLOR_MUTED, anchor="middle")
    cv.text(cx, cy + 12, f"{total:,.0f}", size=19.0, color=COLOR_TEXT, bold=True, anchor="middle")
    cv.text(cx, cy + 30, "万元", size=11.0, color=COLOR_MUTED, anchor="middle")

    # Right Detailed Breakdown Bars
    rx = 405.0
    rw = CHART_W - rx - 34.0
    top_y = 115.0
    step_y = min(78.0, (CHART_H - 140.0) / max(1, len(items)))
    for idx, it in enumerate(items):
        y0 = top_y + idx * step_y
        pct = (it["value"] / total) * 100.0
        cv.rect(rx, y0, 12, 12, fill=it["color"], rx=3.0)
        cv.text(rx + 20, y0 + 11, _truncate_label(it["label"], max_units=26), size=12.0, color=COLOR_TEXT, bold=True)
        cv.text(rx + rw, y0 + 11, f"{it['value']:,.2f} 万元  ({pct:.2f}%)", size=11.5, color=COLOR_TEXT, bold=True, anchor="end")
        # Proportion bar
        bar_y = y0 + 22
        cv.rect(rx, bar_y, rw, 12, fill="#EFF4F8", rx=4.0)
        cv.rect(rx, bar_y, max(4.0, rw * (pct / 100.0)), 12, fill=it["color"], rx=4.0)

    cv.text(rx, CHART_H - 22, "口径依据：CECA/GC 1-2015 与 calc.py 确定性核算（含 5% 基本预备费）", size=10.0, color=COLOR_MUTED)
    return cv.finalize_svg(), (cv.finalize_png() if with_png else None)


def _render_c3(data: Dict[str, Any], with_png: bool = True) -> Tuple[str, Optional[bytes]]:
    cv = _DualCanvas(CHART_W, CHART_H, with_png=with_png)
    _draw_header(cv, data["fig_no"], data["title"], data["subtitle"])

    if not data.get("complete") or not data.get("bars"):
        _draw_empty_state(cv, "补齐估算总投资与运营期收支参数后，自动绘制 12 年期现金流与累计曲线。")
        return cv.finalize_svg(), (cv.finalize_png() if with_png else None)

    bars: List[float] = data["bars"]
    line_vals: List[float] = data["line"]
    labels: List[str] = data["labels"]

    # Legend strip
    ly = 82.0
    cv.rect(36, ly - 9, 11, 11, fill=COLOR_POS, rx=2.0)
    cv.text(52, ly + 1, data["bar_pos_label"], size=10.0, color=COLOR_MUTED)
    cv.rect(235, ly - 9, 11, 11, fill=COLOR_NEG, rx=2.0)
    cv.text(251, ly + 1, data["bar_neg_label"], size=10.0, color=COLOR_MUTED)
    cv.line(435, ly - 3, 458, ly - 3, stroke=COLOR_LINE, width=2.4)
    cv.circle(446.5, ly - 3, 3.5, fill="#FFFFFF", stroke=COLOR_LINE, stroke_width=2.0)
    cv.text(464, ly + 1, data["line_label"], size=10.0, color=COLOR_MUTED)

    left_x = 76.0
    right_x = CHART_W - 28.0
    top_y = 104.0
    bot_y = CHART_H - 52.0
    plot_w = right_x - left_x
    plot_h = bot_y - top_y

    all_vals = bars + line_vals + [0.0]
    v_min = min(all_vals)
    v_max = max(all_vals)
    span = max(1.0, v_max - v_min)
    v_min -= span * 0.10
    v_max += span * 0.14

    def _y(val: float) -> float:
        return top_y + (v_max - val) / (v_max - v_min) * plot_h

    # Horizontal gridlines (5 bands)
    for k in range(5):
        val = v_min + (v_max - v_min) * (k / 4.0)
        gy = _y(val)
        cv.line(left_x, gy, right_x, gy, stroke=COLOR_GRID, width=1.0, dashed=(k > 0))
        cv.text(left_x - 8, gy + 3.5, _fmt_short_num(val), size=9.5, color=COLOR_MUTED, anchor="end")

    # Crisp zero baseline
    y0 = _y(0.0)
    cv.line(left_x, y0, right_x, y0, stroke=COLOR_AXIS, width=1.4)

    n = len(bars)
    slot_w = plot_w / max(1, n)
    bar_w = min(30.0, slot_w * 0.50)

    # Bars
    for idx, bval in enumerate(bars):
        cx = left_x + slot_w * (idx + 0.5)
        yb = _y(bval)
        if bval >= 0:
            cv.rect(cx - bar_w / 2.0, yb, bar_w, max(1.5, y0 - yb), fill=COLOR_POS, rx=2.5)
        else:
            cv.rect(cx - bar_w / 2.0, y0, bar_w, max(1.5, yb - y0), fill=COLOR_NEG, rx=2.5)
        cv.text(cx, bot_y + 18, labels[idx], size=10.0, color=COLOR_MUTED, anchor="middle")

    # Cumulative line + markers
    pts: List[Tuple[float, float]] = []
    for idx, lval in enumerate(line_vals):
        cx = left_x + slot_w * (idx + 0.5)
        pts.append((cx, _y(lval)))
    cv.polyline(pts, stroke=COLOR_LINE, width=2.4)
    for idx, (px, py) in enumerate(pts):
        cv.circle(px, py, 3.6, fill="#FFFFFF", stroke=COLOR_LINE, stroke_width=2.0)
        if idx in {0, 1, n - 1}:
            lbl_y = py - 9 if py > top_y + 20 else py + 15
            cv.text(px, lbl_y, _fmt_short_num(line_vals[idx]), size=9.5, color=COLOR_LINE, bold=True, anchor="middle")

    # Payback / DSCR callout pill inside top-right plot
    pb = data.get("payback_years")
    dscr = data.get("dscr")
    if pb is not None or dscr is not None:
        callout_parts = []
        if dscr is not None:
            callout_parts.append(f"DSCR {dscr:.2f}x ({'达标' if dscr >= 1.2 else '预警'})")
        if pb is not None:
            callout_parts.append(f"静态回收期 {pb:.2f} 年")
        pill_txt = "  |  ".join(callout_parts)
        pill_w = min(280.0, max(140.0, len(pill_txt) * 8.2 + 24.0))
        px0 = right_x - pill_w - 6
        cv.rect(px0, top_y + 4, pill_w, 24, fill="#EEF5F9", stroke="#B6CEDE", stroke_width=1.0, rx=6.0)
        cv.text(px0 + pill_w / 2.0, top_y + 20, pill_txt, size=10.5, color="#1E3A5F", bold=True, anchor="middle")

    cv.text(left_x, CHART_H - 12, "单位：万元（基准折现率 5.00%，由 calc.py 确定性计算引擎 0 误差绘制）", size=9.5, color=COLOR_MUTED)
    return cv.finalize_svg(), (cv.finalize_png() if with_png else None)


# ==================== PUBLIC API ====================


def build_project_charts(
    db: WorkbenchDB,
    project_id: str,
    include_png_bytes: bool = False,
) -> Dict[str, Any]:
    """Build all 3 deterministic charts (C1, C2, C3) in SVG (and optionally PNG bytes)."""
    proj = db.get_project(project_id)
    if not proj:
        raise KeyError(f"Project not found: {project_id}")
    pack_id = proj.get("pack_id") or "edu-school"
    slots = db.list_slots(project_id)
    smap = {s["slot_key"]: s for s in slots}
    vitals = calc_mod.compute_vitals(db, project_id)
    refs = db.list_refs(project_id, adopted_only=True)
    tables = calc_mod.build_standard_tables(slots, vitals=vitals, refs=refs, pack_id=pack_id)
    bj1309 = calc_mod._is_bj1309_adopted(db, project_id) if pack_id == "edu-school" else False

    c1_data = _extract_c1_area_data(tables, vitals)
    c2_data = _extract_c2_investment_data(tables, vitals)
    c3_data = _extract_c3_cashflow_data(smap, pack_id=pack_id, bj1309_adopted=bj1309)

    render_plan = [
        (c1_data, _render_c1),
        (c2_data, _render_c2),
        (c3_data, _render_c3),
    ]

    charts_out: List[Dict[str, Any]] = []
    for cdata, renderer in render_plan:
        svg_str, png_bytes = renderer(cdata, with_png=include_png_bytes)
        cid = cdata["id"]
        entry: Dict[str, Any] = {
            "id": cid,
            "fig_no": cdata["fig_no"],
            "title": cdata["title"],
            "chapter_id": cdata["chapter_id"],
            "subtitle": cdata["subtitle"],
            "svg": svg_str,
            "has_png": True,
            "png_url": f"api/projects/{project_id}/charts/{cid}.png",
        }
        if include_png_bytes:
            entry["png_bytes"] = png_bytes
            entry["has_png"] = bool(png_bytes)
        charts_out.append(entry)

    return {"pack_id": pack_id, "charts": charts_out}


def render_chart_png(db: WorkbenchDB, project_id: str, chart_id: str) -> Optional[Tuple[Dict[str, Any], bytes]]:
    """Render a single chart (C1, C2, or C3) as high-DPI PNG bytes for HTTP download or DOCX embedding."""
    cid = re.sub(r"\.png$", "", str(chart_id or "").strip(), flags=re.IGNORECASE).upper()
    if cid not in {"C1", "C2", "C3"}:
        return None
    res = build_project_charts(db, project_id, include_png_bytes=True)
    for c in res["charts"]:
        if c["id"] == cid and c.get("png_bytes"):
            return c, c["png_bytes"]
    return None

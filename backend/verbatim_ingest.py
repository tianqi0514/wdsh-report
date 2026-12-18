"""Verbatim Design-Institute Document Assembly & Media Asset Extraction (v1.2.0).

Preserves design-institute prose, complex OOXML tables (colspan/rowspan), and embedded
drawings/diagrams verbatim into project chapters without LLM truncation or silent
overwriting, while flagging duplicate/conflicting tables (never auto-picking one side)
and honest test/data gaps (never fabricating missing parameters).
"""
from __future__ import annotations

import hashlib
import html as html_lib
import io
import re
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from xml.etree import ElementTree as ET

from .doc_parser import _safe_parse_xml_bytes, _validate_office_zip_safe

_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
_WP_NS = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
_V_NS = "urn:schemas-microsoft-com:vml"
_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"

_ALLOWED_IMG_EXTS = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}

_SECTION_ROUTE_RULES: List[Tuple[str, str, Tuple[str, ...]]] = [
    ("ch05", "pass_a", ("设计总说明", "总平面", "总图", "竖向设计", "建筑设计", "平面布局", "立面", "剖面", "室内装修", "围护结构", "门窗", "交通组织")),
    ("ch05", "pass_b", ("结构设计", "荷载", "抗震", "地基", "基础", "给排水", "给水", "排水", "中水", "消防", "海绵城市", "雨水调蓄", "喷淋")),
    ("ch05", "pass_c", ("暖通", "空调", "通风", "防排烟", "能源系统", "地源热泵", "空气源热泵", "冷热负荷", "机房配电", "取排热", "供冷", "供热", "换热孔")),
    ("ch05", "pass_d", ("电气", "供配电", "变配电", "照明", "照度", "弱电", "智能化", "室外工程", "管线综合", "数字化", "bim", "建设管理", "招标", "装配式")),
    ("ch04", "site", ("选址", "场址", "红线", "地质", "岩土", "初勘", "水文", "气象", "文物", "市政配套")),
    ("ch03", "demand", ("需求分析", "用房规模", "教学用房", "办学规模", "产出方案", "功能需求")),
    ("ch06", "ops", ("运营模式", "运营组织", "安全保障", "人力资源", "物业")),
    ("ch07", "inv", ("投资估算", "资金筹措", "二类费用", "工程建设其他费", "造价")),
    ("ch08", "impact", ("生态环境", "环境保护", "资源和能源", "节能", "节水", "碳达峰", "绿建评分", "绿色学校")),
    ("ch09", "risk", ("风险识别", "风险分析", "风险评价", "风险管控")),
]

_KNOWN_SUPERSEDED_STANDARDS: List[Tuple[str, str, str]] = [
    ("GB 50016-2014", "GB 55037-2022", "建筑防火通用规范（全文强制）"),
    ("GB50016-2014", "GB 55037-2022", "建筑防火通用规范（全文强制）"),
    ("GBJ 50015-2003", "GB 55020-2021", "建筑给水排水与节水通用规范（全文强制）"),
    ("GBJ50015-2003", "GB 55020-2021", "建筑给水排水与节水通用规范（全文强制）"),
    ("GB 50057-94", "GB 50057-2010", "建筑物防雷设计规范"),
    ("GB 3096-1993", "GB 3096-2008", "声环境质量标准"),
    ("GB 8978-1996", "DB11/ 307-2013", "水污染物综合排放标准（北京地标严于国标）"),
    ("GB 50189-2005", "GB 55015-2021", "建筑节能与可再生能源利用通用规范（全文强制）"),
]

_MISSING_GAP_PATTERNS: List[Tuple[str, re.Pattern[str]]] = [
    ("岩土热响应试验", re.compile(r"(岩土热响应|地源热响应|热响应测试|导热系数试验)[^。；\n]{0,36}(待补|尚未取得|暂缺|后续补充|待开展|替换)")),
    ("正式地勘报告", re.compile(r"(正式)?(工程地质勘察|地勘)(报告|成果)?[^。；\n]{0,36}(待补|尚未取得|暂缺|后替换|待完成|待提供)")),
    ("文物勘探报告", re.compile(r"(文勘|文物勘探|文物影响评价)[^。；\n]{0,36}(待补|尚未取得|暂缺|后补充|待提供)")),
    ("占位符待核", re.compile(r"(XX+|XXXX)\s*(?:平方米|m2|m²|万元|kW|个|间)")),
    ("待专业确认", re.compile(r"(请|需|待)(?:建研院|暖通专业|电气专业|设计院|甲方|勘察单位)[^。；\n]{0,30}(补充|确认|复核|核定|提供)")),
]

_FIG_CAPTION_RE = re.compile(r"^(?:附?图\s*\d+(?:[-—.]\d+)?)\s*[:：、\s]?\s*(.{2,60})$")
_TABLE_CAPTION_RE = re.compile(r"^(?:附?表\s*\d+(?:[-—.]\d+)?)\s*[:：、\s]?\s*(.{0,60})$")
_KW_UNIT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:kW|kw|KW|千瓦)")


def _local(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def _wattr(elem: ET.Element, name: str) -> str:
    return str(elem.attrib.get(f"{{{_W_NS}}}{name}", ""))


def _elem_plain_text(elem: ET.Element) -> str:
    parts: List[str] = []
    for node in elem.iter():
        lt = _local(node.tag)
        if lt == "t" and node.text:
            parts.append(node.text)
        elif lt == "tab":
            parts.append(" ")
        elif lt == "br":
            parts.append("\n")
    return "".join(parts)


def _route_section(title: str, body_preview: str = "", default_chapter: str = "ch05") -> Tuple[str, str]:
    hay = f"{title} {body_preview[:240]}".lower()
    best_ch, best_pass, best_score = default_chapter, "pass_a", 0
    for ch_id, pass_id, kws in _SECTION_ROUTE_RULES:
        score = sum(3 if kw.lower() in title.lower() else (1 if kw.lower() in hay else 0) for kw in kws)
        if score > best_score:
            best_score = score
            best_ch, best_pass = ch_id, pass_id
    return best_ch, best_pass


def _parse_outline_level_map(zf: zipfile.ZipFile) -> Dict[str, int]:
    """Map Word styleId -> outline level (0=H1, 1=H2, 2=H3, 3=H4)."""
    out: Dict[str, int] = {}
    if "word/styles.xml" not in zf.namelist():
        return out
    try:
        sroot = _safe_parse_xml_bytes(zf.read("word/styles.xml"), "styles.xml")
    except Exception:
        return out
    for st in sroot.findall(f".//{{{_W_NS}}}style"):
        sid = _wattr(st, "styleId")
        if not sid:
            continue
        lvl_el = st.find(f"./{{{_W_NS}}}pPr/{{{_W_NS}}}outlineLvl")
        if lvl_el is not None:
            raw_v = _wattr(lvl_el, "val")
            if raw_v.isdigit():
                out[sid] = int(raw_v)
                continue
        name_el = st.find(f"./{{{_W_NS}}}name")
        nm = _wattr(name_el, "val").lower() if name_el is not None else ""
        if nm in {"heading 1", "标题 1"}:
            out[sid] = 0
        elif nm in {"heading 2", "标题 2"}:
            out[sid] = 1
        elif nm in {"heading 3", "标题 3"}:
            out[sid] = 2
        elif nm in {"heading 4", "标题 4"}:
            out[sid] = 3
    return out


def _parse_rels_map(zf: zipfile.ZipFile) -> Dict[str, str]:
    """Map rId -> zip entry path (e.g., word/media/image1.png)."""
    rels: Dict[str, str] = {}
    rel_path = "word/_rels/document.xml.rels"
    if rel_path not in zf.namelist():
        return rels
    try:
        rroot = _safe_parse_xml_bytes(zf.read(rel_path), "document.xml.rels")
    except Exception:
        return rels
    for rel in rroot.findall(f".//{{{_REL_NS}}}Relationship"):
        rid = str(rel.attrib.get("Id") or "")
        target = str(rel.attrib.get("Target") or "").replace("\\", "/")
        if not rid or not target:
            continue
        if target.startswith("/"):
            norm = target.lstrip("/")
        elif target.startswith("word/"):
            norm = target
        else:
            norm = f"word/{target}"
        rels[rid] = norm
    return rels


def _guess_image_size(data: bytes) -> Tuple[int, int]:
    """Read PNG/JPEG dimensions cleanly (uses Pillow if available)."""
    try:
        from PIL import Image  # type: ignore

        with Image.open(io.BytesIO(data)) as im:
            return int(im.width), int(im.height)
    except Exception:
        return 0, 0


def _guess_asset_kind(caption: str) -> str:
    cap = caption or ""
    if any(k in cap for k in ("照片", "实景", "航拍", "现状")):
        return "photo"
    if any(k in cap for k in ("原理", "系统图", "流程", "拓扑", "架构", "流线")):
        return "diagram"
    if any(k in cap for k in ("位置", "区位", "总平面", "总图", "平面", "立面", "剖面", "鸟瞰", "效果", "分区")):
        return "drawing"
    return "schematic"


def _render_tbl_to_html(tbl_elem: ET.Element, caption: str = "") -> Dict[str, Any]:
    """Convert OOXML <w:tbl> into lossless HTML <table> preserving colspan and rowspan."""
    tr_elems = [ch for ch in tbl_elem if _local(ch.tag) == "tr"]
    if not tr_elems:
        return {"caption": caption, "html": "", "rows_count": 0, "cols_count": 0, "grid_rows": []}

    # First pass: collect raw cell metadata including gridSpan and vMerge
    parsed_rows: List[List[Dict[str, Any]]] = []
    max_cols = 0
    for r_idx, tr in enumerate(tr_elems):
        row_cells: List[Dict[str, Any]] = []
        col_cursor = 0
        for tc in tr:
            if _local(tc.tag) != "tc":
                continue
            tc_pr = tc.find(f"./{{{_W_NS}}}tcPr")
            colspan = 1
            vmerge = None
            if tc_pr is not None:
                gs = tc_pr.find(f"./{{{_W_NS}}}gridSpan")
                if gs is not None:
                    gv = _wattr(gs, "val")
                    if gv.isdigit() and int(gv) >= 1:
                        colspan = min(int(gv), 40)
                vm = tc_pr.find(f"./{{{_W_NS}}}vMerge")
                if vm is not None:
                    vm_val = _wattr(vm, "val").lower()
                    vmerge = "restart" if vm_val == "restart" else "continue"
            paras_txt = []
            for p in tc:
                if _local(p.tag) == "p":
                    pt = _elem_plain_text(p).strip()
                    if pt:
                        paras_txt.append(pt)
            cell_text = "\n".join(paras_txt).strip()
            row_cells.append(
                {
                    "r": r_idx,
                    "col": col_cursor,
                    "colspan": colspan,
                    "rowspan": 1,
                    "vmerge": vmerge,
                    "hidden": False,
                    "text": cell_text,
                }
            )
            col_cursor += colspan
        if col_cursor > max_cols:
            max_cols = col_cursor
        parsed_rows.append(row_cells)

    # Second pass: resolve vertical merges into HTML rowspan
    active_vmerge: Dict[int, Dict[str, Any]] = {}
    for row_cells in parsed_rows:
        for cell in row_cells:
            c0 = cell["col"]
            if cell["vmerge"] == "continue" and c0 in active_vmerge:
                anchor = active_vmerge[c0]
                anchor["rowspan"] += 1
                if cell["text"] and cell["text"] not in anchor["text"]:
                    anchor["text"] = f"{anchor['text']}\n{cell['text']}".strip()
                cell["hidden"] = True
            elif cell["vmerge"] == "restart":
                for cc in range(c0, c0 + cell["colspan"]):
                    active_vmerge[cc] = cell
            else:
                for cc in range(c0, c0 + cell["colspan"]):
                    active_vmerge.pop(cc, None)

    grid_rows: List[List[str]] = []
    html_parts: List[str] = []
    if caption:
        html_parts.append(f'<p class="verbatim-tbl-caption"><strong>{html_lib.escape(caption)}</strong></p>')
    html_parts.append('<table class="verbatim-table" data-source-kind="input">')

    for r_idx, row_cells in enumerate(parsed_rows):
        tag = "th" if r_idx == 0 else "td"
        if r_idx == 0:
            html_parts.append("<thead>")
        elif r_idx == 1:
            html_parts.append("<tbody>")
        html_parts.append("<tr>")
        flat_vals: List[str] = []
        for cell in row_cells:
            flat_vals.append(cell["text"].replace("\n", " "))
            if cell["hidden"]:
                continue
            attrs: List[str] = []
            if cell["colspan"] >= 2:
                attrs.append(f'colspan="{cell["colspan"]}"')
            if cell["rowspan"] >= 2:
                attrs.append(f'rowspan="{cell["rowspan"]}"')
            attr_str = (" " + " ".join(attrs)) if attrs else ""
            esc_txt = html_lib.escape(cell["text"]).replace("\n", "<br/>")
            html_parts.append(f"<{tag}{attr_str}>{esc_txt}</{tag}>")
        html_parts.append("</tr>")
        if r_idx == 0:
            html_parts.append("</thead>")
        grid_rows.append(flat_vals)

    if len(parsed_rows) > 1:
        html_parts.append("</tbody>")
    html_parts.append("</table>")

    return {
        "caption": caption,
        "html": "".join(html_parts),
        "rows_count": len(parsed_rows),
        "cols_count": max_cols,
        "grid_rows": grid_rows,
        "plain_text": " ".join(" ".join(r) for r in grid_rows),
    }


def _extract_img_rids_from_para(p_elem: ET.Element) -> List[str]:
    rids: List[str] = []
    for node in p_elem.iter():
        lt = _local(node.tag)
        if lt == "blip":
            rid = str(node.attrib.get(f"{{{_R_NS}}}embed") or "")
            if rid and rid not in rids:
                rids.append(rid)
        elif lt == "imagedata":
            rid = str(node.attrib.get(f"{{{_R_NS}}}id") or "")
            if rid and rid not in rids:
                rids.append(rid)
    return rids


def _normalize_table_key(caption: str) -> str:
    """Normalize table title ignoring number prefixes/whitespace to detect duplicate same-topic tables."""
    s = re.sub(r"^(?:附?表\s*\d+(?:[-—.]\d+)?)\s*[:：、\s]*", "", (caption or "").strip())
    s = re.sub(r"\s+|（.*?）|\(.*?\)|单位[:：].*", "", s)
    return s.lower()


def _extract_summary_numbers(table_obj: Dict[str, Any]) -> Dict[str, float]:
    """Extract comparable numeric totals/power values from a parsed table."""
    nums: Dict[str, float] = {}
    plain = str(table_obj.get("plain_text") or "")
    # Capture explicit kW / total row figures
    for row in table_obj.get("grid_rows") or []:
        row_joined = " ".join(str(c) for c in row)
        if any(k in row_joined for k in ("合计", "总计", "总电量", "冬季", "夏季", "配电", "负荷", "装机")):
            label = re.sub(r"\s+", "", str(row[0] if row else ""))[:16]
            if len(row) > 1 and str(row[1]).strip():
                part2 = re.sub(r"\s+", "", str(row[1]))[:14]
                label = f"{label}:{part2}"
            m_vals = [float(x) for x in re.findall(r"\b(\d+(?:\.\d+)?)\b", row_joined) if float(x) >= 10]
            if m_vals:
                nums[label or "合计"] = m_vals[-1]
    kw_hits = [float(x) for x in _KW_UNIT_RE.findall(plain)]
    if kw_hits and "max_kw" not in nums:
        nums["max_kw"] = max(kw_hits)
    return nums


def detect_duplicate_or_conflicting_tables(sections: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Detect duplicate table numbers/titles across sections and flag numeric conflicts WITHOUT choosing one side."""
    buckets: Dict[str, List[Tuple[Dict[str, Any], Dict[str, Any]]]] = {}
    for sec in sections:
        for tbl in sec.get("tables") or []:
            cap = str(tbl.get("caption") or "").strip()
            if not cap:
                continue
            key = _normalize_table_key(cap)
            if len(key) < 3:
                continue
            buckets.setdefault(key, []).append((sec, tbl))

    conflicts: List[Dict[str, Any]] = []
    for norm_key, items in buckets.items():
        if len(items) < 2:
            continue
        # Compare extracted numeric fingerprints pairwise
        fingerprints = [_extract_summary_numbers(t) for _s, t in items]
        diffs: List[str] = []
        base_fp = fingerprints[0]
        base_plain = re.sub(r"\s+", "", str(items[0][1].get("plain_text") or ""))
        for idx in range(1, len(items)):
            cur_fp = fingerprints[idx]
            cur_plain = re.sub(r"\s+", "", str(items[idx][1].get("plain_text") or ""))
            if cur_plain == base_plain:
                continue
            all_k = sorted(set(base_fp.keys()) | set(cur_fp.keys()))
            for k in all_k:
                v0 = base_fp.get(k)
                v1 = cur_fp.get(k)
                if v0 is not None and v1 is not None and abs(v0 - v1) > 0.01:
                    diffs.append(f"{k}: {v0:g} vs {v1:g}（差值 {abs(v1 - v0):g}）")
            if not diffs:
                # Fallback: compare row-level text difference (still strictly flag!)
                r0 = items[0][1].get("grid_rows") or []
                r1 = items[idx][1].get("grid_rows") or []
                for ri in range(min(len(r0), len(r1))):
                    s0 = " | ".join(r0[ri])
                    s1 = " | ".join(r1[ri])
                    if s0 != s1:
                        diffs.append(f"第{ri + 1}行口径不同: [{s0[:40]}] vs [{s1[:40]}]")
                        if len(diffs) >= 4:
                            break
        if diffs or len({t.get("plain_text", "") for _s, t in items}) > 1:
            cap_display = str(items[0][1].get("caption") or norm_key)
            conflict_obj = {
                "table_key": norm_key,
                "caption": cap_display,
                "occurrence_count": len(items),
                "chapter_ids": list(dict.fromkeys(s["chapter_id"] for s, _t in items)),
                "section_titles": list(dict.fromkeys(s["title"] for s, _t in items)),
                "differences": diffs[:8],
                "resolution_rule": "已同时保留全部版本原表，严禁自动取最大值或最后版本；请相关专业确认设备选型与运行工况后裁决。",
            }
            conflicts.append(conflict_obj)
            # Mark every participating section so UI & gate flag it clearly
            for sec, _t in items:
                sec.setdefault("table_conflicts", []).append(conflict_obj)
    return conflicts


def detect_missing_test_gaps(sections: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Identify honest missing tests/reports/placeholders inside verbatim design prose."""
    gaps: List[Dict[str, Any]] = []
    seen: set = set()
    for sec in sections:
        plain = str(sec.get("plain_text") or "")
        for label, rx in _MISSING_GAP_PATTERNS:
            for m in rx.finditer(plain):
                excerpt = m.group(0).strip()
                sig = (sec["chapter_id"], sec["title"], label, excerpt[:40])
                if sig in seen:
                    continue
                seen.add(sig)
                gap_obj = {
                    "gap_type": label,
                    "chapter_id": sec["chapter_id"],
                    "section_title": sec["title"],
                    "excerpt": excerpt[:120],
                    "action_hint": f"保留已知设计前提，不得编造「{label}」结论或数值；请相关专业补件后更新。",
                }
                gaps.append(gap_obj)
                sec.setdefault("missing_gaps", []).append(gap_obj)
    return gaps


def extract_docx_verbatim_bundle(
    file_bytes: bytes,
    filename: str = "design_spec.docx",
    default_chapter: str = "ch05",
    min_image_bytes: int = 2048,
) -> Dict[str, Any]:
    """Parse a design-institute .docx preserving prose, complex tables, and embedded drawings verbatim."""
    _validate_office_zip_safe(file_bytes, label=filename)
    with zipfile.ZipFile(io.BytesIO(file_bytes)) as zf:
        if "word/document.xml" not in zf.namelist():
            raise ValueError(f"{filename} 缺少 word/document.xml，不是有效的 DOCX 文档")
        outline_map = _parse_outline_level_map(zf)
        rels_map = _parse_rels_map(zf)
        doc_root = _safe_parse_xml_bytes(zf.read("word/document.xml"), "word/document.xml")
        body = doc_root.find(f"{{{_W_NS}}}body")
        if body is None:
            raise ValueError(f"{filename} 文档体为空")

        media_by_rid: Dict[str, Dict[str, Any]] = {}
        extracted_images: List[Dict[str, Any]] = []
        seen_hashes: Dict[str, Dict[str, Any]] = {}

        def _register_media(rid: str, caption: str, chapter_id: str) -> Optional[Dict[str, Any]]:
            if rid in media_by_rid:
                info = media_by_rid[rid]
                if caption and not info.get("caption"):
                    info["caption"] = caption
                return info
            entry_path = rels_map.get(rid) or ""
            if not entry_path or entry_path not in zf.namelist():
                return None
            ext = Path(entry_path).suffix.lower()
            mime = _ALLOWED_IMG_EXTS.get(ext)
            if not mime:
                return None
            raw = zf.read(entry_path)
            if len(raw) < min_image_bytes:
                return None
            sha = hashlib.sha256(raw).hexdigest()
            if sha in seen_hashes:
                info = seen_hashes[sha]
                media_by_rid[rid] = info
                return info
            w, h = _guess_image_size(raw)
            img_info: Dict[str, Any] = {
                "temp_key": f"img_{sha[:10]}",
                "sha256": sha,
                "orig_name": Path(entry_path).name,
                "ext": ext,
                "mime_type": mime,
                "bytes": raw,
                "size_bytes": len(raw),
                "width": w,
                "height": h,
                "caption": caption,
                "fig_no": "",
                "target_chapter": chapter_id,
                "asset_kind": _guess_asset_kind(caption),
            }
            m_fig = re.match(r"^(附?图\s*\d+(?:[-—.]\d+)?)\s*(.*)$", caption or "")
            if m_fig:
                img_info["fig_no"] = m_fig.group(1).replace(" ", "")
                img_info["caption"] = (m_fig.group(2) or caption).strip(" ：:")
            media_by_rid[rid] = img_info
            seen_hashes[sha] = img_info
            extracted_images.append(img_info)
            return img_info

        sections: List[Dict[str, Any]] = []
        cur_sec: Optional[Dict[str, Any]] = None
        last_para_text = ""
        pending_img_rids: List[Tuple[str, Dict[str, Any]]] = []

        def _ensure_section(title: str, level: int = 2) -> Dict[str, Any]:
            nonlocal cur_sec
            ch_id, pass_id = _route_section(title, default_chapter=default_chapter)
            sec: Dict[str, Any] = {
                "title": title.strip()[:120] or "设计专业说明",
                "level": level,
                "chapter_id": ch_id,
                "pass_id": pass_id,
                "items": [],  # ordered list of ('p'|'tbl'|'img'|'h', payload)
                "tables": [],
                "images": [],
                "table_conflicts": [],
                "missing_gaps": [],
                "plain_parts": [],
            }
            sections.append(sec)
            cur_sec = sec
            return sec

        h_num_re = re.compile(r"^(?:第[一二三四五六七八九十\d]+章\s*|\d+(?:\.\d+){1,3}\s+|[一二三四五六七八九十]+、\s*)(.{1,50})$")

        for child in body:
            lt = _local(child.tag)
            if lt == "p":
                txt = _elem_plain_text(child).strip()
                ppr = child.find(f"./{{{_W_NS}}}pPr")
                style_id = ""
                outline_lvl: Optional[int] = None
                if ppr is not None:
                    ps_el = ppr.find(f"./{{{_W_NS}}}pStyle")
                    if ps_el is not None:
                        style_id = _wattr(ps_el, "val")
                    ol_el = ppr.find(f"./{{{_W_NS}}}outlineLvl")
                    if ol_el is not None and _wattr(ol_el, "val").isdigit():
                        outline_lvl = int(_wattr(ol_el, "val"))
                if outline_lvl is None and style_id in outline_map:
                    outline_lvl = outline_map[style_id]

                img_rids = _extract_img_rids_from_para(child)
                is_fig_cap = bool(txt and _FIG_CAPTION_RE.match(txt) and len(txt) <= 72)

                # Attach caption to immediately preceding pending images
                if is_fig_cap and pending_img_rids:
                    for _rid, img_obj in pending_img_rids:
                        if not img_obj.get("caption"):
                            m_fig = re.match(r"^(附?图\s*\d+(?:[-—.]\d+)?)\s*[:：、\s]*(.*)$", txt)
                            if m_fig:
                                img_obj["fig_no"] = m_fig.group(1).replace(" ", "")
                                img_obj["caption"] = (m_fig.group(2) or txt).strip()
                            else:
                                img_obj["caption"] = txt
                            img_obj["asset_kind"] = _guess_asset_kind(img_obj["caption"])
                    pending_img_rids.clear()

                is_heading = False
                h_level = 2
                if txt and len(txt) <= 68 and not txt.endswith(("。", "；")):
                    if outline_lvl is not None and outline_lvl in {0, 1, 2}:
                        is_heading = True
                        h_level = outline_lvl + 1
                    elif h_num_re.match(txt) and not is_fig_cap and not _TABLE_CAPTION_RE.match(txt):
                        is_heading = True
                        h_level = 1 if txt.startswith("第") else (2 if txt.count(".") <= 1 else 3)

                if is_heading and (cur_sec is None or cur_sec["items"] or cur_sec["tables"]):
                    # Start a new block for L1/L2 (keep L3 inside current L2 if L2 is small)
                    if h_level <= 2 or cur_sec is None or len("".join(cur_sec["plain_parts"])) > 1800:
                        _ensure_section(txt, level=h_level)
                        last_para_text = txt
                        continue
                    else:
                        cur_sec["items"].append(("h", txt))
                        cur_sec["plain_parts"].append(txt)
                        last_para_text = txt
                        continue

                if cur_sec is None and (txt or img_rids):
                    _ensure_section(Path(filename).stem[:40], level=2)

                if cur_sec is not None:
                    if img_rids:
                        cap_guess = txt if is_fig_cap else ""
                        for rid in img_rids:
                            img_obj = _register_media(rid, cap_guess, cur_sec["chapter_id"])
                            if img_obj is not None:
                                cur_sec["images"].append(img_obj["temp_key"])
                                cur_sec["items"].append(("img", img_obj["temp_key"]))
                                if not img_obj.get("caption"):
                                    pending_img_rids.append((rid, img_obj))
                    if txt and not is_fig_cap:
                        pending_img_rids.clear()
                    if txt and not (is_fig_cap and cur_sec["items"] and cur_sec["items"][-1][0] == "img"):
                        cur_sec["items"].append(("p", txt))
                        cur_sec["plain_parts"].append(txt)
                        last_para_text = txt
                    elif txt and is_fig_cap:
                        last_para_text = txt

            elif lt == "tbl":
                pending_img_rids.clear()
                if cur_sec is None:
                    _ensure_section(Path(filename).stem[:40], level=2)
                tbl_caption = ""
                if last_para_text and (
                    _TABLE_CAPTION_RE.match(last_para_text)
                    or ("表" in last_para_text[:6] and len(last_para_text) <= 68)
                ):
                    tbl_caption = last_para_text
                tbl_obj = _render_tbl_to_html(child, caption=tbl_caption)
                if tbl_obj["html"] and cur_sec is not None:
                    # Drop redundant preceding caption paragraph because _render_tbl_to_html emits .verbatim-tbl-caption
                    if tbl_caption and cur_sec["items"] and cur_sec["items"][-1] == ("p", tbl_caption):
                        cur_sec["items"].pop()
                    cur_sec["tables"].append(tbl_obj)
                    cur_sec["items"].append(("tbl", tbl_obj))
                    cur_sec["plain_parts"].append(tbl_obj["plain_text"])

        # Finalize each section's plain_text & html (images use __MEDIA_PLACEHOLDER__<temp_key>__)
        valid_sections: List[Dict[str, Any]] = []
        for idx, sec in enumerate(sections, start=1):
            if not sec["items"] and not sec["tables"] and not sec["images"]:
                continue
            plain_text = "\n".join(sec["plain_parts"]).strip()
            # Refine chapter route with full content
            ch_id, pass_id = _route_section(sec["title"], plain_text, default_chapter=default_chapter)
            sec["chapter_id"] = ch_id
            sec["pass_id"] = pass_id
            sec["plain_text"] = plain_text
            sec["char_count"] = len(plain_text)
            sec["tables_count"] = len(sec["tables"])
            sec["images_count"] = len(sec["images"])
            sec["seq_hint"] = idx
            valid_sections.append(sec)

        # Also update extracted_images' chapter_id based on refined section routing
        temp_to_img = {im["temp_key"]: im for im in extracted_images}
        for sec in valid_sections:
            for tk in sec["images"]:
                if tk in temp_to_img:
                    temp_to_img[tk]["target_chapter"] = sec["chapter_id"]

        # Detect duplicate/conflicting tables & missing test gaps
        table_conflicts = detect_duplicate_or_conflicting_tables(valid_sections)
        missing_gaps = detect_missing_test_gaps(valid_sections)

        # Build HTML per section (with conflict banner + gap note + figure placeholders)
        superseded_hits: List[Dict[str, str]] = []
        for sec in valid_sections:
            parts: List[str] = []
            if sec.get("table_conflicts"):
                seen_cf_keys = set()
                for cf in sec["table_conflicts"]:
                    cf_key = str(cf.get("table_key") or cf.get("caption") or "")
                    if cf_key in seen_cf_keys:
                        continue
                    seen_cf_keys.add(cf_key)
                    diff_lines = "；".join(html_lib.escape(d) for d in (cf.get("differences") or [])[:4])
                    parts.append(
                        f'<div class="table-conflict-banner" data-conflict-key="{html_lib.escape(cf["table_key"])}">'
                        f'<strong>待核实原表冲突：{html_lib.escape(cf["caption"])}（检出 {cf["occurrence_count"]} 份版本）</strong>'
                        + (f"<div>{diff_lines}</div>" if diff_lines else "")
                        + f'<div>{html_lib.escape(cf["resolution_rule"])}</div>'
                        f"</div>"
                    )
            for kind, payload in sec["items"]:
                if kind == "h":
                    parts.append(f"<h4>{html_lib.escape(str(payload))}</h4>")
                elif kind == "p":
                    pt = str(payload)
                    for old_std, new_std, std_name in _KNOWN_SUPERSEDED_STANDARDS:
                        if old_std in pt:
                            superseded_hits.append(
                                {
                                    "chapter_id": sec["chapter_id"],
                                    "section_title": sec["title"],
                                    "old_std": old_std,
                                    "new_std": new_std,
                                    "std_name": std_name,
                                }
                            )
                    parts.append(f"<p>{html_lib.escape(pt)}</p>")
                elif kind == "tbl":
                    parts.append(str(payload["html"]))
                elif kind == "img":
                    parts.append(f"[[MEDIA_SLOT:{payload}]]")
            if sec.get("missing_gaps"):
                gap_items = "".join(
                    f"<li><strong>{html_lib.escape(g['gap_type'])}</strong>：{html_lib.escape(g['excerpt'])}</li>"
                    for g in sec["missing_gaps"][:5]
                )
                parts.append(
                    f'<div class="verbatim-gap-note"><strong>原件未决/待补试验项（严禁编造）：</strong><ul>{gap_items}</ul></div>'
                )
            sec["html_content"] = "\n".join(parts)

        # Deduplicate superseded standard warnings
        dedup_sup: List[Dict[str, str]] = []
        seen_sup: set = set()
        for sh in superseded_hits:
            k = (sh["chapter_id"], sh["old_std"])
            if k not in seen_sup:
                seen_sup.add(k)
                dedup_sup.append(sh)

        return {
            "filename": filename,
            "sections": valid_sections,
            "images": extracted_images,
            "table_conflicts": table_conflicts,
            "missing_gaps": missing_gaps,
            "superseded_standards": dedup_sup,
            "total_chars": sum(s["char_count"] for s in valid_sections),
            "total_tables": sum(s["tables_count"] for s in valid_sections),
            "total_images": len(extracted_images),
        }


def calibrate_verbatim_html_with_slots(
    html_content: str,
    slots_map: Dict[str, Any],
    api_base_prefix: str = "",
    temp_to_asset: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Tuple[str, List[str]]:
    """Replace [[MEDIA_SLOT:...]] placeholders with real <figure> tags and wrap exact known slot values gently.

    Strictly preserves all prose, tables, conflict banners, and gap notes without rewriting.
    """
    out = html_content or ""
    if temp_to_asset:
        for temp_key, asset in temp_to_asset.items():
            aid = str(asset.get("id") or "")
            if not aid:
                continue
            cap = str(asset.get("caption") or asset.get("fig_no") or "工程附图")
            fig_no = str(asset.get("fig_no") or "")
            label = f"{fig_no} {cap}".strip() if (fig_no and fig_no not in cap) else cap
            src_url = f"{api_base_prefix}/media/{aid}/raw"
            fig_html = (
                f'<figure class="report-figure" data-asset-id="{html_lib.escape(aid)}" data-fig-no="{html_lib.escape(fig_no)}">'
                f'<img src="{html_lib.escape(src_url)}" alt="{html_lib.escape(label)}" />'
                f"<figcaption>{html_lib.escape(label)}</figcaption>"
                f"</figure>"
            )
            out = out.replace(f"[[MEDIA_SLOT:{temp_key}]]", fig_html)

    # Remove any unresolved placeholder tokens cleanly
    out = re.sub(r"\[\[MEDIA_SLOT:[^\]]+\]\]", "", out)

    # Light-touch slot-chip binding ONLY outside tags & outside conflict banners
    matched_keys: List[str] = []
    bind_specs: List[Tuple[str, str, str, str]] = []  # (key, num_str, unit_re_alt, display_text)
    for k, raw in (slots_map or {}).items():
        if isinstance(raw, dict):
            val = raw.get("value")
            unit = str(raw.get("unit") or "").strip()
            status = str(raw.get("status") or "")
        else:
            val, unit, status = raw, "", "confirmed"
        if val is None or status == "missing" or not unit:
            continue
        if isinstance(val, (int, float)) and abs(float(val)) >= 10:
            v_int = str(int(round(float(val)))) if abs(float(val) - round(float(val))) < 1e-6 else f"{float(val):.2f}"
            v_comma = f"{int(round(float(val))):,}" if abs(float(val) - round(float(val))) < 1e-6 else f"{float(val):,.2f}"
            unit_alts = [re.escape(unit)]
            if unit in {"m²", "㎡"}:
                unit_alts.extend(["m²", "m2", "㎡", "平方米"])
            elif unit == "班":
                unit_alts.extend(["个班", "班"])
            unit_alt_re = "(?:" + "|".join(dict.fromkeys(unit_alts)) + ")"
            for disp_num in dict.fromkeys([v_comma, v_int]):
                bind_specs.append((k, disp_num, unit_alt_re, f"{v_comma} {unit}"))

    bind_specs.sort(key=lambda x: len(x[1]), reverse=True)
    if bind_specs:
        segments = re.split(r"(<[^>]+>)", out)
        in_protected = 0
        for idx, seg in enumerate(segments):
            if not seg:
                continue
            if seg.startswith("<"):
                low = seg.lower()
                if "slot-chip" in low or "table-conflict-banner" in low or "verbatim-gap-note" in low or low.startswith("<figcaption"):
                    in_protected += 1
                elif low.startswith(("</span", "</div", "</figcaption")) and in_protected > 0:
                    in_protected -= 1
                continue
            if in_protected > 0:
                continue
            updated = seg
            seen_k_in_seg: set = set()
            for k, disp_num, unit_alt_re, disp in bind_specs:
                if k in seen_k_in_seg:
                    continue
                pat = re.compile(rf"(?<!\d){re.escape(disp_num)}\s*{unit_alt_re}(?!\d)")
                if pat.search(updated):
                    chip = f'<span class="slot-chip" data-slot-key="{html_lib.escape(k)}">{html_lib.escape(disp)}</span>'
                    updated, cnt = pat.subn(chip, updated, count=1)
                    if cnt > 0:
                        matched_keys.append(k)
                        seen_k_in_seg.add(k)
            segments[idx] = updated
        out = "".join(segments)

    return out, list(dict.fromkeys(matched_keys))

"""External Word (.docx) full roundtrip diff & apply engine (anti-WPS XML-strip resilient).

Supports:
- Track A: native OOXML tracked changes (<w:ins>, <w:del>) & word/comments.xml comments
- Track B: WPS-safe heading/section-number exact alignment + difflib.SequenceMatcher (>=0.45) fallback
- Three categorized change streams:
  1. text_edits[]    -> word-level red/green diff; apply locks unlocked blocks & attaches suggestions for locked blocks
  2. numeric_drifts[] -> table & prose numeric diffs -> live dag_engine.simulate_change() blast_radius
  3. word_comments[]  -> idempotent insert into requirements (source_type='docx_comment') + sync block_discussions
"""
from __future__ import annotations

import difflib
import html as html_lib
import io
import re
import zipfile
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple
from xml.etree import ElementTree as ET

from . import calc as calc_mod
from . import dag_engine
from . import doc_parser
from .db import VersionConflictError, WorkbenchDB, make_id, utc_now

_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_W = f"{{{_W_NS}}}"
_CP_NS = "http://schemas.openxmlformats.org/package/2006/metadata/core-properties"
_CP = f"{{{_CP_NS}}}"

_CHAPTER_HEADING_RE = re.compile(r"^\s*(?:第[一二三四五六七八九十百0-9]+章|附表[一二三四五六七八九十0-9]+)\b")
_SECTION_NO_RE = re.compile(r"^\s*(\d+(?:\.\d+)+)\s*(.*)$")
_EXPORT_ID_HINT_RE = re.compile(r"w1212_export_id=([A-Za-z0-9_-]+)")
_NUM_RE = re.compile(r"[-+]?\d{1,3}(?:,\d{3})+(?:\.\d+)?|[-+]?\d+(?:\.\d+)?")

_BLOCKER_COMMENT_RE = re.compile(r"(?:必须|严禁|一票否决|阻断|重大|超标|废止|错误|务必要|红线|硬伤)")
_HIGH_COMMENT_RE = re.compile(r"(?:建议修改|补充|重新测算|核对|核实|调整|完善|更新)")

# Common Chinese label aliases -> canonical slot_key for table & prose numeric drift detection
_METRIC_LABEL_ALIASES: Dict[str, str] = {
    "估算总投资": "total_investment",
    "项目总投资": "total_investment",
    "总投资": "total_investment",
    "工程费用": "eng_cost",
    "建安工程费": "eng_cost",
    "建安工程费用": "eng_cost",
    "建筑安装工程费": "eng_cost",
    "工程建设其他费": "other_cost",
    "工程建设其他费用": "other_cost",
    "其他费用": "other_cost",
    "基本预备费": "contingency_cost",
    "预备费": "contingency_cost",
    "市政配套费": "infra_cost",
    "室外及市政配套费": "infra_cost",
    "大型医疗设备购置费": "medical_equip_cost",
    "新能源投资": "renewable_energy_cost",
    "新能源建设投资": "renewable_energy_cost",
    "新能源专项投资": "renewable_energy_cost",
    "新能源补助": "renewable_subsidy",
    "新能源市级补助": "renewable_subsidy",
    "总建筑面积": "total_area",
    "地上建筑面积": "above_ground_area",
    "地下建筑面积": "underground_area",
    "总用地面积": "site_area",
    "建设用地面积": "site_area",
    "规划用地面积": "site_area",
    "用地面积": "site_area",
    "园区总用地面积": "site_area_mu",
    "人防面积": "civil_defense_area",
    "配建人防面积": "civil_defense_area",
    "人防工程面积": "civil_defense_area",
    "办学规模": "class_count",
    "教学班数": "class_count",
    "班数": "class_count",
    "每班人数": "students_per_class",
    "在校生人数": "total_students",
    "在校生总人数": "total_students",
    "学生总数": "total_students",
    "规划总床位": "bed_count",
    "规划床位数": "bed_count",
    "总床位数": "bed_count",
    "床位数": "bed_count",
    "日门急诊量": "outpatient_daily",
    "容积率": "far",
    "建筑密度": "building_density",
    "绿地率": "green_rate",
    "建设工期": "duration_months",
    "拟申请专项债": "special_bond_amount",
    "专项债金额": "special_bond_amount",
    "暖通冷热负荷": "hvac_load_kw",
    "机动车车位": "parking_spaces",
    "教职工编制": "staff_count",
}


def _strip_html(raw: str) -> str:
    txt = re.sub(r"<[^>]+>", " ", raw or "")
    txt = html_lib.unescape(txt)
    return re.sub(r"\s+", " ", txt).strip()


def _norm_heading(text: str) -> str:
    s = re.sub(r"\[人工定稿锁定\]", "", text or "")
    s = re.sub(r"（(?:待补[^）]*留白|人工润色锁定|待提资与生成|骨架留白)）", "", s)
    s = re.sub(r"[\s:：\-—·、，,。()（）\[\]【】]+", "", s)
    return s.lower().strip()


def _norm_compare_text(text: str) -> str:
    s = html_lib.unescape(text or "")
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _extract_section_no(text: str) -> str:
    m = _SECTION_NO_RE.match(text or "")
    return m.group(1) if m else ""


def _tokenize_zh_en(text: str) -> List[str]:
    """Tokenize Chinese text into numbers, ASCII words, and single CJK chars for crisp word-level diff."""
    return re.findall(r"\d+(?:[,\.]\d+)*|[A-Za-z0-9_/-]+|[\u4e00-\u9fff]|[^\s]", text or "")


def _build_word_diff_html(old_text: str, new_text: str) -> str:
    """Build compact red/green inline diff HTML comparing old_text -> new_text."""
    a = _tokenize_zh_en(old_text)
    b = _tokenize_zh_en(new_text)
    sm = difflib.SequenceMatcher(None, a, b)
    chunks: List[str] = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            chunks.append(html_lib.escape("".join(a[i1:i2])))
        elif tag == "delete":
            seg = "".join(a[i1:i2])
            if seg:
                chunks.append(f'<del class="rt-del">{html_lib.escape(seg)}</del>')
        elif tag == "insert":
            seg = "".join(b[j1:j2])
            if seg:
                chunks.append(f'<ins class="rt-ins">{html_lib.escape(seg)}</ins>')
        elif tag == "replace":
            old_seg = "".join(a[i1:i2])
            new_seg = "".join(b[j1:j2])
            if old_seg:
                chunks.append(f'<del class="rt-del">{html_lib.escape(old_seg)}</del>')
            if new_seg:
                chunks.append(f'<ins class="rt-ins">{html_lib.escape(new_seg)}</ins>')
    return "".join(chunks)


def _plain_text_to_block_html(text: str, title: str = "") -> str:
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    if not lines:
        return "<p></p>"
    return "".join(f"<p>{html_lib.escape(ln)}</p>" for ln in lines)


def _para_style_val(p_elem: ET.Element) -> str:
    ppr = p_elem.find(f"{_W}pPr")
    if ppr is None:
        return ""
    ps = ppr.find(f"{_W}pStyle")
    if ps is None:
        return ""
    return str(ps.attrib.get(f"{_W}val") or ps.attrib.get("val") or "").strip()


def _extract_paragraph_with_revisions(p_elem: ET.Element) -> Dict[str, Any]:
    """Extract final accepted paragraph text PLUS any native OOXML <w:ins> and <w:del> revisions."""
    accepted_parts: List[str] = []
    ins_items: List[Dict[str, str]] = []
    del_items: List[Dict[str, str]] = []

    def _walk(node: ET.Element, in_del: bool = False) -> None:
        tag = node.tag
        if tag == f"{_W}ins":
            author = str(node.attrib.get(f"{_W}author") or node.attrib.get("author") or "").strip()
            date = str(node.attrib.get(f"{_W}date") or node.attrib.get("date") or "").strip()
            ins_txt = "".join(t.text or "" for t in node.iter(f"{_W}t"))
            if ins_txt:
                ins_items.append({"author": author, "date": date, "text": ins_txt})
                if not in_del:
                    accepted_parts.append(ins_txt)
            return
        if tag == f"{_W}del":
            author = str(node.attrib.get(f"{_W}author") or node.attrib.get("author") or "").strip()
            date = str(node.attrib.get(f"{_W}date") or node.attrib.get("date") or "").strip()
            del_txt = "".join(t.text or "" for t in node.iter(f"{_W}delText"))
            if not del_txt:
                del_txt = "".join(t.text or "" for t in node.iter(f"{_W}t"))
            if del_txt:
                del_items.append({"author": author, "date": date, "text": del_txt})
            return
        if tag == f"{_W}t" and not in_del:
            if node.text:
                accepted_parts.append(node.text)
            return
        if tag == f"{_W}tab" and not in_del:
            accepted_parts.append(" ")
            return
        if tag == f"{_W}br" and not in_del:
            accepted_parts.append("\n")
            return
        for child in node:
            _walk(child, in_del=in_del)

    _walk(p_elem, in_del=False)
    text = re.sub(r"[ \t\r\f\v]+", " ", "".join(accepted_parts)).strip()
    return {
        "text": text,
        "style": _para_style_val(p_elem),
        "ins": ins_items,
        "del": del_items,
    }


def _extract_cell_text(tc_elem: ET.Element) -> str:
    paras = []
    for p in tc_elem.findall(f"{_W}p"):
        info = _extract_paragraph_with_revisions(p)
        if info["text"]:
            paras.append(info["text"])
    return " ".join(paras).strip()


def _parse_docx_structure(docx_bytes: bytes) -> Dict[str, Any]:
    """Parse word/document.xml & docProps/core.xml via hardened XML parser."""
    if not docx_bytes:
        raise ValueError("无法解析空 Word 文档（0 字节），请上传有效的 .docx 文件。")
    doc_parser._validate_office_zip_safe(docx_bytes, label="修订版 Word 文档")
    try:
        zf = zipfile.ZipFile(io.BytesIO(docx_bytes))
    except (zipfile.BadZipFile, OSError) as exc:
        raise ValueError(f"无法解析损坏或非标准 OOXML 格式的 Word 文档：{exc}") from exc

    export_id_hint = ""
    sections: List[Dict[str, Any]] = []
    tables: List[Dict[str, Any]] = []
    all_revisions_count = 0

    with zf:
        names = set(zf.namelist())
        if "word/document.xml" not in names:
            raise ValueError("上传文件缺少 word/document.xml，不是有效的 Word (.docx) 文档。")

        if "docProps/core.xml" in names:
            try:
                core_root = doc_parser._safe_parse_xml_bytes(zf.read("docProps/core.xml"), label="docProps/core.xml")
                for kw_el in core_root.iter():
                    if kw_el.tag.endswith("keywords") and kw_el.text:
                        m_eid = _EXPORT_ID_HINT_RE.search(kw_el.text)
                        if m_eid:
                            export_id_hint = m_eid.group(1)
                            break
            except Exception:
                pass

        doc_root = doc_parser._safe_parse_xml_bytes(zf.read("word/document.xml"), label="word/document.xml")
        body = doc_root.find(f"{_W}body")
        if body is None:
            raise ValueError("Word 文档缺少正文节点 (w:body)。")

        current_chapter = ""
        current_section: Optional[Dict[str, Any]] = None
        in_appendix = False
        table_idx = 0

        for child in body:
            if child.tag == f"{_W}p":
                pinfo = _extract_paragraph_with_revisions(child)
                txt = pinfo["text"]
                style_l = pinfo["style"].lower()
                if not txt:
                    continue
                if pinfo["ins"] or pinfo["del"]:
                    all_revisions_count += len(pinfo["ins"]) + len(pinfo["del"])

                is_h1 = (
                    style_l in {"heading1", "heading 1", "1", "标题 1", "标题1"}
                    or bool(_CHAPTER_HEADING_RE.match(txt))
                )
                is_h2 = (
                    style_l in {"heading2", "heading 2", "heading3", "heading 3", "2", "3", "标题 2", "标题2", "标题 3", "标题3"}
                    or (bool(_SECTION_NO_RE.match(txt)) and len(txt) <= 65 and "。" not in txt and "：" not in txt[:35] and ":" not in txt[:35])
                )

                if is_h1:
                    if txt.startswith("附表"):
                        in_appendix = True
                    else:
                        in_appendix = False
                    current_chapter = txt[:100]
                    current_section = None
                    continue

                if is_h2 and not in_appendix:
                    sec_no = _extract_section_no(txt)
                    current_section = {
                        "chapter_hint": current_chapter,
                        "heading": txt,
                        "section_no": sec_no,
                        "paragraphs": [],
                        "ins": list(pinfo["ins"]),
                        "del": list(pinfo["del"]),
                    }
                    sections.append(current_section)
                    continue

                if current_section is not None and not in_appendix:
                    # Skip table captions / figure captions from prose body matching
                    if re.match(r"^(?:表|图)\s*\d+[-—]\d+", txt):
                        continue
                    # Skip internal review callout banner
                    if txt.startswith("【内部校审留白提示】") or txt.startswith("【资料待补提醒】"):
                        continue
                    current_section["paragraphs"].append(txt)
                    if pinfo["ins"]:
                        current_section["ins"].extend(pinfo["ins"])
                    if pinfo["del"]:
                        current_section["del"].extend(pinfo["del"])

            elif child.tag == f"{_W}tbl":
                rows: List[List[str]] = []
                for tr in child.findall(f"{_W}tr"):
                    row_cells = [_extract_cell_text(tc) for tc in tr.findall(f"{_W}tc")]
                    if any(row_cells):
                        rows.append(row_cells)
                if not rows:
                    continue
                table_idx += 1
                tables.append(
                    {
                        "index": table_idx,
                        "chapter_hint": current_chapter,
                        "section_hint": current_section["heading"] if current_section else "",
                        "headers": rows[0],
                        "rows": rows[1:] if len(rows) > 1 else [],
                    }
                )

    for sec in sections:
        sec["text"] = "\n".join(sec["paragraphs"]).strip()

    return {
        "export_id_hint": export_id_hint,
        "sections": sections,
        "tables": tables,
        "revisions_count": all_revisions_count,
    }


def _build_live_fallback_snapshot(db: WorkbenchDB, project_id: str) -> Dict[str, Any]:
    """Build an in-memory baseline snapshot from current live DB state when no export_snapshot exists."""
    proj = db.get_project(project_id) or {}
    pack_id = str(proj.get("pack_id") or "edu-school")
    blocks = db.get_all_blocks(project_id)
    slots = db.list_slots(project_id)
    slots_map = {s["slot_key"]: s for s in slots}
    refs = db.list_refs(project_id, adopted_only=True)

    snap_blocks: List[Dict[str, Any]] = []
    for blk in blocks:
        title = str(blk.get("title") or "")
        rendered_html, _ = calc_mod.render_slot_chips_in_html(blk.get("html_content") or "", slots_map)
        plain = _strip_html(rendered_html)
        snap_blocks.append(
            {
                "block_id": str(blk["id"]),
                "chapter_id": str(blk["chapter_id"]),
                "title": title,
                "heading": title,
                "section_no": _extract_section_no(title),
                "locked": bool(blk.get("locked")),
                "version": int(blk.get("version") or 1),
                "text": plain,
                "slot_keys": list(blk.get("slot_keys") or []),
            }
        )

    vitals = calc_mod.compute_vitals(slots, pack_id=pack_id)
    std_tables = calc_mod.build_standard_tables(slots, vitals=vitals, refs=refs, pack_id=pack_id)
    snap_tables = [
        {
            "table_id": str(st.get("id") or f"sched_{idx}"),
            "chapter_id": str(st.get("chapter_id") or ""),
            "title": str(st.get("title") or ""),
            "headers": list(st.get("headers") or st.get("columns") or []),
            "rows": [list(r) for r in (st.get("rows") or [])],
            "slot_refs": list(st.get("slot_refs") or []),
        }
        for idx, st in enumerate(std_tables)
    ]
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
    return {
        "export_id": "live_fallback",
        "export_mode": "live",
        "filename": "",
        "blocks": snap_blocks,
        "tables": snap_tables,
        "slots_digest": slots_digest,
    }


def _resolve_snapshot(
    db: WorkbenchDB,
    project_id: str,
    explicit_export_id: Optional[str],
    doc_export_id_hint: str,
) -> Tuple[Dict[str, Any], str]:
    if explicit_export_id:
        snap = db.get_export_snapshot(project_id, explicit_export_id)
        if snap:
            return snap, "explicit_export_id"
    if doc_export_id_hint:
        snap = db.get_export_snapshot(project_id, doc_export_id_hint)
        if snap:
            return snap, "docx_core_properties"
    latest = db.get_latest_export_snapshot(project_id)
    if latest:
        return latest, "latest_export_snapshot"
    return _build_live_fallback_snapshot(db, project_id), "live_db_fallback"


def _align_sections_to_blocks(
    snap_blocks: List[Dict[str, Any]],
    doc_sections: List[Dict[str, Any]],
) -> List[Tuple[Dict[str, Any], Dict[str, Any], str, float]]:
    """Two-stage alignment (Track B): exact heading/section_no first, SequenceMatcher >= 0.45 fallback."""
    matched: List[Tuple[Dict[str, Any], Dict[str, Any], str, float]] = []
    used_block_ids: Set[str] = set()
    used_sec_idxs: Set[int] = set()

    # Pass 1A: exact normalized heading match
    by_norm_heading: Dict[str, List[Dict[str, Any]]] = {}
    by_sec_no: Dict[str, List[Dict[str, Any]]] = {}
    for sb in snap_blocks:
        nh = _norm_heading(sb.get("heading") or sb.get("title") or "")
        if nh:
            by_norm_heading.setdefault(nh, []).append(sb)
        sno = str(sb.get("section_no") or _extract_section_no(sb.get("heading") or sb.get("title") or ""))
        if sno:
            by_sec_no.setdefault(sno, []).append(sb)

    for idx, sec in enumerate(doc_sections):
        nh = _norm_heading(sec.get("heading") or "")
        cands = [b for b in by_norm_heading.get(nh, []) if b["block_id"] not in used_block_ids]
        if cands:
            chosen = cands[0]
            used_block_ids.add(chosen["block_id"])
            used_sec_idxs.add(idx)
            matched.append((chosen, sec, "heading_exact", 1.0))
            continue

        sno = str(sec.get("section_no") or "")
        if sno:
            cands2 = [b for b in by_sec_no.get(sno, []) if b["block_id"] not in used_block_ids]
            if cands2:
                chosen = cands2[0]
                used_block_ids.add(chosen["block_id"])
                used_sec_idxs.add(idx)
                matched.append((chosen, sec, "section_no", 0.95))

    # Pass 2: difflib.SequenceMatcher >= 0.45 semantic fallback for remaining blocks/sections
    rem_blocks = [b for b in snap_blocks if b["block_id"] not in used_block_ids]
    rem_secs = [(idx, sec) for idx, sec in enumerate(doc_sections) if idx not in used_sec_idxs]

    scored_pairs: List[Tuple[float, Dict[str, Any], int, Dict[str, Any]]] = []
    for sb in rem_blocks:
        sb_txt = _norm_compare_text(sb.get("text") or "")
        sb_head = _norm_heading(sb.get("heading") or sb.get("title") or "")
        for idx, sec in rem_secs:
            sec_txt = _norm_compare_text(sec.get("text") or "")
            sec_head = _norm_heading(sec.get("heading") or "")
            text_sim = difflib.SequenceMatcher(None, sb_txt[:1200], sec_txt[:1200]).ratio() if (sb_txt and sec_txt) else 0.0
            head_sim = difflib.SequenceMatcher(None, sb_head, sec_head).ratio() if (sb_head and sec_head) else 0.0
            score = max(text_sim, head_sim * 0.92 if head_sim >= 0.65 else 0.0)
            if score >= 0.45:
                scored_pairs.append((score, sb, idx, sec))

    scored_pairs.sort(key=lambda x: x[0], reverse=True)
    for score, sb, idx, sec in scored_pairs:
        if sb["block_id"] in used_block_ids or idx in used_sec_idxs:
            continue
        used_block_ids.add(sb["block_id"])
        used_sec_idxs.add(idx)
        matched.append((sb, sec, "fuzzy_sequence", round(score, 3)))

    return matched


def _parse_first_number(raw: Any) -> Optional[float]:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        return float(raw)
    s = str(raw).strip()
    if not s or "待补" in s or s in {"—", "-", "N/A", "无"}:
        return None
    m = _NUM_RE.search(s)
    if not m:
        return None
    try:
        return float(m.group(0).replace(",", ""))
    except ValueError:
        return None


def _build_label_to_slot_map(
    slots_map: Dict[str, Dict[str, Any]],
    slots_digest: Dict[str, Dict[str, Any]],
) -> Dict[str, str]:
    mapping: Dict[str, str] = {}
    for alias, sk in _METRIC_LABEL_ALIASES.items():
        if sk in slots_map or sk in slots_digest:
            mapping[_norm_heading(alias)] = sk
    for sk, info in slots_digest.items():
        lbl = _norm_heading(str(info.get("label") or ""))
        if lbl:
            mapping[lbl] = sk
    for sk, s in slots_map.items():
        lbl = _norm_heading(str(s.get("label") or ""))
        if lbl:
            mapping[lbl] = sk
    return mapping


def _match_label_to_slot_key(
    label_text: str,
    label_map: Dict[str, str],
) -> Optional[str]:
    norm = _norm_heading(label_text)
    if not norm:
        return None
    if norm in label_map:
        return label_map[norm]
    # Substring match preferring longest known label
    best_sk: Optional[str] = None
    best_len = 0
    for k_norm, sk in label_map.items():
        if len(k_norm) >= 3 and (k_norm in norm or norm in k_norm):
            if len(k_norm) > best_len:
                best_len = len(k_norm)
                best_sk = sk
    return best_sk


def _detect_numeric_drifts(
    doc_tables: List[Dict[str, Any]],
    snap_tables: List[Dict[str, Any]],
    text_edits: List[Dict[str, Any]],
    slots_map: Dict[str, Dict[str, Any]],
    slots_digest: Dict[str, Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Detect numeric changes across returned Word tables & edited prose vs snapshot/live slot values."""
    label_map = _build_label_to_slot_map(slots_map, slots_digest)
    drifts_by_key: Dict[str, Dict[str, Any]] = {}

    def _maybe_record(
        slot_key: str,
        new_val: float,
        source_kind: str,
        location: str,
        raw_text: str,
    ) -> None:
        slot_live = slots_map.get(slot_key)
        slot_snap = slots_digest.get(slot_key)
        if not slot_live and not slot_snap:
            return
        baseline_raw = slot_snap.get("value") if slot_snap and slot_snap.get("value") is not None else (
            slot_live.get("value") if slot_live else None
        )
        old_val = _parse_first_number(baseline_raw)
        if old_val is None:
            return
        # Handle percentage decimal ratio storage (e.g. reserve_rate=0.05 displayed as 5%)
        unit = calc_mod.clean_unit((slot_live or slot_snap or {}).get("unit"))
        eff_new = new_val
        if unit == "%" and not slot_key.endswith("_pct") and 0 < abs(old_val) < 1 and abs(new_val) >= 1:
            eff_new = new_val / 100.0
        if abs(eff_new - old_val) <= max(1e-4, abs(old_val) * 1e-6):
            return
        # Table drifts override prose drifts for the same slot_key
        existing = drifts_by_key.get(slot_key)
        if existing and existing["source_kind"] == "table" and source_kind != "table":
            return
        is_derived = bool((slot_live or {}).get("formula")) or (slot_live or {}).get("status") == "derived"
        drifts_by_key[slot_key] = {
            "id": make_id("drift"),
            "slot_key": slot_key,
            "label": str((slot_live or slot_snap or {}).get("label") or slot_key),
            "unit": unit,
            "old_value": old_val,
            "old_val": old_val,
            "new_value": round(eff_new, 4) if isinstance(eff_new, float) else eff_new,
            "new_val": round(eff_new, 4) if isinstance(eff_new, float) else eff_new,
            "delta": round(eff_new - old_val, 4),
            "source_kind": source_kind,
            "location": location,
            "source_location": location,
            "table_title": location if source_kind == "table" else "",
            "raw_text": raw_text[:160],
            "is_derived": is_derived,
            "current_version": int((slot_live or {}).get("version") or 1),
        }

    # 1. Inspect every extracted Word table
    for tbl in doc_tables:
        headers = [str(h or "").strip() for h in (tbl.get("headers") or [])]
        rows = tbl.get("rows") or []
        if not headers or not rows:
            continue
        # Skip sensitivity table (intentional ±10% hypotheticals!) and file/reference tables
        header_joined = " ".join(headers)
        if any(skip_kw in header_joined for skip_kw in ("敏感因素", "变动幅度", "标准/文号", "分类目录", "文件名称", "核验页码")):
            continue

        # Identify label column and value column(s)
        label_col = 0
        value_cols: List[int] = []
        for idx, h in enumerate(headers):
            if any(k in h for k in ("指标", "费用", "项目名称", "工程或费用", "项目要素", "科目", "名称")):
                label_col = idx
            if any(k in h for k in ("当前值", "数值", "金额", "估算", "合计", "唯一口径", "规模", "面积", "投资", "指标值")):
                value_cols.append(idx)
        if not value_cols:
            # Default: check column 1..min(3, len-1)
            value_cols = [i for i in range(1, min(len(headers), 4)) if i != label_col]

        tbl_loc = tbl.get("chapter_hint") or tbl.get("section_hint") or f"表 #{tbl.get('index', 1)}"
        is_cover = "项目要素" in header_joined and "当前生效唯一口径" in header_joined

        for row in rows:
            if label_col >= len(row):
                continue
            row_label = str(row[label_col] or "").strip()
            if not row_label:
                continue
            sk = _match_label_to_slot_key(row_label, label_map)
            if not sk:
                # Sometimes col 1 has the label when col 0 is 序号 / 分组
                if len(row) > 1:
                    alt_label = str(row[1] or "").strip()
                    sk = _match_label_to_slot_key(alt_label, label_map)
                    if sk:
                        row_label = alt_label
            if not sk:
                continue
            # For cover table, skip multi-number compound rows like "总建筑面积: 27428 m²（地上...）" unless simple
            for vc in value_cols:
                if vc >= len(row):
                    continue
                cell_txt = str(row[vc] or "").strip()
                if not cell_txt:
                    continue
                if is_cover and ("/" in cell_txt or "（" in cell_txt):
                    # Extract leading number for simple single-slot match only if clean
                    val_num = _parse_first_number(cell_txt.split("（")[0].split("/")[0])
                else:
                    val_num = _parse_first_number(cell_txt)
                if val_num is not None:
                    _maybe_record(sk, val_num, "table", f"{tbl_loc} · {row_label}", cell_txt)
                    break

    # 2. Inspect edited prose blocks for inline metric changes
    metric_label_pat = "|".join(re.escape(k) for k in sorted(_METRIC_LABEL_ALIASES.keys(), key=len, reverse=True))
    prose_metric_re = re.compile(
        rf"({metric_label_pat})\s*(?:约|为|达|共计|约合|拟设|拟配|调增至|调减至|调整为|改为|:|：)?\s*([-+]?\d{{1,3}}(?:,\d{{3}})*(?:\.\d+)?|[-+]?\d+(?:\.\d+)?)"
    )
    for edit in text_edits:
        old_t = edit.get("old_text") or ""
        new_t = edit.get("new_text") or ""
        old_vals: Dict[str, float] = {}
        for m in prose_metric_re.finditer(old_t):
            sk = _METRIC_LABEL_ALIASES.get(m.group(1))
            v = _parse_first_number(m.group(2))
            if sk and v is not None:
                old_vals[sk] = v
        for m in prose_metric_re.finditer(new_t):
            sk = _METRIC_LABEL_ALIASES.get(m.group(1))
            v = _parse_first_number(m.group(2))
            if not sk or v is None:
                continue
            if sk in old_vals and abs(old_vals[sk] - v) <= 1e-6:
                continue
            _maybe_record(
                sk,
                v,
                "prose",
                f"{edit.get('chapter_id', '')} · {edit.get('title', '')}",
                m.group(0),
            )

    # Sort deterministic: input/editable slots first, then derived
    drifts = list(drifts_by_key.values())
    drifts.sort(key=lambda d: (1 if d["is_derived"] else 0, d["slot_key"]))
    return drifts


def _map_comments_to_blocks(
    raw_comments: List[Dict[str, Any]],
    blocks: List[Dict[str, Any]],
    filename: str,
) -> List[Dict[str, Any]]:
    """Align extracted Word comments to project chapters & blocks and infer priority."""
    by_sec_no: Dict[str, Dict[str, Any]] = {}
    by_norm_title: Dict[str, Dict[str, Any]] = {}
    for b in blocks:
        sno = _extract_section_no(b.get("title") or "")
        if sno:
            by_sec_no[sno] = b
        nt = _norm_heading(b.get("title") or "")
        if nt:
            by_norm_title[nt] = b

    mapped: List[Dict[str, Any]] = []
    for c in raw_comments:
        sec_hint = str(c.get("section_hint") or "").strip()
        ch_hint = str(c.get("chapter_hint") or "").strip()
        anchor = str(c.get("anchor_text") or "").strip()
        ctext = str(c.get("comment_text") or "").strip()
        if not ctext:
            continue

        matched_blk: Optional[Dict[str, Any]] = None
        # 1. Exact section number or heading match
        sno = _extract_section_no(sec_hint)
        if sno and sno in by_sec_no:
            matched_blk = by_sec_no[sno]
        if matched_blk is None and sec_hint:
            ns = _norm_heading(sec_hint)
            if ns in by_norm_title:
                matched_blk = by_norm_title[ns]
        # 2. Anchor text substring or fuzzy match against block prose
        if matched_blk is None and anchor:
            anchor_short = anchor[:40]
            for b in blocks:
                plain = _strip_html(b.get("html_content") or "")
                if anchor_short and anchor_short in plain:
                    matched_blk = b
                    break
        if matched_blk is None and anchor:
            best_score = 0.0
            for b in blocks:
                plain = _strip_html(b.get("html_content") or "")
                sc = difflib.SequenceMatcher(None, anchor[:200], plain[:800]).ratio() if plain else 0.0
                if sc > best_score:
                    best_score = sc
                    if sc >= 0.25:
                        matched_blk = b
        # 3. Chapter hint fallback -> first block in matching chapter
        chapter_id = str(matched_blk["chapter_id"]) if matched_blk else ""
        if not chapter_id and ch_hint:
            m_ch = re.search(r"第([0-9一二三四五六七八九十]+)章", ch_hint)
            if m_ch:
                cn_map = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
                raw_n = m_ch.group(1)
                num = int(raw_n) if raw_n.isdigit() else cn_map.get(raw_n, 0)
                if 1 <= num <= 10:
                    chapter_id = f"ch{num:02d}"
                    matched_blk = next((b for b in blocks if b["chapter_id"] == chapter_id), None)

        priority = "normal"
        if _BLOCKER_COMMENT_RE.search(ctext):
            priority = "blocker"
        elif _HIGH_COMMENT_RE.search(ctext):
            priority = "high"

        mapped.append(
            {
                "id": make_id("wc"),
                "comment_id": str(c.get("comment_id") or ""),
                "author": str(c.get("author") or "审校专家"),
                "date": str(c.get("date") or ""),
                "comment_text": ctext,
                "anchor_text": anchor,
                "chapter_id": chapter_id,
                "block_id": str(matched_blk["id"]) if matched_blk else "",
                "block_title": str(matched_blk.get("title") or "") if matched_blk else sec_hint,
                "priority": priority,
                "source_ref": f"{filename}#comment-{c.get('comment_id') or ''}",
            }
        )
    return mapped


def compute_roundtrip_diff(
    db: WorkbenchDB,
    project_id: str,
    docx_bytes: bytes,
    filename: str = "revised.docx",
    export_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Compare an externally edited Word (.docx) against export snapshot (anti-WPS resilient).

    Returns categorized text_edits[], numeric_drifts[] + live blast_radius, and word_comments[].
    """
    proj = db.get_project(project_id)
    if not proj:
        raise KeyError(f"Project not found: {project_id}")

    parsed = _parse_docx_structure(docx_bytes)
    raw_comments = doc_parser.extract_docx_comments(docx_bytes)
    snapshot, snap_source = _resolve_snapshot(
        db,
        project_id,
        explicit_export_id=export_id,
        doc_export_id_hint=parsed["export_id_hint"],
    )

    live_blocks = db.get_all_blocks(project_id)
    live_blocks_map = {str(b["id"]): b for b in live_blocks}
    slots = db.list_slots(project_id)
    slots_map = {str(s["slot_key"]): s for s in slots}
    slots_digest = snapshot.get("slots_digest") or {}

    aligned = _align_sections_to_blocks(snapshot.get("blocks") or [], parsed["sections"])

    text_edits: List[Dict[str, Any]] = []
    for sb, sec, match_method, confidence in aligned:
        bid = str(sb["block_id"])
        live_blk = live_blocks_map.get(bid)
        old_text = _norm_compare_text(sb.get("text") or "")
        new_text = _norm_compare_text(sec.get("text") or "")
        has_revs = bool(sec.get("ins") or sec.get("del"))
        if new_text == old_text and not has_revs:
            continue
        is_locked = bool(live_blk.get("locked")) if live_blk else bool(sb.get("locked"))
        diff_html = _build_word_diff_html(old_text, new_text)
        proposed_html = _plain_text_to_block_html(sec.get("text") or new_text, title=str(sb.get("title") or ""))
        text_edits.append(
            {
                "id": make_id("tedit"),
                "block_id": bid,
                "chapter_id": str((live_blk or sb).get("chapter_id") or ""),
                "title": str((live_blk or sb).get("title") or sb.get("heading") or bid),
                "heading": str(sec.get("heading") or sb.get("heading") or ""),
                "track": "track_a_revisions" if has_revs else "track_b_semantic",
                "match_method": match_method,
                "confidence": confidence,
                "locked": is_locked,
                "apply_mode": "attach_suggestion" if is_locked else "overwrite_and_lock",
                "current_version": int((live_blk or sb).get("version") or 1),
                "old_text": old_text,
                "new_text": new_text,
                "diff_html": diff_html,
                "proposed_html": proposed_html,
                "revisions": {
                    "ins": sec.get("ins") or [],
                    "del": sec.get("del") or [],
                },
            }
        )

    numeric_drifts = _detect_numeric_drifts(
        doc_tables=parsed["tables"],
        snap_tables=snapshot.get("tables") or [],
        text_edits=text_edits,
        slots_map=slots_map,
        slots_digest=slots_digest,
    )

    # Simulate live DAG blast radius on editable input drifts (or all drifts if none editable)
    editable_drifts = [d for d in numeric_drifts if not d.get("is_derived")]
    patch_drifts = editable_drifts or numeric_drifts
    blast_radius: Optional[Dict[str, Any]] = None
    if patch_drifts:
        scalar_updates = {d["slot_key"]: d["new_value"] for d in patch_drifts}
        sim_res = dag_engine.simulate_change(
            db,
            project_id,
            {"scalars": scalar_updates},
        )
        blast_radius = sim_res.get("blast_radius") if isinstance(sim_res, dict) and isinstance(sim_res.get("blast_radius"), dict) else sim_res

    word_comments = _map_comments_to_blocks(raw_comments, live_blocks, filename)

    return {
        "ok": True,
        "filename": filename,
        "export_id": snapshot.get("export_id") or "",
        "snapshot_source": snap_source,
        "has_native_revisions": parsed["revisions_count"] > 0,
        "native_revisions_count": parsed["revisions_count"],
        "aligned_sections_count": len(aligned),
        "matched_blocks_count": len(aligned),
        "parsed_sections_count": len(parsed["sections"]),
        "parsed_tables_count": len(parsed["tables"]),
        "text_edits": text_edits,
        "numeric_drifts": numeric_drifts,
        "blast_radius": blast_radius,
        "word_comments": word_comments,
        "summary": {
            "text_edits_count": len(text_edits),
            "locked_text_edits_count": sum(1 for e in text_edits if e["locked"]),
            "numeric_drifts_count": len(numeric_drifts),
            "word_comments_count": len(word_comments),
            "blocker_comments_count": sum(1 for c in word_comments if c["priority"] == "blocker"),
        },
    }


def apply_roundtrip(
    db: WorkbenchDB,
    project_id: str,
    payload: Dict[str, Any],
) -> Dict[str, Any]:
    """Apply selected external Word roundtrip changes cleanly.

    - Unlocked text_edits -> write html_content & lock block (locked=1 by default)
    - Already locked text_edits -> NEVER overwrite (V7), attach red-green PatchSuggestion instead
    - Selected numeric_drifts -> atomic dag_engine.commit_change() (409 on stale base_versions)
    - Selected word_comments -> idempotent requirements (source_type='docx_comment') + sync block_discussions
    """
    proj = db.get_project(project_id)
    if not proj:
        raise KeyError(f"Project not found: {project_id}")

    filename = str(payload.get("filename") or "外部修订版.docx")
    actor = str(payload.get("actor") or "human")
    base_versions = payload.get("base_versions") if isinstance(payload.get("base_versions"), dict) else {}
    default_lock = bool(payload.get("lock_accepted", True))
    import_to_reqs = bool(payload.get("import_comments_to_requirements", True))
    create_comment_patches = bool(payload.get("create_comment_patches", False))

    # Accept both canonical keys (text_edits/numeric_drifts/word_comments) and frontend keys (accepted_*)
    raw_text_edits = payload.get("text_edits") if isinstance(payload.get("text_edits"), list) else (
        payload.get("accepted_texts") if isinstance(payload.get("accepted_texts"), list) else []
    )
    raw_numeric_drifts = payload.get("numeric_drifts") if isinstance(payload.get("numeric_drifts"), list) else (
        payload.get("accepted_numerics") if isinstance(payload.get("accepted_numerics"), list) else []
    )
    raw_word_comments = payload.get("word_comments") if isinstance(payload.get("word_comments"), list) else (
        payload.get("accepted_comments") if isinstance(payload.get("accepted_comments"), list) else []
    )
    text_edits = raw_text_edits
    numeric_drifts = raw_numeric_drifts
    word_comments = raw_word_comments

    # Step 1: Pre-check optimistic locks BEFORE mutating any entity
    for item in text_edits:
        if not isinstance(item, dict):
            continue
        bid = str(item.get("block_id") or "").strip()
        if not bid:
            continue
        bv = item.get("base_version", base_versions.get(bid))
        if bv is not None:
            existing_blk = db.get_block(project_id, bid)
            if existing_blk and int(existing_blk.get("version") or 1) != int(bv):
                raise VersionConflictError(
                    "block",
                    bid,
                    int(bv),
                    int(existing_blk.get("version") or 1),
                    existing_blk,
                )

    slot_base_versions: Dict[str, int] = {}
    slots_map = {s["slot_key"]: s for s in db.list_slots(project_id)}
    for item in numeric_drifts:
        if not isinstance(item, dict):
            continue
        sk = str(item.get("slot_key") or "").strip()
        if not sk:
            continue
        bv = item.get("base_version", base_versions.get(sk))
        if bv is not None:
            slot_base_versions[sk] = int(bv)
            existing_s = slots_map.get(sk)
            if existing_s and int(existing_s.get("version") or 1) != int(bv):
                raise VersionConflictError(
                    "slot",
                    sk,
                    int(bv),
                    int(existing_s.get("version") or 1),
                    existing_s,
                )

    # Step 2: Commit numeric drifts via DAG engine FIRST so subsequent prose edits & locked suggestions
    # incorporate the latest slot state and are never clobbered by numeric recalc suggestions.
    numeric_commit: Optional[Dict[str, Any]] = None
    scalar_updates: Dict[str, Any] = {}
    for item in numeric_drifts:
        if not isinstance(item, dict):
            continue
        sk = str(item.get("slot_key") or "").strip()
        if not sk:
            continue
        if "new_value" in item:
            scalar_updates[sk] = item["new_value"]
        elif "value" in item:
            scalar_updates[sk] = item["value"]
        elif "new_val" in item:
            scalar_updates[sk] = item["new_val"]
    if scalar_updates:
        numeric_commit = dag_engine.commit_change(
            db,
            project_id,
            {"scalars": scalar_updates},
            base_versions=slot_base_versions or None,
            actor=actor,
            reason=f"Word回流:{filename}",
        )

    # Step 3: Apply text edits (unlocked -> overwrite + lock; locked -> red-green suggestion preserving DAG slot notes)
    applied_text_edits: List[Dict[str, Any]] = []
    locked_suggestions: List[Dict[str, Any]] = []
    for item in text_edits:
        if not isinstance(item, dict):
            continue
        bid = str(item.get("block_id") or "").strip()
        if not bid:
            continue
        existing_blk = db.get_block(project_id, bid)
        if not existing_blk:
            continue
        proposed_html = str(item.get("proposed_html") or item.get("new_html") or "").strip()
        new_text = str(item.get("new_text") or "").strip()
        if not proposed_html and new_text:
            proposed_html = _plain_text_to_block_html(new_text, title=str(existing_blk.get("title") or ""))
        if not proposed_html:
            continue

        if existing_blk.get("locked") and not bool(item.get("force_overwrite_locked")):
            prev_sug = existing_blk.get("suggestion") if isinstance(existing_blk.get("suggestion"), dict) else {}
            prev_changed_slots = list(prev_sug.get("changed_slots") or [])
            sug = {
                "id": make_id("sug_rt"),
                "source": "docx_roundtrip",
                "title": f"外部修订版 Word 回流建议（{filename}）",
                "reason": "本段已人工定稿锁定（🔒），外部修订版改动以红绿建议卡呈报，未直接覆盖原文。",
                "old_excerpt": _strip_html(existing_blk.get("html_content") or "")[:240],
                "new_excerpt": (new_text or _strip_html(proposed_html))[:240],
                "proposed_html": proposed_html,
                "changed_slots": prev_changed_slots,
                "verdict": "待人工确认",
                "created_at": utc_now(),
            }
            db.set_block_suggestion(project_id, bid, sug)
            locked_suggestions.append({"block_id": bid, "suggestion_id": sug["id"], "chapter_id": existing_blk["chapter_id"]})
        else:
            should_lock = bool(item.get("lock", default_lock))
            saved = db.upsert_block(
                project_id,
                {
                    "id": bid,
                    "html_content": proposed_html,
                    "stage": "ready",
                    "owner": "human",
                    "locked": should_lock,
                    "locked_by": actor if should_lock else "",
                    "lock_reason": f"外部修订版 Word 回流定稿（{filename}）" if should_lock else "",
                    "suggestion": None,
                },
            )
            applied_text_edits.append(
                {
                    "block_id": bid,
                    "chapter_id": saved.get("chapter_id") or existing_blk["chapter_id"],
                    "locked": bool(saved.get("locked")),
                    "version": int(saved.get("version") or 1),
                }
            )

    # Step 4: Idempotently persist Word comments into requirements & sync block_discussions
    requirements_created: List[Dict[str, Any]] = []
    requirements_deduped: List[Dict[str, Any]] = []
    discussions_created: List[Dict[str, Any]] = []

    existing_discussions = db.list_discussions(project_id)
    disc_fingerprints: Set[Tuple[str, str, str]] = set()
    for d in existing_discussions:
        for cm in (d.get("comments") or []):
            disc_fingerprints.add(
                (str(d.get("block_id") or ""), str(d.get("anchor_text") or "").strip(), str(cm.get("text") or "").strip())
            )

    for c in word_comments:
        if not isinstance(c, dict):
            continue
        ctext = str(c.get("comment_text") or c.get("content") or "").strip()
        if not ctext:
            continue
        cid = str(c.get("chapter_id") or "").strip()
        bid = str(c.get("block_id") or "").strip()
        author = str(c.get("author") or "审校专家").strip()
        anchor = str(c.get("anchor_text") or "").strip()
        priority = str(c.get("priority") or "normal").strip().lower()
        src_ref = str(c.get("source_ref") or f"{filename}#comment-{c.get('comment_id') or c.get('id') or ''}").strip()

        if import_to_reqs:
            req_rec, created = db.upsert_docx_comment_requirement(
                project_id,
                {
                    "source_ref": src_ref,
                    "author": author,
                    "chapter_id": cid,
                    "block_id": bid,
                    "content": ctext,
                    "priority": priority,
                    "status": "open",
                },
            )
            if created:
                requirements_created.append(req_rec)
            else:
                requirements_deduped.append(req_rec)

        if create_comment_patches and bid:
            tblk = db.get_block(project_id, bid)
            if tblk and not tblk.get("suggestion"):
                db.set_block_suggestion(
                    project_id,
                    bid,
                    {
                        "id": make_id("sug_cmt"),
                        "source": "docx_comment",
                        "title": f"外部专家批注建议（{author}）",
                        "reason": ctext[:220],
                        "old_excerpt": _strip_html(tblk.get("html_content") or "")[:200],
                        "new_excerpt": f"请依据专家意见修订：{ctext[:200]}",
                        "proposed_html": tblk.get("html_content") or "",
                        "changed_slots": [],
                        "verdict": "待人工处理",
                        "created_at": utc_now(),
                    },
                )

        # Idempotent sync to block_discussions (when attached to a block or chapter)
        fp = (bid, anchor, ctext)
        if fp not in disc_fingerprints and (bid or cid):
            disc = db.create_discussion(
                project_id,
                {
                    "chapter_id": cid,
                    "block_id": bid,
                    "anchor_text": anchor or ctext[:40],
                    "author": author,
                    "role": "reviewer",
                    "text": ctext,
                },
            )
            disc_fingerprints.add(fp)
            discussions_created.append(disc)

    db.log_decision(
        project_id,
        action="docx_roundtrip_apply",
        entity_type="project",
        entity_id=project_id,
        detail={
            "filename": filename,
            "applied_text_edits": len(applied_text_edits),
            "locked_suggestions": len(locked_suggestions),
            "numeric_drifts_committed": len(scalar_updates),
            "requirements_created": len(requirements_created),
            "requirements_deduped": len(requirements_deduped),
            "discussions_created": len(discussions_created),
        },
        actor=actor,
    )

    return {
        "ok": True,
        "filename": filename,
        "applied_text_edits": applied_text_edits,
        "locked_suggestions": locked_suggestions,
        "numeric_commit": numeric_commit,
        "requirements_created": requirements_created,
        "requirements_deduped": requirements_deduped,
        "discussions_created": discussions_created,
        "summary": {
            "applied_text_edits_count": len(applied_text_edits),
            "locked_suggestions_count": len(locked_suggestions),
            "numeric_drifts_count": len(scalar_updates),
            "requirements_created_count": len(requirements_created),
            "requirements_deduped_count": len(requirements_deduped),
            "discussions_created_count": len(discussions_created),
        },
    }

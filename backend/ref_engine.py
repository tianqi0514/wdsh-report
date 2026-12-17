"""Three-source retrieval engine: SQLite FTS5 local KB + user uploaded policy (highest priority) + Tavily Web search."""
from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import calc as calc_mod
from . import doc_parser
from . import query_sanitizer as query_sanitizer_mod
from .db import WorkbenchDB, build_fts_tokens, make_id


def _precedence_boost(ref: Dict[str, Any]) -> float:
    """Priority weighting: uploaded > GB 55xxx mandatory current > current policy/standard > web > superseded."""
    score = 0.0
    rt = ref.get("ref_type", "standard")
    status = ref.get("status", "current")
    code = (ref.get("code") or "").upper()

    if rt == "uploaded":
        score += 250.0
    elif rt == "policy":
        score += 45.0
    elif rt == "standard":
        score += 40.0
    elif rt == "local":
        score += 38.0
    elif rt == "web":
        score += 30.0

    # Full-text mandatory GB 55xxx standards receive highest technical standard precedence
    if re.search(r"GB\s*55\d{3}", code):
        score += 35.0
    if status == "current":
        score += 20.0
    elif status == "superseded":
        score -= 50.0
    if ref.get("adopted"):
        score += 12.0
    return score


def _build_fts_match_expr(query: str) -> str:
    tokens = build_fts_tokens(query).split()
    if not tokens:
        return ""
    # Limit to 12 most informative tokens; quote each token for FTS5 safety
    safe_terms = []
    for t in tokens[:12]:
        cleaned = re.sub(r'["\'*():^]', "", t)
        if cleaned:
            safe_terms.append(f'"{cleaned}"')
    if not safe_terms:
        return ""
    return " OR ".join(safe_terms)


def search_refs(
    db: WorkbenchDB,
    project_id: str,
    query: str = "",
    ref_type: Optional[str] = None,
    adopted_only: bool = False,
    limit: int = 30,
) -> List[Dict[str, Any]]:
    """Hybrid FTS5 + substring search with uploaded & GB 55xxx precedence weighting."""
    q = (query or "").strip()
    all_refs = db.list_refs(project_id, ref_type=ref_type, adopted_only=adopted_only)
    if not q:
        scored = []
        for r in all_refs:
            rc = dict(r)
            rc["score"] = round(_precedence_boost(r), 2)
            scored.append(rc)
        scored.sort(key=lambda x: (-x["score"], x["code"]))
        return scored[:limit]

    fts_scores: Dict[str, float] = {}
    match_expr = _build_fts_match_expr(q)
    if match_expr:
        try:
            with db._connect(db.project_db_path(project_id)) as conn:
                rows = conn.execute(
                    "SELECT id, bm25(ref_sources_fts) AS rank FROM ref_sources_fts WHERE ref_sources_fts MATCH ? LIMIT 100",
                    (match_expr,),
                ).fetchall()
            for r in rows:
                # bm25 returns negative numbers (closer to -inf is better in SQLite FTS5)
                fts_scores[r["id"]] = max(1.0, 25.0 - float(r["rank"] or 0.0))
        except Exception:
            fts_scores = {}

    q_lower = q.lower()
    q_parts = [p for p in re.split(r"[\s,，、]+", q_lower) if p]
    results: List[Dict[str, Any]] = []
    for ref in all_refs:
        hay_code = (ref.get("code") or "").lower()
        hay_title = (ref.get("title") or "").lower()
        hay_summary = (ref.get("summary") or "").lower()
        hay_full = (ref.get("full_text") or "").lower()

        text_score = fts_scores.get(ref["id"], 0.0)
        if q_lower in hay_code:
            text_score += 80.0
        if q_lower in hay_title:
            text_score += 55.0
        if q_lower in hay_summary:
            text_score += 35.0
        if q_lower in hay_full:
            text_score += 20.0
        for part in q_parts:
            if len(part) >= 2:
                if part in hay_code:
                    text_score += 25.0
                elif part in hay_title:
                    text_score += 18.0
                elif part in hay_summary or part in hay_full:
                    text_score += 10.0

        if text_score > 0:
            rc = dict(ref)
            rc["score"] = round(text_score + _precedence_boost(ref), 2)
            results.append(rc)

    results.sort(key=lambda x: (-x["score"], x["code"]))
    return results[:limit]


def upload_policy_file(
    db: WorkbenchDB,
    project_id: str,
    filename: str,
    file_bytes: bytes,
    code: str = "",
    title: str = "",
    publisher: str = "用户上传红头文件",
) -> Dict[str, Any]:
    """Parse uploaded PDF/DOCX/MD/TXT policy document and store as highest-priority ref_type='uploaded'."""
    # Parse BEFORE persisting so corrupted/0-byte documents fail cleanly without leaving orphaned files
    pages, parse_meta = doc_parser.parse_document_bytes_with_meta(filename, file_bytes)

    uploads_dir = db.project_uploads_dir(project_id) / "policies"
    uploads_dir.mkdir(parents=True, exist_ok=True)
    safe_name = re.sub(r"[^A-Za-z0-9._\-\u4e00-\u9fff]", "_", filename)
    stored_path = uploads_dir / f"{make_id('pol')}_{safe_name}"
    stored_path.write_bytes(file_bytes)
    full_text = "\n\n".join(f"[{p['page']}]\n{p['text']}" for p in pages if p.get("text"))
    stem = Path(filename).stem
    inferred_code = code.strip() or stem
    inferred_title = title.strip() or stem

    # Try to extract document number (e.g. 京发改〔2025〕xx号 or 朝发改〔2025〕xx号)
    if not code.strip():
        m_docno = re.search(r"[\u4e00-\u9fff]{2,8}[〔\[（(]20\d{2}[〕\]）)]\d+号", full_text)
        if m_docno:
            inferred_code = m_docno.group(0)

    first_para = ""
    for line in full_text.splitlines():
        clean_l = line.strip()
        if clean_l and not clean_l.startswith("[P"):
            first_para = clean_l[:260]
            break

    clauses: List[Dict[str, Any]] = []
    for p in pages[:8]:
        txt = (p.get("text") or "").strip()
        if txt:
            clauses.append(
                {
                    "clause_no": p["page"],
                    "title": f"{inferred_title} ({p['page']})",
                    "text": txt[:800],
                    "commentary": "【最高优先级】由项目负责人上传至本项目红头文件库。",
                    "pdf_pages": p["page"],
                    "modality": "mandatory",
                }
            )

    ocr_warning = str(parse_meta.get("warning") or "")
    summary_text = first_para or ocr_warning or f"用户上传政策文件：{filename}"

    ref = db.upsert_ref(
        project_id,
        {
            "id": make_id("ref_up"),
            "ref_type": "uploaded",
            "code": inferred_code,
            "title": inferred_title,
            "status": "current",
            "superseded_by": "",
            "publisher": publisher,
            "pub_date": "",
            "url": "",
            "adopted": 1,
            "clauses": clauses,
            "summary": summary_text,
            "full_text": full_text,
        },
    )
    ref["is_scanned_pdf"] = bool(parse_meta.get("is_scanned_pdf"))
    ref["scanned_pages"] = list(parse_meta.get("scanned_pages") or [])
    ref["ocr_status"] = str(parse_meta.get("ocr_status") or "not_needed")
    ref["ocr_warning"] = ocr_warning
    db.log_decision(
        project_id,
        "upload_policy_ref",
        "ref",
        ref["id"],
        {
            "filename": filename,
            "code": inferred_code,
            "is_scanned_pdf": ref["is_scanned_pdf"],
            "ocr_status": ref["ocr_status"],
        },
        actor="human",
    )
    return ref


def adopt_ref(db: WorkbenchDB, project_id: str, ref_id: str, adopted: bool = True) -> Dict[str, Any]:
    """Adopt or un-adopt a reference and trigger deterministic recalc (e.g. 京发改〔2023〕1309号 30% subsidy)."""
    ref = db.set_ref_adopted(project_id, ref_id, adopted)
    if not ref:
        raise KeyError(f"Reference not found: {ref_id}")
    db.log_decision(project_id, "adopt_ref", "ref", ref_id, {"adopted": adopted, "code": ref["code"]}, actor="human")
    recalc = calc_mod.recalc_project(db, project_id, create_suggestions_for_locked=False)
    return {"ref": ref, "recalc": recalc}


def run_web_policy_search(
    db: WorkbenchDB,
    ai_engine: Any,
    project_id: str,
    query: Optional[str] = None,
) -> Dict[str, Any]:
    """Delegate live web policy search to ai_engine.tavily_policy_search through fail-closed query_sanitizer."""
    proj = db.get_project(project_id) or {}
    pack_id = str(proj.get("pack_id") or "edu-school").strip()
    effective_query = (query or "").strip()
    if not effective_query:
        loc = proj.get("location") or "北京市"
        if pack_id == "hospital":
            effective_query = f"{loc} 政府投资 综合医院 医疗卫生 建设标准 抗震 绿色建筑 政策"
        elif pack_id == "industrial-park":
            effective_query = f"{loc} 产业园区 标准厂房 地方政府专项债 工业用地 控制指标 政策"
        else:
            effective_query = f"{loc} 政府投资 中小学 教育建筑 新能源供热 绿色建筑 政策 补助"

    eff_mode, _ = query_sanitizer_mod.get_effective_security_mode(db, project_id)
    pctx = query_sanitizer_mod.build_project_sensitive_terms(db, project_id)
    tavily_url = getattr(ai_engine, "tavily_url", "https://api.tavily.com/search") if ai_engine is not None else "https://api.tavily.com/search"

    # Hard air_gapped short-circuit before any delegation (even if ai_engine is mocked or None)
    if eff_mode == "air_gapped":
        gate = query_sanitizer_mod.assert_outbound_allowed(
            tavily_url,
            kind="web",
            mode=eff_mode,
            query=effective_query,
            project_ctx=pctx,
            project_id=project_id,
            db=db,
            target_service="tavily",
        )
        return {
            "query": "",
            "sanitized_query": "",
            "security_mode": eff_mode,
            "allowed": False,
            "code": str(gate.get("code") or "AIR_GAPPED_BLOCKED"),
            "reason": str(gate.get("reason") or "当前处于涉密纯内网模式（air_gapped），已物理禁止外网检索"),
            "stripped_count": 0,
            "stripped_categories": [],
            "results": [],
            "refs": search_refs(db, project_id, query="", ref_type="web", limit=30),
        }

    gate_meta: Optional[Dict[str, Any]] = None
    raw_results: List[Dict[str, Any]] = []
    if ai_engine is not None and hasattr(ai_engine, "tavily_policy_search"):
        has_builtin_gate = isinstance(getattr(ai_engine, "_last_web_search_gate", None), dict)
        if has_builtin_gate:
            ai_engine._last_web_search_gate.pop(str(project_id or ""), None)
            raw_results = ai_engine.tavily_policy_search(project_id, effective_query) or []
            gate_meta = ai_engine._last_web_search_gate.get(str(project_id or ""))
        else:
            # Mock or custom ai_engine without built-in gate: enforce sanitizer here (zero bypass!)
            gate_meta = query_sanitizer_mod.assert_outbound_allowed(
                tavily_url,
                kind="web",
                mode=eff_mode,
                query=effective_query,
                include_domains=query_sanitizer_mod.PRIVATE_VPC_ALLOWED_DOMAINS if eff_mode == "private_vpc" else None,
                project_ctx=pctx,
                project_id=project_id,
                db=db,
                target_service="tavily",
            )
            if not gate_meta.get("allowed"):
                return {
                    "query": "",
                    "sanitized_query": "",
                    "security_mode": eff_mode,
                    "allowed": False,
                    "code": str(gate_meta.get("code") or "OUTBOUND_BLOCKED"),
                    "reason": str(gate_meta.get("reason") or "出网检索已被安全策略拦截"),
                    "stripped_count": int(gate_meta.get("stripped_count") or 0),
                    "stripped_categories": list(gate_meta.get("stripped_categories") or []),
                    "results": [],
                    "refs": search_refs(db, project_id, query="", ref_type="web", limit=30),
                }
            raw_results = ai_engine.tavily_policy_search(project_id, gate_meta["sanitized_query"]) or []

    if gate_meta is None:
        gate_meta = query_sanitizer_mod.sanitize_outbound_query(effective_query, project_ctx=pctx, mode=eff_mode)

    if not gate_meta.get("allowed", True):
        return {
            "query": "",
            "sanitized_query": "",
            "security_mode": eff_mode,
            "allowed": False,
            "code": str(gate_meta.get("code") or "OUTBOUND_BLOCKED"),
            "reason": str(gate_meta.get("reason") or "出网检索已被安全策略拦截"),
            "stripped_count": int(gate_meta.get("stripped_count") or 0),
            "stripped_categories": list(gate_meta.get("stripped_categories") or []),
            "results": [],
            "refs": search_refs(db, project_id, query="", ref_type="web", limit=30),
        }

    saved_refs: List[Dict[str, Any]] = []
    for idx, item in enumerate(raw_results, start=1):
        if not isinstance(item, dict):
            continue
        rid = str(item.get("id") or make_id(f"web{idx}"))
        ref = db.upsert_ref(
            project_id,
            {
                "id": rid,
                "ref_type": "web",
                "code": str(item.get("code") or item.get("title") or f"WEB-{idx}")[:80],
                "title": str(item.get("title") or item.get("code") or f"Web 政策检索结果 #{idx}"),
                "status": str(item.get("status") or "current"),
                "superseded_by": str(item.get("superseded_by") or ""),
                "publisher": str(item.get("publisher") or item.get("source") or "Web 实时检索"),
                "pub_date": str(item.get("pub_date") or ""),
                "url": str(item.get("url") or ""),
                "adopted": int(bool(item.get("adopted", False))),
                "clauses": item.get("clauses") or [],
                "summary": str(item.get("summary") or item.get("snippet") or item.get("content") or "")[:600],
                "full_text": str(item.get("full_text") or item.get("content") or item.get("summary") or ""),
            },
        )
        saved_refs.append(ref)

    sanitized_q = str(gate_meta.get("sanitized_query") or effective_query)
    return {
        "query": sanitized_q,
        "sanitized_query": sanitized_q,
        "security_mode": eff_mode,
        "allowed": True,
        "code": "OK",
        "reason": "",
        "stripped_count": int(gate_meta.get("stripped_count") or 0),
        "stripped_categories": list(gate_meta.get("stripped_categories") or []),
        "results": saved_refs,
        "refs": search_refs(db, project_id, query="", ref_type="web", limit=30),
    }

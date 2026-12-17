"""Runtime Proof Ledger (Plan C M3 — Axis 4: Dual-Track Evidence Extraction & Verification).

Design invariants:
1. Official-Prose Purity (ZERO bracket pollution in report prose or .docx):
   - Facts (`P-id` / slots) are extracted primarily from native `<span class="slot-chip" data-slot-key="...">`.
   - Norm obligations (`O-clause`) are extracted primarily from verified `<span class="cite-pill" data-ref-id="...">`.
   - Thesis & gap anchors (`〔T1〕`, `〔P-far〕`, `〔O-GB50099-4.3.2〕`, `〔GAP-geotech_bearing〕`) and optional
     block JSON fields (`thesis_ids`, `gap_keys`) are extracted into structured `proof_json` and then
     COMPLETELY STRIPPED from prose HTML — while preserving official Chinese document year brackets such
     as `发改投资规〔2023〕304号` and `京教建〔2018〕11号`.
2. Four `<10ms` deterministic proof gates:
   - Gate 1: Argument spine thesis coverage (`PROOF_MISSING_THESIS`).
   - Gate 2: Mandatory norm/clause obligation closure (`PROOF_MISSING_OBLIGATION`).
   - Gate 3: Anti-fake-evidence verification (`PROOF_FAKE_SLOT_EVIDENCE`, `PROOF_FAKE_THESIS_EVIDENCE`,
             `PROOF_INVALID_CITATION`) — rejects hollow claims whose referenced value/keyword is absent!
   - Gate 4: First-class `gap` citizenship (`ACCEPTABLE_EVIDENCE = ("slot_chip", "cite_pill", "calc_table", "gap")`) —
             honest `stage="pending"` blocks with real missing slots always PASS without coercing fabrication.
3. Seamless DAG coupling:
   - Automatically builds `claim_bindings` records linking each block to its `watched_keys` and relevant
     pack `assertion_ids` so `dag_engine.simulate_change()` / `commit_change()` flags `claim_invalidated`
     accurately on upstream numeric drift.
"""
from __future__ import annotations

import html as html_lib
import json
import re
import time
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple

ACCEPTABLE_EVIDENCE: Tuple[str, ...] = ("slot_chip", "cite_pill", "calc_table", "gap")

# Matches ONLY proof-ledger inline anchors (e.g. 〔T1〕, 〔T1, T2〕, 〔P-site_area〕, 〔O-GB50099-4.3.2〕, 〔GAP-geotech_bearing〕),
# NEVER matching Chinese official document year brackets like 发改投资规〔2023〕304号 or 京教建〔2018〕11号!
_PROOF_ANCHOR_TOKEN = (
    r"(?:"
    r"T\d{1,2}"
    r"|(?:P|O|GAP|CLAIM|PROOF|EVIDENCE|REF)(?:[-_:][A-Za-z0-9._\u4e00-\u9fa5/§]+)+"
    r"|GAP"
    r")"
)
_PROOF_ANCHOR_RE = re.compile(
    rf"〔\s*{_PROOF_ANCHOR_TOKEN}(?:\s*[,，、;；/\s]+\s*{_PROOF_ANCHOR_TOKEN})*\s*〕"
)
_SINGLE_TOKEN_RE = re.compile(_PROOF_ANCHOR_TOKEN)

_SLOT_CHIP_RE = re.compile(
    r'<span\b[^>]*\bclass=["\'][^"\']*\bslot-chip\b[^"\']*["\'][^>]*\bdata-slot-key=["\']([a-zA-Z0-9_]+)["\'][^>]*>(.*?)</span>'
    r'|<span\b[^>]*\bdata-slot-key=["\']([a-zA-Z0-9_]+)["\'][^>]*\bclass=["\'][^"\']*\bslot-chip\b[^"\']*["\'][^>]*>(.*?)</span>',
    re.IGNORECASE | re.DOTALL,
)
_CITE_PILL_RE = re.compile(
    r'<span\b[^>]*\bclass=["\'][^"\']*\bcite-pill\b[^"\']*["\'][^>]*\bdata-ref-id=["\']([^"\']+)["\'][^>]*>(.*?)</span>'
    r'|<span\b[^>]*\bdata-ref-id=["\']([^"\']+)["\'][^>]*\bclass=["\'][^"\']*\bcite-pill\b[^"\']*["\'][^>]*>(.*?)</span>',
    re.IGNORECASE | re.DOTALL,
)
_TAG_RE = re.compile(r"<[^>]+>")
_CN_STOPWORDS: Set[str] = {
    "本项目", "项目", "工程", "建设", "方案", "设计", "采用", "满足", "符合", "要求",
    "标准", "规范", "通过", "结合", "实现", "分析", "综合", "确保", "合理", "主要",
    "其中", "以及", "相关", "指标", "控制", "规划", "依据", "研究", "报告", "可行性",
}


def _strip_html(raw: str) -> str:
    txt = _TAG_RE.sub("", raw or "")
    return html_lib.unescape(txt)


def _norm_code(raw: str) -> str:
    return re.sub(r"[\s\-—_《》§第条（）()【】\[\]]+", "", str(raw or "")).upper()


def _extract_numeric_tokens(val: Any) -> List[str]:
    """Return canonical numeric token variants for verifying whether a slot's value appears in prose."""
    if val is None:
        return []
    s = str(val).strip()
    if not s:
        return []
    out: List[str] = []
    # Exact string (stripped)
    out.append(s)
    # Remove commas
    no_comma = s.replace(",", "")
    if no_comma != s:
        out.append(no_comma)
    # Numeric float normalization (e.g. 1.20 -> "1.2", "1.20"; 38745.0 -> "38745", "38,745")
    try:
        num = float(no_comma)
        if abs(num - round(num)) < 1e-6:
            iv = int(round(num))
            for cand in (str(iv), f"{iv:,}"):
                if cand not in out:
                    out.append(cand)
        else:
            for cand in (f"{num:.2f}", f"{num:.1f}", f"{num:g}", f"{num:,.2f}"):
                if cand not in out:
                    out.append(cand)
            # Percentage proportion (e.g. 0.05 <-> 5%)
            if 0 < num < 1:
                pct = num * 100.0
                for cand in (f"{pct:.0f}%", f"{pct:.1f}%", f"{pct:.2f}%", f"{pct:g}%"):
                    if cand not in out:
                        out.append(cand)
    except (ValueError, TypeError):
        pass
    return [t for t in out if t]


def _extract_substantive_keywords(text: str, *, max_terms: int = 12) -> List[str]:
    """Extract meaningful Chinese/alphanumeric domain tokens from a thesis statement/title."""
    raw = str(text or "")
    # Extract 2–6 char Chinese sequences and alphanumeric standard/metric codes
    tokens: List[str] = []
    for m in re.finditer(r"[A-Za-z]{1,6}[-/]?\d{2,5}|\d+(?:\.\d+)?(?:\s*(?:%|㎡|m²|万元|kW|kVA|m|米|班|床|人|层|度))|[\u4e00-\u9fa5]{2,8}", raw):
        tok = m.group(0).strip()
        if not tok or tok in _CN_STOPWORDS:
            continue
        # For long Chinese phrases (>4 chars), also add 2-3 char domain sub-phrases cleanly
        if re.fullmatch(r"[\u4e00-\u9fa5]{5,8}", tok):
            for sub in (tok[:2], tok[2:4], tok[-2:], tok[:3], tok[-3:]):
                if sub not in _CN_STOPWORDS and sub not in tokens:
                    tokens.append(sub)
        if tok not in tokens:
            tokens.append(tok)
        if len(tokens) >= max_terms:
            break
    return tokens


def strip_proof_anchors_text(text: str) -> str:
    """Strip ONLY proof-ledger inline anchors (`〔T1〕`, `〔P-...〕`, `〔O-...〕`, `〔GAP-...〕`) from plain text,
    leaving Chinese official document year brackets like `发改投资规〔2023〕304号` 100% intact.
    """
    if not text or "〔" not in text:
        return text or ""
    cleaned = _PROOF_ANCHOR_RE.sub("", text)
    # Clean up double spaces left behind without collapsing newlines
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    return cleaned


def check_zero_proof_anchor_leak(text_or_html: str) -> List[str]:
    """Return any residual proof-ledger `〔...〕` anchor strings still present (0 expected after stripping)."""
    if not text_or_html or "〔" not in text_or_html:
        return []
    plain = _strip_html(text_or_html)
    return [m.group(0) for m in _PROOF_ANCHOR_RE.finditer(plain)]


def extract_and_strip_anchors(
    html_content: str,
    *,
    block_meta: Optional[Dict[str, Any]] = None,
) -> Tuple[str, Dict[str, Any]]:
    """Extract structured dual-track `proof_json` from HTML chips/pills + inline `〔...〕` anchors + block JSON fields,
    then strip all inline proof `〔...〕` anchors from HTML text nodes so report prose & Word have 0 leakage.

    Returns:
        (cleaned_html, proof_json)
    """
    raw_html = str(html_content or "")
    meta = block_meta if isinstance(block_meta, dict) else {}

    slot_chips: List[Dict[str, str]] = []
    chip_slot_keys: List[str] = []
    for m in _SLOT_CHIP_RE.finditer(raw_html):
        sk = (m.group(1) or m.group(3) or "").strip()
        disp = _strip_html(m.group(2) or m.group(4) or "").strip()
        if sk:
            slot_chips.append({"slot_key": sk, "display": disp})
            if sk not in chip_slot_keys:
                chip_slot_keys.append(sk)

    cite_pills: List[Dict[str, str]] = []
    pill_ref_ids: List[str] = []
    for m in _CITE_PILL_RE.finditer(raw_html):
        rid = (m.group(1) or m.group(3) or "").strip()
        lbl = _strip_html(m.group(2) or m.group(4) or "").strip()
        if rid:
            cite_pills.append({"ref_id": rid, "label": lbl})
            if rid not in pill_ref_ids:
                pill_ref_ids.append(rid)

    has_calc_table = bool(re.search(r"<table\b", raw_html, flags=re.IGNORECASE))

    # Extract inline proof anchors strictly from HTML text nodes & strip them cleanly
    raw_anchors: List[str] = []
    thesis_ids: List[str] = []
    claimed_slots: List[str] = []
    claimed_obligations: List[str] = []
    gap_keys: List[str] = []

    def _consume_token(tok: str) -> None:
        t = tok.strip()
        if not t:
            return
        if re.fullmatch(r"T\d{1,2}", t):
            if t not in thesis_ids:
                thesis_ids.append(t)
        elif re.match(r"^P[-_:]", t):
            key = re.sub(r"^P[-_:]", "", t).strip()
            if key and key not in claimed_slots:
                claimed_slots.append(key)
        elif re.match(r"^O[-_:]", t):
            ob = re.sub(r"^O[-_:]", "", t).strip()
            if ob and ob not in claimed_obligations:
                claimed_obligations.append(ob)
        elif re.match(r"^GAP(?:[-_:].+)?$", t):
            gk = re.sub(r"^GAP[-_:]?", "", t).strip() or "__gap__"
            if gk not in gap_keys:
                gap_keys.append(gk)
        elif re.match(r"^REF[-_:]", t):
            ob = re.sub(r"^REF[-_:]", "", t).strip()
            if ob and ob not in claimed_obligations:
                claimed_obligations.append(ob)

    parts = re.split(r"(<[^>]+>)", raw_html)
    for idx in range(0, len(parts), 2):
        seg = parts[idx]
        if not seg or "〔" not in seg:
            continue
        for am in _PROOF_ANCHOR_RE.finditer(seg):
            raw_anchors.append(am.group(0))
            for tm in _SINGLE_TOKEN_RE.finditer(am.group(0)):
                _consume_token(tm.group(0))
        cleaned_seg = _PROOF_ANCHOR_RE.sub("", seg)
        parts[idx] = re.sub(r"[ \t]{2,}", " ", cleaned_seg)
    cleaned_html = "".join(parts)

    # Also merge optional structured JSON fields emitted by Flash alongside HTML
    for raw_t in (meta.get("thesis_ids") or []):
        st = str(raw_t or "").strip().upper()
        if re.fullmatch(r"T\d{1,2}", st) and st not in thesis_ids:
            thesis_ids.append(st)
    for raw_g in (meta.get("gap_keys") or []):
        sg = str(raw_g or "").strip()
        if sg and sg not in gap_keys:
            gap_keys.append(sg)
    bm = meta.get("blank_meta") if isinstance(meta.get("blank_meta"), dict) else {}
    for ms in (bm.get("missing_slots") or []):
        sk = str(ms.get("slot_key") if isinstance(ms, dict) else ms or "").strip()
        if sk and sk not in gap_keys:
            gap_keys.append(sk)
    for raw_ob in (meta.get("obligations") or meta.get("claimed_obligations") or []):
        so = str(raw_ob or "").strip()
        if so and so not in claimed_obligations:
            claimed_obligations.append(so)
    for raw_ps in (meta.get("claimed_slots") or meta.get("proof_slots") or []):
        sp = re.sub(r"^P[-_:]", "", str(raw_ps or "").strip())
        if sp and sp not in claimed_slots:
            claimed_slots.append(sp)

    # Evidence kinds present in this block
    evidence_types: List[str] = []
    if slot_chips:
        evidence_types.append("slot_chip")
    if cite_pills:
        evidence_types.append("cite_pill")
    if has_calc_table:
        evidence_types.append("calc_table")
    if str(meta.get("stage") or "").strip().lower() == "pending" or gap_keys:
        evidence_types.append("gap")

    proof_json: Dict[str, Any] = {
        "slot_chips": slot_chips,
        "slot_keys": list(dict.fromkeys(chip_slot_keys + claimed_slots)),
        "chip_slot_keys": chip_slot_keys,
        "claimed_slots": claimed_slots,
        "cite_pills": cite_pills,
        "ref_ids": pill_ref_ids,
        "claimed_obligations": claimed_obligations,
        "thesis_ids": thesis_ids,
        "gap_keys": [g for g in gap_keys if g != "__gap__"],
        "has_gap_marker": bool(gap_keys or str(meta.get("stage") or "").strip().lower() == "pending"),
        "has_calc_table": has_calc_table,
        "evidence_types": evidence_types,
        "raw_anchors_stripped": raw_anchors,
    }
    return cleaned_html, proof_json


def _match_assertion_ids_for_keys(
    watched_keys: Sequence[str],
    assertions: Optional[Dict[str, Any]],
) -> List[str]:
    """Find pack assertion_ids whose watched_keys or expression reference any of `watched_keys`."""
    if not watched_keys or not assertions:
        return []
    key_set = {str(k).strip() for k in watched_keys if str(k).strip()}
    if not key_set:
        return []
    matched: List[str] = []
    items: Iterable[Tuple[str, Any]]
    if isinstance(assertions, dict):
        items = assertions.items()
    elif isinstance(assertions, list):
        items = [
            (str(a.get("assertion_id") or a.get("id") or f"a_{i}"), a)
            for i, a in enumerate(assertions)
            if isinstance(a, dict)
        ]
    else:
        return []
    for aid, spec in items:
        if isinstance(spec, dict):
            a_keys = spec.get("watched_keys") or []
            expr = str(spec.get("expr") or "")
        else:
            a_keys = getattr(spec, "watched_keys", None) or []
            expr = str(getattr(spec, "expr", "") or "")
        hit = False
        if any(str(ak).strip() in key_set for ak in a_keys):
            hit = True
        elif expr:
            for k in key_set:
                if re.search(rf"\b{re.escape(k)}\b", expr):
                    hit = True
                    break
        if hit and str(aid) not in matched:
            matched.append(str(aid))
    return matched


def verify_chapter_proofs(
    chapter_id: str,
    blocks: Sequence[Dict[str, Any]],
    *,
    argument_spine: Optional[Dict[str, Any]] = None,
    confirmed_slots: Optional[Sequence[Dict[str, Any]]] = None,
    missing_slot_keys: Optional[Sequence[str]] = None,
    current_refs: Optional[Sequence[Dict[str, Any]]] = None,
    required_clauses: Optional[Sequence[str]] = None,
    assertions: Optional[Dict[str, Any]] = None,
    validate_citation_fn: Optional[Callable] = None,
    project_id: Optional[str] = None,
    pack_id: Optional[str] = None,
    slot_aliases: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """Run all 4 `<10ms` deterministic proof-ledger checks on a drafted chapter.

    Gates:
    1. Spine thesis coverage (`PROOF_MISSING_THESIS`)
    2. Mandatory obligation / clause closure (`PROOF_MISSING_OBLIGATION`)
    3. Anti-fake-evidence check (`PROOF_FAKE_SLOT_EVIDENCE`, `PROOF_FAKE_THESIS_EVIDENCE`, `PROOF_INVALID_CITATION`)
    4. First-class `gap` citizenship (real missing-slot pending blocks always PASS)
    """
    t0 = time.perf_counter()
    cid = str(chapter_id or "").strip().lower()
    aliases = slot_aliases or {}

    confirmed_map: Dict[str, Dict[str, Any]] = {}
    for s in (confirmed_slots or []):
        if isinstance(s, dict) and s.get("slot_key") and s.get("value") is not None:
            sk = str(s["slot_key"]).strip()
            confirmed_map[sk] = s
            canon = aliases.get(sk)
            if canon and canon not in confirmed_map:
                confirmed_map[canon] = s

    missing_set: Set[str] = {str(k).strip() for k in (missing_slot_keys or []) if str(k).strip()}
    for k in list(missing_set):
        canon = aliases.get(k)
        if canon:
            missing_set.add(canon)

    refs_by_id: Dict[str, Dict[str, Any]] = {}
    refs_norm_codes: Dict[str, Dict[str, Any]] = {}
    for r in (current_refs or []):
        if not isinstance(r, dict):
            continue
        rid = str(r.get("id") or "").strip()
        if rid:
            refs_by_id[rid] = r
            refs_norm_codes[_norm_code(rid)] = r
        code = str(r.get("code") or "").strip()
        if code:
            refs_norm_codes[_norm_code(code)] = r

    # Unwrap argument_spine payload (supports both full DB wrapper {"spine_json": {...}} and inner spine dict)
    spine: Dict[str, Any] = {}
    if isinstance(argument_spine, dict):
        if isinstance(argument_spine.get("spine"), dict):
            spine = argument_spine["spine"]
        elif isinstance(argument_spine.get("spine_json"), dict):
            spine = argument_spine["spine_json"]
        elif isinstance(argument_spine.get("spine_json"), str) and argument_spine["spine_json"].strip():
            try:
                spine = json.loads(argument_spine["spine_json"])
            except Exception:
                spine = {}
        else:
            spine = argument_spine

    theses_by_id: Dict[str, Dict[str, Any]] = {}
    for t in (spine.get("core_theses") or []):
        if isinstance(t, dict) and t.get("id"):
            tid = str(t["id"]).strip().upper()
            theses_by_id[tid] = t

    ch_contracts = spine.get("chapter_contracts") if isinstance(spine.get("chapter_contracts"), dict) else {}
    ch_contract = ch_contracts.get(cid) or ch_contracts.get(chapter_id) or {}
    if not isinstance(ch_contract, dict):
        ch_contract = {}

    required_theses: List[str] = [
        str(t).strip().upper()
        for t in (ch_contract.get("thesis_ids") or [])
        if str(t).strip()
    ]
    req_obligations: List[str] = []
    for raw_ob in list(required_clauses or []) + list(ch_contract.get("required_obligations") or []):
        so = str(raw_ob or "").strip()
        if so and so not in req_obligations:
            req_obligations.append(so)

    checks: List[Dict[str, Any]] = []
    block_proofs: Dict[str, Dict[str, Any]] = {}
    claim_bindings: List[Dict[str, Any]] = []
    failed_block_ids: List[str] = []
    gap_blocks: List[str] = []
    chapter_gap_slots: Set[str] = set()
    chapter_valid_cite_norms: Set[str] = set()
    covered_theses: Set[str] = set()
    covered_obligations: Set[str] = set()

    def _add_check(
        code: str,
        severity: str,
        message: str,
        *,
        block_id: Optional[str] = None,
        detail: Optional[Dict[str, Any]] = None,
    ) -> None:
        item: Dict[str, Any] = {
            "code": code,
            "severity": severity,
            "chapter_id": cid,
            "block_id": block_id,
            "message": message,
        }
        if detail:
            item["detail"] = detail
        checks.append(item)
        if severity == "error" and block_id and block_id not in failed_block_ids:
            failed_block_ids.append(block_id)

    def _thesis_substantiated_in_block(
        tid: str,
        plain_text: str,
        b_chip_keys: Set[str],
        b_cite_norms: Set[str],
    ) -> Tuple[bool, str]:
        t_obj = theses_by_id.get(tid)
        if not t_obj:
            return (len(plain_text.strip()) >= 30, "unknown_thesis_id")
        # 1. Check anchor_slots in chip keys or confirmed value in prose
        for ask in (t_obj.get("anchor_slots") or []):
            ak = str(ask).strip()
            canon_ak = aliases.get(ak, ak)
            if ak in b_chip_keys or canon_ak in b_chip_keys:
                return True, f"anchor_slot:{ak}"
            sl = confirmed_map.get(canon_ak) or confirmed_map.get(ak)
            if sl is not None:
                for ntok in _extract_numeric_tokens(sl.get("value")):
                    if len(ntok) >= 2 and ntok in plain_text:
                        return True, f"slot_val:{ak}={ntok}"
        # 2. Check anchor_refs in cite pills or plain text
        for ar in (t_obj.get("anchor_refs") or []):
            an = _norm_code(str(ar))
            if an and (any(an in cn or cn in an for cn in b_cite_norms) or an in _norm_code(plain_text)):
                return True, f"anchor_ref:{ar}"
        # 3. Check substantive domain keywords from title + statement
        kws = _extract_substantive_keywords(
            f"{t_obj.get('title') or ''} {t_obj.get('statement') or ''}",
            max_terms=14,
        )
        matched_kws = [kw for kw in kws if kw in plain_text]
        if matched_kws:
            return True, f"keywords:{','.join(matched_kws[:3])}"
        return False, "no_anchor_or_keyword_match"

    for idx, blk in enumerate(blocks or []):
        if not isinstance(blk, dict):
            continue
        bid = str(blk.get("id") or f"{cid}-blk-{idx + 1}").strip()
        stage = str(blk.get("stage") or "ready").strip().lower()
        html_raw = str(blk.get("html_content") or "")
        # Reuse existing proof_json if already extracted during _apply_chapter_blocks, or extract fresh
        existing_proof = blk.get("proof_json") if isinstance(blk.get("proof_json"), dict) else None
        cleaned_html, fresh_proof = extract_and_strip_anchors(html_raw, block_meta=blk)
        if existing_proof:
            # Merge previously extracted anchors (since html_content was already stripped before save!)
            proof = dict(fresh_proof)
            for lk in ("thesis_ids", "claimed_slots", "claimed_obligations", "gap_keys", "raw_anchors_stripped"):
                merged_l = list(dict.fromkeys(list(existing_proof.get(lk) or []) + list(fresh_proof.get(lk) or [])))
                proof[lk] = merged_l
            proof["slot_keys"] = list(dict.fromkeys(list(fresh_proof.get("slot_keys") or []) + list(existing_proof.get("claimed_slots") or [])))
            proof["has_gap_marker"] = bool(existing_proof.get("has_gap_marker") or fresh_proof.get("has_gap_marker"))
        else:
            proof = fresh_proof

        plain_text = _strip_html(cleaned_html)
        b_chip_keys = set(proof["chip_slot_keys"])
        b_chip_keys.update(aliases.get(k, k) for k in list(b_chip_keys))
        b_all_slot_keys = set(proof["slot_keys"]) | set(str(k) for k in (blk.get("slot_keys") or []) if k)
        b_gap_keys = [gk for gk in proof["gap_keys"] if gk in missing_set or aliases.get(gk, gk) in missing_set]
        is_valid_gap = bool(
            (stage == "pending" and (b_gap_keys or not confirmed_map))
            or (stage == "pending" and proof["has_gap_marker"] and missing_set)
            or (b_gap_keys and ("留白" in plain_text or "待补充" in plain_text or "缺失" in plain_text or stage == "pending"))
        )

        # Gate 4: First-class `gap` citizenship
        if is_valid_gap:
            gap_blocks.append(bid)
            chapter_gap_slots.update(b_gap_keys)
            if "gap" not in proof["evidence_types"]:
                proof["evidence_types"].append("gap")

        # Gate 3A: Validate cite-pills & claimed obligations (no unregistered hallucinated citations!)
        b_valid_cite_norms: Set[str] = set()
        for pill in proof["cite_pills"]:
            rid = pill["ref_id"]
            lbl = pill["label"]
            ref_valid = True
            if validate_citation_fn is not None and current_refs:
                try:
                    vres = validate_citation_fn(
                        rid,
                        lbl,
                        current_refs,
                        project_id=project_id,
                        pack_id=pack_id,
                    )
                    if isinstance(vres, dict) and not vres.get("ref_valid", True):
                        ref_valid = False
                except Exception:
                    pass
            elif current_refs:
                ref_valid = (rid in refs_by_id) or (_norm_code(rid) in refs_norm_codes)

            if not ref_valid:
                _add_check(
                    "PROOF_INVALID_CITATION",
                    "error",
                    f"段落「{blk.get('title') or bid}」引用了未登记依据 `{rid}`（{lbl}），请改用已登记现行规范 ref_id 或移除伪引文",
                    block_id=bid,
                    detail={"ref_id": rid, "label": lbl},
                )
            else:
                b_valid_cite_norms.add(_norm_code(rid))
                if lbl:
                    b_valid_cite_norms.add(_norm_code(lbl))
                ref_obj = refs_by_id.get(rid) or refs_norm_codes.get(_norm_code(rid))
                if ref_obj and ref_obj.get("code"):
                    b_valid_cite_norms.add(_norm_code(str(ref_obj["code"])))

        chapter_valid_cite_norms.update(b_valid_cite_norms)

        # Check claimed_obligations (e.g. 〔O-GB50099-4.3.2〕) actually backed by valid cite-pill or registered ref
        for ob in proof["claimed_obligations"]:
            ob_norm = _norm_code(ob)
            if not ob_norm:
                continue
            backed = any(ob_norm in cn or cn in ob_norm for cn in b_valid_cite_norms if cn)
            if not backed and current_refs:
                # Check if the base standard code exists in valid cite-pills
                base_std = _norm_code(re.split(r"[-§\s]", ob)[0])
                if len(base_std) >= 4:
                    backed = any(base_std in cn for cn in b_valid_cite_norms)
            if not backed and not is_valid_gap:
                _add_check(
                    "PROOF_INVALID_CITATION",
                    "error",
                    f"段落「{blk.get('title') or bid}」声明履行强条义务 `{ob}`，但正文缺少对应的已登记 cite-pill 规范引文",
                    block_id=bid,
                    detail={"obligation": ob},
                )

        # Gate 3B: Anti-fake-slot evidence check (rejects hollow `P-<slot_key>` claims!)
        if not is_valid_gap:
            for csk in proof["claimed_slots"]:
                canon_csk = aliases.get(csk, csk)
                sl = confirmed_map.get(canon_csk) or confirmed_map.get(csk)
                if sl is None:
                    # Claimed a missing/non-existent slot as factual proof in a ready block!
                    _add_check(
                        "PROOF_FAKE_SLOT_EVIDENCE",
                        "error",
                        f"段落「{blk.get('title') or bid}」声明引用参数 `{csk}`，但该参数在项目台账中未核定或不存在（缺数应诚实留白，严禁伪造交证）",
                        block_id=bid,
                        detail={"slot_key": csk, "reason": "unconfirmed_or_missing"},
                    )
                    continue
                val_tokens = _extract_numeric_tokens(sl.get("value"))
                in_chip = (csk in b_chip_keys) or (canon_csk in b_chip_keys)
                in_prose = any(tok in plain_text for tok in val_tokens if tok)
                if not in_chip and not in_prose:
                    _add_check(
                        "PROOF_FAKE_SLOT_EVIDENCE",
                        "error",
                        f"段落「{blk.get('title') or bid}」声称交证参数 `{csk}`（核定值 {sl.get('value')}），但正文既无对应 slot-chip 也未出现真实数值（判定为伪证据）",
                        block_id=bid,
                        detail={"slot_key": csk, "expected_value": str(sl.get("value")), "reason": "value_absent"},
                    )

        # Gate 3C: Anti-fake-thesis evidence check (rejects hollow `〔T1〕` / `thesis_ids` tagging!)
        verified_block_theses: List[str] = []
        for tid in proof["thesis_ids"]:
            if is_valid_gap:
                verified_block_theses.append(tid)
                covered_theses.add(tid)
                continue
            ok_t, why_t = _thesis_substantiated_in_block(tid, plain_text, b_chip_keys, b_valid_cite_norms)
            if ok_t:
                verified_block_theses.append(tid)
                covered_theses.add(tid)
            else:
                t_title = (theses_by_id.get(tid) or {}).get("title") or tid
                _add_check(
                    "PROOF_FAKE_THESIS_EVIDENCE",
                    "error",
                    f"段落「{blk.get('title') or bid}」声称支撑全篇主线 `{tid}`（{t_title}），但正文未包含任何关联参数、规范或主线核心论据（判定为伪交证）",
                    block_id=bid,
                    detail={"thesis_id": tid, "reason": why_t},
                )

        # Also check implicit natural substantiation for chapter-required theses (zero cognitive overload on Flash!)
        if stage == "ready" and len(plain_text.strip()) >= 40:
            for req_tid in required_theses:
                if req_tid in covered_theses:
                    continue
                ok_imp, _ = _thesis_substantiated_in_block(req_tid, plain_text, b_chip_keys, b_valid_cite_norms)
                if ok_imp:
                    covered_theses.add(req_tid)
                    if req_tid not in verified_block_theses:
                        verified_block_theses.append(req_tid)

        # Check residual proof anchor leak inside cleaned_html (safety double-check)
        leaks = check_zero_proof_anchor_leak(cleaned_html)
        if leaks:
            _add_check(
                "PROOF_ANCHOR_LEAK",
                "error",
                f"段落「{blk.get('title') or bid}」正文残留未剥离交证锚点：{', '.join(leaks[:4])}",
                block_id=bid,
                detail={"leaks": leaks[:6]},
            )

        proof["verified_theses"] = verified_block_theses
        proof["is_valid_gap"] = is_valid_gap
        proof["proof_passed"] = bid not in failed_block_ids
        block_proofs[bid] = proof

        # Build DAG claim_binding entry for this block (links watched_keys + assertions + theses)
        watched_keys = sorted(
            {
                aliases.get(k, k)
                for k in (b_all_slot_keys | set(b_gap_keys))
                if k and (k in confirmed_map or aliases.get(k, k) in confirmed_map or k in missing_set)
            }
        )
        matched_aids = _match_assertion_ids_for_keys(watched_keys, assertions)
        if watched_keys or matched_aids or verified_block_theses:
            claim_bindings.append(
                {
                    "id": f"cb_{bid}",
                    "block_id": bid,
                    "chapter_id": cid,
                    "assertion_ids": matched_aids,
                    "watched_keys": watched_keys,
                    "status": "clean",
                    "last_eval": {
                        "verified_theses": verified_block_theses,
                        "evidence_types": proof["evidence_types"],
                        "is_valid_gap": is_valid_gap,
                    },
                }
            )

    # Gate 1: Check chapter-level spine thesis coverage
    missing_theses: List[str] = []
    for req_tid in required_theses:
        if req_tid in covered_theses:
            continue
        # Gate 4: If thesis's anchor_slots are missing and covered by chapter gap blocks, pass honestly!
        t_obj = theses_by_id.get(req_tid) or {}
        t_anchors = {aliases.get(str(k), str(k)) for k in (t_obj.get("anchor_slots") or []) if k}
        if t_anchors and (t_anchors & (chapter_gap_slots | missing_set)) and gap_blocks:
            covered_theses.add(req_tid)
            continue
        missing_theses.append(req_tid)
        t_title = t_obj.get("title") or req_tid
        t_stmt = str(t_obj.get("statement") or "")[:60]
        _add_check(
            "PROOF_MISSING_THESIS",
            "error",
            f"本章未覆盖论证脊梁主线 `{req_tid}`（{t_title}：{t_stmt}），请在本章相关段落结合核定参数与规范落位论证（缺料则诚实留白）",
            block_id=None,
            detail={"thesis_id": req_tid, "title": t_title},
        )

    # Gate 2: Check chapter-level mandatory obligation / clause closure
    missing_obligations: List[str] = []
    chapter_plain_norm = _norm_code(" ".join(_strip_html(str(b.get("html_content") or "")) for b in (blocks or []) if isinstance(b, dict)))
    for raw_ob in req_obligations:
        ob_clean = re.sub(r"^O[-_:]", "", raw_ob).strip()
        ob_norm = _norm_code(ob_clean)
        # Extract standard code prefix (before § or space) so GB 50099-2011 §4.3.2 matches pill GB 50099-2011
        std_part = re.split(r"[§第]", ob_clean)[0].strip()
        std_norm = _norm_code(std_part)
        # Match against verified cite-pills (preferred) or standard code in pills
        hit_pill = any(
            (ob_norm and (ob_norm in cn or cn in ob_norm))
            or (len(std_norm) >= 4 and std_norm in cn)
            for cn in chapter_valid_cite_norms
        )
        # Also allow registered ref_id match if raw_ob was a ref_id
        if not hit_pill and ob_clean in refs_by_id:
            code_n = _norm_code(str(refs_by_id[ob_clean].get("code") or ""))
            hit_pill = bool(code_n and any(code_n in cn for cn in chapter_valid_cite_norms))
        if hit_pill:
            covered_obligations.add(raw_ob)
            continue
        # Gate 4: If all chapter blocks are honest pending gap blocks due to missing data, allow gap closure!
        if gap_blocks and all(
            (str(b.get("stage") or "ready").lower() == "pending")
            for b in (blocks or [])
            if isinstance(b, dict)
        ):
            covered_obligations.add(raw_ob)
            continue
        # If the norm code itself isn't registered in current_refs at all, warn rather than false-blocking!
        norm_registered = (
            not current_refs
            or (ob_clean in refs_by_id)
            or (std_norm in refs_norm_codes)
            or any(len(std_norm) >= 4 and std_norm in rk for rk in refs_norm_codes)
        )
        missing_obligations.append(raw_ob)
        _add_check(
            "PROOF_MISSING_OBLIGATION",
            "error" if norm_registered else "warning",
            f"本章缺少强制条款/规范义务 `{raw_ob}` 的合法 cite-pill 交证引文",
            block_id=None,
            detail={"obligation": raw_ob, "in_prose_plain": bool(len(std_norm) >= 4 and std_norm in chapter_plain_norm)},
        )

    errors = [c for c in checks if c.get("severity") == "error"]
    warnings = [c for c in checks if c.get("severity") != "error"]
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    return {
        "passed": len(errors) == 0,
        "chapter_id": cid,
        "elapsed_ms": elapsed_ms,
        "acceptable_evidence": list(ACCEPTABLE_EVIDENCE),
        "checks": checks,
        "errors": errors,
        "warnings": warnings,
        "failed_block_ids": failed_block_ids,
        "block_proofs": block_proofs,
        "claim_bindings": claim_bindings,
        "covered_theses": sorted(covered_theses),
        "missing_theses": missing_theses,
        "covered_obligations": sorted(covered_obligations),
        "missing_obligations": missing_obligations,
        "gap_blocks": gap_blocks,
        "summary": {
            "pass": len(errors) == 0,
            "error_count": len(errors),
            "warning_count": len(warnings),
            "blocks_verified": len(block_proofs),
            "claim_bindings_count": len(claim_bindings),
            "gap_blocks_count": len(gap_blocks),
            "elapsed_ms": elapsed_ms,
        },
    }


def persist_chapter_claim_bindings(
    db: Any,
    project_id: str,
    chapter_id: str,
    claim_bindings: Sequence[Dict[str, Any]],
) -> int:
    """Persist proof_ledger-derived claim_bindings to SQLite v2 so dag_engine tracks block-level claims."""
    if not db or not project_id or not claim_bindings:
        return 0
    saved = 0
    if hasattr(db, "upsert_claim_binding"):
        for cb in claim_bindings:
            if not isinstance(cb, dict) or not cb.get("block_id"):
                continue
            try:
                db.upsert_claim_binding(project_id, cb)
                saved += 1
            except Exception:
                continue
        return saved

    # Direct SQLite fallback when db lacks helper
    if hasattr(db, "_connect") and hasattr(db, "project_db_path"):
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        try:
            with db._connect(db.project_db_path(project_id)) as conn:
                for cb in claim_bindings:
                    if not isinstance(cb, dict) or not cb.get("block_id"):
                        continue
                    cid_row = str(cb.get("id") or f"cb_{cb['block_id']}")
                    conn.execute(
                        """
                        INSERT INTO claim_bindings (
                            id, block_id, chapter_id, assertion_ids_json, watched_keys_json,
                            status, last_eval_json, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(id) DO UPDATE SET
                            chapter_id=excluded.chapter_id,
                            assertion_ids_json=excluded.assertion_ids_json,
                            watched_keys_json=excluded.watched_keys_json,
                            status=excluded.status,
                            last_eval_json=excluded.last_eval_json,
                            updated_at=excluded.updated_at
                        """,
                        (
                            cid_row,
                            str(cb["block_id"]),
                            str(cb.get("chapter_id") or chapter_id),
                            json.dumps(list(cb.get("assertion_ids") or []), ensure_ascii=False),
                            json.dumps(list(cb.get("watched_keys") or []), ensure_ascii=False),
                            str(cb.get("status") or "clean"),
                            json.dumps(cb.get("last_eval") or {}, ensure_ascii=False),
                            now,
                        ),
                    )
                    saved += 1
        except Exception:
            pass
    return saved


def format_proof_errors_for_heal(proof_result: Optional[Dict[str, Any]], *, max_items: int = 10) -> str:
    """Format proof_ledger errors into concise, actionable 3-part self-heal instructions for Flash."""
    if not isinstance(proof_result, dict):
        return ""
    errs = proof_result.get("errors") or []
    if not errs:
        return ""
    lines: List[str] = []
    for e in errs[:max_items]:
        code = str(e.get("code") or "PROOF_ERR")
        bid = str(e.get("block_id") or "章节级")
        msg = str(e.get("message") or "").strip()
        lines.append(f"- [{code}] block={bid} | {msg}")
    return "\n".join(lines)

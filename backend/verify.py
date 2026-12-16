"""Deterministic V1-V10 hard-gate verifier and auto-fixer for 1212zz-可研智写工作台."""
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
    r"(?:总投资|估算总投资|工程费用|总建筑面积|地上建筑面积|地下建筑面积|总用地面积)\s*(?:约|为|达|共计|约合)?\s*([\d,]+(?:\.\d+)?)\s*(?:万元|亿元|m²|㎡|平方米)"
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

    findings: List[Dict[str, Any]] = []
    chapter_ref_coverage: Dict[str, Set[str]] = {}
    chapter_has_ready: Dict[str, bool] = {}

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

        # V1: Citation grounding check (zero-false-positive normalized alias matching)
        for m in _CITE_PILL_RE.finditer(html):
            rid = m.group(1).strip()
            pill_label = _strip_html(m.group(2))
            cov.add(rid)
            cov.add(_norm_code(rid))
            rid_keys = _ref_match_keys(rid)
            cov.update(rid_keys)

            matched_ref = None
            if rid in ref_ids_set:
                matched_ref = next((r for r in refs if r["id"] == rid), None)
            elif _norm_code(rid) in ref_norm_codes:
                matched_ref = ref_norm_codes[_norm_code(rid)]
            else:
                for rk in rid_keys:
                    if rk in ref_alias_index:
                        matched_ref = ref_alias_index[rk]
                        break
                # Prefix match for codes like GB55019 -> gb550192021 (only for >=5-char alphanumeric std codes)
                if matched_ref is None:
                    for rk in rid_keys:
                        if len(rk) >= 5 and re.search(r"[a-z]", rk) and re.search(r"\d", rk):
                            for ak, robj in ref_alias_index.items():
                                if ak.startswith(rk) or rk.startswith(ak) and len(ak) >= 5:
                                    matched_ref = robj
                                    break
                        if matched_ref is not None:
                            break
                # Also allow exact normalized match on pill display code if it's a registered standard code
                if matched_ref is None and pill_label:
                    for pk in _ref_match_keys(pill_label):
                        if pk in ref_alias_index and len(pk) >= 5:
                            matched_ref = ref_alias_index[pk]
                            break

            if matched_ref is not None:
                cov.add(matched_ref["id"])
                cov.add(_norm_code(matched_ref["code"]))
                cov.update(_ref_match_keys(matched_ref["code"]))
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

        # V2: Unsourced hardcoded key metrics outside SlotChip
        plain_no_chips = _strip_chips_and_cites(html)
        for m in _V2_METRIC_RE.finditer(plain_no_chips):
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
                "title": "V1–V10 确定性硬伤修复建议",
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

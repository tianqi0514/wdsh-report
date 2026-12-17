"""Norm Freshness Watcher & Soft/Hard Volatility Governance (Plan C Ch12 + volatility.yaml).

Enforces 7 soft-constraint TTL classes (V1 90d / V2 120d / V3 180d / V4 180d / V5 365d / V6 365d / V7 180d),
persists norm status into workbench.db `norm_watch_status`, routes all online checks through `query_sanitizer`
(physically blocking external lookups under `air_gapped`), and provides C21 cited-norm freshness verification.
"""
from __future__ import annotations

import os
import re
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

import yaml

from . import pack_registry
from . import query_sanitizer as qs
from .db import WorkbenchDB, make_id, utc_now

DEFAULT_STALENESS_WINDOW_DAYS = 90

DEFAULT_VOLATILE_CLASSES: Dict[str, Dict[str, Any]] = {
    "V1_norm_version": {
        "cn": "规范/标准的版本号",
        "ttl_days": 90,
        "volatility": "soft",
        "replace_by": ["SEARCH", "客户素材"],
        "on_replace": "更新编号与颁布年份，并复核引用的条款号在新版中是否保持一致",
    },
    "V2_policy_document": {
        "cn": "政策/规划/批复的文号与有效期",
        "ttl_days": 120,
        "volatility": "soft",
        "replace_by": ["SEARCH", "客户素材"],
        "on_replace": "标明新文与旧文的替代/补充/并行关系并更新文号",
    },
    "V3_index_quota": {
        "cn": "面积定额、用地指标、配建比例",
        "ttl_days": 180,
        "volatility": "soft",
        "replace_by": ["SEARCH", "客户素材"],
        "on_replace": "更新定额后必须触发 DAG 重算（simulate/commit）",
    },
    "V4_price_cost": {
        "cn": "单方造价、材料价格、费率",
        "ttl_days": 180,
        "volatility": "soft",
        "replace_by": ["SEARCH", "客户素材"],
        "on_replace": "同步更新价格年份口径并重算投资估算",
    },
    "V5_statistics": {
        "cn": "统计数据与区域背景数据",
        "ttl_days": 365,
        "volatility": "soft",
        "replace_by": ["SEARCH", "客户素材"],
        "on_replace": "注明统计公报年份与来源机构",
    },
    "V6_benchmark": {
        "cn": "同类项目对标值",
        "ttl_days": 365,
        "volatility": "soft",
        "replace_by": ["SEARCH"],
        "on_replace": "超期对标案例宁可不对标，待更新同类样本",
    },
    "V7_org_public_info": {
        "cn": "建设单位的公开信息",
        "ttl_days": 180,
        "volatility": "soft",
        "replace_by": ["客户素材"],
        "search_replace_forbidden": True,
        "on_replace": "仅允许以客户正式素材更新，严禁凭公网检索单方改写建设单位口径",
    },
}


def load_volatile_classes(config: Any = None) -> Dict[str, Dict[str, Any]]:
    """Load volatility.yaml via yaml.safe_load if present alongside packs/pack-factory, merged onto defaults."""
    out = {k: dict(v) for k, v in DEFAULT_VOLATILE_CLASSES.items()}
    candidates: List[Path] = []
    env_vol = os.environ.get("W1212_VOLATILITY_YAML", "").strip()
    if env_vol:
        candidates.append(Path(env_vol))
    if config is not None:
        packs_dir = getattr(config, "packs_dir", None)
        if packs_dir is not None:
            candidates.append(Path(packs_dir) / "volatility.yaml")
            candidates.append(Path(packs_dir).parent / "pack-factory" / "core" / "references" / "volatility.yaml")
    candidates.append(Path(__file__).resolve().parent.parent / "packs" / "volatility.yaml")

    for p in candidates:
        if p.is_file():
            try:
                raw = yaml.safe_load(p.read_text(encoding="utf-8"))
                if isinstance(raw, dict) and isinstance(raw.get("volatile_classes"), dict):
                    for k, v in raw["volatile_classes"].items():
                        if isinstance(v, dict):
                            merged = dict(out.get(str(k), {}))
                            merged.update(
                                {
                                    "cn": str(v.get("cn") or merged.get("cn") or k),
                                    "ttl_days": int(v.get("ttl_days") or merged.get("ttl_days") or 90),
                                    "volatility": "soft",
                                    "replace_by": list(v.get("replace_by") or merged.get("replace_by") or ["SEARCH"]),
                                    "on_replace": str(v.get("on_replace") or merged.get("on_replace") or ""),
                                }
                            )
                            out[str(k)] = merged
                    break
            except Exception:
                continue
    return out


def _parse_iso_date(raw: Optional[str]) -> Optional[date]:
    s = str(raw or "").strip()
    if not s:
        return None
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})", s)
    if not m:
        return None
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def _norm_code_key(code: str) -> str:
    return re.sub(r"[\s\-_/（）()《》【】\[\]〔〕]+", "", str(code or "")).upper()


def _evaluate_freshness(item: Dict[str, Any], ref_date: date) -> Dict[str, Any]:
    raw_status = str(item.get("status") or "in_use_unverified").strip().lower()
    sup_by = str(item.get("superseded_by") or "").strip()
    verified_at = str(item.get("verified_at") or "").strip()
    ttl_days = int(item.get("staleness_days") or DEFAULT_STALENESS_WINDOW_DAYS)
    code = str(item.get("code") or item.get("norm_id") or "")

    v_date = _parse_iso_date(verified_at)
    age_days: Optional[int] = (ref_date - v_date).days if v_date is not None else None

    if raw_status in {"superseded", "obsolete"} or sup_by:
        eff_status = "superseded"
        needs_review = True
    elif raw_status == "repealed":
        eff_status = "repealed"
        needs_review = True
    elif v_date is not None:
        if age_days is not None and age_days > ttl_days:
            eff_status = "stale"
            needs_review = True
        else:
            eff_status = "verified_current"
            needs_review = False
    else:
        eff_status = "in_use_unverified"
        needs_review = True

    soft_replace_trace = ""
    if eff_status in {"superseded", "repealed"}:
        if sup_by:
            soft_replace_trace = f"软约束已按新版替换：{code} → {sup_by} · 提示：请复核条款号映射"
        else:
            soft_replace_trace = f"软约束提醒：{code} 已废止/失效，请按现行国标或地方通规替换并复核条款号"

    out = dict(item)
    out["raw_status"] = raw_status
    out["status"] = eff_status
    out["age_days"] = age_days
    out["overdue_days"] = max(0, age_days - ttl_days) if (age_days is not None and age_days > ttl_days) else 0
    out["staleness_days"] = ttl_days
    out["needs_review"] = needs_review
    out["soft_replace_trace"] = soft_replace_trace
    return out


def _collect_pack_norms(
    db: WorkbenchDB,
    pack_id: Optional[str] = None,
) -> List[Dict[str, Any]]:
    packs_to_scan: List[str]
    if pack_id:
        packs_to_scan = [str(pack_id)]
    else:
        packs_to_scan = [p["pack_id"] for p in pack_registry.list_packs(db.config)]

    merged: Dict[str, Dict[str, Any]] = {}
    for pid in packs_to_scan:
        try:
            pack = pack_registry.get_pack(pid, config=db.config)
        except Exception:
            continue
        # Known superseded mapping from mandatory_official.yaml
        sup_map: Dict[str, str] = {}
        for sp in pack.superseded_standards:
            oc = _norm_code_key(sp.get("old_code") or "")
            nc = str(sp.get("new_code") or "").strip()
            if oc and nc:
                sup_map[oc] = nc

        for nid, nrec in pack.norms_registry.items():
            rec = dict(nrec)
            nk = _norm_code_key(rec.get("code") or "")
            if nk in sup_map and not rec.get("superseded_by"):
                rec["status"] = "superseded"
                rec["superseded_by"] = sup_map[nk]
            merged[nid] = rec
    return list(merged.values())


def list_norm_watch(
    db: WorkbenchDB,
    pack_id: Optional[str] = None,
    project_id: Optional[str] = None,
    today: Optional[date] = None,
) -> Dict[str, Any]:
    """Return merged norm watch status across pack norms.yaml/standards_kb + persisted DB status."""
    ref_date = today or datetime.now(timezone.utc).date()
    eff_pack = pack_id
    if not eff_pack and project_id:
        proj = db.get_project(project_id)
        if proj:
            eff_pack = str(proj.get("pack_id") or "")

    pack_norms = _collect_pack_norms(db, pack_id=eff_pack or None)
    by_id: Dict[str, Dict[str, Any]] = {str(n["norm_id"]): dict(n) for n in pack_norms}

    # Overlay persisted norm_watch_status rows from workbench.db
    persisted = db.list_norm_watch_status(pack_id=eff_pack or None)
    for row in persisted:
        nid = str(row["norm_id"])
        if nid in by_id:
            base = dict(by_id[nid])
            for k in ("status", "superseded_by", "verified_at", "verified_source", "staleness_days", "last_checked_at", "volatility", "code", "title"):
                if row.get(k) not in (None, ""):
                    base[k] = row[k]
            by_id[nid] = base
        else:
            by_id[nid] = dict(row)

    # Also overlay project-level ref_sources if project_id provided (e.g., superseded or user-uploaded refs)
    if project_id:
        try:
            for r in db.list_refs(project_id):
                rid = str(r.get("id") or "")
                if rid and rid not in by_id:
                    st_raw = str(r.get("status") or "current").strip().lower()
                    sup_by = str(r.get("superseded_by") or "").strip()
                    by_id[rid] = {
                        "norm_id": rid,
                        "pack_id": eff_pack or "",
                        "code": str(r.get("code") or rid),
                        "title": str(r.get("title") or r.get("code") or rid),
                        "volatility": "soft",
                        "volatile_class": "V2_policy_document" if r.get("ref_type") in {"policy", "local", "uploaded"} else "V1_norm_version",
                        "status": "superseded" if (st_raw in {"superseded", "obsolete", "repealed"} or sup_by) else "in_use_unverified",
                        "superseded_by": sup_by,
                        "verified_at": "",
                        "verified_source": str(r.get("url") or ""),
                        "staleness_days": DEFAULT_STALENESS_WINDOW_DAYS,
                        "last_checked_at": "",
                    }
        except Exception:
            pass

    items: List[Dict[str, Any]] = [_evaluate_freshness(v, ref_date) for v in by_id.values()]
    # Sort: superseded/repealed first, then stale, then unverified, then verified_current
    order_rank = {"superseded": 0, "repealed": 0, "stale": 1, "in_use_unverified": 2, "verified_current": 3}
    items.sort(key=lambda x: (order_rank.get(x["status"], 9), str(x.get("code") or "")))

    summary = {
        "total": len(items),
        "verified_current": sum(1 for x in items if x["status"] == "verified_current"),
        "stale": sum(1 for x in items if x["status"] == "stale"),
        "superseded": sum(1 for x in items if x["status"] in {"superseded", "repealed"}),
        "unverified": sum(1 for x in items if x["status"] == "in_use_unverified"),
    }
    eff_sec, sys_floor = qs.get_effective_security_mode(db, project_id)
    return {
        "items": items,
        "summary": summary,
        "staleness_window_days": DEFAULT_STALENESS_WINDOW_DAYS,
        "volatile_classes": load_volatile_classes(db.config),
        "security_mode": eff_sec,
        "system_floor": sys_floor,
        "web_check_allowed": eff_sec != "air_gapped",
    }


def run_norm_watch(
    db: WorkbenchDB,
    pack_id: Optional[str] = None,
    norm_ids: Optional[Sequence[str]] = None,
    project_id: Optional[str] = None,
    ai_engine: Any = None,
    today: Optional[date] = None,
) -> Dict[str, Any]:
    """Run read-only freshness watch (respecting air_gapped / private_vpc via query_sanitizer) and persist status."""
    ref_date = today or datetime.now(timezone.utc).date()
    now_iso = utc_now()
    today_str = ref_date.strftime("%Y-%m-%d")
    eff_sec, _floor = qs.get_effective_security_mode(db, project_id)

    current = list_norm_watch(db, pack_id=pack_id, project_id=project_id, today=ref_date)
    target_set = {str(x).strip() for x in (norm_ids or []) if str(x).strip()}
    targets = [
        it for it in current["items"]
        if (not target_set or it["norm_id"] in target_set or it["code"] in target_set)
    ]

    online_checked = 0
    blocked_reason = ""
    checked_ids: List[str] = []

    if eff_sec == "air_gapped":
        # Physically block outbound network check and record auditable block event
        gate = qs.assert_outbound_allowed(
            "https://api.tavily.com/search",
            kind="web",
            mode=eff_sec,
            query=f"norm_watcher:{pack_id or 'all'}",
            project_id=project_id,
            db=db,
            target_service="norm_watcher",
            actor="norm_watcher",
        )
        blocked_reason = str(gate.get("code") or "AIR_GAPPED_BLOCKED")
        # Still persist local registry/superseded snapshot cleanly without touching network
        for it in targets:
            db.upsert_norm_watch_status(
                {
                    "norm_id": it["norm_id"],
                    "pack_id": it.get("pack_id") or pack_id or "",
                    "code": it["code"],
                    "title": it.get("title") or it["code"],
                    "volatility": it.get("volatility") or "soft",
                    "status": it["raw_status"] if it["raw_status"] in {"verified_current", "superseded", "repealed"} else "in_use_unverified",
                    "superseded_by": it.get("superseded_by") or "",
                    "verified_at": it.get("verified_at") or "",
                    "verified_source": it.get("verified_source") or "",
                    "staleness_days": int(it.get("staleness_days") or DEFAULT_STALENESS_WINDOW_DAYS),
                    "last_checked_at": now_iso,
                }
            )
            checked_ids.append(it["norm_id"])
    else:
        ai_cfg = ai_engine.is_configured() if (ai_engine is not None and hasattr(ai_engine, "is_configured")) else {}
        can_tavily = bool(ai_cfg.get("tavily_configured")) and hasattr(ai_engine, "tavily_policy_search")
        for it in targets[:20]:
            new_status = str(it.get("raw_status") or "in_use_unverified")
            new_sup = str(it.get("superseded_by") or "")
            new_ver_at = str(it.get("verified_at") or "")
            new_ver_src = str(it.get("verified_source") or "")

            if new_status not in {"superseded", "repealed"} and can_tavily and project_id:
                query_text = f"{it['code']} {it.get('title', '')} 现行 有效 废止 替代".strip()
                gate = qs.assert_outbound_allowed(
                    "https://api.tavily.com/search",
                    kind="web",
                    mode=eff_sec,
                    query=query_text,
                    project_id=project_id,
                    db=db,
                    target_service="norm_watcher",
                    actor="norm_watcher",
                )
                if gate.get("allowed"):
                    try:
                        hits = ai_engine.tavily_policy_search(project_id, gate.get("sanitized_query") or query_text) or []
                        online_checked += 1
                        if hits:
                            combined = " ".join(
                                f"{h.get('code', '')} {h.get('title', '')} {h.get('summary', '')}"
                                for h in hits[:3]
                                if isinstance(h, dict)
                            )
                            first_url = str((hits[0] if isinstance(hits[0], dict) else {}).get("url") or "")
                            if any(w in combined for w in ("已废止", "废止", "替代", "作废")):
                                new_status = "superseded"
                                m_new = re.search(r"(GB/?T?\s*5\d{4}-\d{4}|JGJ/?T?\s*\d+-\d{4}|建标\s*\d+-\d{4})", combined)
                                if m_new and _norm_code_key(m_new.group(1)) != _norm_code_key(it["code"]):
                                    new_sup = m_new.group(1)
                            elif any(w in combined for w in ("现行", "实施", "发布", "有效")):
                                new_status = "verified_current"
                                new_ver_at = today_str
                                if first_url:
                                    new_ver_src = first_url
                    except Exception:
                        pass

            db.upsert_norm_watch_status(
                {
                    "norm_id": it["norm_id"],
                    "pack_id": it.get("pack_id") or pack_id or "",
                    "code": it["code"],
                    "title": it.get("title") or it["code"],
                    "volatility": it.get("volatility") or "soft",
                    "status": new_status,
                    "superseded_by": new_sup,
                    "verified_at": new_ver_at,
                    "verified_source": new_ver_src,
                    "staleness_days": int(it.get("staleness_days") or DEFAULT_STALENESS_WINDOW_DAYS),
                    "last_checked_at": now_iso,
                }
            )
            checked_ids.append(it["norm_id"])

    refreshed = list_norm_watch(db, pack_id=pack_id, project_id=project_id, today=ref_date)
    refreshed["checked_count"] = len(checked_ids)
    refreshed["online_checked"] = online_checked
    refreshed["blocked_reason"] = blocked_reason
    return refreshed


def check_c21_cited_norms(
    db: WorkbenchDB,
    project_id: str,
    blocks: Sequence[Dict[str, Any]],
    refs: Sequence[Dict[str, Any]],
    pack_id: str = "edu-school",
    today: Optional[date] = None,
) -> List[Dict[str, Any]]:
    """C21_volatile_verified: check ONLY norms actually cited in report blocks for stale/superseded/repealed status."""
    watch = list_norm_watch(db, pack_id=pack_id, project_id=project_id, today=today)
    items = watch.get("items") or []
    # Only flag items that are explicitly stale (> TTL from verified_at) or superseded/repealed
    flagged = [it for it in items if it.get("status") in {"stale", "superseded", "repealed"}]
    if not flagged:
        return []

    by_id = {str(it["norm_id"]): it for it in flagged}
    by_code = {_norm_code_key(it["code"]): it for it in flagged if it.get("code")}
    ref_code_by_id = {str(r.get("id") or ""): _norm_code_key(r.get("code") or "") for r in refs}

    findings: List[Dict[str, Any]] = []
    seen_pairs: Set[Tuple[str, str]] = set()
    for blk in blocks:
        bid = str(blk.get("id") or "")
        cid = str(blk.get("chapter_id") or "")
        html_str = str(blk.get("html_content") or "")
        plain_norm = _norm_code_key(re.sub(r"<[^>]+>", " ", html_str))

        cited_ids: Set[str] = set(str(x) for x in (blk.get("ref_ids") or []) if x)
        cited_ids.update(re.findall(r'data-ref-id=["\']([^"\']+)["\']', html_str))

        matched_items: List[Dict[str, Any]] = []
        for rid in cited_ids:
            if rid in by_id:
                matched_items.append(by_id[rid])
            else:
                rk = ref_code_by_id.get(rid) or _norm_code_key(rid)
                if rk and rk in by_code:
                    matched_items.append(by_code[rk])
        for ck, it in by_code.items():
            if len(ck) >= 6 and ck in plain_norm and it not in matched_items:
                matched_items.append(it)

        for it in matched_items:
            pair = (bid, str(it["norm_id"]))
            if pair in seen_pairs:
                continue
            seen_pairs.add(pair)
            st = str(it.get("status") or "")
            code = str(it.get("code") or it["norm_id"])
            sup = str(it.get("superseded_by") or "")
            if st in {"superseded", "repealed"}:
                detail = (
                    f"正文引用的规范「{code}」已被新版「{sup}」替代（软约束自动替换建议，请复核条款号映射）。"
                    if sup
                    else f"正文引用的规范「{code}」已废止/失效，请按现行规范替换并核对条款号。"
                )
                findings.append(
                    {
                        "id": make_id("lint"),
                        "rule_id": "C21",
                        "severity": "error",
                        "chapter_id": cid,
                        "block_id": bid,
                        "title": f"C21 规范时效拦截：已引用废止/替代规范 {code}",
                        "detail": detail,
                        "matched_text": code,
                        "fix_action": f"替换为现行版本 {sup}" if sup else "核查并替换为现行有效规范",
                        "auto_fixable": bool(sup),
                        "status": "open",
                    }
                )
            elif st == "stale":
                age = it.get("age_days")
                ttl = it.get("staleness_days") or DEFAULT_STALENESS_WINDOW_DAYS
                findings.append(
                    {
                        "id": make_id("lint"),
                        "rule_id": "C21",
                        "severity": "warning",
                        "chapter_id": cid,
                        "block_id": bid,
                        "title": f"C21 规范保鲜期超限：{code} 已超 {ttl} 天未复核",
                        "detail": f"正文引用的软约束规范「{code}」上次核验于 {it.get('verified_at')}（距今 {age} 天，超过 {ttl} 天保鲜窗口），请出稿前复核现行有效性。",
                        "matched_text": code,
                        "fix_action": "在规范页点击「核验现行」或人工确认现行状态",
                        "auto_fixable": False,
                        "status": "open",
                    }
                )
    return findings

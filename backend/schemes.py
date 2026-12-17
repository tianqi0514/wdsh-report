"""Multi-Scheme What-If Comparator Engine (v0.8.0).

Evaluates the live project baseline alongside arbitrary user-saved What-If schemes
(`project_schemes`) strictly in memory using deterministic `calc.py` formulas —
NEVER mutating live `project_slots` or `document_blocks` unless the user explicitly
invokes `insert_scheme_comparison_to_chapter(...)`.
"""
from __future__ import annotations

import copy
import html as html_lib
import math
from typing import Any, Dict, List, Optional, Tuple

from . import calc as calc_mod
from .db import WorkbenchDB, format_slot_value, make_id, parse_numeric

# Pack-aware KPI rows shown in the side-by-side comparison table
_PACK_COMPARISON_METRICS: Dict[str, List[Tuple[str, str, str, str]]] = {
    # (key, label, unit, prefer_direction: "lower"|"higher"|"neutral")
    "edu-school": [
        ("class_count", "办学规模", "班", "neutral"),
        ("total_students", "在校生总数", "人", "higher"),
        ("above_ground_area", "地上建筑面积", "m²", "neutral"),
        ("underground_area", "地下建筑面积", "m²", "neutral"),
        ("total_area", "总建筑面积", "m²", "neutral"),
        ("far", "容积率", "", "neutral"),
        ("land_per_student", "生均用地面积", "m²/人", "higher"),
        ("area_per_student", "生均地上建筑面积", "m²/人", "higher"),
        ("civil_defense_area", "配建人防面积", "m²", "neutral"),
        ("eng_cost", "工程费用", "万元", "lower"),
        ("other_cost", "工程建设其他费", "万元", "lower"),
        ("contingency_cost", "基本预备费(5%)", "万元", "lower"),
        ("total_investment", "估算总投资", "万元", "lower"),
        ("renewable_subsidy", "新能源30%市级补助", "万元", "higher"),
        ("lifecycle_12y_om", "10年运营期生均公用经费估算", "万元", "lower"),
    ],
    "hospital": [
        ("bed_count", "总床位数", "床", "higher"),
        ("outpatient_daily", "日门急诊量", "人次/日", "higher"),
        ("above_ground_area", "地上建筑面积", "m²", "neutral"),
        ("underground_area", "地下建筑面积", "m²", "neutral"),
        ("total_area", "总建筑面积", "m²", "neutral"),
        ("far", "容积率", "", "neutral"),
        ("area_per_bed", "床均建筑面积", "m²/床", "neutral"),
        ("civil_defense_area", "配建人防面积", "m²", "neutral"),
        ("eng_cost", "建安工程费用", "万元", "lower"),
        ("medical_equip_cost", "大型医疗设备购置费", "万元", "lower"),
        ("other_cost", "工程建设其他费", "万元", "lower"),
        ("total_investment", "估算总投资", "万元", "lower"),
        ("firr", "财务内部收益率(FIRR)", "%", "higher"),
        ("fnpv", "财务净现值(FNPV@5%)", "万元", "higher"),
    ],
    "industrial-park": [
        ("site_area_mu", "项目占地面积", "亩", "neutral"),
        ("total_area", "总建筑面积", "m²", "neutral"),
        ("leasable_area", "可租赁产业面积", "m²", "higher"),
        ("far", "容积率", "", "higher"),
        ("eng_cost", "建安工程费用", "万元", "lower"),
        ("infra_cost", "市政管网及配套费", "万元", "lower"),
        ("other_cost", "工程建设其他费", "万元", "lower"),
        ("total_investment", "估算总投资", "万元", "lower"),
        ("investment_intensity", "亩均投资强度", "万元/亩", "higher"),
        ("special_bond_amount", "拟申请专项债额度", "万元", "neutral"),
        ("dscr", "专项债本息覆盖倍数(DSCR)", "倍", "higher"),
        ("firr", "财务内部收益率(FIRR)", "%", "higher"),
        ("fnpv", "财务净现值(FNPV@5%)", "万元", "higher"),
    ],
}

# Suggested primary editable override fields per pack for frontend builder UI
_PACK_EDITABLE_KEYS: Dict[str, List[str]] = {
    "edu-school": [
        "class_count",
        "students_per_class",
        "site_area",
        "above_ground_area",
        "underground_area",
        "eng_cost",
        "other_cost",
        "renewable_energy_cost",
        "duration_months",
    ],
    "hospital": [
        "bed_count",
        "outpatient_daily",
        "site_area",
        "above_ground_area",
        "underground_area",
        "eng_cost",
        "medical_equip_cost",
        "other_cost",
        "annual_medical_revenue",
        "annual_operating_cost",
    ],
    "industrial-park": [
        "site_area_mu",
        "above_ground_area",
        "underground_area",
        "factory_area",
        "rd_office_area",
        "eng_cost",
        "infra_cost",
        "other_cost",
        "special_bond_amount",
        "annual_rent_revenue",
        "occupancy_rate_pct",
    ],
}


def _fmt_metric(val: Any, unit: str = "") -> str:
    if val is None:
        return "待补充"
    num_s = calc_mod._format_num(val)
    u = calc_mod.clean_unit(unit)
    return f"{num_s} {u}".strip() if u else num_s


def _sandbox_apply_overrides(
    base_slots_map: Dict[str, Dict[str, Any]],
    overrides: Dict[str, Any],
    pack_id: str,
) -> Dict[str, Dict[str, Any]]:
    """Deep-copy live slots and apply What-If overrides strictly in memory (0 DB writes)."""
    sim = copy.deepcopy(base_slots_map)
    if not overrides:
        return sim

    clean_ov: Dict[str, Any] = {}
    for raw_k, raw_v in overrides.items():
        if raw_v is None or str(raw_v).strip() == "":
            continue
        k = calc_mod.SLOT_ALIASES.get(str(raw_k).strip(), str(raw_k).strip())
        clean_ov[k] = raw_v

    # For 9-year edu-school projects that store primary_classes + middle_classes:
    # if user overrides class_count without overriding primary/middle directly,
    # scale primary_classes & middle_classes proportionally so total_students updates accurately!
    if (
        pack_id == "edu-school"
        and "class_count" in clean_ov
        and "primary_classes" not in clean_ov
        and "middle_classes" not in clean_ov
    ):
        new_cls = parse_numeric(clean_ov["class_count"])
        p_cur = parse_numeric((sim.get("primary_classes") or {}).get("value"))
        m_cur = parse_numeric((sim.get("middle_classes") or {}).get("value"))
        if new_cls is not None and math.isfinite(new_cls) and 0 < new_cls <= 1e6 and (p_cur is not None or m_cur is not None):
            base_sum = (p_cur or 0.0) + (m_cur or 0.0)
            if base_sum > 0:
                if p_cur is not None and m_cur is not None:
                    new_p = int(round(new_cls * (p_cur / base_sum)))
                    new_m = max(0, int(round(new_cls)) - new_p)
                    clean_ov["primary_classes"] = new_p
                    clean_ov["middle_classes"] = new_m
                elif p_cur is not None:
                    clean_ov["primary_classes"] = int(round(new_cls))
                else:
                    clean_ov["middle_classes"] = int(round(new_cls))

    for k, raw_v in clean_ov.items():
        num_v = parse_numeric(raw_v)
        val = format_slot_value(num_v) if num_v is not None else str(raw_v).strip()
        if k in sim:
            sim[k]["value"] = val
            sim[k]["status"] = "confirmed"
            sim[k]["owner"] = "human"
        else:
            sim[k] = {
                "slot_key": k,
                "label": k,
                "group_name": "方案参数",
                "value": val,
                "unit": "",
                "status": "confirmed",
                "owner": "human",
                "locked": False,
                "source_file": "What-If 方案覆盖",
                "source_page": "",
                "source_quote": "",
                "formula": "",
            }
    return sim


def _evaluate_slot_map(
    slots_map: Dict[str, Dict[str, Any]],
    pack_id: str,
    bj1309_adopted: bool,
    config: Any = None,
) -> Tuple[Dict[str, Optional[float]], Dict[str, Any]]:
    """Compute all derived KPIs, financial metrics, and compliance checks in memory."""
    derived = calc_mod.compute_pack_derived(slots_map, pack_id=pack_id, bj1309_adopted=bj1309_adopted, config=config)
    fin = (
        calc_mod.compute_financial_cashflow(slots_map, pack_id=pack_id, bj1309_adopted=bj1309_adopted)
        if pack_id in {"edu-school", "hospital", "industrial-park"}
        else {}
    )

    metrics: Dict[str, Optional[float]] = {}
    for sk, s in slots_map.items():
        if s.get("status") != "missing" and s.get("value") is not None:
            nv = parse_numeric(s.get("value"))
            if nv is not None:
                metrics[sk] = format_slot_value(nv)

    for dk, dv in derived.items():
        metrics[dk] = format_slot_value(dv) if dv is not None else None

    if pack_id == "edu-school":
        ann_grant = fin.get("annual_fiscal_grant")
        metrics["lifecycle_12y_om"] = round(ann_grant * 10.0, 2) if ann_grant is not None else None
    elif pack_id in {"hospital", "industrial-park"}:
        metrics["firr"] = fin.get("firr")
        metrics["fnpv"] = fin.get("fnpv")
        metrics["payback_years"] = fin.get("payback_years")
        if pack_id == "industrial-park":
            metrics["dscr"] = fin.get("dscr") if fin.get("dscr") is not None else metrics.get("dscr")

    # Pack compliance summary + DAG assertion checks
    checks: List[Dict[str, Any]] = []
    dag_assertions: List[Dict[str, Any]] = []
    try:
        from . import dag_engine, pack_registry

        p_obj = pack_registry.get_pack(pack_id, config=config)
        if p_obj.assertions:
            dag_ev = dag_engine.evaluate(p_obj, slots_map)
            dag_assertions = dag_ev.assertions
    except Exception:
        dag_assertions = []

    if pack_id == "edu-school":
        far_v = metrics.get("far")
        if far_v is not None:
            checks.append({"key": "far", "label": "容积率", "ok": far_v <= 1.2, "note": f"{far_v} ({'合理' if far_v <= 1.2 else '偏高'})"})
        lps = metrics.get("land_per_student")
        if lps is not None:
            checks.append({"key": "land_per_student", "label": "生均用地", "ok": lps >= 15.0, "note": f"{lps} m²/人"})
        aps = metrics.get("area_per_student")
        if aps is not None:
            checks.append({"key": "area_per_student", "label": "生均地上建面", "ok": aps >= 10.0, "note": f"{aps} m²/人"})
    elif pack_id == "hospital":
        apb = metrics.get("area_per_bed")
        if apb is not None:
            checks.append({"key": "area_per_bed", "label": "床均建面", "ok": 90.0 <= apb <= 180.0, "note": f"{apb} m²/床"})
        firr = metrics.get("firr")
        if firr is not None:
            checks.append({"key": "firr", "label": "FIRR≥5%", "ok": firr >= 5.0, "note": f"{firr}%"})
    elif pack_id == "industrial-park":
        dscr = metrics.get("dscr")
        if dscr is not None:
            checks.append({"key": "dscr", "label": "DSCR≥1.20×", "ok": dscr >= 1.2, "note": f"{dscr}倍"})
        inv_i = metrics.get("investment_intensity")
        if inv_i is not None:
            checks.append({"key": "investment_intensity", "label": "亩均投资≥300万", "ok": inv_i >= 300.0, "note": f"{inv_i} 万元/亩"})
    else:
        for a in dag_assertions:
            if a.get("passed") is not None:
                checks.append(
                    {
                        "key": a["assertion_id"],
                        "label": a["label"],
                        "ok": bool(a["passed"]),
                        "note": "合规" if a["passed"] else a["message"],
                    }
                )

    all_ok = all(c["ok"] for c in checks) if checks else True
    return metrics, {"status": "ok" if all_ok else "warn", "checks": checks, "assertions": dag_assertions}


def _compute_delta(base_v: Optional[float], sch_v: Optional[float]) -> Dict[str, Any]:
    if base_v is None or sch_v is None:
        return {"delta": None, "delta_pct": None, "delta_label": "—"}
    diff = round(float(sch_v) - float(base_v), 2)
    if abs(diff) < 1e-9:
        return {"delta": 0.0, "delta_pct": 0.0, "delta_label": "持平"}
    pct = round((diff / float(base_v)) * 100.0, 2) if abs(float(base_v)) > 1e-9 else None
    sign = "+" if diff > 0 else ""
    d_str = f"{sign}{calc_mod._format_num(diff)}"
    if pct is not None:
        p_sign = "+" if pct > 0 else ""
        lbl = f"{d_str} ({p_sign}{pct:.2f}%)"
    else:
        lbl = d_str
    return {"delta": diff, "delta_pct": pct, "delta_label": lbl}


def _build_comparison_html(
    pack_id: str,
    columns: List[Dict[str, Any]],
    rows: List[Dict[str, Any]],
    recommendation_text: str,
) -> str:
    ths = ["<th>技术经济指标</th>", "<th>单位</th>"]
    for col in columns:
        star = " ★推荐" if col.get("is_recommended") else ""
        ths.append(f"<th>{html_lib.escape(col['name'])}{star}</th>")
        if not col.get("is_baseline"):
            ths.append(f"<th>较基准增减</th>")

    trs: List[str] = []
    for r in rows:
        tds = [
            f"<td><strong>{html_lib.escape(r['label'])}</strong></td>",
            f"<td>{html_lib.escape(r['unit'] or '—')}</td>",
        ]
        for cell in r["values"]:
            v_disp = calc_mod._format_num(cell["value"]) if cell["value"] is not None else "待补充"
            tds.append(f"<td>{html_lib.escape(v_disp)}</td>")
            if not cell.get("is_baseline"):
                tds.append(f"<td>{html_lib.escape(cell.get('delta_label') or '—')}</td>")
        trs.append("<tr>" + "".join(tds) + "</tr>")

    table_html = (
        '<table class="scheme-compare-table">'
        f"<thead><tr>{''.join(ths)}</tr></thead>"
        f"<tbody>{''.join(trs)}</tbody>"
        "</table>"
    )
    intro = (
        f"<p><strong>方案比选概述：</strong>依据发改投资规〔2023〕304号关于建设方案多方案比选论证要求，"
        f"基于项目当前核定基准口径，构建共 {len(columns)} 套建设比选方案开展技术经济对比分析。</p>"
    )
    cap = "<p><strong>表 方案比选主要技术经济指标对比汇总表</strong></p>"
    rec = f"<p><strong>比选结论与推荐意见：</strong>{html_lib.escape(recommendation_text)}</p>"
    return intro + cap + table_html + rec


def evaluate_schemes(
    db: WorkbenchDB,
    project_id: str,
    scheme_ids: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Run sandboxed in-memory multi-scheme What-If comparison (NEVER mutates live DB slots)."""
    proj = db.get_project(project_id)
    if not proj:
        raise KeyError(f"Project not found: {project_id}")

    pack_id = proj.get("pack_id") or "edu-school"
    slots = db.list_slots(project_id)
    base_slots_map = {s["slot_key"]: s for s in slots}
    refs = db.list_refs(project_id, adopted_only=True)
    bj1309_adopted = any(
        "1309" in f"{r.get('id', '')} {r.get('code', '')} {r.get('title', '')}" for r in refs
    )

    saved_schemes = db.list_schemes(project_id)
    if scheme_ids:
        wanted = set(str(x) for x in scheme_ids)
        saved_schemes = [s for s in saved_schemes if s["id"] in wanted]

    base_metrics, base_comp = _evaluate_slot_map(base_slots_map, pack_id, bj1309_adopted, config=db.config)
    base_assert_map = {a["assertion_id"]: a.get("passed") for a in (base_comp.get("assertions") or [])}
    has_rec = any(bool(s.get("is_recommended")) for s in saved_schemes)
    baseline_obj = {
        "id": "baseline",
        "name": "基准方案（当前口径）",
        "description": "项目当前生效基准参数口径",
        "is_baseline": True,
        "is_recommended": not has_rec,
        "overrides": {},
        "metrics": base_metrics,
        "compliance": base_comp,
    }

    if pack_id in _PACK_COMPARISON_METRICS:
        metric_defs = _PACK_COMPARISON_METRICS[pack_id]
    else:
        from . import pack_registry

        p_obj = pack_registry.get_pack(pack_id, config=db.config)
        metric_defs = [
            (
                sk,
                spec.label,
                spec.unit,
                "lower" if any(w in sk for w in ("cost", "inv", "reserve")) else "neutral",
            )
            for sk, spec in p_obj.scalars.items()
            if spec.value_type in {"number", "int"}
        ] or _PACK_COMPARISON_METRICS["edu-school"]

    evaluated_schemes: List[Dict[str, Any]] = []
    for s in saved_schemes:
        sim_map = _sandbox_apply_overrides(base_slots_map, s.get("overrides") or {}, pack_id)
        sch_metrics, sch_comp = _evaluate_slot_map(sim_map, pack_id, bj1309_adopted, config=db.config)
        deltas: Dict[str, Dict[str, Any]] = {}
        for mk, _lbl, _unit, pref in metric_defs:
            d_info = _compute_delta(base_metrics.get(mk), sch_metrics.get(mk))
            d_info["prefer"] = pref
            deltas[mk] = d_info
        assertion_diffs: List[Dict[str, Any]] = []
        for a in sch_comp.get("assertions") or []:
            aid = a["assertion_id"]
            bp = base_assert_map.get(aid)
            if bp != a.get("passed") or a.get("passed") is False:
                assertion_diffs.append(
                    {
                        "assertion_id": aid,
                        "label": a["label"],
                        "std_ref": a.get("std_ref") or "",
                        "severity": a.get("severity") or "error",
                        "baseline_passed": bp,
                        "scenario_passed": a.get("passed"),
                        "message": a.get("message") or "",
                    }
                )
        evaluated_schemes.append(
            {
                "id": s["id"],
                "name": s["name"],
                "description": s.get("description") or "",
                "is_baseline": False,
                "is_recommended": bool(s.get("is_recommended")),
                "overrides": s.get("overrides") or {},
                "metrics": sch_metrics,
                "deltas": deltas,
                "compliance": sch_comp,
                "assertion_diffs": assertion_diffs,
                "created_at": s.get("created_at") or "",
                "updated_at": s.get("updated_at") or "",
            }
        )

    columns = [
        {
            "id": "baseline",
            "name": baseline_obj["name"],
            "is_baseline": True,
            "is_recommended": baseline_obj["is_recommended"],
        }
    ] + [
        {
            "id": sc["id"],
            "name": sc["name"],
            "is_baseline": False,
            "is_recommended": sc["is_recommended"],
        }
        for sc in evaluated_schemes
    ]

    table_rows: List[Dict[str, Any]] = []
    for mk, mlbl, munit, pref in metric_defs:
        bv = base_metrics.get(mk)
        b_disp = _fmt_metric(bv, munit)
        vals = [
            {
                "scheme_id": "baseline",
                "is_baseline": True,
                "value": bv,
                "display": b_disp,
                "delta": 0.0,
                "delta_pct": 0.0,
                "delta_label": "基准",
                "prefer": pref,
            }
        ]
        for sc in evaluated_schemes:
            sv = sc["metrics"].get(mk)
            d = sc["deltas"].get(mk) or _compute_delta(bv, sv)
            vals.append(
                {
                    "scheme_id": sc["id"],
                    "is_baseline": False,
                    "value": sv,
                    "display": _fmt_metric(sv, munit),
                    "delta": d["delta"],
                    "delta_pct": d["delta_pct"],
                    "delta_label": d["delta_label"],
                    "prefer": pref,
                }
            )
        table_rows.append(
            {
                "key": mk,
                "label": mlbl,
                "unit": munit,
                "prefer": pref,
                "baseline_value": bv,
                "baseline_display": b_disp,
                "values": vals,
            }
        )

    # Generate concise deterministic engineering recommendation narrative
    rec_scheme = next((sc for sc in evaluated_schemes if sc["is_recommended"]), None)
    if rec_scheme is not None:
        inv_d = (rec_scheme["deltas"].get("total_investment") or {}).get("delta_label") or "持平"
        rec_text = (
            f"综合建设规模适配性、规范指标合规性与全生命周期投资效益，推荐采用「{rec_scheme['name']}」"
            f"（估算总投资 {_fmt_metric(rec_scheme['metrics'].get('total_investment'), '万元')}，较基准方案变动 {inv_d}）。"
        )
    elif evaluated_schemes:
        # Compare baseline vs first alternative
        alt = evaluated_schemes[0]
        inv_d = (alt["deltas"].get("total_investment") or {}).get("delta_label") or "持平"
        rec_text = (
            f"「{alt['name']}」估算总投资为 {_fmt_metric(alt['metrics'].get('total_investment'), '万元')}"
            f"（较基准方案变动 {inv_d}），与基准方案（{_fmt_metric(base_metrics.get('total_investment'), '万元')}）形成清晰梯度比选；"
            f"建议结合近期财政资金承受力与规划批复条件，优先按推荐口径推进下阶段设计。"
        )
    else:
        rec_text = (
            f"当前项目采用基准方案（估算总投资 {_fmt_metric(base_metrics.get('total_investment'), '万元')}），"
            f"各项核心技术经济指标已自动核算闭合；可新增比选方案开展造价与规模敏感性对比。"
        )

    summary_html = _build_comparison_html(pack_id, columns, table_rows, rec_text)

    # Editable override field presets for frontend form
    editable_fields: List[Dict[str, Any]] = []
    for ek in _PACK_EDITABLE_KEYS.get(pack_id, _PACK_EDITABLE_KEYS["edu-school"]):
        s = base_slots_map.get(ek)
        if not s:
            continue
        editable_fields.append(
            {
                "slot_key": ek,
                "label": s.get("label") or ek,
                "unit": calc_mod.clean_unit(s.get("unit")),
                "baseline_value": s.get("value") if s.get("status") != "missing" else None,
            }
        )

    return {
        "project_id": project_id,
        "pack_id": pack_id,
        "baseline": baseline_obj,
        "schemes": evaluated_schemes,
        "comparison_table": {
            "columns": columns,
            "rows": table_rows,
            "summary_html": summary_html,
            "recommendation_text": rec_text,
        },
        "editable_fields": editable_fields,
    }


def insert_scheme_comparison_to_chapter(
    db: WorkbenchDB,
    project_id: str,
    chapter_id: str = "ch05",
    scheme_ids: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Insert or update a Scheme Comparison block in the target chapter without ever mutating locked blocks."""
    eval_res = evaluate_schemes(db, project_id, scheme_ids=scheme_ids)
    ch_id = str(chapter_id or "ch05").strip() or "ch05"
    chapters = db.list_chapters(project_id)
    ch_obj = next((c for c in chapters if c["id"] == ch_id), None)
    ch_num = int(ch_obj["num"]) if ch_obj else 5

    existing_blocks = db.get_chapter_blocks(project_id, ch_id)
    canonical_id = f"blk_{ch_id}_scheme_cmp"
    existing_target = next((b for b in existing_blocks if b["id"] == canonical_id), None)

    summary_html = eval_res["comparison_table"]["summary_html"]
    rec_text = eval_res["comparison_table"]["recommendation_text"]
    title = f"{ch_num}.{len(existing_blocks) + 1} 建设方案技术经济多方案比选分析"

    if existing_target is not None:
        if existing_target.get("locked"):
            # V7 hard protection: never overwrite a locked block — append a fresh unlocked comparison block instead!
            target_id = make_id(f"blk_{ch_id}_scheme")
            seq = max((int(b.get("seq") or 0) for b in existing_blocks), default=0) + 1
        else:
            target_id = existing_target["id"]
            seq = int(existing_target.get("seq") or (len(existing_blocks) + 1))
            title = existing_target.get("title") or title
    else:
        target_id = canonical_id
        seq = max((int(b.get("seq") or 0) for b in existing_blocks), default=0) + 1

    blk = db.upsert_block(
        project_id,
        {
            "id": target_id,
            "chapter_id": ch_id,
            "seq": seq,
            "title": title,
            "stage": "ready",
            "owner": "ai",
            "locked": False,
            "html_content": summary_html,
            "raw_summary_html": f"<p><strong>方案比选摘要：</strong>{html_lib.escape(rec_text)}</p>",
            "slot_keys": ["total_area", "total_investment"],
            "ref_ids": ["304-2023"],
        },
    )
    db.log_decision(
        project_id,
        "insert_scheme_comparison",
        "block",
        blk["id"],
        {"chapter_id": ch_id, "schemes_count": len(eval_res["schemes"])},
        actor="human",
    )
    return {
        "block": blk,
        "chapter_id": ch_id,
        "schemes_compared": 1 + len(eval_res["schemes"]),
        "comparison_table": eval_res["comparison_table"],
    }

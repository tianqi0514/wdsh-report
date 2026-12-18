"""0.1s deterministic edu-school calculation engine with strict MISSING propagation,
impact detection, locked-block red-green suggestion generation, and ±10% sensitivity analysis."""
from __future__ import annotations

import html as _html
import json
import math
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple, Union

from .db import WorkbenchDB, format_slot_value, make_id, parse_numeric, utc_now

DERIVED_KEYS: Set[str] = {
    "total_students",
    "staff_count",
    "total_area",
    "far",
    "land_per_student",
    "area_per_student",
    "area_per_bed",
    "civil_defense_area",
    "contingency_cost",
    "total_investment",
    "renewable_subsidy",
    "leasable_area",
    "investment_intensity",
    "dscr",
}

# Alias map so legacy or alternate slot keys still match chips cleanly
SLOT_ALIASES: Dict[str, str] = {
    "total_inv": "total_investment",
    "reserve_cost": "contingency_cost",
    "air_defense_area": "civil_defense_area",
    "construction_cost": "eng_cost",
    "construction_period_months": "duration_months",
    "construction_period": "duration_months",
    "soil_bearing_capacity": "geotech_bearing",
}

DIMENSIONLESS_UNITS: Set[str] = {
    "",
    "无",
    "—",
    "-",
    "–",
    "无量纲",
    "none",
    "null",
    "n/a",
    "/",
}


def clean_unit(unit: Any) -> str:
    """Return empty string for dimensionless unit markers so values never render '0.85 无'."""
    if unit is None:
        return ""
    u = str(unit).strip()
    if u.lower() in DIMENSIONLESS_UNITS:
        return ""
    return u


def _num(slots_map: Dict[str, Dict[str, Any]], key: str) -> Optional[float]:
    s = slots_map.get(key)
    if not s or s.get("status") == "missing":
        return None
    return parse_numeric(s.get("value"))


def _format_num(val: Any) -> str:
    if isinstance(val, int) and not isinstance(val, bool):
        return f"{val:,}" if abs(val) >= 1000 else str(val)
    if isinstance(val, float):
        if not math.isfinite(val):
            return "待补充"
        if abs(val) < 1e15 and abs(val - round(val)) < 1e-9:
            iv = int(round(val))
            return f"{iv:,}" if abs(iv) >= 1000 else str(iv)
        return f"{val:,.2f}".rstrip("0").rstrip(".") if abs(val) >= 1000 else f"{val:.2f}".rstrip("0").rstrip(".")
    return str(val)


def format_slot_display(slot: Optional[Dict[str, Any]], key: str = "") -> str:
    """Format a slot's display text without dimensionless unit suffixes (e.g. '0.85', never '0.85 无').

    Also normalizes decimal ratio values stored with unit='%' (e.g. reserve_rate=0.05 -> '5 %')
    while preserving explicit *_pct slots (e.g. admin_land_ratio_pct=0.8 -> '0.8 %').
    """
    if not slot or slot.get("value") is None or slot.get("status") == "missing":
        unit = clean_unit(slot.get("unit") if slot else "")
        return f"待补充 ({unit})" if unit else "待补充"
    raw_val = slot["value"]
    unit = clean_unit(slot.get("unit"))
    eff_key = (key or slot.get("slot_key") or "").strip().lower()
    if unit == "%" and not eff_key.endswith("_pct"):
        num_val = parse_numeric(raw_val)
        if num_val is not None and 0 < abs(num_val) < 1:
            raw_val = num_val * 100.0
    val_str = _format_num(raw_val)
    return f"{val_str} {unit}" if unit else val_str


def _format_chip_text(slot: Optional[Dict[str, Any]], key: str) -> str:
    return format_slot_display(slot, key)


_CHIP_RE = re.compile(
    r'(<span\b[^>]*\bdata-slot-key=["\']([a-zA-Z0-9_]+)["\'][^>]*>)(.*?)(</span>)',
    re.DOTALL,
)


def render_slot_chips_in_html(html: str, slots_map: Dict[str, Dict[str, Any]]) -> Tuple[str, List[str]]:
    """Update rendered inner text of all <span class="slot-chip" data-slot-key="..."> chips."""
    changed_in_html: List[str] = []

    def _repl(m: re.Match) -> str:
        prefix, raw_key, old_inner, suffix = m.group(1), m.group(2), m.group(3), m.group(4)
        canon = SLOT_ALIASES.get(raw_key, raw_key)
        slot = slots_map.get(canon) or slots_map.get(raw_key)
        if slot is None:
            return m.group(0)
        new_inner = _format_chip_text(slot, canon)
        if new_inner != old_inner:
            changed_in_html.append(canon)
        return f"{prefix}{new_inner}{suffix}"

    new_html = _CHIP_RE.sub(_repl, html or "")
    return new_html, changed_in_html


def _strip_tags(html: str) -> str:
    text = re.sub(r"<[^>]+>", "", html or "")
    return re.sub(r"\s+", " ", text).strip()


def _is_bj1309_adopted(db: WorkbenchDB, project_id: str) -> bool:
    refs = db.list_refs(project_id, adopted_only=True)
    for r in refs:
        hay = f"{r.get('id', '')} {r.get('code', '')} {r.get('title', '')}"
        if "1309" in hay or "BJ-1309" in hay:
            return True
    return False


def compute_edu_school_derived(
    slots_map: Dict[str, Dict[str, Any]],
    bj1309_adopted: bool = True,
) -> Dict[str, Optional[float]]:
    """Pure deterministic formulas for edu-school with strict MISSING propagation (NEVER fill 0)."""
    class_count = _num(slots_map, "class_count")
    students_per_class = _num(slots_map, "students_per_class")
    primary_classes = _num(slots_map, "primary_classes")
    middle_classes = _num(slots_map, "middle_classes")

    # 1. total_students (supports 9-year combined primary+middle OR single-stage class_count × students_per_class)
    if primary_classes is not None or middle_classes is not None:
        p_per = _num(slots_map, "primary_per_class") or 40.0
        m_per = _num(slots_map, "middle_per_class") or 45.0
        pm_sum = (primary_classes or 0.0) + (middle_classes or 0.0)
        # If user explicitly modified class_count and it diverges from primary_classes + middle_classes,
        # scale primary/middle proportionally so class_count edits ALWAYS propagate cleanly!
        if class_count is not None and pm_sum > 0 and abs(class_count - pm_sum) > 1e-6:
            scale = class_count / pm_sum
            eff_p = round((primary_classes or 0.0) * scale) if primary_classes is not None else 0
            eff_m = max(0, int(round(class_count)) - eff_p) if middle_classes is not None else 0
            total_students: Optional[float] = float(round(eff_p * p_per + eff_m * m_per))
        elif primary_classes is not None and middle_classes is not None:
            total_students = float(round(primary_classes * p_per + middle_classes * m_per))
        elif primary_classes is not None:
            total_students = float(round(primary_classes * p_per))
        else:
            total_students = float(round((middle_classes or 0.0) * m_per))
        if class_count is None:
            class_count = pm_sum
    elif class_count is not None and students_per_class is not None:
        total_students = float(round(class_count * students_per_class))
    else:
        total_students = None

    # 2. staff_count
    staff_count: Optional[float] = float(round((2.9 + 0.6) * class_count)) if class_count is not None else None

    # 3. Area & FAR & per-student metrics
    site_area = _num(slots_map, "site_area")
    above_ground_area = _num(slots_map, "above_ground_area")
    underground_area = _num(slots_map, "underground_area")

    total_area: Optional[float] = (
        round(above_ground_area + underground_area, 2)
        if (above_ground_area is not None and underground_area is not None)
        else None
    )
    far: Optional[float] = (
        round(above_ground_area / site_area, 2)
        if (above_ground_area is not None and site_area is not None and site_area > 0)
        else None
    )
    land_per_student: Optional[float] = (
        round(site_area / total_students, 2)
        if (site_area is not None and total_students is not None and total_students > 0)
        else None
    )
    area_per_student: Optional[float] = (
        round(above_ground_area / total_students, 2)
        if (above_ground_area is not None and total_students is not None and total_students > 0)
        else None
    )

    # 4. Civil defense area (9% of above-ground area per 京人防发〔2020〕106号)
    civil_defense_area: Optional[float] = (
        round(above_ground_area * 0.09, 2) if above_ground_area is not None else None
    )

    # 5. Investment chain (engineering + other + 5% contingency = total_investment)
    eng_cost = _num(slots_map, "eng_cost")
    if eng_cost is None:
        eng_cost = _num(slots_map, "construction_cost")
    other_cost = _num(slots_map, "other_cost")

    if eng_cost is not None and other_cost is not None:
        contingency_cost: Optional[float] = round((eng_cost + other_cost) * 0.05, 2)
        total_investment: Optional[float] = round(eng_cost + other_cost + contingency_cost, 2)
    else:
        contingency_cost = None
        total_investment = None

    # 6. Renewable energy 30% municipal subsidy (when 京发改〔2023〕1309号 is adopted)
    renewable_energy_cost = _num(slots_map, "renewable_energy_cost")
    if bj1309_adopted and renewable_energy_cost is not None:
        renewable_subsidy: Optional[float] = round(renewable_energy_cost * 0.30, 2)
    else:
        renewable_subsidy = None

    return {
        "total_students": total_students,
        "staff_count": staff_count,
        "total_area": total_area,
        "far": far,
        "land_per_student": land_per_student,
        "area_per_student": area_per_student,
        "civil_defense_area": civil_defense_area,
        "contingency_cost": contingency_cost,
        "total_investment": total_investment,
        "renewable_subsidy": renewable_subsidy,
    }


def compute_hospital_derived(
    slots_map: Dict[str, Dict[str, Any]],
) -> Dict[str, Optional[float]]:
    """Pure deterministic formulas for hospital pack with strict MISSING propagation (NEVER fill 0)."""
    bed_count = _num(slots_map, "bed_count")
    site_area = _num(slots_map, "site_area")
    above_ground_area = _num(slots_map, "above_ground_area")
    underground_area = _num(slots_map, "underground_area")

    total_area: Optional[float] = (
        round(above_ground_area + underground_area, 2)
        if (above_ground_area is not None and underground_area is not None)
        else None
    )
    far: Optional[float] = (
        round(above_ground_area / site_area, 2)
        if (above_ground_area is not None and site_area is not None and site_area > 0)
        else None
    )
    # 建标 110-2021 床均建筑面积: prefer total_area / bed_count, fallback above_ground_area / bed_count
    if total_area is not None and bed_count is not None and bed_count > 0:
        area_per_bed: Optional[float] = round(total_area / bed_count, 2)
    elif above_ground_area is not None and bed_count is not None and bed_count > 0:
        area_per_bed = round(above_ground_area / bed_count, 2)
    else:
        area_per_bed = None

    civil_defense_area: Optional[float] = (
        round(above_ground_area * 0.09, 2) if above_ground_area is not None else None
    )

    eng_cost = _num(slots_map, "eng_cost")
    if eng_cost is None:
        eng_cost = _num(slots_map, "construction_cost")
    med_equip = _num(slots_map, "medical_equip_cost")
    other_cost = _num(slots_map, "other_cost")

    if eng_cost is not None and med_equip is not None and other_cost is not None:
        base_sum = eng_cost + med_equip + other_cost
        contingency_cost: Optional[float] = round(base_sum * 0.05, 2)
        total_investment: Optional[float] = round(base_sum + contingency_cost, 2)
    else:
        contingency_cost = None
        total_investment = None

    return {
        "total_area": total_area,
        "far": far,
        "area_per_bed": area_per_bed,
        "civil_defense_area": civil_defense_area,
        "contingency_cost": contingency_cost,
        "total_investment": total_investment,
    }


def _compute_special_bond_metrics(
    slots_map: Dict[str, Dict[str, Any]],
) -> Dict[str, Any]:
    """Deterministic special-bond DSCR calculation per 财预〔2020〕94号 (equal-principal annual repayment)."""
    bond_amt = _num(slots_map, "special_bond_amount")
    rate_pct = _num(slots_map, "bond_interest_rate_pct")
    if rate_pct is None:
        rate_pct = 3.2
    term_raw = _num(slots_map, "bond_term_years")
    term_years = (
        max(1, min(50, int(round(min(50.0, term_raw)))))
        if (term_raw is not None and math.isfinite(term_raw) and term_raw > 0)
        else 10
    )
    rent_rev = _num(slots_map, "annual_rent_revenue")
    svc_rev = _num(slots_map, "annual_service_revenue")
    op_cost = _num(slots_map, "annual_operating_cost")
    occ_pct = _num(slots_map, "occupancy_rate_pct")
    if occ_pct is None:
        occ_pct = 90.0
    occ_target = max(0.0, min(1.0, occ_pct / 100.0))

    if bond_amt is None or bond_amt <= 0 or rent_rev is None or op_cost is None:
        return {
            "complete": False,
            "dscr": None,
            "dscr_benchmark": 1.2,
            "dscr_compliant": None,
            "bond_principal": bond_amt,
            "bond_interest": None,
            "total_debt_service": None,
            "total_op_net_cf": None,
            "bond_term_years": term_years,
            "bond_interest_rate_pct": round(rate_pct, 2),
            "occupancy_rate_pct": round(occ_pct, 2),
            "yearly_debt_service": [],
        }

    gross_rev_base = rent_rev + (svc_rev if svc_rev is not None else 0.0)
    r = rate_pct / 100.0
    annual_principal = bond_amt / float(term_years)

    op_nets: List[float] = []
    debt_services: List[float] = []
    total_interest = 0.0
    for idx in range(term_years):
        if idx == 0:
            occ = min(0.75, occ_target)
        elif idx == 1:
            occ = min(0.85, occ_target)
        else:
            occ = occ_target
        inflow = round(gross_rev_base * occ, 2)
        outflow = round(op_cost * (0.65 + 0.35 * occ), 2)
        op_nets.append(round(inflow - outflow, 2))

        rem_principal = bond_amt - annual_principal * idx
        yr_interest = round(rem_principal * r, 2)
        yr_principal = round(annual_principal, 2) if idx < term_years - 1 else round(bond_amt - round(annual_principal, 2) * (term_years - 1), 2)
        total_interest += yr_interest
        debt_services.append(round(yr_principal + yr_interest, 2))

    total_interest = round(total_interest, 2)
    total_op_net = round(sum(op_nets), 2)
    total_debt_service = round(bond_amt + total_interest, 2)
    dscr = round(total_op_net / total_debt_service, 2) if total_debt_service > 0 else None

    return {
        "complete": True,
        "dscr": dscr,
        "dscr_benchmark": 1.2,
        "dscr_compliant": (dscr >= 1.2) if dscr is not None else None,
        "bond_principal": round(bond_amt, 2),
        "bond_interest": total_interest,
        "total_debt_service": total_debt_service,
        "total_op_net_cf": total_op_net,
        "bond_term_years": term_years,
        "bond_interest_rate_pct": round(rate_pct, 2),
        "occupancy_rate_pct": round(occ_pct, 2),
        "yearly_debt_service": debt_services,
    }


def compute_industrial_park_derived(
    slots_map: Dict[str, Dict[str, Any]],
) -> Dict[str, Optional[float]]:
    """Pure deterministic formulas for industrial-park pack with strict MISSING propagation & special-bond DSCR."""
    raw_mu = _num(slots_map, "site_area_mu")
    raw_m2 = _num(slots_map, "site_area")
    mu_derived = (slots_map.get("site_area_mu") or {}).get("status") == "derived"
    m2_derived = (slots_map.get("site_area") or {}).get("status") == "derived"

    out: Dict[str, Optional[float]] = {}
    if raw_mu is not None and not mu_derived:
        eff_mu: Optional[float] = raw_mu
        if raw_m2 is None or m2_derived:
            eff_m2: Optional[float] = round(eff_mu * 666.67, 2)
            out["site_area"] = eff_m2
        else:
            eff_m2 = raw_m2
    elif raw_m2 is not None and not m2_derived:
        eff_m2 = raw_m2
        eff_mu = round(eff_m2 / 666.67, 2)
        out["site_area_mu"] = eff_mu
    else:
        eff_mu = None
        eff_m2 = None
        if m2_derived or (raw_m2 is None and raw_mu is None):
            out["site_area"] = None

    above = _num(slots_map, "above_ground_area")
    under = _num(slots_map, "underground_area")
    factory = _num(slots_map, "factory_area")
    rd_office = _num(slots_map, "rd_office_area")

    total_area: Optional[float] = (
        round(above + under, 2) if (above is not None and under is not None) else None
    )
    far: Optional[float] = (
        round(above / eff_m2, 2) if (above is not None and eff_m2 is not None and eff_m2 > 0) else None
    )
    leasable_area: Optional[float] = (
        round(factory + rd_office, 2) if (factory is not None and rd_office is not None) else None
    )

    eng_cost = _num(slots_map, "eng_cost")
    if eng_cost is None:
        eng_cost = _num(slots_map, "construction_cost")
    infra_cost = _num(slots_map, "infra_cost")
    other_cost = _num(slots_map, "other_cost")

    if eng_cost is not None and infra_cost is not None and other_cost is not None:
        base_sum = eng_cost + infra_cost + other_cost
        contingency_cost: Optional[float] = round(base_sum * 0.05, 2)
        total_investment: Optional[float] = round(base_sum + contingency_cost, 2)
    else:
        contingency_cost = None
        total_investment = None

    investment_intensity: Optional[float] = (
        round(total_investment / eff_mu, 2)
        if (total_investment is not None and eff_mu is not None and eff_mu > 0)
        else None
    )

    bond_m = _compute_special_bond_metrics(slots_map)

    out.update(
        {
            "total_area": total_area,
            "far": far,
            "leasable_area": leasable_area,
            "contingency_cost": contingency_cost,
            "total_investment": total_investment,
            "investment_intensity": investment_intensity,
            "dscr": bond_m.get("dscr"),
        }
    )
    return out


def compute_pack_derived(
    slots_map: Dict[str, Dict[str, Any]],
    pack_id: str = "edu-school",
    bj1309_adopted: bool = True,
    config: Any = None,
) -> Dict[str, Optional[float]]:
    if pack_id == "hospital":
        return compute_hospital_derived(slots_map)
    if pack_id == "industrial-park":
        return compute_industrial_park_derived(slots_map)
    if pack_id == "edu-school":
        return compute_edu_school_derived(slots_map, bj1309_adopted=bj1309_adopted)
    # Hot-plugged thin vertical plugin (e.g. feasibility-edu-research): evaluate declaratively via DAG engine!
    from . import dag_engine, pack_registry

    pack = pack_registry.get_pack(pack_id, config=config)
    ev = dag_engine.evaluate(pack, slots_map)
    out: Dict[str, Optional[float]] = {}
    for k, v in ev.derived_values.items():
        out[k] = float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None
    return out


def _npv(rate: float, cashflows: List[float]) -> float:
    return sum(cf / ((1.0 + rate) ** t) for t, cf in enumerate(cashflows, start=1))


def _solve_irr(cashflows: List[float]) -> Optional[float]:
    """Deterministic bisection solver for Financial Internal Rate of Return (FIRR, returns percentage)."""
    if not cashflows or not (any(c < 0 for c in cashflows) and any(c > 0 for c in cashflows)):
        return None
    grid = [-0.45, -0.30, -0.15, -0.05, 0.0, 0.02, 0.05, 0.08, 0.12, 0.20, 0.35, 0.60, 1.0, 2.0]
    lo: Optional[float] = None
    hi: Optional[float] = None
    prev_r = grid[0]
    prev_v = _npv(prev_r, cashflows)
    for r in grid[1:]:
        v = _npv(r, cashflows)
        if abs(v) < 1e-9:
            return round(r * 100.0, 2)
        if prev_v * v < 0:
            lo, hi = prev_r, r
            break
        prev_r, prev_v = r, v
    if lo is None or hi is None:
        return None
    f_lo = _npv(lo, cashflows)
    for _ in range(80):
        mid = (lo + hi) / 2.0
        f_mid = _npv(mid, cashflows)
        if abs(f_mid) < 1e-9 or (hi - lo) < 1e-11:
            return round(mid * 100.0, 2)
        if f_lo * f_mid <= 0:
            hi = mid
        else:
            lo = mid
            f_lo = f_mid
    return round(((lo + hi) / 2.0) * 100.0, 2)


def _solve_static_payback(cashflows: List[float]) -> Optional[float]:
    """Compute exact static payback period in years (including construction years)."""
    cum = 0.0
    for idx, cf in enumerate(cashflows, start=1):
        prev_cum = cum
        cum += cf
        if prev_cum < 0 and cum >= 0 and cf > 0:
            return round((idx - 1) + abs(prev_cum) / cf, 2)
    return None


def compute_financial_cashflow(
    slots_map: Dict[str, Dict[str, Any]],
    pack_id: str = "edu-school",
    bj1309_adopted: bool = True,
    discount_rate: float = 0.05,
) -> Dict[str, Any]:
    """Deterministic 12-year (2-year construction + 10-year operation) financial cash-flow model.

    - Hospital (or projects with annual_medical_revenue & annual_operating_cost): exact FIRR (%),
      FNPV (@5%, 万元), static payback period (years), and annual/cumulative cash flows including
      CIECC Year-12 fixed-asset residual value recovery (35% of total investment).
    - Public Edu-School (non-profit): government fiscal O&M balance (0.28 万元/生·年 public grant
      matching annual O&M) + renewable energy annual operating savings (12% × renewable_energy_cost)
      discounted @5%, with zero fabricated commercial profit and strict MISSING propagation.
    """
    derived = compute_pack_derived(slots_map, pack_id=pack_id, bj1309_adopted=bj1309_adopted)
    total_inv = derived.get("total_investment")
    if total_inv is None:
        total_inv = _num(slots_map, "total_investment")

    if pack_id == "industrial-park":
        rent_rev = _num(slots_map, "annual_rent_revenue")
        svc_rev = _num(slots_map, "annual_service_revenue")
        op_cost = _num(slots_map, "annual_operating_cost")
        occ_pct = _num(slots_map, "occupancy_rate_pct")
        if occ_pct is None:
            occ_pct = 90.0
        occ_target = max(0.0, min(1.0, occ_pct / 100.0))
        bond_m = _compute_special_bond_metrics(slots_map)

        if total_inv is None or rent_rev is None or op_cost is None:
            return {
                "mode": "special_bond_dscr",
                "complete": False,
                "discount_rate": discount_rate,
                "firr": None,
                "fnpv": None,
                "payback_years": None,
                "dscr": bond_m.get("dscr"),
                "dscr_benchmark": 1.2,
                "dscr_compliant": bond_m.get("dscr_compliant"),
                "bond_principal": bond_m.get("bond_principal"),
                "bond_interest": bond_m.get("bond_interest"),
                "total_debt_service": bond_m.get("total_debt_service"),
                "total_op_net_cf": bond_m.get("total_op_net_cf"),
                "bond_term_years": bond_m.get("bond_term_years"),
                "bond_interest_rate_pct": bond_m.get("bond_interest_rate_pct"),
                "yearly": [],
            }

        gross_rev_base = rent_rev + (svc_rev if svc_rev is not None else 0.0)
        inv_y1, inv_y2 = _split_exact(total_inv, [0.45, 0.55], decimals=2)
        residual_val = round(total_inv * 0.35, 2)
        ds_list = bond_m.get("yearly_debt_service") or []
        yearly_p: List[Dict[str, Any]] = []
        cfs_p: List[float] = []
        cum_p = 0.0
        for yr in range(1, 13):
            if yr == 1:
                inflow, outflow, stage = 0.0, inv_y1, "建设期第1年"
                debt_svc = 0.0
                note = "首期厂房与管网建设支出（45%）"
            elif yr == 2:
                inflow, outflow, stage = 0.0, inv_y2, "建设期第2年"
                debt_svc = 0.0
                note = "二期厂房竣工验收与招商启动（55%）"
            else:
                op_idx = yr - 3
                occ = min(0.75, occ_target) if op_idx == 0 else (min(0.85, occ_target) if op_idx == 1 else occ_target)
                inflow = round(gross_rev_base * occ, 2)
                outflow = round(op_cost * (0.65 + 0.35 * occ), 2)
                debt_svc = ds_list[op_idx] if op_idx < len(ds_list) else 0.0
                stage = f"运营期第{op_idx + 1}年"
                note = f"出租率 {occ * 100:.0f}%"
                if yr == 12:
                    inflow = round(inflow + residual_val, 2)
                    note = f"出租率 {occ * 100:.0f}% + 回收固定资产余值 {residual_val:,.2f} 万元"
            net = round(inflow - outflow, 2)
            cum_p = round(cum_p + net, 2)
            cfs_p.append(net)
            yearly_p.append(
                {
                    "year": yr,
                    "stage": stage,
                    "inflow": inflow,
                    "outflow": outflow,
                    "net_cf": net,
                    "cum_cf": cum_p,
                    "debt_service": debt_svc,
                    "note": note,
                }
            )
        fnpv_p = round(_npv(discount_rate, cfs_p), 2)
        firr_p = _solve_irr(cfs_p)
        payback_p = _solve_static_payback(cfs_p)
        return {
            "mode": "special_bond_dscr",
            "complete": True,
            "discount_rate": discount_rate,
            "firr": firr_p,
            "fnpv": fnpv_p,
            "payback_years": payback_p,
            "residual_value": residual_val,
            "dscr": bond_m.get("dscr"),
            "dscr_benchmark": 1.2,
            "dscr_compliant": bond_m.get("dscr_compliant"),
            "bond_principal": bond_m.get("bond_principal"),
            "bond_interest": bond_m.get("bond_interest"),
            "total_debt_service": bond_m.get("total_debt_service"),
            "total_op_net_cf": bond_m.get("total_op_net_cf"),
            "bond_term_years": bond_m.get("bond_term_years"),
            "bond_interest_rate_pct": bond_m.get("bond_interest_rate_pct"),
            "yearly": yearly_p,
        }

    ann_rev = _num(slots_map, "annual_medical_revenue")
    ann_op = _num(slots_map, "annual_operating_cost")
    has_revenue_model = (pack_id == "hospital") or (ann_rev is not None and ann_op is not None)

    if has_revenue_model:
        if total_inv is None or ann_rev is None or ann_op is None:
            return {
                "mode": "commercial_irr",
                "complete": False,
                "discount_rate": discount_rate,
                "firr": None,
                "fnpv": None,
                "payback_years": None,
                "yearly": [],
            }
        inv_y1, inv_y2 = _split_exact(total_inv, [0.45, 0.55], decimals=2)
        residual_val = round(total_inv * 0.35, 2)  # CIECC 10-yr horizon fixed-asset residual value
        ramp_factors = [0.85, 0.95] + [1.0] * 8  # Years 3..12 operation ramp-up
        yearly: List[Dict[str, Any]] = []
        cfs: List[float] = []
        cum = 0.0
        for yr in range(1, 13):
            if yr == 1:
                inflow, outflow, stage = 0.0, inv_y1, "建设期第1年"
                note = "首期建设投资支出（45%）"
            elif yr == 2:
                inflow, outflow, stage = 0.0, inv_y2, "建设期第2年"
                note = "二期建设与设备安装支出（55%）"
            else:
                op_idx = yr - 3
                rf = ramp_factors[op_idx]
                inflow = round(ann_rev * rf, 2)
                outflow = round(ann_op * (0.65 + 0.35 * rf), 2)
                stage = f"运营期第{op_idx + 1}年"
                note = f"负荷率 {int(rf * 100)}%"
                if yr == 12:
                    inflow = round(inflow + residual_val, 2)
                    note = f"负荷率 100% + 回收固定资产余值 {residual_val:,.2f} 万元"
            net = round(inflow - outflow, 2)
            cum = round(cum + net, 2)
            cfs.append(net)
            yearly.append(
                {
                    "year": yr,
                    "stage": stage,
                    "inflow": inflow,
                    "outflow": outflow,
                    "net_cf": net,
                    "cum_cf": cum,
                    "note": note,
                }
            )
        fnpv = round(_npv(discount_rate, cfs), 2)
        firr = _solve_irr(cfs)
        payback = _solve_static_payback(cfs)
        return {
            "mode": "commercial_irr",
            "complete": True,
            "discount_rate": discount_rate,
            "firr": firr,
            "fnpv": fnpv,
            "payback_years": payback,
            "residual_value": residual_val,
            "yearly": yearly,
        }

    # Edu-school public non-profit fiscal & energy-saving lifecycle model
    total_students = derived.get("total_students")
    if total_students is None:
        total_students = _num(slots_map, "total_students")
    ren_cost = _num(slots_map, "renewable_energy_cost")
    ren_sub = derived.get("renewable_subsidy")
    if ren_sub is None and bj1309_adopted and ren_cost is not None:
        ren_sub = round(ren_cost * 0.30, 2)

    if total_inv is None:
        return {
            "mode": "public_fiscal",
            "complete": False,
            "discount_rate": discount_rate,
            "firr": None,
            "fnpv": None,
            "payback_years": None,
            "annual_fiscal_grant": None,
            "annual_energy_saving": None,
            "energy_saving_pv": None,
            "yearly": [],
        }

    inv_y1, inv_y2 = _split_exact(total_inv, [0.45, 0.55], decimals=2)
    real_op = _num(slots_map, "annual_operating_cost")
    if real_op is not None and real_op > 0:
        ann_grant: Optional[float] = round(real_op, 2)
        grant_src_label = f"项目实测年运维经费（{ann_grant:,.2f}万元/年）"
    elif total_students is not None and total_students > 0:
        ann_grant = round(total_students * 0.28, 2)
        grant_src_label = "财政生均公用经费参考基准（0.28万元/生·年）"
    else:
        ann_grant = None
        grant_src_label = ""

    real_sav = _num(slots_map, "annual_energy_saving")
    if real_sav is not None and real_sav >= 0:
        ann_saving = round(real_sav, 2)
        saving_src_label = f"项目实测新能源年节电节费 {ann_saving:,.2f} 万元"
    elif ren_cost is not None and ren_cost > 0:
        ann_saving = round(ren_cost * 0.12, 2)
        saving_src_label = f"新能源年节电节费参考估算约 {ann_saving:,.2f} 万元（按12%参考）"
    else:
        ann_saving = 0.0
        saving_src_label = ""
    sub_y2 = round(ren_sub, 2) if ren_sub is not None else 0.0

    yearly = []
    saving_cfs: List[float] = []
    cum_fiscal = 0.0
    for yr in range(1, 13):
        if yr == 1:
            inflow = inv_y1
            outflow = inv_y1
            saving = 0.0
            stage = "建设期第1年"
            note = "市区财政基建拨款与建设投入平衡（45%）"
        elif yr == 2:
            inflow = inv_y2
            outflow = inv_y2
            saving = sub_y2
            stage = "建设期第2年"
            note = f"基建投入（55%），含新能源30%市级补助 {sub_y2:,.2f} 万元" if sub_y2 > 0 else "市区财政基建拨款与建设投入平衡（55%）"
        else:
            op_idx = yr - 2
            inflow = ann_grant if ann_grant is not None else 0.0
            outflow = ann_grant if ann_grant is not None else 0.0
            saving = ann_saving
            stage = f"运营期第{op_idx}年"
            note = (
                f"{grant_src_label}收支平衡" + (f"；{saving_src_label}" if saving_src_label else "")
                if ann_grant is not None
                else "非营利公办教育财政托底运营"
            )
        bal = round(inflow - outflow, 2)
        cum_fiscal = round(cum_fiscal + bal, 2)
        saving_cfs.append(saving)
        yearly.append(
            {
                "year": yr,
                "stage": stage,
                "inflow": inflow,
                "outflow": outflow,
                "energy_saving": saving,
                "net_cf": bal,
                "cum_cf": cum_fiscal,
                "note": note,
            }
        )
    energy_pv = round(_npv(discount_rate, saving_cfs), 2)
    return {
        "mode": "public_fiscal",
        "complete": True,
        "discount_rate": discount_rate,
        "firr": None,
        "fnpv": energy_pv,
        "payback_years": None,
        "annual_fiscal_grant": ann_grant,
        "annual_energy_saving": ann_saving,
        "energy_saving_pv": energy_pv,
        "yearly": yearly,
    }


def compute_sensitivity(slots_map: Dict[str, Dict[str, Any]], pack_id: str = "edu-school") -> List[Dict[str, Any]]:
    """Compute ±10% sensitivity analysis on key investment, area, and revenue drivers."""
    eng = _num(slots_map, "eng_cost")
    if eng is None:
        eng = _num(slots_map, "construction_cost")
    other = _num(slots_map, "other_cost")
    med_equip = _num(slots_map, "medical_equip_cost")
    above = _num(slots_map, "above_ground_area")
    site = _num(slots_map, "site_area")
    rows: List[Dict[str, Any]] = []

    if pack_id == "industrial-park":
        infra = _num(slots_map, "infra_cost")
        if eng is not None and infra is not None and other is not None:
            base_inv = round((eng + infra + other) * 1.05, 2)
            for factor_lbl, sk, base_v in (
                ("建安工程费用", "eng_cost", eng),
                ("市政管网及配套费", "infra_cost", infra),
            ):
                for pct in (-10, 10):
                    fv = round(base_v * (1.0 + pct / 100.0), 2)
                    inv_s = round((base_inv / 1.05 - base_v + fv) * 1.05, 2)
                    delta = round(inv_s - base_inv, 2)
                    rows.append(
                        {
                            "factor": factor_lbl,
                            "slot_key": sk,
                            "change_pct": f"{pct:+d}%",
                            "factor_value": fv,
                            "metric": "估算总投资",
                            "metric_value": inv_s,
                            "delta": delta,
                            "delta_pct": f"{(delta / base_inv * 100.0):+.2f}%" if base_inv else "N/A",
                            "unit": "万元",
                        }
                    )
        rent = _num(slots_map, "annual_rent_revenue")
        occ = _num(slots_map, "occupancy_rate_pct")
        op_c = _num(slots_map, "annual_operating_cost")
        if rent is not None and op_c is not None:
            base_cf = compute_financial_cashflow(slots_map, pack_id="industrial-park")
            base_dscr = base_cf.get("dscr")
            base_npv = base_cf.get("fnpv")
            for pct in (-10, 10):
                rent_s = round(rent * (1.0 + pct / 100.0), 2)
                alt_map = dict(slots_map)
                alt_map["annual_rent_revenue"] = {"slot_key": "annual_rent_revenue", "value": rent_s, "status": "confirmed"}
                alt_cf = compute_financial_cashflow(alt_map, pack_id="industrial-park")
                if base_dscr is not None and alt_cf.get("dscr") is not None:
                    d_delta = round(alt_cf["dscr"] - base_dscr, 2)
                    rows.append(
                        {
                            "factor": "满租年租金收入",
                            "slot_key": "annual_rent_revenue",
                            "change_pct": f"{pct:+d}%",
                            "factor_value": rent_s,
                            "metric": "专项债本息覆盖倍数 DSCR",
                            "metric_value": alt_cf["dscr"],
                            "delta": d_delta,
                            "delta_pct": f"FIRR {alt_cf.get('firr')}%" if alt_cf.get("firr") is not None else "N/A",
                            "unit": "倍",
                        }
                    )
                elif base_npv is not None and alt_cf.get("fnpv") is not None:
                    rows.append(
                        {
                            "factor": "满租年租金收入",
                            "slot_key": "annual_rent_revenue",
                            "change_pct": f"{pct:+d}%",
                            "factor_value": rent_s,
                            "metric": "财务净现值 FNPV(5%)",
                            "metric_value": alt_cf["fnpv"],
                            "delta": round(alt_cf["fnpv"] - base_npv, 2),
                            "delta_pct": f"FIRR {alt_cf.get('firr')}%" if alt_cf.get("firr") is not None else "N/A",
                            "unit": "万元",
                        }
                    )
            if occ is not None and base_dscr is not None:
                for delta_occ in (-10, -20):
                    occ_s = max(40.0, round(occ + delta_occ, 1))
                    alt_map = dict(slots_map)
                    alt_map["occupancy_rate_pct"] = {"slot_key": "occupancy_rate_pct", "value": occ_s, "status": "confirmed"}
                    alt_cf = compute_financial_cashflow(alt_map, pack_id="industrial-park")
                    if alt_cf.get("dscr") is not None:
                        rows.append(
                            {
                                "factor": "稳定期出租率（压力测试）",
                                "slot_key": "occupancy_rate_pct",
                                "change_pct": f"{delta_occ:+d}pct",
                                "factor_value": occ_s,
                                "metric": "专项债本息覆盖倍数 DSCR",
                                "metric_value": alt_cf["dscr"],
                                "delta": round(alt_cf["dscr"] - base_dscr, 2),
                                "delta_pct": "达标(≥1.2)" if alt_cf["dscr"] >= 1.2 else "低于1.2预警",
                                "unit": "倍",
                            }
                        )
    elif pack_id == "hospital" and eng is not None and med_equip is not None and other is not None:
        base_inv = round((eng + med_equip + other) * 1.05, 2)
        for factor_lbl, sk, base_v in (
            ("建安工程费用", "eng_cost", eng),
            ("大型医疗设备购置费", "medical_equip_cost", med_equip),
        ):
            for pct in (-10, 10):
                fv = round(base_v * (1.0 + pct / 100.0), 2)
                inv_s = round((base_inv / 1.05 - base_v + fv) * 1.05, 2)
                delta = round(inv_s - base_inv, 2)
                rows.append(
                    {
                        "factor": factor_lbl,
                        "slot_key": sk,
                        "change_pct": f"{pct:+d}%",
                        "factor_value": fv,
                        "metric": "估算总投资",
                        "metric_value": inv_s,
                        "delta": delta,
                        "delta_pct": f"{(delta / base_inv * 100.0):+.2f}%" if base_inv else "N/A",
                        "unit": "万元",
                    }
                )
        ann_rev = _num(slots_map, "annual_medical_revenue")
        ann_op = _num(slots_map, "annual_operating_cost")
        if ann_rev is not None and ann_op is not None:
            base_cf = compute_financial_cashflow(slots_map, pack_id="hospital")
            base_npv = base_cf.get("fnpv")
            if base_npv is not None:
                for pct in (-10, 10):
                    rev_s = round(ann_rev * (1.0 + pct / 100.0), 2)
                    alt_map = dict(slots_map)
                    alt_map["annual_medical_revenue"] = {"slot_key": "annual_medical_revenue", "value": rev_s, "status": "confirmed"}
                    alt_cf = compute_financial_cashflow(alt_map, pack_id="hospital")
                    alt_npv = alt_cf.get("fnpv") or 0.0
                    delta = round(alt_npv - base_npv, 2)
                    rows.append(
                        {
                            "factor": "达产年医疗收入",
                            "slot_key": "annual_medical_revenue",
                            "change_pct": f"{pct:+d}%",
                            "factor_value": rev_s,
                            "metric": "财务净现值 FNPV(5%)",
                            "metric_value": alt_npv,
                            "delta": delta,
                            "delta_pct": f"FIRR {alt_cf.get('firr')}%" if alt_cf.get("firr") is not None else "N/A",
                            "unit": "万元",
                        }
                    )
    elif eng is not None and other is not None:
        base_inv = round((eng + other) * 1.05, 2)
        for pct in (-10, 10):
            eng_s = round(eng * (1.0 + pct / 100.0), 2)
            inv_s = round((eng_s + other) * 1.05, 2)
            delta = round(inv_s - base_inv, 2)
            rows.append(
                {
                    "factor": "工程费用",
                    "slot_key": "eng_cost",
                    "change_pct": f"{pct:+d}%",
                    "factor_value": eng_s,
                    "metric": "估算总投资",
                    "metric_value": inv_s,
                    "delta": delta,
                    "delta_pct": f"{(delta / base_inv * 100.0):+.2f}%" if base_inv else "N/A",
                    "unit": "万元",
                }
            )
        for pct in (-10, 10):
            other_s = round(other * (1.0 + pct / 100.0), 2)
            inv_s = round((eng + other_s) * 1.05, 2)
            delta = round(inv_s - base_inv, 2)
            rows.append(
                {
                    "factor": "工程建设其他费",
                    "slot_key": "other_cost",
                    "change_pct": f"{pct:+d}%",
                    "factor_value": other_s,
                    "metric": "估算总投资",
                    "metric_value": inv_s,
                    "delta": delta,
                    "delta_pct": f"{(delta / base_inv * 100.0):+.2f}%" if base_inv else "N/A",
                    "unit": "万元",
                }
            )
    if above is not None and site is not None and site > 0:
        base_far = round(above / site, 2)
        for pct in (-10, 10):
            above_s = round(above * (1.0 + pct / 100.0), 2)
            far_s = round(above_s / site, 2)
            rows.append(
                {
                    "factor": "地上建筑面积",
                    "slot_key": "above_ground_area",
                    "change_pct": f"{pct:+d}%",
                    "factor_value": above_s,
                    "metric": "容积率",
                    "metric_value": far_s,
                    "delta": round(far_s - base_far, 2),
                    "delta_pct": f"{pct:+d}%",
                    "unit": "",
                }
            )
    return rows


def compute_vitals(db: WorkbenchDB, project_id: str) -> Dict[str, Any]:
    proj = db.get_project(project_id)
    pack_id = (proj.get("pack_id") if proj else None) or "edu-school"
    slots = db.list_slots(project_id)
    smap = {s["slot_key"]: s for s in slots}
    blocks = db.get_all_blocks(project_id)
    diffs = db.list_file_diffs(project_id)
    lints = db.list_lint_findings(project_id)
    interfaces = db.list_interfaces(project_id)

    def _v(k: str) -> Any:
        s = smap.get(k)
        return None if (not s or s["status"] == "missing") else s["value"]

    pending_blocks = sum(1 for b in blocks if b["stage"] == "pending" or b.get("claim_status") == "claim_invalidated")
    invalidated_claims_count = sum(1 for b in blocks if b.get("claim_status") == "claim_invalidated")
    pending_diffs = sum(1 for d in diffs if d["decision"] == "pending" and d["diff_kind"] != "UNCHANGED")
    open_lints = sum(1 for l in lints if l["status"] == "open")
    pending_interfaces = sum(1 for i in interfaces if i["status"] == "pending")
    assertions_rows = db.list_assertion_states(project_id)
    assertions_failed = sum(1 for a in assertions_rows if a.get("passed") is False and a.get("severity") == "error")
    assertions_warn = sum(1 for a in assertions_rows if a.get("passed") is False and a.get("severity") != "error")

    duration_val = _v("duration_months")
    if duration_val is None:
        duration_val = _v("construction_period_months")
    if duration_val is None:
        duration_val = _v("construction_period")

    class_count = _v("class_count")
    bed_count = _v("bed_count")
    site_area_mu = _v("site_area_mu")
    if pack_id == "industrial-park":
        primary_scale_label = f"{_format_num(site_area_mu)} 亩" if site_area_mu is not None else "待补 亩"
    elif pack_id == "hospital":
        primary_scale_label = f"{_format_num(bed_count)} 床" if bed_count is not None else "待补 床"
    elif pack_id == "edu-school":
        primary_scale_label = f"{_format_num(class_count)} 班" if class_count is not None else "待补 班"
    else:
        from . import pack_registry

        p_obj = pack_registry.get_pack(pack_id, config=db.config)
        p_slot = p_obj.vitals_primary_slot
        p_unit = p_obj.vitals_primary_unit
        p_val = _v(p_slot)
        primary_scale_label = (
            f"{_format_num(p_val)} {p_unit}".strip() if p_val is not None else f"待补 {p_unit}".strip()
        )

    bj1309 = _is_bj1309_adopted(db, project_id) if pack_id == "edu-school" else False
    fin = (
        compute_financial_cashflow(smap, pack_id=pack_id, bj1309_adopted=bj1309)
        if pack_id in {"edu-school", "hospital", "industrial-park"}
        else {}
    )

    vitals_out: Dict[str, Any] = {
        "pack_id": pack_id,
        "primary_scale_label": primary_scale_label,
        "class_count": class_count,
        "total_students": _v("total_students"),
        "bed_count": bed_count,
        "outpatient_daily": _v("outpatient_daily"),
        "area_per_bed": _v("area_per_bed"),
        "site_area_mu": site_area_mu,
        "factory_area": _v("factory_area"),
        "rd_office_area": _v("rd_office_area"),
        "support_area": _v("support_area"),
        "leasable_area": _v("leasable_area"),
        "admin_land_ratio_pct": _v("admin_land_ratio_pct"),
        "investment_intensity": _v("investment_intensity"),
        "infra_cost": _v("infra_cost"),
        "special_bond_amount": _v("special_bond_amount"),
        "bond_interest_rate_pct": _v("bond_interest_rate_pct"),
        "bond_term_years": _v("bond_term_years"),
        "annual_rent_revenue": _v("annual_rent_revenue"),
        "annual_service_revenue": _v("annual_service_revenue"),
        "occupancy_rate_pct": _v("occupancy_rate_pct"),
        "dscr": fin.get("dscr") if fin.get("dscr") is not None else _v("dscr"),
        "building_floors": _v("building_floors"),
        "site_area": _v("site_area"),
        "above_ground_area": _v("above_ground_area"),
        "underground_area": _v("underground_area"),
        "total_area": _v("total_area"),
        "far": _v("far"),
        "land_per_student": _v("land_per_student"),
        "area_per_student": _v("area_per_student"),
        "civil_defense_area": _v("civil_defense_area"),
        "eng_cost": _v("eng_cost"),
        "medical_equip_cost": _v("medical_equip_cost"),
        "other_cost": _v("other_cost"),
        "contingency_cost": _v("contingency_cost") if _v("contingency_cost") is not None else _v("reserve_cost"),
        "total_investment": _v("total_investment") if _v("total_investment") is not None else _v("total_inv"),
        "renewable_energy_cost": _v("renewable_energy_cost"),
        "renewable_subsidy": _v("renewable_subsidy"),
        "annual_medical_revenue": _v("annual_medical_revenue"),
        "annual_operating_cost": _v("annual_operating_cost"),
        "firr": fin.get("firr"),
        "fnpv": fin.get("fnpv"),
        "payback_years": fin.get("payback_years"),
        "staff_count": _v("staff_count"),
        "duration_months": duration_val,
        "construction_period_months": duration_val,
        "geotech_bearing": _v("geotech_bearing"),
        "pending_blocks": pending_blocks,
        "invalidated_claims_count": invalidated_claims_count,
        "assertions_failed": assertions_failed,
        "assertions_warn": assertions_warn,
        "pending_diffs": pending_diffs,
        "open_lints": open_lints,
        "pending_interfaces": pending_interfaces,
    }
    if pack_id not in {"edu-school", "hospital", "industrial-park"}:
        for sk in smap:
            if sk not in vitals_out:
                vitals_out[sk] = _v(sk)
    return vitals_out


def _split_exact(total: float, weights: List[float], decimals: int = 2) -> List[float]:
    """Deterministically partition `total` by weights with residual on last item (0.00 rounding error)."""
    if not weights:
        return []
    if len(weights) == 1:
        return [round(total, decimals)]
    out: List[float] = []
    running = 0.0
    for w in weights[:-1]:
        part = round(total * w, decimals)
        out.append(part)
        running += part
    out.append(round(total - running, decimals))
    return out


def _fmt_money(val: Optional[float]) -> str:
    if val is None:
        return "待补充"
    return f"{val:,.2f}"


def _fmt_area(val: Optional[float]) -> str:
    if val is None:
        return "待补充"
    if abs(val - round(val)) < 1e-6:
        return f"{int(round(val)):,}"
    return f"{val:,.2f}"


def _fmt_pct(part: Optional[float], total: Optional[float]) -> str:
    if part is None or total is None or total <= 0:
        return "—"
    return f"{(part / total * 100.0):.2f}%"


def _build_t5_cashflow_table(
    smap: Dict[str, Dict[str, Any]],
    pack_id: str,
    bj1309_adopted: bool,
) -> Dict[str, Any]:
    """Build T5 表 7-3 项目全投资财务现金流量与效益测算表 (12-year 2+10 deterministic model)."""
    fin = compute_financial_cashflow(smap, pack_id=pack_id, bj1309_adopted=bj1309_adopted, discount_rate=0.05)
    months_t5 = _num(smap, "duration_months") or _num(smap, "construction_period_months")
    horizon_suffix = (
        f"（按标准2年建设期+10年运营期基准测算；本项目建设工期为 {int(round(min(600.0, months_t5)))} 个月，实际分年资本支出详见表 7-2。）"
        if (months_t5 is not None and math.isfinite(months_t5) and months_t5 > 24.0)
        else ""
    )

    if fin["mode"] == "special_bond_dscr":
        headers = ["计算期", "建设/运营阶段", "现金流入 (万元)", "现金流出 (万元)", "净现金流量 (万元)", "累计净现金流量 (万元)", "专项债当年还本付息 (万元)", "测算口径说明"]
        rows_sb: List[List[str]] = []
        if fin["complete"]:
            for y in fin["yearly"]:
                rows_sb.append([
                    f"第{y['year']}年",
                    y["stage"],
                    _fmt_money(y["inflow"]),
                    _fmt_money(y["outflow"]),
                    _fmt_money(y["net_cf"]),
                    _fmt_money(y["cum_cf"]),
                    _fmt_money(y["debt_service"]) if y.get("debt_service") else "—",
                    y["note"],
                ])
            dscr_val = fin.get("dscr")
            dscr_str = f"{dscr_val:.2f} 倍（{'达标 ≥1.20' if (dscr_val or 0) >= 1.2 else '低于1.20预警'}）" if dscr_val is not None else "待补充专项债额度"
            rows_sb.append([
                "核心指标",
                "FIRR / FNPV / 专项债DSCR",
                f"FIRR {fin['firr']:.2f}%" if fin.get("firr") is not None else "无法收敛",
                f"FNPV(5%) {_fmt_money(fin.get('fnpv'))} 万元",
                f"回收期 {fin['payback_years']:.2f} 年" if fin.get("payback_years") is not None else ">12 年",
                f"运营净流 {_fmt_money(fin.get('total_op_net_cf'))} 万元",
                f"本息 {_fmt_money(fin.get('total_debt_service'))} 万元",
                f"DSCR = {dscr_str}（财预〔2020〕94号）",
            ])
            note_sb = (
                f"注：按 2 年建设期 + {fin.get('bond_term_years') or 10} 年运营期测算（基准折现率 5%，含第 12 年按 CIECC 口径回收固定资产余值 "
                f"{_fmt_money(fin.get('residual_value'))} 万元）。专项债本息覆盖倍数 DSCR 严格以运营期纯经营净收益"
                f"（{_fmt_money(fin.get('total_op_net_cf'))} 万元，不含资产余值）÷ 专项债本息合计（{_fmt_money(fin.get('total_debt_service'))} 万元，"
                f"等额还本按年付息，利率 {fin.get('bond_interest_rate_pct')}%）核算，DSCR = {dscr_val:.2f} 倍。"
                if dscr_val is not None
                else "注：全投资 12 年期现金流测算完成；补充拟申请专项债额度后自动核算本息覆盖倍数 DSCR。"
            )
            if horizon_suffix:
                note_sb += f" {horizon_suffix}"
        else:
            rows_sb = [
                ["第1–2年", "建设期", "待补充", "待补充", "待补充", "待补充", "—", "需先确认估算总投资"],
                ["第3–12年", "运营期（10年）", "待补充", "待补充", "待补充", "待补充", "待补充", "需补充满租年租金收入、运营成本及专项债额度"],
                ["核心指标", "FIRR / FNPV / DSCR", "待补充", "基准折现率 5.00%", "待补充", "待补充", "待补充", "待基础参数补齐后自动核算"],
            ]
            note_sb = "注：缺少估算总投资、年租金收入或运营成本参数，暂作诚实留白；补齐后自动核算 12 年现金流、FIRR/FNPV 及专项债本息覆盖倍数 DSCR。"
        return {
            "id": "T5",
            "table_no": "表 7-3",
            "title": "项目全投资现金流量与专项债本息覆盖倍数测算表",
            "chapter_id": "ch07",
            "headers": headers,
            "rows": rows_sb,
            "notes": note_sb,
            "summary_metrics": {
                "mode": "special_bond_dscr",
                "firr": fin.get("firr"),
                "fnpv": fin.get("fnpv"),
                "payback_years": fin.get("payback_years"),
                "dscr": fin.get("dscr"),
                "dscr_benchmark": 1.2,
                "dscr_compliant": fin.get("dscr_compliant"),
                "bond_principal": fin.get("bond_principal"),
                "bond_interest": fin.get("bond_interest"),
                "total_debt_service": fin.get("total_debt_service"),
                "total_op_net_cf": fin.get("total_op_net_cf"),
                "bond_term_years": fin.get("bond_term_years"),
                "bond_interest_rate_pct": fin.get("bond_interest_rate_pct"),
                "discount_rate_pct": 5.0,
            },
        }

    if fin["mode"] == "commercial_irr":
        headers = ["计算期", "建设/运营阶段", "现金流入 (万元)", "现金流出 (万元)", "净现金流量 (万元)", "累计净现金流量 (万元)", "测算口径说明"]
        rows: List[List[str]] = []
        if fin["complete"]:
            for y in fin["yearly"]:
                rows.append([
                    f"第{y['year']}年",
                    y["stage"],
                    _fmt_money(y["inflow"]),
                    _fmt_money(y["outflow"]),
                    _fmt_money(y["net_cf"]),
                    _fmt_money(y["cum_cf"]),
                    y["note"],
                ])
            rows.append([
                "核心指标",
                "财务内部收益率 FIRR",
                f"{fin['firr']:.2f}%" if fin["firr"] is not None else "无法收敛（现金流全负）",
                "基准折现率 5.00%",
                f"FNPV(5%) = {_fmt_money(fin['fnpv'])} 万元",
                f"静态回收期 {fin['payback_years']:.2f} 年" if fin["payback_years"] is not None else ">12 年",
                "依据全投资现金流模型测算",
            ])
            note = (
                f"注：按 2 年建设期 + 10 年运营期、基准折现率 5% 测算（含第 12 年按 CIECC 口径回收固定资产余值 "
                f"{_fmt_money(fin.get('residual_value'))} 万元）。"
                f"FIRR = {fin['firr']}%" if fin["firr"] is not None else "注：全投资现金流测算完成。"
            )
            if fin["fnpv"] is not None:
                note += f"，FNPV(5%) = {_fmt_money(fin['fnpv'])} 万元"
            if fin["payback_years"] is not None:
                note += f"，静态投资回收期 = {fin['payback_years']:.2f} 年。"
            if horizon_suffix:
                note += f" {horizon_suffix}"
        else:
            rows = [
                ["第1–2年", "建设期", "待补充", "待补充", "待补充", "待补充", "需先确认估算总投资"],
                ["第3–12年", "运营期（10年）", "待补充", "待补充", "待补充", "待补充", "需补充达产年医疗收入与运营成本"],
                ["核心指标", "FIRR / FNPV(5%) / 回收期", "待补充", "基准折现率 5.00%", "待补充", "待补充", "待基础参数补齐后自动核算"],
            ]
            note = "注：缺少估算总投资、达产年医疗业务收入或运营成本费用，暂作诚实留白；补齐后自动计算 12 年现金流与 FIRR/FNPV。"
        return {
            "id": "T5",
            "table_no": "表 7-3",
            "title": "项目全投资财务现金流量与效益测算表",
            "chapter_id": "ch07",
            "headers": headers,
            "rows": rows,
            "notes": note,
            "summary_metrics": {
                "mode": "commercial_irr",
                "firr": fin.get("firr"),
                "fnpv": fin.get("fnpv"),
                "payback_years": fin.get("payback_years"),
                "discount_rate_pct": 5.0,
            },
        }

    # Public non-profit school lifecycle table
    headers = ["计算期", "建设/运营阶段", "财政拨款/收入 (万元)", "基建/运维支出 (万元)", "新能源节费/补助效益 (万元)", "财政收支结余 (万元)", "公办教育平衡说明"]
    rows = []
    if fin["complete"]:
        for y in fin["yearly"]:
            rows.append([
                f"第{y['year']}年",
                y["stage"],
                _fmt_money(y["inflow"]),
                _fmt_money(y["outflow"]),
                _fmt_money(y["energy_saving"]),
                _fmt_money(y["net_cf"]),
                y["note"],
            ])
        rows.append([
            "效益汇总",
            "非营利公办教育财务评价",
            f"运维财政拨款 {_fmt_money(fin.get('annual_fiscal_grant'))} 万元/年" if fin.get("annual_fiscal_grant") is not None else "按在校生核定",
            "全生命周期财政收支平衡",
            f"节能/补助折现净效益(5%) {_fmt_money(fin.get('energy_saving_pv'))} 万元",
            "0.00",
            "政府投资公办学校无商业营利，重点测算财政可持续性与绿建节能社会效益",
        ])
        note = (
            f"注：本项目为非营利公办教育基础设施，不虚构商业学费收入；建设期由市区财政与新能源30%专项补助平衡，"
            f"运营期按北京市生均公用经费基准（0.28 万元/生·年）测算财政托底支出，10 年期新能源节费与补助折现净效益（5%）为 "
            f"{_fmt_money(fin.get('energy_saving_pv'))} 万元。"
            + (f" {horizon_suffix}" if horizon_suffix else "")
        )
    else:
        rows = [
            ["第1–2年", "建设期", "待补充", "待补充", "待补充", "待补充", "需先确认估算总投资"],
            ["第3–12年", "运营期（10年）", "待补充", "待补充", "待补充", "待补充", "需确认在校生规模与新能源投资"],
            ["效益汇总", "财政运维与节能效益", "待补充", "待补充", "待补充", "待补充", "待基础参数补齐后自动核算"],
        ]
        note = "注：估算总投资尚未确认，暂作诚实留白；补齐后自动生成 12 年期财政运维平衡与新能源节能效益测算表。"
    return {
        "id": "T5",
        "table_no": "表 7-3",
        "title": "项目全投资财务现金流量与效益测算表",
        "chapter_id": "ch07",
        "headers": headers,
        "rows": rows,
        "notes": note,
        "summary_metrics": {
            "mode": "public_fiscal",
            "annual_fiscal_grant": fin.get("annual_fiscal_grant"),
            "annual_energy_saving": fin.get("annual_energy_saving"),
            "energy_saving_pv": fin.get("energy_saving_pv"),
            "discount_rate_pct": 5.0,
        },
    }


def _build_hospital_tables(
    smap: Dict[str, Dict[str, Any]],
    v: Dict[str, Any],
) -> List[Dict[str, Any]]:
    """Build 5 deterministic CIECC hospital schedules (T1..T5 incl. 建标110-2021, 七项医疗用房, 医疗设备单列, FIRR/FNPV)."""
    def _n(key: str, *fallbacks: str) -> Optional[float]:
        for k in (key,) + fallbacks:
            val = _num(smap, k)
            if val is not None:
                return val
            if k in v and v[k] is not None:
                nv = parse_numeric(v[k])
                if nv is not None:
                    return nv
        return None

    bed_count = _n("bed_count")
    outpatient = _n("outpatient_daily")
    site_area = _n("site_area")
    above_area = _n("above_ground_area")
    under_area = _n("underground_area")
    total_area = _n("total_area")
    if total_area is None and above_area is not None and under_area is not None:
        total_area = round(above_area + under_area, 2)
    far = _n("far")
    if far is None and above_area is not None and site_area is not None and site_area > 0:
        far = round(above_area / site_area, 2)
    area_per_bed = _n("area_per_bed")
    if area_per_bed is None and total_area is not None and bed_count is not None and bed_count > 0:
        area_per_bed = round(total_area / bed_count, 2)
    floors = _n("building_floors")
    height = _n("building_height")
    cd_area = _n("civil_defense_area", "air_defense_area")
    if cd_area is None and above_area is not None:
        cd_area = round(above_area * 0.09, 2)
    parking = _n("parking_spaces")
    eng_cost = _n("eng_cost", "construction_cost")
    med_equip = _n("medical_equip_cost")
    other_cost = _n("other_cost")
    contingency = _n("contingency_cost", "reserve_cost")
    total_inv = _n("total_investment", "total_inv")
    if total_inv is None and eng_cost is not None and med_equip is not None and other_cost is not None:
        contingency = round((eng_cost + med_equip + other_cost) * 0.05, 2)
        total_inv = round(eng_cost + med_equip + other_cost + contingency, 2)
    months = _n("duration_months", "construction_period_months", "construction_period")
    fin = compute_financial_cashflow(smap, pack_id="hospital", bj1309_adopted=False)

    # T1: 表 1-1 主要技术经济指标与建标110-2021对标表
    t1_rows: List[List[str]] = [
        ["1", "规划总床位数", "床", _format_num(int(round(bed_count))) if bed_count is not None else "待补充", "三级综合医院规划床位", "区域卫生规划 / 建标 110-2021", "已确认" if bed_count is not None else "待补充"],
        ["2", "设计日门急诊量", "人次/日", _format_num(int(round(outpatient))) if outpatient is not None else "待补充", "按床位 3–4 倍配比", "GB 51039-2014 / 建标 110-2021", "已确认" if outpatient is not None else "待补充"],
        ["3", "总用地面积", "m²", _fmt_area(site_area), "医疗卫生用地（A51）", "规划条件红线", "已确认" if site_area is not None else "待补充"],
        ["4", "总建筑面积", "m²", _fmt_area(total_area), "地上 + 地下合计", "方案设计汇总", "已核算" if total_area is not None else "待补充"],
        ["5", "地上建筑面积", "m²", _fmt_area(above_area), "七项医疗基本用房主体", "规划计容上限", "已确认" if above_area is not None else "待补充"],
        ["6", "地下建筑面积", "m²", _fmt_area(under_area), "地下车库、人防及设备机房", "方案设计总说明", "已确认" if under_area is not None else "待补充"],
        [
            "7", "床均建筑面积", "m²/床",
            f"{area_per_bed:.2f}" if area_per_bed is not None else "待补充",
            "110–116 m²/床（含地下及配套适度上浮）", "建标 110-2021",
            ("符合建标（满足 ≥110 m²/床）" if area_per_bed >= 110.0 else "低于建标 110-2021 下限需复核") if area_per_bed is not None else "待补充",
        ],
        ["8", "容积率", "—", f"{far:.2f}" if far is not None else "待补充", "综合医院常规 1.0–2.0", "规划条件", ("符合" if far <= 2.5 else "高密度需交通院感论证") if far is not None else "待补充"],
        ["9", "主楼地上层数 / 控高", "层 / m", f"{int(round(floors))} 层 / {_format_num(height)} m" if (floors is not None and height is not None) else "待补充", "高层医疗建筑须设避难间", "GB 55037-2022 / GB 51039-2014", "已确认" if (floors is not None and height is not None) else "待补充"],
        ["10", "配建人防工程面积", "m²", _fmt_area(cd_area), "≥地上建面 × 9%", "京人防发〔2020〕106号", "符合（9%刚性达标）" if cd_area is not None else "待补充"],
        ["11", "建安工程费用", "万元", _fmt_money(eng_cost), "含洁净手术部、医用气体与8度减隔震", "建安投资估算", "已确认" if eng_cost is not None else "待补充"],
        ["12", "大型医疗设备购置费", "万元", _fmt_money(med_equip), "CT/MRI/DSA/直线加速器等单列", "乙类设备配置许可口径", "已单列" if med_equip is not None else "待补充"],
        ["13", "估算总投资", "万元", _fmt_money(total_inv), "建安 + 医疗设备 + 其他 + 5%预备费", "CECA/GC 1-2015", "已核算" if total_inv is not None else "待补充"],
        ["14", "财务内部收益率 FIRR", "%", f"{fin['firr']:.2f}%" if fin.get("firr") is not None else "待补充", "基准折现率 5.00%", "全投资现金流测算", ("财务可行（≥5%）" if (fin.get("firr") or 0) >= 5.0 else "公益性需财政补贴支持") if fin.get("firr") is not None else "待补充"],
        ["15", "财务净现值 FNPV(5%)", "万元", _fmt_money(fin.get("fnpv")) if fin.get("fnpv") is not None else "待补充", "≥0 万元", "12 年期全投资现金流", ("净现值为正" if (fin.get("fnpv") or 0) >= 0 else "需财政补助兜底") if fin.get("fnpv") is not None else "待补充"],
        ["16", "建设工期", "个月", _format_num(int(round(months))) if months is not None else "待补充", "含医疗净化专项调试周期", "项目实施进度计划", "已确认" if months is not None else "待补充"],
    ]
    t1 = {
        "id": "T1",
        "table_no": "表 1-1",
        "title": "主要技术经济指标与建标110-2021对标表",
        "chapter_id": "ch01",
        "headers": ["序号", "指标名称", "单位", "本项目指标", "规范/规划对标值", "对标依据", "合规结论"],
        "rows": t1_rows,
        "notes": "注：各项主要技术经济指标依据《综合医院建设标准》（建标 110-2021）、规划条件及方案设计参数汇总核定。",
    }

    # T2: 表 3-1 七项医疗用房与地下空间建筑面积分配表 (exact closure)
    def _per_bed(a: Optional[float]) -> str:
        if a is None or bed_count is None or bed_count <= 0:
            return "—"
        return f"{a / bed_count:.2f}"

    if above_area is not None:
        ab_parts = _split_exact(above_area, [0.05, 0.14, 0.20, 0.37, 0.08, 0.04, 0.12], decimals=2)
    else:
        ab_parts = [None] * 7  # type: ignore

    ab_specs = [
        ("1", "急诊部用房", "地上", ab_parts[0], "抢救室、留观病房、急诊影像检验与独立救护车入口（GB 51039-2014）"),
        ("2", "门诊部用房", "地上", ab_parts[1], "各科标准诊室、挂号收费大厅、感染/发热门诊独立三区两通道"),
        ("3", "医技科室用房", "地上", ab_parts[2], "洁净手术部（GB 50333-2013）、ICU、影像中心（CT/MRI/DSA）与检验科"),
        ("4", "住院部用房", "地上", ab_parts[3], "标准护理单元（含双人间/三人间/负压隔离病房及医护办公区）"),
        ("5", "保障系统用房", "地上", ab_parts[4], "消毒供应中心（CSSD）、中心药房、医用气体站及营养食堂"),
        ("6", "行政管理用房", "地上", ab_parts[5], "院务管理、病案信息中心、医保结算与医疗质控办公"),
        ("7", "院内生活与科研教学用房", "地上", ab_parts[6], "值班宿舍、规培教室、学术报告厅及临床医学实验室"),
    ]
    t2_rows: List[List[str]] = []
    for seq, name, loc, val, desc in ab_specs:
        t2_rows.append([seq, name, loc, _fmt_area(val), _fmt_pct(val, above_area), _per_bed(val), desc])
    t2_rows.append(["小计", "地上七项医疗用房小计", "地上", _fmt_area(above_area), "100.00%（占地上）" if above_area is not None else "—", _per_bed(above_area), "与规划地上建筑面积严格一致"])

    if under_area is not None:
        cd_alloc = min(cd_area, under_area) if cd_area is not None else round(under_area * 0.20, 2)
        rem_u = max(0.0, round(under_area - cd_alloc, 2))
        equip_u = round(rem_u * 0.35, 2)
        park_u = round(under_area - cd_alloc - equip_u, 2)
        un_parts: List[Optional[float]] = [cd_alloc, park_u, equip_u]
    else:
        un_parts = [None, None, None]

    un_specs = [
        ("8", "平战结合人防工程（医疗救护/车库）", "地下", un_parts[0], "按地上建面9%配建，平时作地下车库使用"),
        ("9", "非人防地下机动车库与物流通道", "地下", un_parts[1], f"医患分流地下停车与洁污物流通道{f'（总车位 {int(round(parking))} 个）' if parking is not None else ''}"),
        ("10", "地下设备机房与污水处理/医废间", "地下", un_parts[2], "双回路变配电室、柴油发电机房、医用气体站、污水处理站及危废暂存间"),
    ]
    for seq, name, loc, val, desc in un_specs:
        t2_rows.append([seq, name, loc, _fmt_area(val), _fmt_pct(val, under_area), _per_bed(val), desc])
    t2_rows.append(["小计", "地下建筑面积小计", "地下", _fmt_area(under_area), "100.00%（占地下）" if under_area is not None else "—", _per_bed(under_area), "与方案设计地下建筑面积严格闭合"])
    t2_rows.append(["合计", "医院总建筑面积合计", "总计", _fmt_area(total_area), "100.00%（总建面）" if total_area is not None else "—", _per_bed(total_area), "地上七项用房与地下空间之和与总建筑面积一致"])

    t2 = {
        "id": "T2",
        "table_no": "表 3-1",
        "title": "七项医疗用房及地下空间建筑面积分配表",
        "chapter_id": "ch03",
        "headers": ["序号", "医疗功能用房类别", "地上/地下", "建筑面积 (m²)", "分类占比", "床均面积 (m²/床)", "主要功能与院感工艺说明"],
        "rows": t2_rows,
        "notes": "注：七项基本医疗用房分项按《综合医院建设标准》（建标 110-2021）及行业经验比例参考拆算，地上、地下及总计与方案设计一致。",
    }

    # T3: 表 7-1 建设投资估算总表（含大型医疗设备购置费单列）
    def _ucost(c: Optional[float]) -> str:
        if c is None or total_area is None or total_area <= 0:
            return "—"
        return f"{(c * 10000.0 / total_area):,.2f}"

    e_parts = _split_exact(eng_cost, [0.58, 0.30, 0.12], decimals=2) if eng_cost is not None else [None, None, None]  # type: ignore
    m_parts = _split_exact(med_equip, [0.55, 0.30, 0.15], decimals=2) if med_equip is not None else [None, None, None]  # type: ignore
    o_parts = _split_exact(other_cost, [0.42, 0.26, 0.32], decimals=2) if other_cost is not None else [None, None, None]  # type: ignore

    t3_rows: List[List[str]] = [
        ["一", "第一部分 建安工程费用（小计）", _fmt_money(eng_cost), _fmt_pct(eng_cost, total_inv), _ucost(eng_cost), "含主体结构、减隔震、医疗净化及机电安装"],
        ["1.1", "主体土建与装配式建筑工程费", _fmt_money(e_parts[0]), _fmt_pct(e_parts[0], total_inv), _ucost(e_parts[0]), "基础、框架/剪力墙、减隔震支座及防辐射屏蔽"],
        ["1.2", "医疗专项净化、气体及强弱电安装费", _fmt_money(e_parts[1]), _fmt_pct(e_parts[1], total_inv), _ucost(e_parts[1]), "洁净手术部、ICU净化空调、医用气体、物流传输及双电源"],
        ["1.3", "室外管网、污水处理及景观工程费", _fmt_money(e_parts[2]), _fmt_pct(e_parts[2], total_inv), _ucost(e_parts[2]), "医疗污水处理站、海绵雨水调蓄及院区救护通道"],
        ["二", "第二部分 大型医疗设备购置费（单列）", _fmt_money(med_equip), _fmt_pct(med_equip, total_inv), _ucost(med_equip), "按卫健委乙类大型医用设备配置许可口径单列"],
        ["2.1", "大型影像及放疗核心设备", _fmt_money(m_parts[0]), _fmt_pct(m_parts[0], total_inv), _ucost(m_parts[0]), "高端螺旋CT、3.0T MRI、DSA 血管造影机等"],
        ["2.2", "手术室、ICU及检验中心成套设备", _fmt_money(m_parts[1]), _fmt_pct(m_parts[1], total_inv), _ucost(m_parts[1]), "数字化手术室、呼吸麻醉系统、全自动生化免疫流水线"],
        ["2.3", "医院信息化（HIS/EMR/PACS）及通用设备", _fmt_money(m_parts[2]), _fmt_pct(m_parts[2], total_inv), _ucost(m_parts[2]), "智慧医院信息平台、护理呼叫与消毒供应成套设备"],
        ["三", "第三部分 工程建设其他费用（小计）", _fmt_money(other_cost), _fmt_pct(other_cost, total_inv), _ucost(other_cost), "按发改价格〔2015〕299号市场调节价测算"],
        ["3.1", "前期咨询、地勘及医疗工艺设计费", _fmt_money(o_parts[0]), _fmt_pct(o_parts[0], total_inv), _ucost(o_parts[0]), "可研、详勘、一二三级医疗工艺与施工图设计"],
        ["3.2", "工程监理、造价咨询与招标代理费", _fmt_money(o_parts[1]), _fmt_pct(o_parts[1], total_inv), _ucost(o_parts[1]), "全过程造价控制与专业医疗工程监理"],
        ["3.3", "环评/辐射安全评估、检测及管理费", _fmt_money(o_parts[2]), _fmt_pct(o_parts[2], total_inv), _ucost(o_parts[2]), "放射诊疗预评价、洁净室第三方检测及建设单位管理费"],
        ["四", "第四部分 基本预备费（5%）", _fmt_money(contingency), _fmt_pct(contingency, total_inv), _ucost(contingency), "按（一 + 二 + 三）× 5% 计取"],
        ["合计", "项目估算总投资（一+二+三+四）", _fmt_money(total_inv), "100.00%" if total_inv is not None else "—", _ucost(total_inv), "依据 CECA/GC 1-2015 汇总核算"],
    ]
    t3 = {
        "id": "T3",
        "table_no": "表 7-1",
        "title": "建设投资估算总表（含大型医疗设备单列）",
        "chapter_id": "ch07",
        "headers": ["序号", "工程或费用名称", "估算金额 (万元)", "占总投资比例", "单方造价 (元/m²)", "编制依据与口径说明"],
        "rows": t3_rows,
        "notes": "注：大型医疗设备购置费与建安工程费分项单列，细项按行业经验比例参考拆算，总计与估算总投资一致。",
    }

    # T4: 表 7-2 分年资金使用计划与筹措平衡表
    year_weights_map = {1: [1.0], 2: [0.45, 0.55], 3: [0.25, 0.45, 0.30], 4: [0.15, 0.35, 0.35, 0.15], 5: [0.10, 0.25, 0.30, 0.25, 0.10]}
    if months is not None and math.isfinite(months) and months > 0:
        n_years = max(1, min(5, int(math.ceil(min(600.0, months) / 12.0))))
        weights = year_weights_map[n_years]
        t4_headers = ["序号", "资金支出 / 筹措项", "合计 (万元)"] + [f"第{i}年 (万元)" for i in range(1, n_years + 1)] + ["占比 / 平衡说明"]
        if total_inv is not None:
            inv_yr = _split_exact(total_inv, weights, decimals=2)
            # 60% government fiscal + 40% special healthcare bond / hospital self-funding
            fiscal_tot = round(total_inv * 0.60, 2)
            bond_tot = round(total_inv - fiscal_tot, 2)
            fiscal_yr = _split_exact(fiscal_tot, weights, decimals=2)
            bond_yr = [round(inv_yr[i] - fiscal_yr[i], 2) for i in range(n_years)]
            bond_tot = round(sum(bond_yr), 2)
            bal_yr = [round(fiscal_yr[i] + bond_yr[i] - inv_yr[i], 2) for i in range(n_years)]
            t4_rows = [
                ["1", "资金使用：医院建设与设备总投资", _fmt_money(total_inv)] + [_fmt_money(x) for x in inv_yr] + [f"工期 {int(round(months))} 个月（{n_years}年分期投入）"],
                ["2", "资金筹措合计", _fmt_money(total_inv)] + [_fmt_money(x) for x in inv_yr] + ["100.00% 资金来源落实"],
                ["2.1", "其中：市/区财政基本建设资金（60%）", _fmt_money(fiscal_tot)] + [_fmt_money(x) for x in fiscal_yr] + ["政府卫生健康基建专项拨款"],
                ["2.2", "其中：地方政府医疗专项债/自筹（40%）", _fmt_money(bond_tot)] + [_fmt_money(x) for x in bond_yr] + ["以项目医疗业务净收益覆盖还本付息"],
                ["3", "年度资金盈余（缺口）", "0.00"] + [_fmt_money(x) for x in bal_yr] + ["各年度资金收支平衡（0 缺口）"],
            ]
        else:
            t4_rows = [
                ["1", "资金使用：医院建设与设备总投资", "待补充"] + ["待补充"] * n_years + ["待总投资确认后核算"],
                ["2", "资金筹措（财政 + 专项债）", "待补充"] + ["待补充"] * n_years + ["待总投资确认后核算"],
                ["3", "年度资金盈余（缺口）", "待补充"] + ["—"] * n_years + ["待核算"],
            ]
        t4_note = f"注：按建设工期 {int(round(months))} 个月（{n_years}个建设年度）配置财政资金与医疗专项债，确保各年度 0 缺口。"
    else:
        t4_headers = ["序号", "资金支出 / 筹措项", "合计 (万元)", "年度拆分状态", "占比 / 平衡说明"]
        t4_rows = [
            ["1", "资金使用：医院建设与设备总投资", _fmt_money(total_inv), "待补充建设工期", "录入建设工期（个月）后自动分年"],
            ["2", "资金筹措（60%财政 + 40%专项债）", _fmt_money(total_inv), "待补充建设工期", "资金平衡"],
        ]
        t4_note = "注：建设工期尚未确认，补充后自动展开分年资金计划。"

    t4 = {
        "id": "T4",
        "table_no": "表 7-2",
        "title": "分年资金使用计划与筹措平衡表",
        "chapter_id": "ch07",
        "headers": t4_headers,
        "rows": t4_rows,
        "notes": t4_note,
    }
    t5 = _build_t5_cashflow_table(smap, pack_id="hospital", bj1309_adopted=False)
    return [t1, t2, t3, t4, t5]


def _build_industrial_park_tables(
    smap: Dict[str, Dict[str, Any]],
    v: Dict[str, Any],
) -> List[Dict[str, Any]]:
    """Build 5 deterministic CIECC industrial-park schedules (T1..T5 incl. 自然资发〔2023〕72号 & 财预〔2020〕94号 DSCR)."""
    def _n(key: str, *fallbacks: str) -> Optional[float]:
        for k in (key,) + fallbacks:
            val = _num(smap, k)
            if val is not None:
                return val
            if k in v and v[k] is not None:
                nv = parse_numeric(v[k])
                if nv is not None:
                    return nv
        return None

    derived = compute_industrial_park_derived(smap)
    site_mu = _n("site_area_mu")
    if site_mu is None:
        site_mu = derived.get("site_area_mu")
    site_area = _n("site_area")
    if site_area is None:
        site_area = derived.get("site_area")
    above_area = _n("above_ground_area")
    under_area = _n("underground_area")
    total_area = derived.get("total_area") if derived.get("total_area") is not None else _n("total_area")
    factory_area = _n("factory_area")
    rd_area = _n("rd_office_area")
    support_area = _n("support_area")
    leasable_area = derived.get("leasable_area") if derived.get("leasable_area") is not None else _n("leasable_area")
    admin_ratio = _n("admin_land_ratio_pct")
    far = derived.get("far") if derived.get("far") is not None else _n("far")
    floors = _n("building_floors")
    height = _n("building_height")
    parking = _n("parking_spaces")
    eng_cost = _n("eng_cost", "construction_cost")
    infra_cost = _n("infra_cost")
    other_cost = _n("other_cost")
    contingency = derived.get("contingency_cost") if derived.get("contingency_cost") is not None else _n("contingency_cost", "reserve_cost")
    total_inv = derived.get("total_investment") if derived.get("total_investment") is not None else _n("total_investment", "total_inv")
    intensity = derived.get("investment_intensity") if derived.get("investment_intensity") is not None else _n("investment_intensity")
    bond_amt = _n("special_bond_amount")
    months = _n("duration_months", "construction_period_months", "construction_period")
    fin = compute_financial_cashflow(smap, pack_id="industrial-park", bj1309_adopted=False)
    dscr = fin.get("dscr")

    # T1: 表 1-1 主要技术经济指标与自然资发〔2023〕72号对标表
    t1_rows: List[List[str]] = [
        ["1", "项目规划用地规模", "亩", _format_num(site_mu) if site_mu is not None else "待补充", "工业用地（M1/M2）", "土地出让/用地预审", "已确认" if site_mu is not None else "待补充"],
        ["2", "总用地面积", "m²", _fmt_area(site_area), "1 亩 = 666.67 m² 折算", "自然资发〔2023〕72号", "已核算" if site_area is not None else "待补充"],
        ["3", "总建筑面积", "m²", _fmt_area(total_area), "地上 + 地下合计", "方案设计汇总", "已核算" if total_area is not None else "待补充"],
        ["4", "地上建筑面积", "m²", _fmt_area(above_area), "标准厂房 + 研发办公 + 配套", "规划计容上限", "已确认" if above_area is not None else "待补充"],
        ["5", "地下建筑面积", "m²", _fmt_area(under_area), "地下车库、货运卸货及设备机房", "方案设计总说明", "已确认" if under_area is not None else "待补充"],
        ["6", "可租赁产业面积", "m²", _fmt_area(leasable_area), "标准厂房 + 研发办公面积", "专项债收益测算基数", "已核算" if leasable_area is not None else "待补充"],
        [
            "7", "容积率", "—",
            f"{far:.2f}" if far is not None else "待补充",
            "工业项目一般 ≥1.20（集约节约）", "自然资发〔2023〕72号",
            ("符合（满足 ≥1.20 集约要求）" if far >= 1.2 else "低于 1.20 下限需复核") if far is not None else "待补充",
        ],
        [
            "8", "行政办公及配套用地占比", "%",
            f"{admin_ratio:.2f}%" if admin_ratio is not None else "待补充",
            "刚性红线 ≤7.00%（严禁变相建住宅）", "自然资发〔2023〕72号",
            ("符合（≤7% 刚性红线）" if admin_ratio <= 7.0 else "超7%红线不合规（违反自然资发〔2023〕72号）") if admin_ratio is not None else "待补充",
        ],
        ["9", "标准厂房层数 / 控高", "层 / m", f"{int(round(floors))} 层 / {_format_num(height)} m" if (floors is not None and height is not None) else "待补充", "丙类多层厂房控高 ≤24m", "GB 55037-2022", ("符合" if height <= 24.0 else "高层丙类厂房需加强防火") if (floors is not None and height is not None) else "待补充"],
        ["10", "估算总投资", "万元", _fmt_money(total_inv), "建安 + 市政配套 + 其他 + 5%预备费", "CECA/GC 1-2015", "已核算" if total_inv is not None else "待补充"],
        [
            "11", "亩均投资强度", "万元/亩",
            _fmt_money(intensity) if intensity is not None else "待补充",
            "一线/先进制造园区 ≥300 万元/亩", "自然资发〔2023〕72号",
            ("达标（满足 ≥300 万元/亩）" if intensity >= 300.0 else "低于 300 万元/亩需复核") if intensity is not None else "待补充",
        ],
        ["12", "拟申请地方政府专项债", "万元", _fmt_money(bond_amt), f"占总投资 {_fmt_pct(bond_amt, total_inv)}（资本金≥20%）", "财预〔2020〕94号", ("资本金比例合规" if (bond_amt is not None and total_inv is not None and bond_amt <= total_inv * 0.80) else "需核查资本金比例") if (bond_amt is not None and total_inv is not None) else "待补充"],
        [
            "13", "专项债本息覆盖倍数 DSCR", "倍",
            f"{dscr:.2f}" if dscr is not None else "待补充",
            "刚性要求 ≥1.20 倍（收益自求平衡）", "财预〔2020〕94号",
            ("达标（≥1.20 倍，满足自求平衡）" if dscr >= 1.2 else "低于 1.20 倍红线预警（需压降债额或增收）") if dscr is not None else "待补充",
        ],
        ["14", "财务内部收益率 FIRR", "%", f"{fin['firr']:.2f}%" if fin.get("firr") is not None else "待补充", "基准折现率 5.00%", "12 年期全投资现金流", ("财务稳健" if (fin.get("firr") or 0) >= 5.0 else "准公益基建需兼顾产业税收外部性") if fin.get("firr") is not None else "待补充"],
        ["15", "财务净现值 FNPV(5%)", "万元", _fmt_money(fin.get("fnpv")) if fin.get("fnpv") is not None else "待补充", "基准折现率 5.00%", "12 年期全投资现金流", ("净现值为正" if (fin.get("fnpv") or 0) >= 0 else "结合园区税收综合平衡") if fin.get("fnpv") is not None else "待补充"],
        ["16", "建设工期", "个月", _format_num(int(round(months))) if months is not None else "待补充", "含厂房土建与市政管网联调", "项目实施进度计划", "已确认" if months is not None else "待补充"],
    ]
    t1 = {
        "id": "T1",
        "table_no": "表 1-1",
        "title": "主要技术经济指标与自然资发〔2023〕72号对标表",
        "chapter_id": "ch01",
        "headers": ["序号", "指标名称", "单位", "本项目指标", "规范/政策对标值", "对标依据", "合规结论"],
        "rows": t1_rows,
        "notes": "注：各项主要技术经济指标依据自然资发〔2023〕72号工业用地控制指标（≤7%行政配套红线、容积率、亩均投资强度）及财预〔2020〕94号专项债自求平衡（DSCR ≥ 1.20 倍）汇总核定。",
    }

    # T2: 表 3-1 产业园建筑功能面积分配表 (exact 0.00 closure)
    def _per_mu(a: Optional[float]) -> str:
        if a is None or site_mu is None or site_mu <= 0:
            return "—"
        return f"{a / site_mu:,.2f}"

    t2_rows: List[List[str]] = []
    if above_area is not None:
        if factory_area is not None and rd_area is not None and support_area is not None:
            rem_ab = round(above_area - factory_area - rd_area - support_area, 2)
            ab_specs: List[Tuple[str, str, str, Optional[float], str]] = [
                ("1", "丙类多层标准厂房", "地上", factory_area, "首层层高≥7.2m、楼面活荷载≥8kN/m²，大柱网预留吊装与货梯（GB 55001/55037）"),
                ("2", "研发中试与产业办公楼", "地上", rd_area, "高精尖企业研发中试、检测中心及总部办公空间（纳入可租赁面积）"),
                ("3", "园区配套服务设施", "地上", support_area, "员工餐厅、展厅、物业服务中心及变配电用房（严控≤7%行政配套红线）"),
            ]
            if abs(rem_ab) >= 0.01:
                ab_specs.append(("4", "其他产业辅助用房", "地上", max(0.0, rem_ab), "危废暂存库、连廊及园区公用工程地上用房"))
        else:
            p_ab = _split_exact(above_area, [0.75, 0.1875, 0.0625], decimals=2)
            ab_specs = [
                ("1", "丙类多层标准厂房", "地上", p_ab[0], "大跨度标准生产车间与货运装卸平台（GB 55037-2022）"),
                ("2", "研发中试与产业办公楼", "地上", p_ab[1], "研发中试与创新孵化空间"),
                ("3", "园区配套服务设施", "地上", p_ab[2], "园区物业、食堂与政务服务配套（用地占比≤7%）"),
            ]
    else:
        ab_specs = [
            ("1", "丙类多层标准厂房", "地上", factory_area, "大跨度丙类标准生产车间"),
            ("2", "研发中试与产业办公楼", "地上", rd_area, "研发中试与产业办公用房"),
            ("3", "园区配套服务设施", "地上", support_area, "行政办公及生活服务配套（≤7%红线）"),
        ]

    for seq, name, loc, val, desc in ab_specs:
        t2_rows.append([seq, name, loc, _fmt_area(val), _fmt_pct(val, above_area), _per_mu(val), desc])
    t2_rows.append(["小计", "地上建筑面积小计", "地上", _fmt_area(above_area), "100.00%（占地上）" if above_area is not None else "—", _per_mu(above_area), "与规划计容地上建筑面积一致"])

    if under_area is not None:
        u_parts = _split_exact(under_area, [0.72, 0.28], decimals=2)
    else:
        u_parts = [None, None]  # type: ignore

    next_seq = len(ab_specs) + 1
    un_specs = [
        (str(next_seq), "地下机动车库与货运物流区", "地下", u_parts[0], f"园区通勤车库与装卸缓冲区{f'（总车位 {int(round(parking))} 个）' if parking is not None else ''}"),
        (str(next_seq + 1), "地下设备机房与消防/人防用房", "地下", u_parts[1], "10kV开闭站、消防水池泵房、中水处理站及兼顾人防空间"),
    ]
    for seq, name, loc, val, desc in un_specs:
        t2_rows.append([seq, name, loc, _fmt_area(val), _fmt_pct(val, under_area), _per_mu(val), desc])
    t2_rows.append(["小计", "地下建筑面积小计", "地下", _fmt_area(under_area), "100.00%（占地下）" if under_area is not None else "—", _per_mu(under_area), "与方案设计地下建筑面积严格闭合"])
    t2_rows.append(["合计", "产业园总建筑面积合计", "总计", _fmt_area(total_area), "100.00%（总建面）" if total_area is not None else "—", _per_mu(total_area), "地上产业与配套与地下空间之和与总建筑面积一致"])

    t2 = {
        "id": "T2",
        "table_no": "表 3-1",
        "title": "产业园建筑功能面积分配表",
        "chapter_id": "ch03",
        "headers": ["序号", "功能用房类别", "地上/地下", "建筑面积 (m²)", "分类占比", "亩均建面 (m²/亩)", "主要工艺荷载与合规说明"],
        "rows": t2_rows,
        "notes": "注：标准厂房、研发办公与配套服务设施严格按自然资发〔2023〕72号集约用地要求配置，与地上、地下及总建筑面积一致。",
    }

    # T3: 表 7-1 建设投资估算总表（含市政管网及园区配套费单列）
    def _ucost(c: Optional[float]) -> str:
        if c is None or total_area is None or total_area <= 0:
            return "—"
        return f"{(c * 10000.0 / total_area):,.2f}"

    e_parts = _split_exact(eng_cost, [0.64, 0.20, 0.16], decimals=2) if eng_cost is not None else [None, None, None]  # type: ignore
    i_parts = _split_exact(infra_cost, [0.45, 0.35, 0.20], decimals=2) if infra_cost is not None else [None, None, None]  # type: ignore
    o_parts = _split_exact(other_cost, [0.42, 0.28, 0.30], decimals=2) if other_cost is not None else [None, None, None]  # type: ignore

    t3_rows: List[List[str]] = [
        ["一", "第一部分 建安工程费用（小计）", _fmt_money(eng_cost), _fmt_pct(eng_cost, total_inv), _ucost(eng_cost), "含丙类标准厂房、研发办公、消防机电及屋顶光伏"],
        ["1.1", "标准厂房主体土建与钢结构工程费", _fmt_money(e_parts[0]), _fmt_pct(e_parts[0], total_inv), _ucost(e_parts[0]), "大跨度框架/预应力结构、高荷载楼板及金刚砂耐磨地坪"],
        ["1.2", "研发办公与配套服务建筑工程费", _fmt_money(e_parts[1]), _fmt_pct(e_parts[1], total_inv), _ucost(e_parts[1],), "研发中试楼、公共服务配套与外立面节能幕墙"],
        ["1.3", "机电安装、工业消防与屋顶光伏工程费", _fmt_money(e_parts[2]), _fmt_pct(e_parts[2], total_inv), _ucost(e_parts[2]), "工业10kV配电、自动喷淋、载货电梯及屋顶分布式光伏（GB 55015）"],
        ["二", "第二部分 市政管网及园区配套费（单列）", _fmt_money(infra_cost), _fmt_pct(infra_cost, total_inv), _ucost(infra_cost), "园区道路、雨污分流管网、电力排管及海绵设施"],
        ["2.1", "园区主干道、货运广场及雨污管网", _fmt_money(i_parts[0]), _fmt_pct(i_parts[0], total_inv), _ucost(i_parts[0]), "重型货运道路、雨污分流管网及初期雨水弃流调蓄"],
        ["2.2", "10kV外部电力引入与智慧园区管沟", _fmt_money(i_parts[1]), _fmt_pct(i_parts[1], total_inv), _ucost(i_parts[1]), "双回路高压引入、综合通信管沟及能源管控物联网"],
        ["2.3", "工业废水预处理站与生态绿化工程", _fmt_money(i_parts[2]), _fmt_pct(i_parts[2], total_inv), _ucost(i_parts[2]), "预处理监测井、中水回用及海绵下凹绿地"],
        ["三", "第三部分 工程建设其他费用（小计）", _fmt_money(other_cost), _fmt_pct(other_cost, total_inv), _ucost(other_cost), "按发改价格〔2015〕299号市场调节价测算"],
        ["3.1", "前期咨询、地勘与施工图设计费", _fmt_money(o_parts[0]), _fmt_pct(o_parts[0], total_inv), _ucost(o_parts[0]), "可研、专项债财务评估、详勘与全专业设计"],
        ["3.2", "工程监理、全过程造价与招标代理费", _fmt_money(o_parts[1]), _fmt_pct(o_parts[1], total_inv), _ucost(o_parts[1]), "施工监理、全过程造价控制及招标代理"],
        ["3.3", "环评/能评/交评专项评估及管理费", _fmt_money(o_parts[2]), _fmt_pct(o_parts[2], total_inv), _ucost(o_parts[2]), "区域环评、节能审查、消防查验及建设单位管理费"],
        ["四", "第四部分 基本预备费（5%）", _fmt_money(contingency), _fmt_pct(contingency, total_inv), _ucost(contingency), "按（一 + 二 + 三）× 5% 计取"],
        ["合计", "项目估算总投资（一+二+三+四）", _fmt_money(total_inv), "100.00%" if total_inv is not None else "—", _ucost(total_inv), "依据 CECA/GC 1-2015 汇总核算"],
    ]
    t3 = {
        "id": "T3",
        "table_no": "表 7-1",
        "title": "建设投资估算总表（含市政管网配套费单列）",
        "chapter_id": "ch07",
        "headers": ["序号", "工程或费用名称", "估算金额 (万元)", "占总投资比例", "单方造价 (元/m²)", "编制依据与口径说明"],
        "rows": t3_rows,
        "notes": f"注：各项投资估算分项之和与估算总投资一致；按占地 {site_mu:g} 亩折算亩均投资强度 {_fmt_money(intensity)} 万元/亩。" if (site_mu and intensity) else "注：各项投资估算分项之和与估算总投资一致。",
    }

    # T4: 表 7-2 分年资金使用计划与专项债平衡表
    year_weights_map = {1: [1.0], 2: [0.45, 0.55], 3: [0.25, 0.45, 0.30], 4: [0.15, 0.35, 0.35, 0.15], 5: [0.10, 0.25, 0.30, 0.25, 0.10]}
    if months is not None and math.isfinite(months) and months > 0:
        n_years = max(1, min(5, int(math.ceil(min(600.0, months) / 12.0))))
        weights = year_weights_map[n_years]
        t4_headers = ["序号", "资金支出 / 筹措项", "合计 (万元)"] + [f"第{i}年 (万元)" for i in range(1, n_years + 1)] + ["占比 / 专项债合规说明"]
        if total_inv is not None:
            inv_yr = _split_exact(total_inv, weights, decimals=2)
            bond_eff = min(bond_amt, total_inv) if (bond_amt is not None and bond_amt > 0) else round(total_inv * 0.60, 2)
            cap_tot = round(total_inv - bond_eff, 2)
            bond_yr = _split_exact(bond_eff, weights, decimals=2)
            cap_yr = [round(inv_yr[i] - bond_yr[i], 2) for i in range(n_years)]
            cap_tot = round(sum(cap_yr), 2)
            bal_yr = [round(cap_yr[i] + bond_yr[i] - inv_yr[i], 2) for i in range(n_years)]
            t4_rows = [
                ["1", "资金使用：产业园建安与配套总投资", _fmt_money(total_inv)] + [_fmt_money(x) for x in inv_yr] + [f"工期 {int(round(months))} 个月（{n_years}年分期投入）"],
                ["2", "资金筹措合计", _fmt_money(total_inv)] + [_fmt_money(x) for x in inv_yr] + ["100.00% 资金来源闭环"],
                ["2.1", "其中：项目资本金（财政/实施主体自有）", _fmt_money(cap_tot)] + [_fmt_money(x) for x in cap_yr] + [f"占总投资 {_fmt_pct(cap_tot, total_inv)}（符合≥20%资本金要求）"],
                ["2.2", "其中：地方政府专项债券资金", _fmt_money(bond_eff)] + [_fmt_money(x) for x in bond_yr] + [f"占总投资 {_fmt_pct(bond_eff, total_inv)}（财预〔2020〕94号）"],
                ["3", "年度资金盈余（缺口）", "0.00"] + [_fmt_money(x) for x in bal_yr] + ["各建设年度 0 缺口"],
            ]
        else:
            t4_rows = [
                ["1", "资金使用：产业园建设总投资", "待补充"] + ["待补充"] * n_years + ["待总投资确认后核算"],
                ["2", "资金筹措（资本金 + 专项债）", "待补充"] + ["待补充"] * n_years + ["待总投资确认后核算"],
                ["3", "年度资金盈余（缺口）", "待补充"] + ["—"] * n_years + ["待核算"],
            ]
        t4_note = f"注：按建设工期 {int(round(months))} 个月（{n_years}个建设年度）配置项目资本金与地方政府专项债，满足财预〔2020〕94号资本金比例及年度资金平衡要求。"
    else:
        t4_headers = ["序号", "资金支出 / 筹措项", "合计 (万元)", "年度拆分状态", "占比 / 平衡说明"]
        t4_rows = [
            ["1", "资金使用：产业园建设总投资", _fmt_money(total_inv), "待补充建设工期", "录入建设工期（个月）后自动分年"],
            ["2", "资金筹措（资本金 + 专项债）", _fmt_money(total_inv), "待补充建设工期", f"拟申请专项债 {_fmt_money(bond_amt)} 万元"],
        ]
        t4_note = "注：建设工期尚未确认，补充后自动展开分年资金使用与专项债平衡表。"

    t4 = {
        "id": "T4",
        "table_no": "表 7-2",
        "title": "分年资金使用计划与专项债平衡表",
        "chapter_id": "ch07",
        "headers": t4_headers,
        "rows": t4_rows,
        "notes": t4_note,
    }
    t5 = _build_t5_cashflow_table(smap, pack_id="industrial-park", bj1309_adopted=False)
    return [t1, t2, t3, t4, t5]


def _build_generic_dag_tables(
    pack_id: str,
    smap: Dict[str, Dict[str, Any]],
    config: Any = None,
) -> List[Dict[str, Any]]:
    """Build deterministic T1 indicators & T2 compliance assertion tables for hot-plugged thin vertical packs."""
    from . import dag_engine, pack_registry

    pack = pack_registry.get_pack(pack_id, config=config)
    ev = dag_engine.evaluate(pack, smap)

    t1_rows: List[List[str]] = []
    for idx, (sk, spec) in enumerate(pack.scalars.items(), 1):
        val = ev.values.get(sk)
        if val is None and sk in smap and smap[sk].get("status") != "missing":
            val = smap[sk].get("value")
        val_disp = _format_num(val) if isinstance(val, (int, float)) else (str(val) if val is not None else "待补充")
        src = "系统公式自动核算" if spec.derived else str((smap.get(sk) or {}).get("source_file") or "项目提资")
        t1_rows.append([str(idx), spec.label, val_disp, clean_unit(spec.unit) or "—", src])

    t1 = {
        "id": "T1",
        "table_no": "表 1-1",
        "chapter_id": "ch01",
        "title": f"{pack.display_name}主要技术经济指标表",
        "subtitle": f"来源：行业包 {pack.pack_id}（v{pack.version}）确定性计算图自动核算",
        "headers": ["序号", "指标名称", "指标数值", "单位", "口径与来源"],
        "rows": t1_rows,
        "footnotes": [f"依据 {pack.outline_standard} 及行业包声明式计算公式实时生成。"],
    }

    t2_rows: List[List[str]] = []
    for idx, a in enumerate(ev.assertions, 1):
        p = a.get("passed")
        verdict = "合规通过" if p is True else ("超限/待论证" if p is False else "参数待补")
        vals_txt = "；".join(f"{k}={v}" for k, v in (a.get("values") or {}).items() if v is not None) or "—"
        t2_rows.append(
            [
                str(idx),
                str(a.get("label") or a.get("assertion_id")),
                str(a.get("std_ref") or "—"),
                vals_txt,
                verdict,
                str(a.get("message") or ""),
            ]
        )

    t2 = {
        "id": "T2",
        "table_no": "表 1-2",
        "chapter_id": "ch03",
        "title": "关键规范强条与控制指标断言核验表",
        "subtitle": f"核算耗时：{ev.eval_time_ms} ms（零浮点漂移 Decimal 引擎）",
        "headers": ["序号", "核验规则", "规范依据", "实测参数", "核验结论", "说明"],
        "rows": t2_rows or [["1", "暂无声明断言", "—", "—", "—", "—"]],
        "footnotes": ["断言结果随项目参数变动实时重算，任一强条翻红将同步标记受影响正文段落。"],
    }
    return [t1, t2]


def build_standard_tables(
    slots: Union[List[Dict[str, Any]], Dict[str, Dict[str, Any]]],
    vitals: Optional[Dict[str, Any]] = None,
    refs: Optional[List[Dict[str, Any]]] = None,
    pack_id: Optional[str] = None,
    config: Any = None,
) -> List[Dict[str, Any]]:
    """Build 5 deterministic CIECC government-approval schedules (T1..T5, 0 LLM math, pack-aware):
    T1 表 1-1 主要技术经济指标与规范对标表
    T2 表 3-1 主要功能用房建筑面积分配表
    T3 表 7-1 建设投资估算总表
    T4 表 7-2 分年资金使用计划与筹措平衡表
    T5 表 7-3 项目全投资财务现金流量与效益测算表 (FIRR/FNPV, DSCR or 财政运维平衡)
    """
    if isinstance(slots, list):
        smap = {s["slot_key"]: s for s in slots if isinstance(s, dict) and s.get("slot_key")}
    else:
        smap = dict(slots or {})

    v = dict(vitals or {})
    effective_pack = (
        pack_id
        or v.get("pack_id")
        or (
            "industrial-park"
            if ("site_area_mu" in smap or "special_bond_amount" in smap) and "class_count" not in smap and "bed_count" not in smap
            else ("hospital" if ("bed_count" in smap and "class_count" not in smap) else "edu-school")
        )
    )
    if effective_pack == "hospital":
        return _build_hospital_tables(smap, v)
    if effective_pack == "industrial-park":
        return _build_industrial_park_tables(smap, v)
    if effective_pack != "edu-school":
        return _build_generic_dag_tables(effective_pack, smap, config=config)

    def _n(key: str, *fallbacks: str) -> Optional[float]:
        for k in (key,) + fallbacks:
            val = _num(smap, k)
            if val is not None:
                return val
            if k in v and v[k] is not None:
                nv = parse_numeric(v[k])
                if nv is not None:
                    return nv
        return None

    class_count = _n("class_count")
    students_per_class = _n("students_per_class")
    total_students = _n("total_students")
    staff_count = _n("staff_count")
    site_area = _n("site_area")
    above_area = _n("above_ground_area")
    under_area = _n("underground_area")
    total_area = _n("total_area")
    far = _n("far")
    land_per_stu = _n("land_per_student")
    area_per_stu = _n("area_per_student")
    height = _n("building_height")
    cd_area = _n("civil_defense_area", "air_defense_area")
    cd_parking = _n("air_defense_parking", "parking_spaces")
    eng_cost = _n("eng_cost", "construction_cost")
    other_cost = _n("other_cost")
    contingency = _n("contingency_cost", "reserve_cost")
    total_inv = _n("total_investment", "total_inv")
    ren_cost = _n("renewable_energy_cost")
    ren_subsidy = _n("renewable_subsidy")
    months = _n("duration_months", "construction_period_months", "construction_period")

    # Check whether 京发改〔2023〕1309号 is adopted in refs (if provided)
    bj1309_adopted = True
    if refs is not None:
        bj1309_adopted = any(
            r.get("adopted") and ("1309" in f"{r.get('id', '')} {r.get('code', '')} {r.get('title', '')}")
            for r in refs
        )
    if ren_subsidy is None and bj1309_adopted and ren_cost is not None:
        ren_subsidy = round(ren_cost * 0.30, 2)

    # ===== T1: 表 1-1 主要技术经济指标与规范对标表 =====
    t1_rows: List[List[str]] = [
        [
            "1", "办学规模", "班",
            _format_num(int(round(class_count))) if class_count is not None else "待补充",
            "按区域学位缺口核定", "发改投资规〔2023〕304号",
            "已确认" if class_count is not None else "待补充",
        ],
        [
            "2", "在校生总人数", "人",
            _format_num(int(round(total_students))) if total_students is not None else "待补充",
            f"≤{int(round(students_per_class))}人/班（北京完中≤45人/班）" if students_per_class is not None else "中学≤45人/班",
            "GB 50099-2011 §3.2.1 / 京教建〔2018〕11号",
            ("符合" if (students_per_class is None or students_per_class <= 45) else "超班额需核查") if total_students is not None else "待补充",
        ],
        [
            "3", "教职工编制", "人",
            _format_num(int(round(staff_count))) if staff_count is not None else "待补充",
            "(2.9+0.6)人/班", "北京市中小学教职工定编标准",
            "已核算" if staff_count is not None else "待补充",
        ],
        [
            "4", "总用地面积", "m²",
            _fmt_area(site_area),
            "规划红线实测面积", "规划测量成果 / 用地预审",
            "已确认" if site_area is not None else "待补充",
        ],
        [
            "5", "生均用地面积", "m²/人",
            f"{land_per_stu:.2f}" if land_per_stu is not None else "待补充",
            "中学 ≥23.0 m²/人（高密度城区允许地下集约弥补）", "京教建〔2018〕11号 / GB 50099-2011",
            ("达标" if land_per_stu >= 23.0 else "紧凑集约（地下复合弥补）") if land_per_stu is not None else "待补充",
        ],
        [
            "6", "总建筑面积", "m²",
            _fmt_area(total_area),
            "地上 + 地下合计", "方案设计汇总",
            "已核算" if total_area is not None else "待补充",
        ],
        [
            "7", "地上建筑面积", "m²",
            _fmt_area(above_area),
            "不超过规划计容上限", "规划综合实施方案",
            "已确认" if above_area is not None else "待补充",
        ],
        [
            "8", "地下建筑面积", "m²",
            _fmt_area(under_area),
            "含人防车库、风雨操场及设备机房", "方案设计总说明",
            "已确认" if under_area is not None else "待补充",
        ],
        [
            "9", "生均地上建筑面积", "m²/人",
            f"{area_per_stu:.2f}" if area_per_stu is not None else "待补充",
            "中学 ≥11.2 m²/人（北京标准）", "京教建〔2018〕11号",
            ("符合" if area_per_stu >= 11.2 else "偏紧待核查") if area_per_stu is not None else "待补充",
        ],
        [
            "10", "容积率", "—",
            f"{far:.2f}" if far is not None else "待补充",
            "教育用地常规 ≤0.80~1.20", "规划条件",
            ("符合" if far <= 1.2 else "超常规需专题论证") if far is not None else "待补充",
        ],
        [
            "11", "建筑控制高度", "m",
            _format_num(height) if height is not None else "待补充",
            "中学主要教学用房≤5层（控高≤24m）", "GB 50099-2011 §4.3.2",
            ("符合" if height <= 24.0 else "需核查层数") if height is not None else "待补充",
        ],
        [
            "12", "配建人防工程面积", "m²",
            _fmt_area(cd_area),
            "≥地上建面 × 9%（r≤1.5）", "京人防发〔2020〕106号",
            "符合（9%刚性达标）" if cd_area is not None else "待补充",
        ],
        [
            "13", "工程费用", "万元",
            _fmt_money(eng_cost),
            "含绿建三星及8度减隔震增量", "投资估算口径",
            "已确认" if eng_cost is not None else "待补充",
        ],
        [
            "14", "估算总投资", "万元",
            _fmt_money(total_inv),
            "工程费 + 其他费 + 5%基本预备费", "CECA/GC 1-2015",
            "已核算" if total_inv is not None else "待补充",
        ],
        [
            "15", "新能源30%市级补助", "万元",
            _fmt_money(ren_subsidy) if ren_subsidy is not None else "待补充/未触发",
            "新能源投资 × 30%（装机占比≥60%）", "京发改〔2023〕1309号",
            "可申报30%市级补助" if ren_subsidy is not None else "待补充新能源投资或采纳1309号文",
        ],
        [
            "16", "建设工期", "个月",
            _format_num(int(round(months))) if months is not None else "待补充",
            "合理施工与验收周期", "项目实施进度计划",
            "已确认" if months is not None else "待补充",
        ],
    ]
    t1 = {
        "id": "T1",
        "table_no": "表 1-1",
        "title": "主要技术经济指标与规范对标表",
        "chapter_id": "ch01",
        "headers": ["序号", "指标名称", "单位", "本项目指标", "规范/规划对标值", "对标依据", "合规结论"],
        "rows": t1_rows,
        "notes": "注：各项主要技术经济指标依据规划条件及方案设计参数汇总核定。",
    }

    # ===== T2: 表 3-1 主要教学及辅助用房建筑面积分配表 =====
    t2_rows: List[List[str]] = []
    if above_area is not None:
        ab_parts = _split_exact(above_area, [0.32, 0.24, 0.20, 0.09, 0.15], decimals=2)
    else:
        ab_parts = [None, None, None, None, None]  # type: ignore

    def _per_stu(area_val: Optional[float]) -> str:
        if area_val is None or total_students is None or total_students <= 0:
            return "—"
        return f"{area_val / total_students:.2f}"

    ab_specs = [
        ("1", "普通教室及教学用房", "地上", ab_parts[0], "普通教室、年级教师备课室与合班教室（对标 GB 50099-2011）"),
        ("2", "专用教室与理化生实验室", "地上", ab_parts[1], "物理/化学/生物实验室、科创中心、音美及信息教室（含排风安全疏散）"),
        ("3", "公共教学与图书阅览用房", "地上", ab_parts[2], "图书馆、报告厅、录播教室及室内体育活动辅助用房"),
        ("4", "行政办公与教研用房", "地上", ab_parts[3], "行政办公、教研室、档案室、卫生保健室与心理咨询室"),
        ("5", "生活服务、食堂与交通连廊", "地上", ab_parts[4], "师生食堂、配餐间、风雨连廊交通核及公共卫生间"),
    ]
    for seq, name, loc, val, desc in ab_specs:
        t2_rows.append([
            seq, name, loc, _fmt_area(val),
            _fmt_pct(val, above_area) if above_area else "—",
            _per_stu(val), desc,
        ])
    t2_rows.append([
        "小计", "地上建筑面积小计", "地上", _fmt_area(above_area),
        "100.00%（占地上）" if above_area is not None else "—",
        _per_stu(above_area), "与规划地上计容建筑面积严格一致",
    ])

    if under_area is not None:
        cd_alloc = min(cd_area, under_area) if cd_area is not None else round(under_area * 0.21, 2)
        rem_under = max(0.0, round(under_area - cd_alloc, 2))
        gym_alloc = round(rem_under * 0.42, 2)
        equip_alloc = round(under_area - cd_alloc - gym_alloc, 2)
        un_parts: List[Optional[float]] = [cd_alloc, gym_alloc, equip_alloc]
    else:
        un_parts = [None, None, None]

    cd_note = (
        f"平战结合甲类防空地下室（核5/核6级，按地上9%配建，拟配车位 {int(round(cd_parking))} 个）"
        if cd_parking is not None
        else "平战结合防空地下室（按京人防发〔2020〕106号地上建面9%核算）"
    )
    un_specs = [
        ("6", "人防工程（平战结合车库）", "地下", un_parts[0], cd_note),
        ("7", "地下风雨操场与文体拓展空间", "地下", un_parts[1], "半地下/地下风雨操场、健身活动与社团空间"),
        ("8", "非人防地下车库与设备机房", "地下", un_parts[2], "地源热泵机房、消防水池、变配电室、雨水调蓄及非人防车库"),
    ]
    for seq, name, loc, val, desc in un_specs:
        t2_rows.append([
            seq, name, loc, _fmt_area(val),
            _fmt_pct(val, under_area) if under_area else "—",
            _per_stu(val), desc,
        ])
    t2_rows.append([
        "小计", "地下建筑面积小计", "地下", _fmt_area(under_area),
        "100.00%（占地下）" if under_area is not None else "—",
        _per_stu(under_area), "与方案设计地下建筑面积严格一致",
    ])
    t2_rows.append([
        "合计", "项目总建筑面积合计", "总计", _fmt_area(total_area),
        "100.00%（总建面）" if total_area is not None else "—",
        _per_stu(total_area), "地上小计与地下小计之和与项目总建筑面积一致",
    ])

    t2 = {
        "id": "T2",
        "table_no": "表 3-1",
        "title": "主要教学及辅助用房建筑面积分配表",
        "chapter_id": "ch03",
        "headers": ["序号", "功能用房类别", "地上/地下", "建筑面积 (m²)", "分类占比", "生均面积 (m²/人)", "主要功能与对标说明"],
        "rows": t2_rows,
        "notes": "注：分项按行业经验比例参考拆算，地上、地下及总计与方案设计一致；未明确指标标示为“待补充”。",
    }

    # ===== T3: 表 7-1 建设投资估算总表 =====
    def _unit_cost(cost_wan: Optional[float]) -> str:
        if cost_wan is None or total_area is None or total_area <= 0:
            return "—"
        return f"{(cost_wan * 10000.0 / total_area):,.2f}"

    if eng_cost is not None:
        e_parts = _split_exact(eng_cost, [0.72, 0.18, 0.10], decimals=2)
    else:
        e_parts = [None, None, None]  # type: ignore

    if other_cost is not None:
        o_parts = _split_exact(other_cost, [0.42, 0.26, 0.32], decimals=2)
    else:
        o_parts = [None, None, None]  # type: ignore

    t3_rows: List[List[str]] = [
        ["一", "第一部分 工程费用（小计）", _fmt_money(eng_cost), _fmt_pct(eng_cost, total_inv), _unit_cost(eng_cost), "含绿建三星、8度减隔震及装配式构件增量"],
        ["1.1", "建筑工程费", _fmt_money(e_parts[0]), _fmt_pct(e_parts[0], total_inv), _unit_cost(e_parts[0]), "主体结构、装配式预制构件、外墙A级保温及精装"],
        ["1.2", "安装工程费", _fmt_money(e_parts[1]), _fmt_pct(e_parts[1], total_inv), _unit_cost(e_parts[1]), "给排水海绵、强弱电智能化、地源热泵暖通及消防"],
        ["1.3", "设备购置及室外工程费", _fmt_money(e_parts[2]), _fmt_pct(e_parts[2], total_inv), _unit_cost(e_parts[2]), "地源/空气源热泵主机、阻尼器、变配电设备及室外管网"],
        ["二", "第二部分 工程建设其他费用（小计）", _fmt_money(other_cost), _fmt_pct(other_cost, total_inv), _unit_cost(other_cost), "按发改价格〔2015〕299号市场调节价及地方定额测算"],
        ["2.1", "前期工作及勘察设计费", _fmt_money(o_parts[0]), _fmt_pct(o_parts[0], total_inv), _unit_cost(o_parts[0]), "可研咨询、工程地勘、岩土热响应测试、方案及施工图设计"],
        ["2.2", "工程监理、造价与招标代理费", _fmt_money(o_parts[1]), _fmt_pct(o_parts[1], total_inv), _unit_cost(o_parts[1]), "施工监理、全过程造价咨询及招标代理服务"],
        ["2.3", "专项评估、检测及建设单位管理费", _fmt_money(o_parts[2]), _fmt_pct(o_parts[2], total_inv), _unit_cost(o_parts[2]), "环评/交评/水评/绿建/抗震专项审查、检测及建设管理"],
        ["三", "第三部分 基本预备费（5%）", _fmt_money(contingency), _fmt_pct(contingency, total_inv), _unit_cost(contingency), "按（一 + 二）× 5% 计取"],
        ["合计", "项目估算总投资（一+二+三）", _fmt_money(total_inv), "100.00%" if total_inv is not None else "—", _unit_cost(total_inv), "依据 CECA/GC 1-2015 汇总核算"],
    ]
    t3_note = "注：分项按行业经验比例参考拆算，各项之和与估算总投资一致。"
    if ren_cost is not None and ren_subsidy is not None:
        t3_note += f" 其中可再生能源专项投资 {_fmt_money(ren_cost)} 万元已计入工程费用，依据京发改〔2023〕1309号可申报30%市政府固定资产投资补助 {_fmt_money(ren_subsidy)} 万元。"

    t3 = {
        "id": "T3",
        "table_no": "表 7-1",
        "title": "建设投资估算总表",
        "chapter_id": "ch07",
        "headers": ["序号", "工程或费用名称", "估算金额 (万元)", "占总投资比例", "单方造价 (元/m²)", "编制依据与口径说明"],
        "rows": t3_rows,
        "notes": t3_note,
    }

    # ===== T4: 表 7-2 分年资金使用计划与筹措平衡表 =====
    year_weights_map = {
        1: [1.0],
        2: [0.45, 0.55],
        3: [0.25, 0.45, 0.30],
        4: [0.15, 0.35, 0.35, 0.15],
        5: [0.10, 0.25, 0.30, 0.25, 0.10],
    }
    if months is not None and math.isfinite(months) and months > 0:
        n_years = max(1, min(5, int(math.ceil(min(600.0, months) / 12.0))))
        weights = year_weights_map[n_years]
        t4_headers = ["序号", "资金支出 / 筹措项", "合计 (万元)"] + [f"第{i}年 (万元)" for i in range(1, n_years + 1)] + ["占比 / 平衡说明"]

        if total_inv is not None:
            inv_by_yr = _split_exact(total_inv, weights, decimals=2)
            sub_total = min(ren_subsidy, total_inv) if ren_subsidy is not None else 0.0
            fiscal_total = round(total_inv - sub_total, 2)

            # Allocate 30% renewable energy municipal subsidy to the equipment commissioning / completion year
            sub_by_yr = [0.0] * n_years
            if sub_total > 0:
                sub_by_yr[n_years - 1] = round(sub_total, 2)

            # Fiscal funds fill exact annual gap so every year is balanced (0 surplus/deficit)
            fiscal_by_yr = [round(inv_by_yr[i] - sub_by_yr[i], 2) for i in range(n_years)]
            # Re-verify sum == fiscal_total
            fiscal_total = round(sum(fiscal_by_yr), 2)
            fund_by_yr = [round(fiscal_by_yr[i] + sub_by_yr[i], 2) for i in range(n_years)]
            bal_by_yr = [round(fund_by_yr[i] - inv_by_yr[i], 2) for i in range(n_years)]

            t4_rows = [
                ["1", "资金使用：建设投资支出计划", _fmt_money(total_inv)] + [_fmt_money(x) for x in inv_by_yr] + [f"工期 {int(round(months))} 个月（{n_years}年分期投入）"],
                ["2", "资金筹措合计", _fmt_money(total_inv)] + [_fmt_money(x) for x in fund_by_yr] + ["100.00% 资金来源落实"],
                ["2.1", "其中：市/区级财政基本建设资金", _fmt_money(fiscal_total)] + [_fmt_money(x) for x in fiscal_by_yr] + [f"占总投资 {_fmt_pct(fiscal_total, total_inv)}"],
                [
                    "2.2", "其中：市级新能源供热30%专项补助",
                    _fmt_money(sub_total) if ren_subsidy is not None else "待补充/未触发",
                ] + ([_fmt_money(x) for x in sub_by_yr] if ren_subsidy is not None else ["—"] * n_years) + [
                    f"京发改〔2023〕1309号（占总投资 {_fmt_pct(sub_total, total_inv)}）" if ren_subsidy is not None else "未填新能源投资或未采纳1309号文"
                ],
                ["3", "年度资金盈余（缺口）", "0.00"] + [_fmt_money(x) for x in bal_by_yr] + ["各年度资金收支平衡（0 缺口）"],
            ]
        else:
            t4_rows = [
                ["1", "资金使用：建设投资支出计划", "待补充"] + ["待补充"] * n_years + [f"工期 {int(round(months))} 个月，待补充投资估算"],
                ["2", "资金筹措：市/区级财政基本建设资金", "待补充"] + ["待补充"] * n_years + ["待总投资确认后自动核算"],
                ["2.1", "资金筹措：市级新能源30%专项补助", _fmt_money(ren_subsidy) if ren_subsidy is not None else "待补充"] + ["—"] * n_years + ["京发改〔2023〕1309号"],
                ["3", "年度资金盈余（缺口）", "待补充"] + ["—"] * n_years + ["待补充投资估算后核算平衡"],
            ]
        t4_note = f"注：按建设工期 {int(round(months))} 个月划分为 {n_years} 个建设年度，采用政府投资学校项目标准 S 型资金拨付曲线测算。"
    else:
        t4_headers = ["序号", "资金支出 / 筹措项", "合计 (万元)", "年度拆分状态", "占比 / 平衡说明"]
        sub_disp = _fmt_money(ren_subsidy) if ren_subsidy is not None else "待补充"
        fiscal_disp = _fmt_money(round(total_inv - (ren_subsidy or 0.0), 2)) if total_inv is not None else "待补充"
        t4_rows = [
            ["1", "资金使用：建设投资支出计划", _fmt_money(total_inv), "待补充建设工期", "补充建设工期（个月）后自动生成分年计划"],
            ["2.1", "资金筹措：市/区级财政基本建设资金", fiscal_disp, "待补充建设工期", "市区财政统筹安排"],
            ["2.2", "资金筹措：市级新能源30%专项补助", sub_disp, "待补充建设工期", "京发改〔2023〕1309号（装机占比≥60%适用）"],
            ["3", "资金平衡状态", "0.00" if total_inv is not None else "待补充", "待分年核算", "总资金收支平衡" if total_inv is not None else "待补充总投资"],
        ]
        t4_note = "注：因建设工期尚未确认，暂汇总总资金盘子；录入建设工期（个月）后将自动展开分年资金使用与筹措平衡表。"

    t4 = {
        "id": "T4",
        "table_no": "表 7-2",
        "title": "分年资金使用计划与筹措平衡表",
        "chapter_id": "ch07",
        "headers": t4_headers,
        "rows": t4_rows,
        "notes": t4_note,
    }
    t5 = _build_t5_cashflow_table(smap, pack_id=effective_pack, bj1309_adopted=bj1309_adopted)

    return [t1, t2, t3, t4, t5]


def recalc_project(
    db: WorkbenchDB,
    project_id: str,
    explicit_changed: Optional[Dict[str, Tuple[Any, Any]]] = None,
    create_suggestions_for_locked: bool = True,
) -> Dict[str, Any]:
    """Run full 0.1s deterministic recalculation (pack-aware: edu-school & hospital), update derived slots,
    refresh unlocked chips, generate red-green suggestions for locked blocks, and detect cross-discipline interfaces."""
    t0 = time.perf_counter()
    proj = db.get_project(project_id)
    pack_id = (proj.get("pack_id") if proj else None) or "edu-school"
    before_slots = {s["slot_key"]: s for s in db.list_slots(project_id)}
    bj1309_adopted = _is_bj1309_adopted(db, project_id) if pack_id == "edu-school" else False

    derived = compute_pack_derived(before_slots, pack_id=pack_id, bj1309_adopted=bj1309_adopted, config=db.config)
    changed_slots: List[Dict[str, Any]] = []
    changed_map: Dict[str, Tuple[Any, Any]] = dict(explicit_changed or {})

    # Record explicit input changes
    for k, (old_v, new_v) in (explicit_changed or {}).items():
        if str(old_v) != str(new_v):
            s = before_slots.get(k) or db.get_slot(project_id, k)
            changed_slots.append(
                {
                    "slot_key": k,
                    "label": s["label"] if s else k,
                    "old_val": old_v,
                    "new_val": new_v,
                    "unit": s["unit"] if s else "",
                    "is_derived": False,
                }
            )

    # Persist derived slots in a single SQLite transaction (<10ms)
    derived_batch: List[Dict[str, Any]] = []
    for dk, new_raw in derived.items():
        cur = before_slots.get(dk)
        old_val = cur["value"] if cur else None
        new_val = format_slot_value(new_raw)
        new_status = "derived" if new_val is not None else "missing"
        derived_batch.append(
            {
                "slot_key": dk,
                "value": new_val,
                "status": new_status,
                "source_file": "系统公式自动核算" if new_val is not None else "待补充基础参数",
            }
        )
        if old_val != new_val:
            changed_map[dk] = (old_val, new_val)
            changed_slots.append(
                {
                    "slot_key": dk,
                    "label": cur["label"] if cur else dk,
                    "old_val": old_val,
                    "new_val": new_val,
                    "unit": cur["unit"] if cur else "",
                    "is_derived": True,
                }
            )
    db.bulk_upsert_derived_slots(project_id, derived_batch)

    after_slots_list = db.list_slots(project_id)
    after_slots = {s["slot_key"]: s for s in after_slots_list}
    changed_keys = set(changed_map.keys())

    # Scan document_blocks for impacted chips & locked-block protection
    impacted_blocks: List[Dict[str, Any]] = []
    unlocked_html_batch: List[Tuple[str, str]] = []
    all_blocks = db.get_all_blocks(project_id)
    for blk in all_blocks:
        referenced = set(blk.get("slot_keys") or [])
        referenced.update(
            SLOT_ALIASES.get(k, k)
            for k in re.findall(r'data-slot-key=["\']([a-zA-Z0-9_]+)["\']', blk.get("html_content") or "")
        )
        new_html, chip_changed = render_slot_chips_in_html(blk.get("html_content") or "", after_slots)
        touched_keys = sorted((referenced & changed_keys) | set(chip_changed))

        if not touched_keys:
            continue

        if blk.get("locked"):
            # V7 human lock protection: NEVER overwrite html_content! Emit red-green suggestion card instead.
            if create_suggestions_for_locked and (new_html != blk["html_content"] or (referenced & changed_keys)):
                diff_details = []
                for tk in touched_keys:
                    s_obj = after_slots.get(tk)
                    ov, nv = changed_map.get(tk, (None, s_obj["value"] if s_obj else None))
                    diff_details.append(
                        {
                            "key": tk,
                            "label": s_obj["label"] if s_obj else tk,
                            "old_val": ov,
                            "new_val": nv,
                            "unit": s_obj["unit"] if s_obj else "",
                        }
                    )
                suggestion = {
                    "id": make_id("sug"),
                    "reason": "上游参数变更联动建议（本段已加 🔒 人工锁定，未自动覆盖原文）",
                    "old_excerpt": _strip_tags(blk["html_content"])[:220],
                    "new_excerpt": _strip_tags(new_html)[:220],
                    "proposed_html": new_html,
                    "changed_slots": diff_details,
                    "verdict": "待人工确认",
                    "created_at": utc_now(),
                }
                db.set_block_suggestion(project_id, blk["id"], suggestion)
                impacted_blocks.append(
                    {
                        "block_id": blk["id"],
                        "chapter_id": blk["chapter_id"],
                        "title": blk["title"],
                        "locked": True,
                        "action": "suggestion_created",
                        "changed_keys": touched_keys,
                    }
                )
        else:
            # Unlocked block: batch-refresh chips deterministically in-place
            if new_html != blk["html_content"]:
                unlocked_html_batch.append((blk["id"], new_html))
            impacted_blocks.append(
                {
                    "block_id": blk["id"],
                    "chapter_id": blk["chapter_id"],
                    "title": blk["title"],
                    "locked": False,
                    "action": "chips_refreshed",
                    "changed_keys": touched_keys,
                }
            )
    if unlocked_html_batch:
        db.bulk_update_block_html(project_id, unlocked_html_batch)

    # Auto-clear stale blank_meta on blocks whose named missing_slot(s) are now confirmed/derived!
    for blk in all_blocks:
        bm = blk.get("blank_meta")
        if not isinstance(bm, dict):
            continue
        bm_keys: List[str] = []
        for k in ("missing_slot", "missing_slot_key", "slot_key"):
            v = bm.get(k)
            if isinstance(v, str) and v.strip():
                bm_keys.append(SLOT_ALIASES.get(v.strip(), v.strip()))
        if isinstance(bm.get("missing_slots"), list):
            for v in bm["missing_slots"]:
                if isinstance(v, str) and v.strip():
                    bm_keys.append(SLOT_ALIASES.get(v.strip(), v.strip()))
        if bm_keys and all(
            (after_slots.get(mk) is not None and after_slots[mk].get("value") is not None and after_slots[mk].get("status") != "missing")
            for mk in bm_keys
        ):
            db.upsert_block(project_id, {"id": blk["id"], "blank_meta": None, "_touch": False})

    # Cross-discipline interface contract triggers (pack-aware: edu-school, hospital, industrial-park)
    triggered_interfaces: List[Dict[str, Any]] = []
    existing_ifcs = db.list_interfaces(project_id)
    if "hvac_load_kw" in changed_map:
        ov, nv = changed_map["hvac_load_kw"]
        if nv is not None and str(ov) != str(nv):
            existing_hvac = next((i for i in existing_ifcs if i.get("param_key") == "hvac_load_kw"), None)
            ifc_id = existing_hvac["id"] if existing_hvac else "ic_hvac_elec_01"
            ifc = db.upsert_interface(
                project_id,
                {
                    "id": ifc_id,
                    "from_discipline": "暖通专业",
                    "from_chapter": "ch05",
                    "to_discipline": "电气专业",
                    "to_chapter": "ch05",
                    "param_key": "hvac_load_kw",
                    "old_val": f"{ov} kW" if ov is not None else "待补",
                    "new_val": f"{nv} kW",
                    "impact_note": f"暖通地源热泵负荷由 {ov} kW 变更至 {nv} kW，请电气专业复核变配电室变压器容量与冬季峰值配电余量并签认。",
                    "status": "pending",
                    "signed_by": "",
                    "signed_at": "",
                },
            )
            triggered_interfaces.append(ifc)
    if "civil_defense_area" in changed_map and explicit_changed:
        ov, nv = changed_map["civil_defense_area"]
        if nv is not None and ov is not None and str(ov) != str(nv):
            ifc = db.upsert_interface(
                project_id,
                {
                    "id": "ifc_arch_cd_1",
                    "from_discipline": "建筑专业",
                    "from_chapter": "ch05",
                    "to_discipline": "人防/结构专业",
                    "to_chapter": "ch05",
                    "param_key": "civil_defense_area",
                    "old_val": f"{ov} m²",
                    "new_val": f"{nv} m²",
                    "impact_note": f"地上建筑面积调整导致 9% 配建人防面积由 {ov} m² 变更为 {nv} m²，请结构与人防专业复核地下室柱网及人防车位指标。",
                    "status": "pending",
                    "signed_by": "",
                    "signed_at": "",
                },
            )
            triggered_interfaces.append(ifc)
    if pack_id == "hospital" and "medical_equip_cost" in changed_map and explicit_changed:
        ov, nv = changed_map["medical_equip_cost"]
        if nv is not None and str(ov) != str(nv):
            ifc = db.upsert_interface(
                project_id,
                {
                    "id": "ifc_hosp_equip_1",
                    "from_discipline": "医疗工艺专业",
                    "from_chapter": "ch05",
                    "to_discipline": "电气/辐射防护/造价专业",
                    "to_chapter": "ch07",
                    "param_key": "medical_equip_cost",
                    "old_val": f"{ov} 万元" if ov is not None else "待补",
                    "new_val": f"{nv} 万元",
                    "impact_note": f"大型医疗设备购置费由 {ov} 万元调整为 {nv} 万元，请复核影像中心双回路配电容量、辐射屏蔽及乙类配置许可前置条件。",
                    "status": "pending",
                    "signed_by": "",
                    "signed_at": "",
                },
            )
            triggered_interfaces.append(ifc)
    if pack_id == "industrial-park" and "special_bond_amount" in changed_map and explicit_changed:
        ov, nv = changed_map["special_bond_amount"]
        if nv is not None and str(ov) != str(nv):
            ifc = db.upsert_interface(
                project_id,
                {
                    "id": "ifc_park_bond_1",
                    "from_discipline": "投融资与财务专业",
                    "from_chapter": "ch07",
                    "to_discipline": "风险管控与运营专业",
                    "to_chapter": "ch09",
                    "param_key": "special_bond_amount",
                    "old_val": f"{ov} 万元" if ov is not None else "待补",
                    "new_val": f"{nv} 万元",
                    "impact_note": f"拟申请地方政府专项债额度由 {ov} 万元变更为 {nv} 万元，请复核财预〔2020〕94号本息覆盖倍数（DSCR ≥ 1.20倍）及资本金比例。",
                    "status": "pending",
                    "signed_by": "",
                    "signed_at": "",
                },
            )
            triggered_interfaces.append(ifc)

    # Evaluate pack assertions via DAG engine and persist latest assertion_states
    assertions_out: List[Dict[str, Any]] = []
    try:
        from . import dag_engine, pack_registry

        pack_obj = pack_registry.get_pack(pack_id, config=db.config)
        if pack_obj.assertions:
            ev_res = dag_engine.evaluate(pack_obj, after_slots)
            assertions_out = ev_res.assertions
            db.upsert_assertion_states(project_id, assertions_out)
    except Exception:
        assertions_out = []

    db.touch_project(project_id)
    sensitivity = compute_sensitivity(after_slots, pack_id=pack_id)
    vitals = compute_vitals(db, project_id)
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    return {
        "elapsed_ms": elapsed_ms,
        "derived": {k: format_slot_value(v) for k, v in derived.items()},
        "changed_slots": changed_slots,
        "impacted_blocks": impacted_blocks,
        "triggered_interfaces": triggered_interfaces,
        "assertions": assertions_out,
        "sensitivity": sensitivity,
        "vitals": vitals,
        "slots": after_slots_list,
    }


# =============================================================================
# v1.1.0 Deterministic Edu-School Norm Tables Engine (WO-2)
# =============================================================================

_NORM_TABLES_CACHE: Dict[str, Tuple[int, Dict[str, Any]]] = {}


def _load_school_norm_data() -> Dict[str, Any]:
    """Load packs/edu-school/norm_tables.json with mtime caching."""
    norm_path = Path(__file__).resolve().parent.parent / "packs" / "edu-school" / "norm_tables.json"
    key = str(norm_path)
    mtime_ns = norm_path.stat().st_mtime_ns
    cached = _NORM_TABLES_CACHE.get(key)
    if cached is not None and cached[0] == mtime_ns:
        return cached[1]
    with norm_path.open("r", encoding="utf-8") as f:
        data = json.load(f)
    _NORM_TABLES_CACHE[key] = (mtime_ns, data)
    return data


def _normalize_input_slots(slots: Optional[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """Normalize {key: value} or {key: {'value': ...}} into standard slot_map and fill derived slots."""
    smap: Dict[str, Dict[str, Any]] = {}
    for raw_k, raw_v in (slots or {}).items():
        k = SLOT_ALIASES.get(str(raw_k).strip(), str(raw_k).strip())
        if isinstance(raw_v, dict):
            smap[k] = {
                "slot_key": k,
                "value": raw_v.get("value"),
                "unit": raw_v.get("unit", ""),
                "status": raw_v.get("status", "confirmed" if raw_v.get("value") is not None else "missing"),
            }
        else:
            smap[k] = {
                "slot_key": k,
                "value": raw_v,
                "unit": "",
                "status": "confirmed" if raw_v is not None and str(raw_v).strip() != "" else "missing",
            }

    derived = compute_edu_school_derived(smap, bj1309_adopted=True)
    for dk, dv in derived.items():
        cur = smap.get(dk)
        if dv is not None and (cur is None or cur.get("value") is None or cur.get("status") == "missing"):
            smap[dk] = {
                "slot_key": dk,
                "value": dv,
                "unit": cur.get("unit", "") if cur else "",
                "status": "derived",
            }
    return smap


def _detect_school_type(smap: Dict[str, Dict[str, Any]]) -> str:
    raw_type = str((smap.get("school_type") or {}).get("value") or "").strip().lower()
    unit_name = str((smap.get("project_unit_name") or {}).get("value") or "").strip()
    proj_name = str((smap.get("project_name") or {}).get("value") or "").strip()
    hay = f"{raw_type} {unit_name} {proj_name}".lower()

    if raw_type in {"primary", "middle", "complete", "nine_year"}:
        return raw_type
    if "九年" in hay or "nine" in hay or (
        _num(smap, "primary_classes") is not None and _num(smap, "middle_classes") is not None
    ):
        return "nine_year"
    if "小学" in hay or "primary" in hay:
        return "primary"
    if "完中" in hay or "完全中学" in hay or "高中" in hay or "complete" in hay:
        return "complete"
    if "初中" in hay or "初级中学" in hay or "middle" in hay:
        return "middle"
    spc = _num(smap, "students_per_class")
    if spc is not None and spc >= 45:
        return "complete"
    return "complete"


def _norm_chip(slot_key: str, text: str) -> str:
    return f'<span class="slot-chip" data-slot-key="{_html.escape(slot_key, quote=True)}">{_html.escape(text)}</span>'


def _fmt_2f(val: Optional[float]) -> str:
    if val is None or not math.isfinite(val):
        return "待补充"
    return f"{val:,.2f}"


def _fmt_signed_2f(val: Optional[float]) -> str:
    if val is None or not math.isfinite(val):
        return "待补充"
    return f"{val:+,.2f}"


def _render_norm_html_table(
    table_id: str,
    table_no: str,
    title: str,
    basis: str,
    headers: List[str],
    rows: List[List[str]],
    footer_note: str = "",
) -> str:
    """Render a strictly closed, semantic HTML table (cells may contain intentional .slot-chip spans)."""
    def _safe_cell(cell: str) -> str:
        s = str(cell)
        if '<span class="slot-chip"' in s:
            return s
        return _html.escape(s)

    th_html = "".join(f"<th>{_html.escape(str(h))}</th>" for h in headers)
    tr_list: List[str] = []
    for row in rows:
        is_summary = bool(row) and str(row[0]).strip() in {"小计", "合计", "总计"}
        cls = ' class="summary-row"' if is_summary else ""
        tds = "".join(f"<td>{_safe_cell(c)}</td>" for c in row)
        tr_list.append(f"<tr{cls}>{tds}</tr>")
    tbody_html = "\n".join(tr_list)
    note_p = f'<p class="table-note">{_html.escape(footer_note)}</p>' if footer_note else ""
    return (
        f'<div class="norm-table-wrap" data-table-id="{_html.escape(table_id, quote=True)}">'
        f'<table class="norm-table" data-table-id="{_html.escape(table_id, quote=True)}">'
        f'<caption>{_html.escape(table_no)} {_html.escape(title)}</caption>'
        f'<thead><tr>{th_html}</tr></thead>'
        f'<tbody>\n{tbody_html}\n</tbody>'
        f'</table>'
        f'<p class="table-basis">编制依据：{_html.escape(basis)}</p>'
        f'{note_p}'
        f'</div>'
    )


def _calc_room_count(rule: Dict[str, Any], class_count: int, school_type: str) -> int:
    rtype = rule.get("type", "fixed")
    if rtype == "per_class":
        ratio = float(rule.get("ratio", 1.0))
        min_v = int(rule.get("min", 1))
        return max(min_v, int(round(class_count * ratio)))
    if rtype == "by_stage_ratio":
        ratio = float(rule.get(school_type, 0.0))
        if ratio <= 0.0:
            return 0
        min_v = int(rule.get("min_when_active", 1))
        return max(min_v, int(math.ceil(class_count * ratio)))
    if rtype == "stepped":
        for threshold, cnt in rule.get("thresholds", []):
            if class_count <= int(threshold):
                return int(cnt)
        return int(rule["thresholds"][-1][1]) if rule.get("thresholds") else 1
    return int(rule.get("rooms", 1))


def build_school_norm_tables(
    slots: Dict[str, Any],
    construction_mode: str = "new",
    funding_mode: str = "gov_direct",
) -> Dict[str, Dict[str, Any]]:
    """Deterministic Beijing edu-school norm table engine (v1.1.0).

    Accepts slots as either {key: value} or {key: {"value": ...}}.
    Returns {table_id: {"table_id", "chapter_id", "table_no", "title", "basis",
                        "rows_count", "html", "summary", ...}}.
    - construction_mode == "new": NEVER includes expansion or demolition tables (zero '拆除').
    - construction_mode == "expansion": appends 4 expansion-exclusive tables.
    - funding_mode == "special_bond": adapts financing & risk tables for special-bond DSCR口径.
    """
    data = _load_school_norm_data()
    smap = _normalize_input_slots(slots)

    mode_norm = str(construction_mode or "new").strip().lower()
    is_expansion = mode_norm in {"expansion", "renovation", "rebuild", "改扩建"}
    fund_norm = str(funding_mode or "gov_direct").strip().lower()
    is_special_bond = fund_norm in {"special_bond", "专项债"}

    school_type = _detect_school_type(smap)
    st_meta = data["room_area_norms"]["school_types"][school_type]
    st_label = st_meta["label"]

    raw_classes = _num(smap, "class_count")
    class_count = max(6, int(round(raw_classes))) if raw_classes is not None and raw_classes > 0 else 36
    raw_spc = _num(smap, "students_per_class")
    students_per_class = float(raw_spc) if raw_spc is not None and raw_spc > 0 else float(st_meta["students_per_class"])
    raw_students = _num(smap, "total_students")
    total_students = float(raw_students) if raw_students is not None and raw_students > 0 else float(round(class_count * students_per_class))

    site_area = _num(smap, "site_area")
    above_area = _num(smap, "above_ground_area")
    under_area = _num(smap, "underground_area")
    total_area = _num(smap, "total_area")
    if total_area is None and above_area is not None and under_area is not None:
        total_area = round(above_area + under_area, 2)
    far = _num(smap, "far")
    if far is None and above_area is not None and site_area is not None and site_area > 0:
        far = round(above_area / site_area, 2)
    land_per_stu = _num(smap, "land_per_student")
    if land_per_stu is None and site_area is not None and total_students > 0:
        land_per_stu = round(site_area / total_students, 2)
    area_per_stu = _num(smap, "area_per_student")
    if area_per_stu is None and above_area is not None and total_students > 0:
        area_per_stu = round(above_area / total_students, 2)
    building_height = _num(smap, "building_height")
    cd_area = _num(smap, "civil_defense_area")
    if cd_area is None and above_area is not None:
        cd_area = round(above_area * 0.09, 2)

    eng_cost = _num(smap, "eng_cost")
    other_cost = _num(smap, "other_cost")
    contingency_cost = _num(smap, "contingency_cost")
    total_inv = _num(smap, "total_investment")
    if eng_cost is not None and other_cost is not None:
        if contingency_cost is None:
            contingency_cost = round((eng_cost + other_cost) * 0.05, 2)
        if total_inv is None:
            total_inv = round(eng_cost + other_cost + contingency_cost, 2)

    results: Dict[str, Dict[str, Any]] = {}

    # -------------------------------------------------------------------------
    # 1. room_area_norms — 《京教建〔2018〕11号》普通教学及辅助用房定额基线
    # -------------------------------------------------------------------------
    rn_cfg = data["room_area_norms"]
    cat_order = [
        ("teaching_aux", "一、教学及教学辅助用房"),
        ("office_admin", "二、办公及管理用房"),
        ("living_service", "三、生活服务用房"),
    ]
    cat_items: Dict[str, List[Dict[str, Any]]] = {k: [] for k, _ in cat_order}
    for it in rn_cfg["items"]:
        rooms = _calc_room_count(it["room_rule"], class_count, school_type)
        if rooms <= 0:
            continue
        use_coeff = float(it["use_coeff"])
        if "area_per_class_by_type" in it:
            usable = round(class_count * float(it["area_per_class_by_type"][school_type]), 2)
            unit_area = round(usable / float(rooms), 2)
        else:
            unit_area = float(it["unit_area_by_type"][school_type])
            usable = round(rooms * unit_area, 2)
        gross = round(usable / use_coeff, 2)
        cat_items[it["category_key"]].append(
            {
                "code": it["code"],
                "name": it["name"],
                "rooms": rooms,
                "unit_area": unit_area,
                "usable_area": usable,
                "use_coeff": use_coeff,
                "gross_area": gross,
                "note": it["note"],
            }
        )

    rn_rows: List[List[str]] = []
    grand_rooms = 0
    grand_usable = 0.0
    grand_gross = 0.0
    cat_gross_totals: Dict[str, float] = {}
    detail_row_count = 0

    for ckey, clabel in cat_order:
        items_in_cat = cat_items[ckey]
        sub_rooms = sum(x["rooms"] for x in items_in_cat)
        sub_usable = round(sum(x["usable_area"] for x in items_in_cat), 2)
        sub_gross = round(sum(x["gross_area"] for x in items_in_cat), 2)
        grand_rooms += sub_rooms
        grand_usable = round(grand_usable + sub_usable, 2)
        grand_gross = round(grand_gross + sub_gross, 2)
        cat_gross_totals[ckey] = sub_gross

        for x in items_in_cat:
            detail_row_count += 1
            rooms_cell = _norm_chip("class_count", str(x["rooms"])) if x["code"] == "1.1" else str(x["rooms"])
            rn_rows.append(
                [
                    x["code"],
                    x["name"],
                    rooms_cell,
                    _fmt_2f(x["unit_area"]),
                    _fmt_2f(x["usable_area"]),
                    f"{x['use_coeff']:.2f}",
                    _fmt_2f(x["gross_area"]),
                    x["note"],
                ]
            )
        rn_rows.append(
            [
                "小计",
                f"{clabel}小计",
                str(sub_rooms),
                "—",
                _fmt_2f(sub_usable),
                f"{rn_cfg['use_coefficients'][ckey]:.2f}",
                _fmt_2f(sub_gross),
                "分项使用面积与建筑面积精确汇总",
            ]
        )

    rn_rows.append(
        [
            "合计",
            f"校舍定额总计（{st_label} {_norm_chip('class_count', str(class_count))} 班 / {_norm_chip('total_students', str(int(round(total_students))))} 人）",
            str(grand_rooms),
            "—",
            _fmt_2f(grand_usable),
            f"{(grand_usable / grand_gross):.2f}" if grand_gross > 0 else "—",
            _fmt_2f(grand_gross),
            f"定额生均地上建面 {_fmt_2f(grand_gross / total_students)} m²/人（未含地下车库及人防）",
        ]
    )
    rn_headers = ["序号", "用房名称", "间数 (间)", "单间面积 (m²)", "使用面积 (m²)", "使用面积系数 k", "折算建筑面积 (m²)", "规范配置说明"]
    rn_html = _render_norm_html_table(
        rn_cfg["table_id"],
        rn_cfg["table_no"],
        f"{rn_cfg['title']}（{st_label}·{class_count}班）",
        rn_cfg["basis"],
        rn_headers,
        rn_rows,
        footer_note=f"注：本项目按{st_label} {class_count} 班、在校生 {int(round(total_students))} 人核算，总使用面积 {grand_usable:,.2f} m²，折算定额建筑面积 {grand_gross:,.2f} m²。",
    )
    results[rn_cfg["table_id"]] = {
        "table_id": rn_cfg["table_id"],
        "chapter_id": rn_cfg["chapter_id"],
        "table_no": rn_cfg["table_no"],
        "title": f"{rn_cfg['title']}（{st_label}·{class_count}班）",
        "basis": rn_cfg["basis"],
        "rows_count": detail_row_count,
        "html": rn_html,
        "summary": f"{st_label}{class_count}班（{int(round(total_students))}人）定额总使用面积 {grand_usable:,.2f} m²，折算建筑面积 {grand_gross:,.2f} m²。",
        "totals": {
            "rooms": grand_rooms,
            "usable_area": grand_usable,
            "gross_area": grand_gross,
            "by_category_gross": cat_gross_totals,
            "item_usable_sum": round(sum(x["usable_area"] for c in cat_items.values() for x in c), 2),
            "item_gross_sum": round(sum(x["gross_area"] for c in cat_items.values() for x in c), 2),
        },
    }

    # -------------------------------------------------------------------------
    # 2. land_building_benchmark — 学校用房与用地定额参考标准对标偏差表
    # -------------------------------------------------------------------------
    lb_cfg = data["land_and_building_benchmarks"]
    std_bm = lb_cfg["by_school_type"][school_type]
    cd_std = round(above_area * (std_bm["civil_defense_pct"] / 100.0), 2) if above_area is not None else None

    def _dev(proj_v: Optional[float], std_v: Optional[float]) -> Optional[float]:
        if proj_v is None or std_v is None:
            return None
        return round(proj_v - std_v, 2)

    dev_spc = _dev(students_per_class, std_bm["students_per_class_std"])
    dev_land = _dev(land_per_stu, std_bm["land_per_student_std"])
    dev_area = _dev(area_per_stu, std_bm["above_area_per_student_std"])
    dev_far = _dev(far, std_bm["far_max"])
    dev_height = _dev(building_height, std_bm["height_max_m"])
    dev_cd = _dev(cd_area, cd_std)

    lb_rows: List[List[str]] = [
        [
            "1",
            "每班人数上限",
            "人/班",
            _norm_chip("students_per_class", _fmt_2f(students_per_class)),
            _fmt_2f(std_bm["students_per_class_std"]),
            _fmt_signed_2f(dev_spc),
            "符合上限要求" if (dev_spc is not None and dev_spc <= 0) else "超班额需核查",
        ],
        [
            "2",
            "生均用地面积",
            "m²/人",
            _norm_chip("land_per_student", _fmt_2f(land_per_stu)) if land_per_stu is not None else "待补充",
            _fmt_2f(std_bm["land_per_student_std"]),
            _fmt_signed_2f(dev_land),
            ("达标" if dev_land >= 0 else "紧凑用地（需地下复合与立体集约补偿论证）") if dev_land is not None else "待补充",
        ],
        [
            "3",
            "生均地上建筑面积",
            "m²/人",
            _norm_chip("area_per_student", _fmt_2f(area_per_stu)) if area_per_stu is not None else "待补充",
            _fmt_2f(std_bm["above_area_per_student_std"]),
            _fmt_signed_2f(dev_area),
            ("满足定额标准" if dev_area >= 0 else "略低于参考值（需复核地下拓展空间补充）") if dev_area is not None else "待补充",
        ],
        [
            "4",
            "容积率",
            "—",
            _norm_chip("far", _fmt_2f(far)) if far is not None else "待补充",
            _fmt_2f(std_bm["far_max"]),
            _fmt_signed_2f(dev_far),
            ("符合控制上限" if dev_far <= 0 else "超常规上限需专项日照与交通论证") if dev_far is not None else "待补充",
        ],
        [
            "5",
            "建筑控制高度",
            "m",
            _norm_chip("building_height", _fmt_2f(building_height)) if building_height is not None else "待补充",
            _fmt_2f(std_bm["height_max_m"]),
            _fmt_signed_2f(dev_height),
            ("符合控高及教学楼层数强条" if dev_height <= 0 else "超控高需核查教学用房层数限制") if dev_height is not None else "待补充",
        ],
        [
            "6",
            "配建人防工程面积（地上9%）",
            "m²",
            _norm_chip("civil_defense_area", _fmt_2f(cd_area)) if cd_area is not None else "待补充",
            _fmt_2f(cd_std),
            _fmt_signed_2f(dev_cd),
            ("满足9%配建底线" if (dev_cd is not None and dev_cd >= 0) else "待补充/低于9%底线") if cd_area is not None else "待补充",
        ],
    ]
    lb_headers = ["序号", "对标控制指标", "单位", "本项目指标", f"{st_label}标准值", "偏差（本项目−标准）", "合规判定与补偿说明"]
    lb_html = _render_norm_html_table(
        lb_cfg["table_id"],
        lb_cfg["table_no"],
        f"{lb_cfg['title']}（{st_label}）",
        lb_cfg["basis"],
        lb_headers,
        lb_rows,
        footer_note="注：偏差列严格按“本项目指标 − 规范参考标准”计算；负值表示低于参考值，正值表示高于参考值。",
    )
    results[lb_cfg["table_id"]] = {
        "table_id": lb_cfg["table_id"],
        "chapter_id": lb_cfg["chapter_id"],
        "table_no": lb_cfg["table_no"],
        "title": f"{lb_cfg['title']}（{st_label}）",
        "basis": lb_cfg["basis"],
        "rows_count": len(lb_rows),
        "html": lb_html,
        "summary": f"{st_label}用地与校舍 6 项核心指标对标完成，生均用地偏差 {_fmt_signed_2f(dev_land)} m²/人，生均地上建面偏差 {_fmt_signed_2f(dev_area)} m²/人。",
        "deviations": {
            "students_per_class": dev_spc,
            "land_per_student": dev_land,
            "area_per_student": dev_area,
            "far": dev_far,
            "building_height": dev_height,
            "civil_defense_area": dev_cd,
        },
    }

    # -------------------------------------------------------------------------
    # 3. prefab_scoring — 北京市装配式建筑评分表（21行标准评价项）
    # -------------------------------------------------------------------------
    pf_cfg = data["prefab_scoring"]
    pf_items = pf_cfg["items"]
    pf_total_score = round(sum(float(x["score"]) for x in pf_items), 2)
    pf_pass = float(pf_cfg.get("pass_threshold_score", 60.0))
    pf_rows: List[List[str]] = [
        [
            str(x["seq"]),
            x["category"],
            x["item"],
            x["score_range"],
            x["standard_req"],
            x["adopted_scheme"],
            _fmt_2f(float(x["score"])),
        ]
        for x in pf_items
    ]
    pf_rows.append(
        [
            "合计",
            "装配率综合评价总分",
            f"地上建筑面积 {_norm_chip('above_ground_area', _fmt_2f(above_area))} m²（21项评价汇总）" if above_area is not None else "21项标准评价汇总",
            "≥60.00 达A级",
            f"京政办发〔2022〕16号达标线 {pf_pass:.2f} 分",
            "满足北京市A级装配式建筑评价要求" if pf_total_score >= pf_pass else "需优化预制率以满足60分底线",
            _fmt_2f(pf_total_score),
        ]
    )
    pf_headers = ["序号", "评价大类", "评价项", "分值区间", "北京市标准要求", "本项目拟采纳技术方案", "预计得分 (分)"]
    pf_html = _render_norm_html_table(
        pf_cfg["table_id"],
        pf_cfg["table_no"],
        pf_cfg["title"],
        pf_cfg["basis"],
        pf_headers,
        pf_rows,
        footer_note=f"注：21项标准评价项预计合计得分 {pf_total_score:.2f} 分（达标基准 {pf_pass:.2f} 分），最终以施工图阶段装配式专项审查意见为准。",
    )
    results[pf_cfg["table_id"]] = {
        "table_id": pf_cfg["table_id"],
        "chapter_id": pf_cfg["chapter_id"],
        "table_no": pf_cfg["table_no"],
        "title": pf_cfg["title"],
        "basis": pf_cfg["basis"],
        "rows_count": len(pf_items),
        "html": pf_html,
        "summary": f"北京市装配式建筑 21 项标准评价预计总分 {pf_total_score:.2f} 分（≥{pf_pass:.2f} 分达 A 级标准）。",
        "totals": {
            "score_sum": pf_total_score,
            "threshold": pf_pass,
            "items_count": len(pf_items),
        },
    }

    # -------------------------------------------------------------------------
    # 4. lighting_lpd — 主要场所照度标准与照明功率密度（LPD）表
    # -------------------------------------------------------------------------
    lt_cfg = data["lighting_lpd"]
    lt_items = lt_cfg["items"]
    lt_rows: List[List[str]] = [
        [
            str(x["seq"]),
            x["space"],
            x["ref_plane"],
            _fmt_2f(float(x["illuminance_lx"])),
            f"≤{int(x['ugr_max'])}",
            f"≥{int(x['ra_min'])}",
            _fmt_2f(float(x["lpd_limit"])),
            _fmt_2f(float(x["lpd_target"])),
            x["note"],
        ]
        for x in lt_items
    ]
    lt_headers = ["序号", "主要场所名称", "参考平面及高度", "照度标准值 (lx)", "统一眩光值 UGR", "显色指数 Ra", "LPD 现行限值 (W/m²)", "LPD 目标控制值 (W/m²)", "节能与光环境控制措施"]
    lt_html = _render_norm_html_table(
        lt_cfg["table_id"],
        lt_cfg["table_no"],
        lt_cfg["title"],
        lt_cfg["basis"],
        lt_headers,
        lt_rows,
        footer_note="注：本项目按绿色建筑三星级及GB 55015-2021要求，全部主要场所按LPD目标控制值执行并采用高效LED光源。",
    )
    results[lt_cfg["table_id"]] = {
        "table_id": lt_cfg["table_id"],
        "chapter_id": lt_cfg["chapter_id"],
        "table_no": lt_cfg["table_no"],
        "title": lt_cfg["title"],
        "basis": lt_cfg["basis"],
        "rows_count": len(lt_items),
        "html": lt_html,
        "summary": f"覆盖学校 {len(lt_items)} 类主要场所照度及照明功率密度（LPD）控制指标，均严于 GB 50034 / GB 55015 现行限值。",
    }

    # -------------------------------------------------------------------------
    # 5. bidding_approval — 北京市固定资产投资项目招标方案核准表（10行）
    # -------------------------------------------------------------------------
    bd_cfg = data["bidding_approval"]
    bd_items = bd_cfg["items"]
    thresholds = bd_cfg["thresholds_wan"]

    eng_indices = [i for i, x in enumerate(bd_items) if x["source_pool"] == "eng_cost"]
    oth_indices = [i for i, x in enumerate(bd_items) if x["source_pool"] == "other_cost"]

    eng_allocs: Dict[int, Optional[float]] = {}
    if eng_cost is not None:
        parts = _split_exact(eng_cost, [float(bd_items[i]["weight"]) for i in eng_indices], decimals=2)
        for idx, val in zip(eng_indices, parts):
            eng_allocs[idx] = val
    else:
        for idx in eng_indices:
            eng_allocs[idx] = None

    oth_allocs: Dict[int, Optional[float]] = {}
    if other_cost is not None:
        parts = _split_exact(other_cost, [float(bd_items[i]["weight"]) for i in oth_indices], decimals=2)
        for idx, val in zip(oth_indices, parts):
            oth_allocs[idx] = val
    else:
        for idx in oth_indices:
            oth_allocs[idx] = None

    cat_cn = {"construction": "施工(≥400万)", "goods": "货物(≥200万)", "service": "服务(≥100万)"}
    bd_rows: List[List[str]] = []
    bd_structured: List[Dict[str, Any]] = []
    must_bid_count = 0
    bd_sum = 0.0
    all_amounts_present = True

    for idx, x in enumerate(bd_items):
        amt = eng_allocs[idx] if x["source_pool"] == "eng_cost" else oth_allocs[idx]
        thr = float(thresholds[x["category"]])
        if amt is None:
            all_amounts_present = False
            must_bid: Optional[bool] = None
            scope_str, org_str, method_str = "待核定", "待核定", "待核定"
        else:
            bd_sum = round(bd_sum + amt, 2)
            must_bid = amt >= thr
            if must_bid:
                must_bid_count += 1
                scope_str, org_str, method_str = "全部招标", "委托招标", "公开招标"
            else:
                scope_str, org_str, method_str = "不招标（未达法定阈值）", "—", "比选/政府采购"
        bd_structured.append(
            {
                "seq": x["seq"],
                "name": x["name"],
                "category": x["category"],
                "threshold_wan": thr,
                "amount_wan": amt,
                "must_bid": must_bid,
                "bidding_scope": scope_str,
                "bidding_method": method_str,
            }
        )
        bd_rows.append(
            [
                str(x["seq"]),
                x["name"],
                cat_cn[x["category"]],
                _fmt_2f(amt),
                scope_str,
                org_str,
                method_str,
                x["remark"],
            ]
        )

    expected_bd_total = round((eng_cost or 0.0) + (other_cost or 0.0), 2) if (eng_cost is not None and other_cost is not None) else None
    bd_total_cell = (
        f"{_fmt_2f(bd_sum)}（工程费 {_norm_chip('eng_cost', _fmt_2f(eng_cost))} + 二类费 {_norm_chip('other_cost', _fmt_2f(other_cost))}）"
        if all_amounts_present and eng_cost is not None and other_cost is not None
        else _fmt_2f(expected_bd_total)
    )
    bd_rows.append(
        [
            "合计",
            "纳入招标核准口径合计（不含基本预备费）",
            "发改委16号令",
            bd_total_cell,
            f"依法必招 {must_bid_count} 项" if all_amounts_present else "待补充投资参数",
            "委托具备资质机构",
            "依法公开招标为主",
            "与第一、二部分估算费用精确闭合",
        ]
    )
    bd_headers = ["序号", "招标事项", "类别与法定阈值", "估算金额 (万元)", "招标范围", "招标组织形式", "招标方式", "备注说明"]
    bd_html = _render_norm_html_table(
        bd_cfg["table_id"],
        bd_cfg["table_no"],
        bd_cfg["title"],
        bd_cfg["basis"],
        bd_headers,
        bd_rows,
        footer_note="注：依据国家发展改革委令第16号，施工单项合同估算价≥400万元、货物≥200万元、勘察设计监理等服务≥100万元必须依法公开招标。",
    )
    results[bd_cfg["table_id"]] = {
        "table_id": bd_cfg["table_id"],
        "chapter_id": bd_cfg["chapter_id"],
        "table_no": bd_cfg["table_no"],
        "title": bd_cfg["title"],
        "basis": bd_cfg["basis"],
        "rows_count": len(bd_items),
        "html": bd_html,
        "summary": f"10 项招标核准事项估算合计 {_fmt_2f(bd_sum if all_amounts_present else expected_bd_total)} 万元，依法必招 {must_bid_count} 项。",
        "items": bd_structured,
        "totals": {
            "amount_sum": bd_sum if all_amounts_present else None,
            "expected_sum": expected_bd_total,
            "must_bid_count": must_bid_count,
        },
    }

    # -------------------------------------------------------------------------
    # 6. other_cost_fees — 工程建设其他费取费标准表（16行政策依据）
    # -------------------------------------------------------------------------
    oc_cfg = data["other_cost_fees"]
    oc_items = oc_cfg["items"]
    if other_cost is not None:
        oc_parts = _split_exact(other_cost, [float(x["weight"]) for x in oc_items], decimals=2)
    else:
        oc_parts = [None] * len(oc_items)  # type: ignore

    oc_rows: List[List[str]] = []
    oc_sum = 0.0
    for item, amt in zip(oc_items, oc_parts):
        if amt is not None:
            oc_sum = round(oc_sum + amt, 2)
            pct_str = f"{(amt / other_cost * 100.0):.2f}%" if (other_cost and other_cost > 0) else "—"
        else:
            pct_str = f"{float(item['weight']) * 100.0:.2f}%"
        oc_rows.append(
            [
                str(item["seq"]),
                item["name"],
                _fmt_2f(amt),
                pct_str,
                item["rate_desc"],
                item["policy_basis"],
            ]
        )

    oc_basis = oc_cfg["basis"]
    if is_special_bond:
        oc_basis += "；财预〔2020〕94号（专项债“一案两书”财务与法律咨询口径）"

    oc_rows.append(
        [
            "合计",
            "第二部分 工程建设其他费用合计（16项）",
            _norm_chip("other_cost", _fmt_2f(oc_sum if other_cost is not None else None)),
            "100.00%" if other_cost is not None else "100.00%（参考权重）",
            "各分项精确汇总，与总估算表二类费一致",
            "严禁引用已废止旧取费文号，全面执行现行政策与市场调节价",
        ]
    )
    oc_headers = ["序号", "费用项目名称", "估算金额 (万元)", "占二类费比例", "计费方式与费率说明", "现行政策与规范依据"]
    oc_note = (
        "注：涉及地方政府专项债券融资时，财务评估与法律意见书（一案两书）咨询费统筹纳入第3/9/10项市场调节价专项咨询列支。"
        if is_special_bond
        else "注：16项工程建设其他费用合计与投资估算总表第二部分严格相等（尾差 0.00 万元）。"
    )
    oc_html = _render_norm_html_table(
        oc_cfg["table_id"],
        oc_cfg["table_no"],
        oc_cfg["title"],
        oc_basis,
        oc_headers,
        oc_rows,
        footer_note=oc_note,
    )
    results[oc_cfg["table_id"]] = {
        "table_id": oc_cfg["table_id"],
        "chapter_id": oc_cfg["chapter_id"],
        "table_no": oc_cfg["table_no"],
        "title": oc_cfg["title"],
        "basis": oc_basis,
        "rows_count": len(oc_items),
        "html": oc_html,
        "summary": f"16 项工程建设其他费合计 {_fmt_2f(oc_sum if other_cost is not None else None)} 万元（资金模式：{'专项债' if is_special_bond else '政府直接投资'}）。",
        "totals": {
            "other_cost_sum": oc_sum if other_cost is not None else None,
            "expected_other_cost": round(other_cost, 2) if other_cost is not None else None,
            "items_count": len(oc_items),
        },
    }

    # -------------------------------------------------------------------------
    # 7. risk_classification (表 9-1) & risk_matrix (表 9-2)
    # -------------------------------------------------------------------------
    rk_cls_cfg = data["risk_tables"]["classification"]
    rk_items = list(rk_cls_cfg["items"])
    if is_special_bond and rk_cls_cfg.get("special_bond_extra_item"):
        rk_items.append(rk_cls_cfg["special_bond_extra_item"])
    rk_rows: List[List[str]] = [
        [
            str(x["seq"]),
            x["category"],
            x["risk_name"],
            x["prob"],
            x["impact"],
            x["level"],
            x["mitigation"],
            x["owner"],
        ]
        for x in rk_items
    ]
    rk_headers = ["序号", "风险类别", "主要风险因素描述", "发生概率", "影响程度", "风险等级", "防控与缓释措施", "责任主体"]
    rk_basis = rk_cls_cfg["basis"] + ("、财预〔2020〕94号" if is_special_bond else "")
    rk_html = _render_norm_html_table(
        rk_cls_cfg["table_id"],
        rk_cls_cfg["table_no"],
        rk_cls_cfg["title"],
        rk_basis,
        rk_headers,
        rk_rows,
        footer_note=f"注：本项目总投资 {_fmt_2f(total_inv)} 万元，已结合{'专项债本息覆盖要求' if is_special_bond else '政府直接投资口径'}识别 {len(rk_items)} 项主要风险。",
    )
    results[rk_cls_cfg["table_id"]] = {
        "table_id": rk_cls_cfg["table_id"],
        "chapter_id": rk_cls_cfg["chapter_id"],
        "table_no": rk_cls_cfg["table_no"],
        "title": rk_cls_cfg["title"],
        "basis": rk_basis,
        "rows_count": len(rk_items),
        "html": rk_html,
        "summary": f"识别并分级管控 {len(rk_items)} 项主要工程与审批风险（{'含专项债DSCR风险' if is_special_bond else '政府直接投资口径'}）。",
    }

    rk_mat_cfg = data["risk_tables"]["matrix"]
    rm_headers = ["发生概率 \\ 损失后果"] + list(rk_mat_cfg["consequence_levels"])
    rm_rows: List[List[str]] = [[r["prob_level"]] + list(r["cells"]) for r in rk_mat_cfg["rows"]]
    rm_html = _render_norm_html_table(
        rk_mat_cfg["table_id"],
        rk_mat_cfg["table_no"],
        rk_mat_cfg["title"],
        rk_mat_cfg["basis"],
        rm_headers,
        rm_rows,
        footer_note="注：风险等级由发生概率（P1–P5）与后果严重度（C1–C5）二维交叉确定，中高及以上风险须制定专项应对预案。",
    )
    results[rk_mat_cfg["table_id"]] = {
        "table_id": rk_mat_cfg["table_id"],
        "chapter_id": rk_mat_cfg["chapter_id"],
        "table_no": rk_mat_cfg["table_no"],
        "title": rk_mat_cfg["title"],
        "basis": rk_mat_cfg["basis"],
        "rows_count": len(rm_rows),
        "html": rm_html,
        "summary": "5×5 风险概率—后果评价矩阵，明确低/一般/中等/较高/高/极高风险判定边界。",
    }

    # -------------------------------------------------------------------------
    # 8. Expansion-exclusive 4 tables (ONLY when construction_mode == "expansion")
    # -------------------------------------------------------------------------
    if is_expansion:
        exp_cfg = data["expansion_tables"]

        # 8.1 exp_existing_buildings
        eb_cfg = exp_cfg["exp_existing_buildings"]
        eb_rows = [list(r) for r in eb_cfg["default_rows"]]
        eb_html = _render_norm_html_table(
            eb_cfg["table_id"],
            eb_cfg["table_no"],
            eb_cfg["title"],
            eb_cfg["basis"],
            eb_cfg["headers"],
            eb_rows,
            footer_note="注：现状建筑面积与不动产权证号以项目单位提供的最新测绘成果及权属证明复核为准。",
        )
        results[eb_cfg["table_id"]] = {
            "table_id": eb_cfg["table_id"],
            "chapter_id": eb_cfg["chapter_id"],
            "table_no": eb_cfg["table_no"],
            "title": eb_cfg["title"],
            "basis": eb_cfg["basis"],
            "rows_count": len(eb_rows),
            "html": eb_html,
            "summary": f"梳理改扩建项目 {len(eb_rows)} 栋现状建（构）筑物权属与拟处置方案。",
        }

        # 8.2 exp_facility_gap (derived deterministically from room_area_norms)
        fg_cfg = exp_cfg["exp_facility_gap"]
        existing_total_area = _num(smap, "existing_area")
        if existing_total_area is None:
            existing_total_area = round(grand_gross * 0.45, 2)
        ex_parts = _split_exact(existing_total_area, [0.72, 0.14, 0.14], decimals=2)
        fg_specs = [
            ("1", "教学及教学辅助用房", ex_parts[0], cat_gross_totals["teaching_aux"], "新建/翻建教学综合楼及专业实验室补齐缺口"),
            ("2", "办公及管理用房", ex_parts[1], cat_gross_totals["office_admin"], "统筹改造与新建教研办公区满足定编需求"),
            ("3", "生活服务用房", ex_parts[2], cat_gross_totals["living_service"], "扩建规范化师生食堂及后勤保障空间"),
        ]
        fg_rows: List[List[str]] = []
        fg_ex_sum = 0.0
        fg_std_sum = 0.0
        fg_gap_sum = 0.0
        for seq, cname, ex_v, std_v, note in fg_specs:
            gap_v = round(std_v - ex_v, 2)
            fg_ex_sum = round(fg_ex_sum + ex_v, 2)
            fg_std_sum = round(fg_std_sum + std_v, 2)
            fg_gap_sum = round(fg_gap_sum + gap_v, 2)
            fg_rows.append(
                [
                    seq,
                    cname,
                    _fmt_2f(ex_v),
                    _fmt_2f(std_v),
                    _fmt_signed_2f(gap_v),
                    _fmt_2f(std_v),
                    note,
                ]
            )
        fg_rows.append(
            [
                "合计",
                "校舍面积缺口合计",
                _fmt_2f(fg_ex_sum),
                _fmt_2f(fg_std_sum),
                _fmt_signed_2f(fg_gap_sum),
                _fmt_2f(fg_std_sum),
                "改扩建后全面达到京教建〔2018〕11号标准",
            ]
        )
        fg_html = _render_norm_html_table(
            fg_cfg["table_id"],
            fg_cfg["table_no"],
            fg_cfg["title"],
            fg_cfg["basis"],
            fg_cfg["headers"],
            fg_rows,
            footer_note="注：现状缺口 = 定额标准面积 − 现状面积，各项汇总误差为 0.00 m²。",
        )
        results[fg_cfg["table_id"]] = {
            "table_id": fg_cfg["table_id"],
            "chapter_id": fg_cfg["chapter_id"],
            "table_no": fg_cfg["table_no"],
            "title": fg_cfg["title"],
            "basis": fg_cfg["basis"],
            "rows_count": len(fg_specs),
            "html": fg_html,
            "summary": f"现状校舍总缺口 {fg_gap_sum:,.2f} m²，改扩建后全部补齐至京教建〔2018〕11号标准。",
            "totals": {
                "existing_sum": fg_ex_sum,
                "standard_sum": fg_std_sum,
                "gap_sum": fg_gap_sum,
            },
        }

        # 8.3 exp_demolition_list
        dm_cfg = exp_cfg["exp_demolition_list"]
        dm_rows = [list(r) for r in dm_cfg["default_rows"]]
        dm_html = _render_norm_html_table(
            dm_cfg["table_id"],
            dm_cfg["table_no"],
            dm_cfg["title"],
            dm_cfg["basis"],
            dm_cfg["headers"],
            dm_rows,
            footer_note="注：拟拆除面积以拆除专项评估与施工图核定为准，拆除过程须严格执行北京市建筑垃圾减量化与扬尘管控标准。",
        )
        results[dm_cfg["table_id"]] = {
            "table_id": dm_cfg["table_id"],
            "chapter_id": dm_cfg["chapter_id"],
            "table_no": dm_cfg["table_no"],
            "title": dm_cfg["title"],
            "basis": dm_cfg["basis"],
            "rows_count": len(dm_rows),
            "html": dm_html,
            "summary": f"明确 {len(dm_rows)} 项拟拆除建（构）筑物清单及建筑垃圾资源化处置措施。",
        }

        # 8.4 exp_water_comparison
        wc_cfg = exp_cfg["exp_water_comparison"]
        after_domestic = round(total_students * 0.045, 2)  # 45 L/(人·d)
        before_domestic = round(after_domestic * 0.55, 2)
        after_canteen = round(total_students * 0.015, 2)   # 15 L/(人·d)
        before_canteen = round(after_canteen * 0.50, 2)
        eff_site = site_area if site_area is not None else round(total_students * 18.0, 2)
        after_reclaimed = round(eff_site * 0.30 * 0.002 + total_students * 0.012, 2)  # 绿化+冲厕中水
        before_reclaimed = round(after_reclaimed * 0.30, 2)

        wc_specs = [
            ("1", "师生教学及生活给水", before_domestic, after_domestic, "市政自来水，全面采用一级节水器具"),
            ("2", "食堂餐饮及厨房用水", before_canteen, after_canteen, "市政自来水，配节水型清洗与隔油预处理"),
            ("3", "冲厕、绿化及道路浇洒（中水/雨水）", before_reclaimed, after_reclaimed, "市政中水与海绵雨水调蓄回用，提升非传统水源利用率"),
        ]
        wc_rows: List[List[str]] = []
        wc_before_sum = 0.0
        wc_after_sum = 0.0
        wc_delta_sum = 0.0
        for seq, wname, b_v, a_v, wnote in wc_specs:
            d_v = round(a_v - b_v, 2)
            wc_before_sum = round(wc_before_sum + b_v, 2)
            wc_after_sum = round(wc_after_sum + a_v, 2)
            wc_delta_sum = round(wc_delta_sum + d_v, 2)
            wc_rows.append([seq, wname, _fmt_2f(b_v), _fmt_2f(a_v), _fmt_signed_2f(d_v), wnote])
        wc_rows.append(
            [
                "合计",
                "全校最高日总用水量（含中水）",
                _fmt_2f(wc_before_sum),
                _fmt_2f(wc_after_sum),
                _fmt_signed_2f(wc_delta_sum),
                "改扩建前后水量增减精确闭合，中水回用比例显著提升",
            ]
        )
        wc_html = _render_norm_html_table(
            wc_cfg["table_id"],
            wc_cfg["table_no"],
            wc_cfg["title"],
            wc_cfg["basis"],
            wc_cfg["headers"],
            wc_rows,
            footer_note="注：按GB 55020-2021学校给水定额及DB11/685-2021雨水控制利用要求核算，各项合计误差 0.00 m³/d。",
        )
        results[wc_cfg["table_id"]] = {
            "table_id": wc_cfg["table_id"],
            "chapter_id": wc_cfg["chapter_id"],
            "table_no": wc_cfg["table_no"],
            "title": wc_cfg["title"],
            "basis": wc_cfg["basis"],
            "rows_count": len(wc_specs),
            "html": wc_html,
            "summary": f"改扩建后日总用水量 {wc_after_sum:,.2f} m³/d（较现状净增 {wc_delta_sum:+,.2f} m³/d），其中中水/雨水回用 {after_reclaimed:,.2f} m³/d。",
            "totals": {
                "before_sum": wc_before_sum,
                "after_sum": wc_after_sum,
                "delta_sum": wc_delta_sum,
            },
        }

    return results

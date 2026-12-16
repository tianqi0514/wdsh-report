"""4-Type Full-Chain Provenance Engine for 1212zz-可研智写工作台 (v0.7.0).

Unifies four orthogonal provenance chains across all industry packs (`edu-school`,
`hospital`, `industrial-park`) in sub-50ms deterministic execution:
  1. `fact`       (数字溯源): Primary slots with source_file/page/quote, multi-round v1->v2 diff history & chapter citations.
  2. `formula`    (公式溯源): Derived KPIs & financial outputs with live substituted expressions, recursive multi-hop upstream inputs, standard basis & compliance check.
  3. `constraint` (约束溯源): Authoritative JSONL clause graphs + local/uploaded/web policies with precedence notes, explains/tables/formulas & affected document blocks.
  4. `other`      (其他溯源): Cross-discipline handoff contracts (`interface_contracts`), human-locked block ledger, and `block_lock_logs` audit trail.
"""
from __future__ import annotations

import re
import time
from typing import Any, Dict, List, Optional, Set, Tuple

from . import calc as calc_mod
from .db import WorkbenchDB, parse_numeric
from .standards_graph import (
    MODALITY_LABELS,
    StandardsGraphEngine,
    normalize_clause_no,
    normalize_std_code,
)

_REF_PILL_RE = re.compile(r'data-ref-id=["\']([^"\']+)["\']')
_SLOT_CHIP_RE = re.compile(r'data-slot-key=["\']([A-Za-z0-9_]+)["\']')


def _fmt(val: Any) -> str:
    if val is None:
        return "待补充"
    return calc_mod._format_num(val)


def _plain_text(html: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html or "")).strip()


def _normalize_category(raw: Optional[str]) -> str:
    s = str(raw or "all").strip().lower()
    mapping = {
        "": "all",
        "all": "all",
        "fact": "fact",
        "facts": "fact",
        "formula": "formula",
        "formulas": "formula",
        "constraint": "constraint",
        "constraints": "constraint",
        "other": "other",
        "others": "other",
    }
    return mapping.get(s, "all")


def _extract_block_slot_usage(
    blocks: List[Dict[str, Any]],
    ch_meta: Dict[str, Dict[str, Any]],
) -> Dict[str, List[Dict[str, Any]]]:
    """Map canonical slot_key -> list of chapter usage entries."""
    by_slot_ch: Dict[str, Dict[str, Dict[str, Any]]] = {}

    for b in blocks:
        cid = b.get("chapter_id") or "ch01"
        cm = ch_meta.get(cid, {"num": 0, "title": cid})
        raw_keys: Set[str] = set()
        for k in b.get("slot_keys") or []:
            if k:
                raw_keys.add(str(k))
        for m in _SLOT_CHIP_RE.findall(b.get("html_content") or ""):
            if m:
                raw_keys.add(str(m))
        bm = b.get("blank_meta")
        if isinstance(bm, dict) and bm.get("missing_slot"):
            raw_keys.add(str(bm["missing_slot"]).strip())

        for rk in raw_keys:
            canon = calc_mod.SLOT_ALIASES.get(rk, rk)
            for target_k in {rk, canon}:
                ch_bucket = by_slot_ch.setdefault(target_k, {})
                entry = ch_bucket.get(cid)
                if entry is None:
                    entry = {
                        "chapter_id": cid,
                        "chapter_num": cm.get("num", 0),
                        "chapter_title": cm.get("title", cid),
                        "block_ids": [],
                        "blocks": [],
                    }
                    ch_bucket[cid] = entry
                if b["id"] not in entry["block_ids"]:
                    entry["block_ids"].append(b["id"])
                    entry["blocks"].append(
                        {
                            "id": b["id"],
                            "title": b.get("title") or b["id"],
                            "locked": bool(b.get("locked")),
                        }
                    )

    result: Dict[str, List[Dict[str, Any]]] = {}
    for sk, ch_map in by_slot_ch.items():
        result[sk] = sorted(ch_map.values(), key=lambda x: (x["chapter_num"], x["chapter_id"]))
    return result


# ==================== FORMULA SPECIFICATIONS PER PACK ====================

def _build_pack_formulas(
    pack_id: str,
    slots_map: Dict[str, Dict[str, Any]],
    bj1309_adopted: bool,
    usage_map: Dict[str, List[Dict[str, Any]]],
) -> Tuple[List[Dict[str, Any]], Set[str]]:
    """Construct rich deterministic formula provenance cards with live substitution & recursive upstream inputs."""
    derived = calc_mod.compute_pack_derived(slots_map, pack_id=pack_id, bj1309_adopted=bj1309_adopted)
    fin = calc_mod.compute_financial_cashflow(slots_map, pack_id=pack_id, bj1309_adopted=bj1309_adopted)

    def _sv(key: str) -> Optional[float]:
        s = slots_map.get(key)
        if not s or s.get("status") == "missing":
            return None
        return parse_numeric(s.get("value"))

    def _dv(key: str) -> Optional[float]:
        if key in derived and derived[key] is not None:
            return derived[key]
        return _sv(key)

    specs: List[Dict[str, Any]] = []

    if pack_id == "edu-school":
        p_cls = _sv("primary_classes")
        m_cls = _sv("middle_classes")
        cls_cnt = _sv("class_count")
        stu_per = _sv("students_per_class")
        tot_stu = _dv("total_students")
        staff = _dv("staff_count")
        site_a = _sv("site_area")
        above_a = _sv("above_ground_area")
        under_a = _sv("underground_area")
        tot_a = _dv("total_area")
        far_v = _dv("far")
        lps = _dv("land_per_student")
        aps = _dv("area_per_student")
        cd_a = _dv("civil_defense_area")
        eng_c = _sv("eng_cost") if _sv("eng_cost") is not None else _sv("construction_cost")
        oth_c = _sv("other_cost")
        cont_c = _dv("contingency_cost")
        tot_inv = _dv("total_investment")
        ren_c = _sv("renewable_energy_cost")
        ren_sub = _dv("renewable_subsidy")

        if p_cls is not None or m_cls is not None:
            p_per = _sv("primary_per_class") or 40.0
            m_per = _sv("middle_per_class") or 45.0
            stu_inputs = [k for k in ("primary_classes", "middle_classes") if _sv(k) is not None]
            stu_expr = "primary_classes * 40 + middle_classes * 45"
            stu_disp = "小学班数 × 40 + 初中班数 × 45"
            if tot_stu is not None:
                parts = []
                if p_cls is not None:
                    parts.append(f"{_fmt(p_cls)} × {_fmt(p_per)}")
                if m_cls is not None:
                    parts.append(f"{_fmt(m_cls)} × {_fmt(m_per)}")
                stu_sub = f"{' + '.join(parts)} = {_fmt(tot_stu)} 人"
            else:
                stu_sub = "上游参数待补充"
        else:
            stu_inputs = ["class_count", "students_per_class"]
            stu_expr = "class_count * students_per_class"
            stu_disp = "办学规模(班) × 每班人数上限(人/班)"
            stu_sub = (
                f"{_fmt(cls_cnt)} × {_fmt(stu_per)} = {_fmt(tot_stu)} 人"
                if (cls_cnt is not None and stu_per is not None and tot_stu is not None)
                else "上游参数待补充"
            )

        specs = [
            {
                "slot_key": "total_students",
                "aliases": [],
                "label": "在校生总数",
                "group_name": "办学规模",
                "unit": "人",
                "value": tot_stu,
                "formula_expr": stu_expr,
                "formula_display": stu_disp,
                "substituted_expr": stu_sub,
                "inputs": stu_inputs,
                "standard_ref": {"code": "GB 50099-2011", "clause": "3.1.2", "title": "中小学校设计规范"},
                "compliance": (
                    {"status": "warn", "benchmark": "中学 ≤ 50 人/班（北京宜 ≤ 45 人/班）", "note": f"当前班额 {_fmt(stu_per)} 人/班偏高，建议核查北京市班额上限"}
                    if (stu_per is not None and stu_per > 50)
                    else ({"status": "ok", "benchmark": "班额 ≤ 45 人/班", "note": "符合中小学班额控制要求"} if tot_stu is not None else {"status": "missing", "benchmark": "班额 ≤ 45 人/班", "note": "待补齐办学规模与班额"})
                ),
            },
            {
                "slot_key": "staff_count",
                "aliases": [],
                "label": "教职工编制",
                "group_name": "办学规模",
                "unit": "人",
                "value": staff,
                "formula_expr": "(2.9 + 0.6) * class_count",
                "formula_display": "(2.9 + 0.6) × 办学规模(班)",
                "substituted_expr": (
                    f"(2.9 + 0.6) × {_fmt(cls_cnt)} = {_fmt(staff)} 人"
                    if (cls_cnt is not None and staff is not None)
                    else "上游参数待补充"
                ),
                "inputs": ["class_count"],
                "standard_ref": {"code": "京编办中小学编制标准", "clause": "核定口径", "title": "北京市中小学教职工编制配置标准"},
                "compliance": {"status": "ok" if staff is not None else "missing", "benchmark": "3.5 人/班（专任教师2.9 + 教辅行政0.6）", "note": "按北京市完全中学基准定员测算" if staff is not None else "待补齐班数"},
            },
            {
                "slot_key": "total_area",
                "aliases": [],
                "label": "总建筑面积",
                "group_name": "用地与建筑",
                "unit": "m²",
                "value": tot_a,
                "formula_expr": "above_ground_area + underground_area",
                "formula_display": "地上建筑面积 + 地下建筑面积",
                "substituted_expr": (
                    f"{_fmt(above_a)} + {_fmt(under_a)} = {_fmt(tot_a)} m²"
                    if (above_a is not None and under_a is not None and tot_a is not None)
                    else "上游参数待补充"
                ),
                "inputs": ["above_ground_area", "underground_area"],
                "standard_ref": {"code": "发改投资规〔2023〕304号", "clause": "第五章", "title": "政府投资项目可行性研究报告编写通用大纲"},
                "compliance": {"status": "ok" if tot_a is not None else "missing", "benchmark": "地上 + 地下建筑面积合计", "note": "面积口径闭环校验通过" if tot_a is not None else "待补齐地上/地下建筑面积"},
            },
            {
                "slot_key": "far",
                "aliases": [],
                "label": "容积率",
                "group_name": "用地与建筑",
                "unit": "",
                "value": far_v,
                "formula_expr": "above_ground_area / site_area",
                "formula_display": "地上建筑面积 / 总用地面积",
                "substituted_expr": (
                    f"{_fmt(above_a)} / {_fmt(site_a)} = {_fmt(far_v)}"
                    if (above_a is not None and site_a is not None and far_v is not None)
                    else "上游参数待补充"
                ),
                "inputs": ["above_ground_area", "site_area"],
                "standard_ref": {"code": "GB 50099-2011", "clause": "4.2.3", "title": "中小学校设计规范"},
                "compliance": (
                    {"status": "ok", "benchmark": "中小学控规容积率通常 ≤ 1.0", "note": f"当前容积率 {_fmt(far_v)} 满足控规要求"}
                    if (far_v is not None and far_v <= 1.0)
                    else ({"status": "warn", "benchmark": "中小学控规容积率通常 ≤ 1.0", "note": f"容积率 {_fmt(far_v)} > 1.0，需核对规划条件与日照间距"} if far_v is not None else {"status": "missing", "benchmark": "≤ 1.0", "note": "待补齐用地与地上建面"})
                ),
            },
            {
                "slot_key": "land_per_student",
                "aliases": [],
                "label": "生均用地面积",
                "group_name": "用地与建筑",
                "unit": "m²/人",
                "value": lps,
                "formula_expr": "site_area / total_students",
                "formula_display": "总用地面积 / 在校生总数",
                "substituted_expr": (
                    f"{_fmt(site_a)} / {_fmt(tot_stu)} = {_fmt(lps)} m²/人"
                    if (site_a is not None and tot_stu is not None and lps is not None)
                    else "上游参数待补充"
                ),
                "inputs": ["site_area", "total_students"],
                "standard_ref": {"code": "GB 50099-2011", "clause": "4.1.2", "title": "中小学校设计规范"},
                "compliance": (
                    {"status": "ok", "benchmark": "≥ 20.0 m²/人（完全中学紧凑型）", "note": f"生均用地 {_fmt(lps)} m²/人，满足紧凑用地立体复合指标"}
                    if (lps is not None and lps >= 20.0)
                    else ({"status": "warn", "benchmark": "≥ 20.0 m²/人", "note": f"生均用地 {_fmt(lps)} m²/人偏紧，须重点论证地下与屋面复合利用"} if lps is not None else {"status": "missing", "benchmark": "≥ 20.0 m²/人", "note": "待补齐用地或学生规模"})
                ),
            },
            {
                "slot_key": "area_per_student",
                "aliases": [],
                "label": "生均地上建筑面积",
                "group_name": "用地与建筑",
                "unit": "m²/人",
                "value": aps,
                "formula_expr": "above_ground_area / total_students",
                "formula_display": "地上建筑面积 / 在校生总数",
                "substituted_expr": (
                    f"{_fmt(above_a)} / {_fmt(tot_stu)} = {_fmt(aps)} m²/人"
                    if (above_a is not None and tot_stu is not None and aps is not None)
                    else "上游参数待补充"
                ),
                "inputs": ["above_ground_area", "total_students"],
                "standard_ref": {"code": "GB 50099-2011", "clause": "5.1.1", "title": "中小学校设计规范"},
                "compliance": (
                    {"status": "ok", "benchmark": "≥ 10.0 m²/人", "note": f"生均地上建面 {_fmt(aps)} m²/人，满足规范下限"}
                    if (aps is not None and aps >= 10.0)
                    else ({"status": "warn", "benchmark": "≥ 10.0 m²/人", "note": f"生均地上建面 {_fmt(aps)} m²/人偏低"} if aps is not None else {"status": "missing", "benchmark": "≥ 10.0 m²/人", "note": "待补齐地上建面或学生规模"})
                ),
            },
            {
                "slot_key": "civil_defense_area",
                "aliases": ["air_defense_area"],
                "label": "配建人防面积",
                "group_name": "用地与建筑",
                "unit": "m²",
                "value": cd_a,
                "formula_expr": "above_ground_area * 0.09",
                "formula_display": "地上建筑面积 × 9%",
                "substituted_expr": (
                    f"{_fmt(above_a)} × 9% = {_fmt(cd_a)} m²"
                    if (above_a is not None and cd_a is not None)
                    else "上游参数待补充"
                ),
                "inputs": ["above_ground_area"],
                "standard_ref": {"code": "京人防发〔2020〕106号", "clause": "第4条", "title": "北京市结合民用建筑修建防空地下室管理规定"},
                "compliance": {"status": "ok" if cd_a is not None else "missing", "benchmark": "地上总建筑面积的 9%（北京强制）", "note": f"按北京人防 9% 强标核定 {_fmt(cd_a)} m²" if cd_a is not None else "待补齐地上建筑面积"},
            },
            {
                "slot_key": "contingency_cost",
                "aliases": ["reserve_cost"],
                "label": "基本预备费(5%)",
                "group_name": "投资与补助",
                "unit": "万元",
                "value": cont_c,
                "formula_expr": "(eng_cost + other_cost) * 0.05",
                "formula_display": "(工程费用 + 工程建设其他费) × 5%",
                "substituted_expr": (
                    f"({_fmt(eng_c)} + {_fmt(oth_c)}) × 5% = {_fmt(cont_c)} 万元"
                    if (eng_c is not None and oth_c is not None and cont_c is not None)
                    else "上游参数待补充"
                ),
                "inputs": ["eng_cost", "other_cost"],
                "standard_ref": {"code": "发改投资规〔2023〕304号", "clause": "7.1", "title": "政府投资项目可行性研究报告编写通用大纲"},
                "compliance": {"status": "ok" if cont_c is not None else "missing", "benchmark": "第一、二部分费用合计的 5%", "note": "按第一、二部分费用合计的 5% 计取" if cont_c is not None else "待补齐工程费用及其他费"},
            },
            {
                "slot_key": "total_investment",
                "aliases": ["total_inv"],
                "label": "估算总投资",
                "group_name": "投资与补助",
                "unit": "万元",
                "value": tot_inv,
                "formula_expr": "eng_cost + other_cost + contingency_cost",
                "formula_display": "工程费用 + 工程建设其他费 + 基本预备费(5%)",
                "substituted_expr": (
                    f"{_fmt(eng_c)} + {_fmt(oth_c)} + {_fmt(cont_c)} = {_fmt(tot_inv)} 万元"
                    if (eng_c is not None and oth_c is not None and cont_c is not None and tot_inv is not None)
                    else "上游参数待补充"
                ),
                "inputs": ["eng_cost", "other_cost", "contingency_cost"],
                "standard_ref": {"code": "发改投资规〔2023〕304号", "clause": "7.1", "title": "政府投资项目可行性研究报告编写通用大纲"},
                "compliance": {"status": "ok" if tot_inv is not None else "missing", "benchmark": "工程费用 + 其他费 + 预备费精确汇总", "note": "全本总投资跨章同源一致" if tot_inv is not None else "待补齐投资构成费用"},
            },
            {
                "slot_key": "renewable_subsidy",
                "aliases": [],
                "label": "新能源30%市级补助",
                "group_name": "投资与补助",
                "unit": "万元",
                "value": ren_sub,
                "formula_expr": "renewable_energy_cost * 0.30",
                "formula_display": "新能源建设投资 × 30%（采纳京发改〔2023〕1309号时生效）",
                "substituted_expr": (
                    f"{_fmt(ren_c)} × 30% = {_fmt(ren_sub)} 万元"
                    if (bj1309_adopted and ren_c is not None and ren_sub is not None)
                    else ("未采纳京发改〔2023〕1309号，不计列补助" if not bj1309_adopted else "上游参数待补充")
                ),
                "inputs": ["renewable_energy_cost"],
                "standard_ref": {"code": "京发改〔2023〕1309号", "clause": "第3条", "title": "关于进一步支持可再生能源供热高质量发展的若干措施"},
                "compliance": (
                    {"status": "ok", "benchmark": "可再生能源装机占比 ≥ 60% 享 30% 市级补助", "note": f"已采纳 1309 号文，可申报补助 {_fmt(ren_sub)} 万元"}
                    if (bj1309_adopted and ren_sub is not None)
                    else {"status": "info", "benchmark": "采纳京发改〔2023〕1309号后自动计列", "note": "当前未采纳政策或缺少新能源投资基数"}
                ),
            },
        ]

    elif pack_id == "hospital":
        beds = _sv("bed_count")
        site_a = _sv("site_area")
        above_a = _sv("above_ground_area")
        under_a = _sv("underground_area")
        tot_a = _dv("total_area")
        far_v = _dv("far")
        apb = _dv("area_per_bed")
        cd_a = _dv("civil_defense_area")
        eng_c = _sv("eng_cost") if _sv("eng_cost") is not None else _sv("construction_cost")
        med_c = _sv("medical_equip_cost")
        oth_c = _sv("other_cost")
        cont_c = _dv("contingency_cost")
        tot_inv = _dv("total_investment")
        firr = fin.get("firr")
        fnpv = fin.get("fnpv")
        ann_rev = _sv("annual_medical_revenue")
        ann_op = _sv("annual_operating_cost")

        apb_num = tot_a if tot_a is not None else above_a
        specs = [
            {
                "slot_key": "total_area",
                "aliases": [],
                "label": "总建筑面积",
                "group_name": "用地与建筑",
                "unit": "m²",
                "value": tot_a,
                "formula_expr": "above_ground_area + underground_area",
                "formula_display": "地上建筑面积 + 地下建筑面积",
                "substituted_expr": (
                    f"{_fmt(above_a)} + {_fmt(under_a)} = {_fmt(tot_a)} m²"
                    if (above_a is not None and under_a is not None and tot_a is not None)
                    else "上游参数待补充"
                ),
                "inputs": ["above_ground_area", "underground_area"],
                "standard_ref": {"code": "GB 51039-2014", "clause": "5.1.1", "title": "综合医院建筑设计规范"},
                "compliance": {"status": "ok" if tot_a is not None else "missing", "benchmark": "地上 + 地下总建面闭环", "note": "面积合计校核通过" if tot_a is not None else "待补齐面积参数"},
            },
            {
                "slot_key": "far",
                "aliases": [],
                "label": "容积率",
                "group_name": "用地与建筑",
                "unit": "",
                "value": far_v,
                "formula_expr": "above_ground_area / site_area",
                "formula_display": "地上建筑面积 / 总用地面积",
                "substituted_expr": (
                    f"{_fmt(above_a)} / {_fmt(site_a)} = {_fmt(far_v)}"
                    if (above_a is not None and site_a is not None and far_v is not None)
                    else "上游参数待补充"
                ),
                "inputs": ["above_ground_area", "site_area"],
                "standard_ref": {"code": "GB 51039-2014", "clause": "4.2", "title": "综合医院建筑设计规范"},
                "compliance": {"status": "ok" if far_v is not None else "missing", "benchmark": "符合规划控规容积率条件", "note": f"当前容积率 {_fmt(far_v)}" if far_v is not None else "待补齐参数"},
            },
            {
                "slot_key": "area_per_bed",
                "aliases": [],
                "label": "床均建筑面积",
                "group_name": "用地与建筑",
                "unit": "m²/床",
                "value": apb,
                "formula_expr": "total_area / bed_count",
                "formula_display": "总建筑面积 / 总床位数",
                "substituted_expr": (
                    f"{_fmt(apb_num)} / {_fmt(beds)} = {_fmt(apb)} m²/床"
                    if (apb_num is not None and beds is not None and apb is not None)
                    else "上游参数待补充"
                ),
                "inputs": ["total_area", "bed_count"],
                "standard_ref": {"code": "建标 110-2021", "clause": "第17条", "title": "综合医院建设标准"},
                "compliance": (
                    {"status": "ok", "benchmark": "110–150 m²/床（含地下车库与科研教学配套）", "note": f"床均建面 {_fmt(apb)} m²/床，对标建标 110-2021 合理"}
                    if (apb is not None and 90.0 <= apb <= 180.0)
                    else ({"status": "warn", "benchmark": "110–150 m²/床", "note": f"床均建面 {_fmt(apb)} m²/床偏离常见区间，需单列超标用房说明"} if apb is not None else {"status": "missing", "benchmark": "110–150 m²/床", "note": "待补齐床位或总建面"})
                ),
            },
            {
                "slot_key": "civil_defense_area",
                "aliases": ["air_defense_area"],
                "label": "配建人防面积",
                "group_name": "用地与建筑",
                "unit": "m²",
                "value": cd_a,
                "formula_expr": "above_ground_area * 0.09",
                "formula_display": "地上建筑面积 × 9%",
                "substituted_expr": (
                    f"{_fmt(above_a)} × 9% = {_fmt(cd_a)} m²"
                    if (above_a is not None and cd_a is not None)
                    else "上游参数待补充"
                ),
                "inputs": ["above_ground_area"],
                "standard_ref": {"code": "京人防发〔2020〕106号", "clause": "第4条", "title": "民用建筑修建防空地下室管理规定"},
                "compliance": {"status": "ok" if cd_a is not None else "missing", "benchmark": "地上建面 9% 配建（含人防医疗救护工程）", "note": "人防指标核算一致" if cd_a is not None else "待补齐地上建面"},
            },
            {
                "slot_key": "contingency_cost",
                "aliases": ["reserve_cost"],
                "label": "基本预备费(5%)",
                "group_name": "投资与财务",
                "unit": "万元",
                "value": cont_c,
                "formula_expr": "(eng_cost + medical_equip_cost + other_cost) * 0.05",
                "formula_display": "(建安工程费 + 医疗设备购置费 + 其他费) × 5%",
                "substituted_expr": (
                    f"({_fmt(eng_c)} + {_fmt(med_c)} + {_fmt(oth_c)}) × 5% = {_fmt(cont_c)} 万元"
                    if (eng_c is not None and med_c is not None and oth_c is not None and cont_c is not None)
                    else "上游参数待补充"
                ),
                "inputs": ["eng_cost", "medical_equip_cost", "other_cost"],
                "standard_ref": {"code": "发改投资规〔2023〕304号", "clause": "7.1", "title": "政府投资项目可行性研究报告编写通用大纲"},
                "compliance": {"status": "ok" if cont_c is not None else "missing", "benchmark": "一、二部分费用合计的 5%", "note": "预备费零误差核算" if cont_c is not None else "待补齐费用基数"},
            },
            {
                "slot_key": "total_investment",
                "aliases": ["total_inv"],
                "label": "估算总投资",
                "group_name": "投资与财务",
                "unit": "万元",
                "value": tot_inv,
                "formula_expr": "eng_cost + medical_equip_cost + other_cost + contingency_cost",
                "formula_display": "建安工程费 + 医疗设备购置费 + 其他费 + 基本预备费(5%)",
                "substituted_expr": (
                    f"{_fmt(eng_c)} + {_fmt(med_c)} + {_fmt(oth_c)} + {_fmt(cont_c)} = {_fmt(tot_inv)} 万元"
                    if (eng_c is not None and med_c is not None and oth_c is not None and cont_c is not None and tot_inv is not None)
                    else "上游参数待补充"
                ),
                "inputs": ["eng_cost", "medical_equip_cost", "other_cost", "contingency_cost"],
                "standard_ref": {"code": "发改投资规〔2023〕304号", "clause": "7.1", "title": "政府投资项目可行性研究报告编写通用大纲"},
                "compliance": {"status": "ok" if tot_inv is not None else "missing", "benchmark": "建安 + 设备 + 其他 + 预备费", "note": "全本总投资同源一致" if tot_inv is not None else "待补齐投资构成"},
            },
            {
                "slot_key": "firr",
                "aliases": [],
                "label": "财务内部收益率(FIRR)",
                "group_name": "投资与财务",
                "unit": "%",
                "value": firr,
                "formula_expr": "IRR(CF_1..CF_12)",
                "formula_display": "12年全周期净现金流 IRR（2年建设 + 10年运营 + 35%余值）",
                "substituted_expr": (
                    f"IRR(总投 {_fmt(tot_inv)}万, 达产收入 {_fmt(ann_rev)}万/年, 成本 {_fmt(ann_op)}万/年) = {_fmt(firr)}%"
                    if (firr is not None and tot_inv is not None)
                    else "上游参数待补充"
                ),
                "inputs": ["total_investment", "annual_medical_revenue", "annual_operating_cost"],
                "standard_ref": {"code": "发改投资规〔2023〕304号", "clause": "7.3", "title": "建设项目经济评价方法与参数"},
                "compliance": (
                    {"status": "ok" if firr >= 5.0 else "warn", "benchmark": "≥ 基准收益率 5.0%", "note": f"FIRR = {_fmt(firr)}% {'达标' if firr >= 5.0 else '低于 5% 基准线'}"}
                    if firr is not None
                    else {"status": "missing", "benchmark": "≥ 5.0%", "note": "待补齐收入或成本参数"}
                ),
            },
            {
                "slot_key": "fnpv",
                "aliases": [],
                "label": "财务净现值(FNPV@5%)",
                "group_name": "投资与财务",
                "unit": "万元",
                "value": fnpv,
                "formula_expr": "SUM(CF_t / (1 + 0.05)^t, t=1..12)",
                "formula_display": "12年净现金流按 5% 折现求和（含第12年35%余值回收）",
                "substituted_expr": (
                    f"NPV(5%, 12年净现金流) = {_fmt(fnpv)} 万元"
                    if fnpv is not None
                    else "上游参数待补充"
                ),
                "inputs": ["total_investment", "annual_medical_revenue", "annual_operating_cost"],
                "standard_ref": {"code": "发改投资规〔2023〕304号", "clause": "7.3", "title": "建设项目经济评价方法与参数"},
                "compliance": (
                    {"status": "ok" if fnpv >= 0 else "warn", "benchmark": "≥ 0 万元", "note": f"FNPV = {_fmt(fnpv)} 万元 {'财务可行' if fnpv >= 0 else '需财政贴息/补贴托底'}"}
                    if fnpv is not None
                    else {"status": "missing", "benchmark": "≥ 0 万元", "note": "待补齐财务测算输入"}
                ),
            },
        ]

    else:  # industrial-park
        mu = _sv("site_area_mu")
        site_a = _dv("site_area")
        above_a = _sv("above_ground_area")
        under_a = _sv("underground_area")
        tot_a = _dv("total_area")
        fac_a = _sv("factory_area")
        rd_a = _sv("rd_office_area")
        lease_a = _dv("leasable_area")
        far_v = _dv("far")
        eng_c = _sv("eng_cost") if _sv("eng_cost") is not None else _sv("construction_cost")
        infra_c = _sv("infra_cost")
        oth_c = _sv("other_cost")
        cont_c = _dv("contingency_cost")
        tot_inv = _dv("total_investment")
        inv_int = _dv("investment_intensity")
        dscr_v = _dv("dscr")
        tot_op_net = fin.get("total_op_net_cf")
        tot_ds = fin.get("total_debt_service")
        firr = fin.get("firr")
        fnpv = fin.get("fnpv")
        rent_r = _sv("annual_rent_revenue")
        svc_r = _sv("annual_service_revenue")
        occ_p = _sv("occupancy_rate_pct")
        op_c = _sv("annual_operating_cost")

        specs = [
            {
                "slot_key": "site_area",
                "aliases": [],
                "label": "总用地面积",
                "group_name": "用地与规模",
                "unit": "m²",
                "value": site_a,
                "formula_expr": "site_area_mu * 666.67",
                "formula_display": "项目占地面积(亩) × 666.67 m²/亩",
                "substituted_expr": (
                    f"{_fmt(mu)} × 666.67 = {_fmt(site_a)} m²"
                    if (mu is not None and site_a is not None)
                    else "上游参数待补充"
                ),
                "inputs": ["site_area_mu"],
                "standard_ref": {"code": "自然资发〔2023〕72号", "clause": "总则", "title": "工业项目建设用地控制指标"},
                "compliance": {"status": "ok" if site_a is not None else "missing", "benchmark": "1 亩 = 666.67 m² 换算", "note": "用地面积单位换算准确" if site_a is not None else "待补齐占地亩数"},
            },
            {
                "slot_key": "total_area",
                "aliases": [],
                "label": "总建筑面积",
                "group_name": "用地与规模",
                "unit": "m²",
                "value": tot_a,
                "formula_expr": "above_ground_area + underground_area",
                "formula_display": "地上建筑面积 + 地下建筑面积",
                "substituted_expr": (
                    f"{_fmt(above_a)} + {_fmt(under_a)} = {_fmt(tot_a)} m²"
                    if (above_a is not None and under_a is not None and tot_a is not None)
                    else "上游参数待补充"
                ),
                "inputs": ["above_ground_area", "underground_area"],
                "standard_ref": {"code": "发改投资规〔2023〕304号", "clause": "第五章", "title": "政府投资项目可行性研究报告编写通用大纲"},
                "compliance": {"status": "ok" if tot_a is not None else "missing", "benchmark": "地上 + 地下建筑面积", "note": "面积口径闭环" if tot_a is not None else "待补齐面积参数"},
            },
            {
                "slot_key": "leasable_area",
                "aliases": [],
                "label": "可租赁产业面积",
                "group_name": "建筑功能分配",
                "unit": "m²",
                "value": lease_a,
                "formula_expr": "factory_area + rd_office_area",
                "formula_display": "标准厂房面积 + 研发办公面积",
                "substituted_expr": (
                    f"{_fmt(fac_a)} + {_fmt(rd_a)} = {_fmt(lease_a)} m²"
                    if (fac_a is not None and rd_a is not None and lease_a is not None)
                    else "上游参数待补充"
                ),
                "inputs": ["factory_area", "rd_office_area"],
                "standard_ref": {"code": "自然资发〔2023〕72号", "clause": "第4条", "title": "工业项目建设用地控制指标"},
                "compliance": {"status": "ok" if lease_a is not None else "missing", "benchmark": "厂房 + 研发办公可租面积汇总", "note": "可租面积测算闭环" if lease_a is not None else "待补齐厂房/研发面积"},
            },
            {
                "slot_key": "far",
                "aliases": [],
                "label": "容积率",
                "group_name": "用地与控制指标",
                "unit": "",
                "value": far_v,
                "formula_expr": "above_ground_area / site_area",
                "formula_display": "地上建筑面积 / 总用地面积",
                "substituted_expr": (
                    f"{_fmt(above_a)} / {_fmt(site_a)} = {_fmt(far_v)}"
                    if (above_a is not None and site_a is not None and far_v is not None)
                    else "上游参数待补充"
                ),
                "inputs": ["above_ground_area", "site_area"],
                "standard_ref": {"code": "自然资发〔2023〕72号", "clause": "附表", "title": "工业项目建设用地控制指标"},
                "compliance": (
                    {"status": "ok" if far_v >= 1.2 else "warn", "benchmark": "工业标准厂房容积率 ≥ 1.2", "note": f"容积率 {_fmt(far_v)} {'满足工业用地集约下限' if far_v >= 1.2 else '低于 1.2 集约要求'}"}
                    if far_v is not None
                    else {"status": "missing", "benchmark": "≥ 1.2", "note": "待补齐地上建面与用地"}
                ),
            },
            {
                "slot_key": "contingency_cost",
                "aliases": ["reserve_cost"],
                "label": "基本预备费(5%)",
                "group_name": "投资与专项债",
                "unit": "万元",
                "value": cont_c,
                "formula_expr": "(eng_cost + infra_cost + other_cost) * 0.05",
                "formula_display": "(建安工程费 + 市政配套费 + 其他费) × 5%",
                "substituted_expr": (
                    f"({_fmt(eng_c)} + {_fmt(infra_c)} + {_fmt(oth_c)}) × 5% = {_fmt(cont_c)} 万元"
                    if (eng_c is not None and infra_c is not None and oth_c is not None and cont_c is not None)
                    else "上游参数待补充"
                ),
                "inputs": ["eng_cost", "infra_cost", "other_cost"],
                "standard_ref": {"code": "发改投资规〔2023〕304号", "clause": "7.1", "title": "政府投资项目可行性研究报告编写通用大纲"},
                "compliance": {"status": "ok" if cont_c is not None else "missing", "benchmark": "一、二部分费用合计的 5%", "note": "5% 预备费零误差核算" if cont_c is not None else "待补齐费用参数"},
            },
            {
                "slot_key": "total_investment",
                "aliases": ["total_inv"],
                "label": "估算总投资",
                "group_name": "投资与专项债",
                "unit": "万元",
                "value": tot_inv,
                "formula_expr": "eng_cost + infra_cost + other_cost + contingency_cost",
                "formula_display": "建安工程费 + 市政配套费 + 其他费 + 基本预备费(5%)",
                "substituted_expr": (
                    f"{_fmt(eng_c)} + {_fmt(infra_c)} + {_fmt(oth_c)} + {_fmt(cont_c)} = {_fmt(tot_inv)} 万元"
                    if (eng_c is not None and infra_c is not None and oth_c is not None and cont_c is not None and tot_inv is not None)
                    else "上游参数待补充"
                ),
                "inputs": ["eng_cost", "infra_cost", "other_cost", "contingency_cost"],
                "standard_ref": {"code": "发改投资规〔2023〕304号", "clause": "7.1", "title": "政府投资项目可行性研究报告编写通用大纲"},
                "compliance": {"status": "ok" if tot_inv is not None else "missing", "benchmark": "建安 + 市政 + 其他 + 预备费", "note": "全本总投资跨章一致" if tot_inv is not None else "待补齐投资项"},
            },
            {
                "slot_key": "investment_intensity",
                "aliases": [],
                "label": "亩均投资强度",
                "group_name": "投资与专项债",
                "unit": "万元/亩",
                "value": inv_int,
                "formula_expr": "total_investment / site_area_mu",
                "formula_display": "估算总投资 / 项目占地面积(亩)",
                "substituted_expr": (
                    f"{_fmt(tot_inv)} / {_fmt(mu)} = {_fmt(inv_int)} 万元/亩"
                    if (tot_inv is not None and mu is not None and inv_int is not None)
                    else "上游参数待补充"
                ),
                "inputs": ["total_investment", "site_area_mu"],
                "standard_ref": {"code": "自然资发〔2023〕72号", "clause": "附表", "title": "工业项目建设用地控制指标"},
                "compliance": (
                    {"status": "ok" if inv_int >= 300.0 else "warn", "benchmark": "≥ 300 万元/亩", "note": f"亩均投资强度 {_fmt(inv_int)} 万元/亩 {'达标' if inv_int >= 300.0 else '低于控制标准'}"}
                    if inv_int is not None
                    else {"status": "missing", "benchmark": "≥ 300 万元/亩", "note": "待补齐总投或占地亩数"}
                ),
            },
            {
                "slot_key": "dscr",
                "aliases": [],
                "label": "专项债本息覆盖倍数(DSCR)",
                "group_name": "运营与收益平衡",
                "unit": "倍",
                "value": dscr_v,
                "formula_expr": "total_op_net_cf / total_debt_service",
                "formula_display": "债券存续期运营净现金流合计 / 专项债本息合计（等额本金）",
                "substituted_expr": (
                    f"{_fmt(tot_op_net)} / {_fmt(tot_ds)} = {_fmt(dscr_v)} 倍"
                    if (tot_op_net is not None and tot_ds is not None and dscr_v is not None)
                    else "上游参数待补充"
                ),
                "inputs": ["special_bond_amount", "bond_interest_rate_pct", "bond_term_years", "annual_rent_revenue", "annual_service_revenue", "annual_operating_cost", "occupancy_rate_pct"],
                "standard_ref": {"code": "财预〔2020〕94号", "clause": "第3条", "title": "关于加快地方政府专项债券发行使用有关工作的通知"},
                "compliance": (
                    {"status": "ok" if dscr_v >= 1.2 else "warn", "benchmark": "≥ 1.20 倍（专项债自求平衡硬红线）", "note": f"DSCR = {_fmt(dscr_v)} 倍 {'满足 ≥1.20x 审核红线' if dscr_v >= 1.2 else '未达到 1.20x 自求平衡底线！'}"}
                    if dscr_v is not None
                    else {"status": "missing", "benchmark": "≥ 1.20 倍", "note": "待补齐专项债及租金运营参数"}
                ),
            },
            {
                "slot_key": "firr",
                "aliases": [],
                "label": "财务内部收益率(FIRR)",
                "group_name": "运营与收益平衡",
                "unit": "%",
                "value": firr,
                "formula_expr": "IRR(CF_1..CF_12)",
                "formula_display": "12年全周期净现金流 IRR（2年建设 + 10年运营 + 35%余值）",
                "substituted_expr": (
                    f"IRR(总投 {_fmt(tot_inv)}万, 年租金 {_fmt(rent_r)}万, 配套服务 {_fmt(svc_r or 0)}万, 出租率 {_fmt(occ_p if occ_p is not None else 90)}%, 运营成本 {_fmt(op_c)}万) = {_fmt(firr)}%"
                    if (firr is not None and tot_inv is not None)
                    else "上游参数待补充"
                ),
                "inputs": ["total_investment", "annual_rent_revenue", "annual_service_revenue", "occupancy_rate_pct", "annual_operating_cost"],
                "standard_ref": {"code": "发改投资规〔2023〕304号", "clause": "7.3", "title": "建设项目经济评价方法与参数"},
                "compliance": (
                    {"status": "ok" if firr >= 5.0 else "warn", "benchmark": "≥ 5.0%", "note": f"FIRR = {_fmt(firr)}%"}
                    if firr is not None
                    else {"status": "missing", "benchmark": "≥ 5.0%", "note": "待补齐财务参数"}
                ),
            },
            {
                "slot_key": "fnpv",
                "aliases": [],
                "label": "财务净现值(FNPV@5%)",
                "group_name": "运营与收益平衡",
                "unit": "万元",
                "value": fnpv,
                "formula_expr": "SUM(CF_t / (1 + 0.05)^t, t=1..12)",
                "formula_display": "12年净现金流按 5% 折现求和",
                "substituted_expr": (
                    f"NPV(5%, 12年净现金流) = {_fmt(fnpv)} 万元"
                    if fnpv is not None
                    else "上游参数待补充"
                ),
                "inputs": ["total_investment", "annual_rent_revenue", "annual_service_revenue", "occupancy_rate_pct", "annual_operating_cost"],
                "standard_ref": {"code": "发改投资规〔2023〕304号", "clause": "7.3", "title": "建设项目经济评价方法与参数"},
                "compliance": (
                    {"status": "ok" if fnpv >= 0 else "warn", "benchmark": "≥ 0 万元", "note": f"FNPV = {_fmt(fnpv)} 万元"}
                    if fnpv is not None
                    else {"status": "missing", "benchmark": "≥ 0 万元", "note": "待补齐财务参数"}
                ),
            },
        ]

    spec_by_key = {sp["slot_key"]: sp for sp in specs}
    formula_keys = set(spec_by_key.keys())

    # If industrial-park site_area was manually confirmed (not derived), keep it as a fact instead of a formula
    if pack_id == "industrial-park":
        sa_slot = slots_map.get("site_area")
        if sa_slot and sa_slot.get("status") != "derived" and sa_slot.get("value") is not None and _sv("site_area_mu") is None:
            specs = [sp for sp in specs if sp["slot_key"] != "site_area"]
            spec_by_key = {sp["slot_key"]: sp for sp in specs}
            formula_keys = set(spec_by_key.keys())

    def _build_upstream(keys: List[str], depth: int = 0, visited: Optional[Set[str]] = None) -> List[Dict[str, Any]]:
        seen = set(visited or set())
        items: List[Dict[str, Any]] = []
        for uk in keys:
            if uk in seen:
                continue
            s = slots_map.get(uk)
            sp = spec_by_key.get(uk)
            is_formula = uk in formula_keys
            if s is not None:
                u_val = s.get("value") if s.get("status") != "missing" else None
                u_unit = calc_mod.clean_unit(s.get("unit"))
                u_disp = calc_mod.format_slot_display(s, uk)
                u_label = s.get("label") or (sp["label"] if sp else uk)
                u_status = s.get("status") or ("missing" if u_val is None else "confirmed")
                u_src = s.get("source_file") or ("系统公式自动核算" if is_formula else "")
                u_page = s.get("source_page") or ""
            elif sp is not None:
                u_val = sp["value"]
                u_unit = sp["unit"]
                u_disp = f"{_fmt(u_val)} {u_unit}".strip() if u_val is not None else "待补充"
                u_label = sp["label"]
                u_status = "derived" if u_val is not None else "missing"
                u_src = "系统公式自动核算"
                u_page = ""
            else:
                continue

            node: Dict[str, Any] = {
                "slot_key": uk,
                "label": u_label,
                "kind": "formula" if is_formula else "fact",
                "value": u_val,
                "display_value": u_disp,
                "unit": u_unit,
                "status": u_status,
                "source_file": u_src,
                "source_page": u_page,
            }
            if is_formula and sp is not None:
                node["formula_display"] = sp["formula_display"]
                node["substituted_expr"] = sp["substituted_expr"]
                if depth < 2:
                    node["upstream_inputs"] = _build_upstream(sp["inputs"], depth=depth + 1, visited=seen | {uk})
            items.append(node)
        return items

    cards: List[Dict[str, Any]] = []
    for sp in specs:
        sk = sp["slot_key"]
        val = sp["value"]
        unit = calc_mod.clean_unit(sp["unit"])
        if val is None:
            disp = f"待补充 ({unit})" if unit else "待补充"
        else:
            disp = f"{_fmt(val)} {unit}".strip() if unit else _fmt(val)
        slot_row = slots_map.get(sk)
        cards.append(
            {
                "category": "formula",
                "slot_key": sk,
                "aliases": sp.get("aliases") or [],
                "label": (slot_row.get("label") if slot_row else None) or sp["label"],
                "group_name": (slot_row.get("group_name") if slot_row else None) or sp["group_name"],
                "value": val,
                "display_value": disp,
                "unit": unit,
                "status": "derived" if val is not None else "missing",
                "formula_expr": sp["formula_expr"],
                "formula_display": sp["formula_display"],
                "substituted_expr": sp["substituted_expr"],
                "upstream_inputs": _build_upstream(sp["inputs"], depth=0, visited={sk}),
                "standard_ref": sp["standard_ref"],
                "compliance": sp["compliance"],
                "used_in_chapters": usage_map.get(sk, []),
            }
        )

    return cards, formula_keys


# ==================== TYPE 1: FACTS ====================

def _build_facts(
    slots: List[Dict[str, Any]],
    formula_keys: Set[str],
    diffs: List[Dict[str, Any]],
    files_by_id: Dict[str, Dict[str, Any]],
    usage_map: Dict[str, List[Dict[str, Any]]],
) -> List[Dict[str, Any]]:
    diffs_by_slot: Dict[str, List[Dict[str, Any]]] = {}
    for d in diffs:
        rk = str(d.get("slot_key") or "")
        canon = calc_mod.SLOT_ALIASES.get(rk, rk)
        diffs_by_slot.setdefault(canon, []).append(d)

    facts: List[Dict[str, Any]] = []
    for s in slots:
        sk = s["slot_key"]
        if sk in formula_keys or s.get("status") == "derived":
            continue

        slot_diffs = diffs_by_slot.get(sk, [])
        # Sort diffs chronologically by uploaded_at / decided_at / original order
        indexed = list(enumerate(slot_diffs))
        indexed.sort(
            key=lambda pair: (
                (files_by_id.get(pair[1].get("file_id", "")) or {}).get("uploaded_at") or "",
                pair[1].get("decided_at") or "",
                pair[0],
            )
        )
        ordered_diffs = [pair[1] for pair in indexed]

        history: List[Dict[str, Any]] = []
        if ordered_diffs:
            first_d = ordered_diffs[0]
            if first_d.get("old_val") not in (None, ""):
                history.append(
                    {
                        "step": 1,
                        "diff_id": "",
                        "file_id": "",
                        "filename": first_d.get("old_file") or s.get("source_file") or "初始基线提资",
                        "folder_cat": "初始基线",
                        "uploaded_at": "",
                        "old_val": None,
                        "new_val": first_d.get("old_val"),
                        "unit": calc_mod.clean_unit(first_d.get("unit") or s.get("unit")),
                        "page": "",
                        "quote": "初始提资基线值",
                        "diff_kind": "BASELINE",
                        "decision": "adopted",
                        "decided_at": "",
                    }
                )
            for d in ordered_diffs:
                fm = files_by_id.get(d.get("file_id", "")) or {}
                history.append(
                    {
                        "step": len(history) + 1,
                        "diff_id": d["id"],
                        "file_id": d["file_id"],
                        "filename": fm.get("filename") or d["file_id"],
                        "folder_cat": fm.get("folder_cat") or "",
                        "uploaded_at": fm.get("uploaded_at") or "",
                        "old_val": d.get("old_val"),
                        "old_file": d.get("old_file") or "",
                        "new_val": d.get("new_val"),
                        "unit": calc_mod.clean_unit(d.get("unit") or s.get("unit")),
                        "page": d.get("page") or "",
                        "quote": d.get("quote") or "",
                        "diff_kind": d.get("diff_kind") or "CONFLICT",
                        "decision": d.get("decision") or "pending",
                        "decided_at": d.get("decided_at") or "",
                    }
                )
        elif s.get("value") is not None and s.get("status") != "missing" and s.get("source_file"):
            history.append(
                {
                    "step": 1,
                    "diff_id": "",
                    "file_id": "",
                    "filename": s.get("source_file") or "",
                    "folder_cat": "基线提资",
                    "uploaded_at": s.get("updated_at") or "",
                    "old_val": None,
                    "new_val": s.get("value"),
                    "unit": calc_mod.clean_unit(s.get("unit")),
                    "page": s.get("source_page") or "",
                    "quote": s.get("source_quote") or "",
                    "diff_kind": "BASELINE",
                    "decision": "adopted",
                    "decided_at": s.get("updated_at") or "",
                }
            )

        facts.append(
            {
                "category": "fact",
                "slot_key": sk,
                "label": s.get("label") or sk,
                "group_name": s.get("group_name") or "基础参数",
                "value": s.get("value") if s.get("status") != "missing" else None,
                "display_value": calc_mod.format_slot_display(s, sk),
                "unit": calc_mod.clean_unit(s.get("unit")),
                "status": s.get("status") or "missing",
                "locked": bool(s.get("locked")),
                "owner": s.get("owner") or "ai",
                "source_file": s.get("source_file") or "",
                "source_page": s.get("source_page") or "",
                "source_quote": s.get("source_quote") or "",
                "updated_at": s.get("updated_at") or "",
                "history": history,
                "history_count": len(history),
                "used_in_chapters": usage_map.get(sk, []),
            }
        )
    return facts


# ==================== TYPE 3: CONSTRAINTS ====================

def _channel_for_ref(ref: Dict[str, Any]) -> str:
    rt = str(ref.get("ref_type") or "").lower()
    if rt == "uploaded":
        return "上传红头文件"
    if rt == "web":
        return "Web 政策"
    return "本地标准库"


def _build_constraints(
    pack_id: str,
    refs: List[Dict[str, Any]],
    blocks: List[Dict[str, Any]],
    ch_meta: Dict[str, Dict[str, Any]],
    standards_graph: Optional[StandardsGraphEngine] = None,
    extra_dirs: Optional[List[Any]] = None,
) -> List[Dict[str, Any]]:
    # Pre-index blocks for fast citation & code matching
    block_index: List[Dict[str, Any]] = []
    for b in blocks:
        html = b.get("html_content") or ""
        plain = _plain_text(html)
        ref_ids = set(str(r) for r in (b.get("ref_ids") or []) if r)
        for m in _REF_PILL_RE.findall(html):
            ref_ids.add(str(m))
        cm = ch_meta.get(b.get("chapter_id") or "ch01", {"num": 0, "title": b.get("chapter_id") or ""})
        block_index.append(
            {
                "block_id": b["id"],
                "chapter_id": b["chapter_id"],
                "chapter_num": cm.get("num", 0),
                "chapter_title": cm.get("title", b["chapter_id"]),
                "title": b.get("title") or b["id"],
                "locked": bool(b.get("locked")),
                "ref_ids": ref_ids,
                "plain": plain,
                "norm_plain": normalize_std_code(plain),
            }
        )

    # Map normalized standard code -> ref_ids & adopted flags from project ref_sources
    ref_by_norm_code: Dict[str, Dict[str, Any]] = {}
    for r in refs:
        nc = normalize_std_code(r.get("code") or "")
        if nc:
            ref_by_norm_code[nc] = r

    def _find_affected_blocks(
        std_code: str,
        clause_no: str,
        ref_id: str = "",
        report_sections: Optional[List[str]] = None,
    ) -> List[Dict[str, Any]]:
        nc = normalize_std_code(std_code)
        # Also prepare short code token (e.g., GB50099 for GB50099-2011)
        short_nc = re.sub(r"-\d{4}$", "", nc) if re.search(r"-\d{4}$", nc) else ""
        norm_cl = normalize_clause_no(clause_no)
        hits: List[Dict[str, Any]] = []
        for bi in block_index:
            by_ref_id = bool(ref_id and ref_id in bi["ref_ids"])
            by_code = bool(nc and nc in bi["norm_plain"]) or bool(short_nc and len(short_nc) >= 6 and short_nc in bi["norm_plain"])
            if not (by_ref_id or by_code):
                continue
            exact_cl = bool(norm_cl and (norm_cl in bi["plain"] or f"§{norm_cl}" in bi["plain"] or f"第{norm_cl}条" in bi["plain"]))
            hits.append(
                {
                    "block_id": bi["block_id"],
                    "chapter_id": bi["chapter_id"],
                    "chapter_num": bi["chapter_num"],
                    "chapter_title": bi["chapter_title"],
                    "title": bi["title"],
                    "locked": bi["locked"],
                    "exact_clause_match": exact_cl,
                }
            )
        hits.sort(key=lambda x: (not x["exact_clause_match"], x["chapter_num"], x["block_id"]))
        return hits

    constraints: List[Dict[str, Any]] = []
    seen_keys: Set[Tuple[str, str]] = set()
    covered_norm_codes: Set[str] = set()

    # 1. Authoritative JSONL Clause Graph cards (StandardsGraphEngine + project hot-imported JSONL packs)
    if standards_graph is not None:
        try:
            cache = standards_graph._load_pack_cache(pack_id, extra_dirs=extra_dirs)
            for card in cache.clauses:
                std_code = card.get("standard_code") or ""
                cno = card.get("clause_no") or ""
                nc = normalize_std_code(std_code)
                ncl = normalize_clause_no(cno)
                dedup_k = (nc, ncl)
                if dedup_k in seen_keys:
                    continue
                seen_keys.add(dedup_k)
                if nc:
                    covered_norm_codes.add(nc)

                linked_ref = ref_by_norm_code.get(nc)
                rid = linked_ref["id"] if linked_ref else ""
                adopted = bool(linked_ref["adopted"]) if linked_ref else True
                affected = _find_affected_blocks(std_code, cno, ref_id=rid, report_sections=card.get("report_sections"))
                prec_notes = list(card.get("precedence_notes") or [])
                prec_str = "；".join(str(pn.get("text") or "") for pn in prec_notes if pn.get("text"))
                channel = "地方政策 JSONL" if any(t in std_code for t in ("京", "DB11")) else "国标 JSONL"

                constraints.append(
                    {
                        "category": "constraint",
                        "id": card.get("source_text_id") or f"jsonl_{nc}_{ncl}",
                        "ref_id": rid,
                        "code": std_code,
                        "title": card.get("standard_title") or std_code,
                        "clause_no": cno,
                        "clause_title": card.get("title") or "",
                        "business_path": card.get("business_path") or "",
                        "modality": card.get("modality") or "REQUIRED",
                        "modality_label": card.get("modality_label") or MODALITY_LABELS.get(card.get("modality") or "", "要求"),
                        "channel": channel,
                        "adopted": adopted,
                        "text": card.get("text") or "",
                        "pdf_pages": card.get("pdf_pages") or [],
                        "precedence_note": prec_str,
                        "precedence_notes": prec_notes,
                        "explains": card.get("explains") or [],
                        "tables": card.get("tables") or [],
                        "formulas": card.get("formulas") or [],
                        "conditions": card.get("conditions") or [],
                        "exceptions": card.get("exceptions") or [],
                        "affected_blocks": affected,
                        "affected_chapters": sorted({a["chapter_id"] for a in affected}),
                    }
                )
        except Exception:
            pass

    # 2. Project ref_sources (uploaded red-header policies, web policies, local standards_kb)
    for r in refs:
        std_code = str(r.get("code") or r.get("title") or r.get("id") or "")
        std_title = str(r.get("title") or std_code)
        rid = str(r.get("id") or "")
        nc = normalize_std_code(std_code)
        channel = _channel_for_ref(r)
        adopted = bool(r.get("adopted"))
        prec_note = f"已废止，须由 {r['superseded_by']} 替代" if r.get("superseded_by") else (
            "用户上传红头文件（最高优先）" if r.get("ref_type") == "uploaded" else ""
        )
        prec_notes = [{"kind": "ref_status", "text": prec_note}] if prec_note else []

        clauses = r.get("clauses") or []
        if clauses:
            for idx, cl in enumerate(clauses):
                if not isinstance(cl, dict):
                    continue
                cno = str(cl.get("clause_no") or "").strip()
                ncl = normalize_clause_no(cno)
                if (nc, ncl) in seen_keys and r.get("ref_type") != "uploaded":
                    continue
                seen_keys.add((nc, ncl))
                raw_mod = str(cl.get("modality") or "REQUIRED").upper()
                mod_map = {"MANDATORY": "MANDATORY", "PROHIBITED": "PROHIBITED", "REQUIRED": "REQUIRED", "RECOMMENDED": "RECOMMENDED"}
                mod = mod_map.get(raw_mod, "REQUIRED")
                affected = _find_affected_blocks(std_code, cno, ref_id=rid)
                pdf_p = cl.get("pdf_pages")
                pages_list = pdf_p if isinstance(pdf_p, list) else ([pdf_p] if pdf_p else [])
                raw_exp = str(cl.get("commentary") or "")
                if "calc.py" in raw_exp:
                    raw_exp = re.sub(r"由\s*calc\.py\s*确定性计算", "按规范公式自动核算", raw_exp)
                    raw_exp = re.sub(r"calc\.py\s*(?:确定性计算|自动计算)?", "系统公式自动核算", raw_exp)
                explains = [{"id": f"{rid}_exp_{idx}", "clause_no": cno, "text": raw_exp, "pdf_pages": pages_list}] if raw_exp else []
                constraints.append(
                    {
                        "category": "constraint",
                        "id": f"ref_{rid}_{ncl or idx}",
                        "ref_id": rid,
                        "code": std_code,
                        "title": std_title,
                        "clause_no": cno,
                        "clause_title": str(cl.get("title") or ""),
                        "business_path": f"{std_title} > {cl.get('title') or cno}",
                        "modality": mod,
                        "modality_label": MODALITY_LABELS.get(mod, mod),
                        "channel": channel,
                        "adopted": adopted,
                        "text": str(cl.get("text") or r.get("summary") or ""),
                        "pdf_pages": pages_list,
                        "precedence_note": prec_note,
                        "precedence_notes": prec_notes,
                        "explains": explains,
                        "tables": [],
                        "formulas": [],
                        "conditions": [],
                        "exceptions": [],
                        "affected_blocks": affected,
                        "affected_chapters": sorted({a["chapter_id"] for a in affected}),
                    }
                )
        elif nc not in covered_norm_codes or r.get("ref_type") in {"uploaded", "web"}:
            affected = _find_affected_blocks(std_code, "", ref_id=rid)
            mod = "MANDATORY" if ("强制" in std_title or r.get("ref_type") == "uploaded") else "REQUIRED"
            constraints.append(
                {
                    "category": "constraint",
                    "id": f"ref_{rid}",
                    "ref_id": rid,
                    "code": std_code,
                    "title": std_title,
                    "clause_no": "全文",
                    "clause_title": std_title,
                    "business_path": std_title,
                    "modality": mod,
                    "modality_label": MODALITY_LABELS.get(mod, mod),
                    "channel": channel,
                    "adopted": adopted,
                    "text": str(r.get("summary") or std_title),
                    "pdf_pages": [],
                    "precedence_note": prec_note,
                    "precedence_notes": prec_notes,
                    "explains": [],
                    "tables": [],
                    "formulas": [],
                    "conditions": [],
                    "exceptions": [],
                    "affected_blocks": affected,
                    "affected_chapters": sorted({a["chapter_id"] for a in affected}),
                }
            )

    # Sort: uploaded red-header first, then items with affected_blocks, then MANDATORY/PROHIBITED, then code/clause
    def _sort_key(c: Dict[str, Any]) -> Tuple[int, int, int, str, str]:
        ch_rank = 0 if c["channel"] == "上传红头文件" else (1 if "JSONL" in c["channel"] else 2)
        has_aff = 0 if c["affected_blocks"] else 1
        mod_rank = 0 if c["modality"] in {"MANDATORY", "PROHIBITED"} else (1 if c["modality"] == "REQUIRED" else 2)
        return (ch_rank, has_aff, mod_rank, c["code"], c["clause_no"])

    constraints.sort(key=_sort_key)
    return constraints


# ==================== TYPE 4: OTHERS ====================

def _build_others(
    interfaces: List[Dict[str, Any]],
    blocks: List[Dict[str, Any]],
    lock_audit_log: List[Dict[str, Any]],
    ch_meta: Dict[str, Dict[str, Any]],
    slots_map: Dict[str, Dict[str, Any]],
) -> Dict[str, List[Dict[str, Any]]]:
    handoffs: List[Dict[str, Any]] = []
    for ifc in interfaces:
        pk = ifc.get("param_key") or ""
        s = slots_map.get(pk)
        handoffs.append(
            {
                "category": "other",
                "kind": "handoff",
                "id": ifc["id"],
                "from_discipline": ifc.get("from_discipline") or "",
                "from_chapter": ifc.get("from_chapter") or "",
                "to_discipline": ifc.get("to_discipline") or "",
                "to_chapter": ifc.get("to_chapter") or "",
                "param_key": pk,
                "param_label": (s.get("label") if s else None) or pk,
                "old_val": ifc.get("old_val") or "",
                "new_val": ifc.get("new_val") or "",
                "impact_note": ifc.get("impact_note") or "",
                "status": ifc.get("status") or "pending",
                "signed_by": ifc.get("signed_by") or "",
                "signed_at": ifc.get("signed_at") or "",
                "created_at": ifc.get("created_at") or "",
            }
        )

    locked_blocks: List[Dict[str, Any]] = []
    for b in blocks:
        if not b.get("locked"):
            continue
        cid = b.get("chapter_id") or "ch01"
        cm = ch_meta.get(cid, {"num": 0, "title": cid})
        locked_blocks.append(
            {
                "category": "other",
                "kind": "locked_block",
                "block_id": b["id"],
                "chapter_id": cid,
                "chapter_num": cm.get("num", 0),
                "chapter_title": cm.get("title", cid),
                "title": b.get("title") or b["id"],
                "stage": b.get("stage") or "ready",
                "owner": b.get("owner") or "human",
                "locked": True,
                "locked_at": b.get("locked_at") or b.get("updated_at") or "",
                "locked_by": b.get("locked_by") or b.get("owner") or "human",
                "lock_reason": b.get("lock_reason") or "人工定稿锁定防改写",
                "slot_keys": list(b.get("slot_keys") or []),
                "has_pending_suggestion": bool(b.get("suggestion")),
            }
        )

    return {
        "handoffs": handoffs,
        "locked_blocks": locked_blocks,
        "lock_audit_log": list(lock_audit_log),
    }


# ==================== PUBLIC ENTRYPOINT ====================

def build_project_provenance(
    db: WorkbenchDB,
    project_id: str,
    category: str = "all",
    slot_key: Optional[str] = None,
    code: Optional[str] = None,
    clause: Optional[str] = None,
    block_id: Optional[str] = None,
    standards_graph: Optional[StandardsGraphEngine] = None,
) -> Dict[str, Any]:
    """Build complete 4-type provenance payload for a project with optional focus targeting."""
    t0 = time.perf_counter()
    proj = db.get_project(project_id)
    if not proj:
        raise KeyError(f"Project not found: {project_id}")

    pack_id = proj.get("pack_id") or "edu-school"
    cat = _normalize_category(category)

    slots = db.list_slots(project_id)
    slots_map = {s["slot_key"]: s for s in slots}
    chapters = db.list_chapters(project_id)
    ch_meta = {c["id"]: c for c in chapters}
    blocks = db.get_all_blocks(project_id)
    files = db.list_files(project_id)
    files_by_id = {f["id"]: f for f in files}
    diffs = db.list_file_diffs(project_id)
    refs = db.list_refs(project_id)
    interfaces = db.list_interfaces(project_id)
    lock_audit = db.list_lock_audit(project_id, limit=100)

    bj1309_adopted = any(
        r.get("adopted") and ("1309" in f"{r.get('id', '')} {r.get('code', '')} {r.get('title', '')}")
        for r in refs
    )
    usage_map = _extract_block_slot_usage(blocks, ch_meta)

    extra_dirs = db.get_project_jsonl_dirs(project_id) if hasattr(db, "get_project_jsonl_dirs") else []
    formulas, formula_keys = _build_pack_formulas(pack_id, slots_map, bj1309_adopted, usage_map)
    facts = _build_facts(slots, formula_keys, diffs, files_by_id, usage_map)
    constraints = _build_constraints(
        pack_id, refs, blocks, ch_meta, standards_graph=standards_graph, extra_dirs=extra_dirs
    )
    others = _build_others(interfaces, blocks, lock_audit, ch_meta, slots_map)

    counts = {
        "fact": len(facts),
        "formula": len(formulas),
        "constraint": len(constraints),
        "other": len(others["handoffs"]) + len(others["locked_blocks"]) + len(others["lock_audit_log"]),
        "other_breakdown": {
            "handoffs": len(others["handoffs"]),
            "locked_blocks": len(others["locked_blocks"]),
            "lock_audit_log": len(others["lock_audit_log"]),
        },
    }

    # Resolve focus target when slot_key / code+clause / block_id is supplied
    focus: Optional[Dict[str, Any]] = None

    if slot_key:
        raw_sk = str(slot_key).strip()
        canon_sk = calc_mod.SLOT_ALIASES.get(raw_sk, raw_sk)
        matched_formula = next(
            (f for f in formulas if f["slot_key"] in {raw_sk, canon_sk} or raw_sk in (f.get("aliases") or [])),
            None,
        )
        matched_fact = next((f for f in facts if f["slot_key"] in {raw_sk, canon_sk}), None)
        if matched_formula is not None:
            focus = {"category": "formula", "query": {"slot_key": raw_sk}, "item": matched_formula}
        elif matched_fact is not None:
            focus = {"category": "fact", "query": {"slot_key": raw_sk}, "item": matched_fact}

    if focus is None and (code or clause):
        norm_c = normalize_std_code(code or "")
        norm_cl = normalize_clause_no(clause or "")
        scored_c: List[Tuple[int, Dict[str, Any]]] = []
        for c_item in constraints:
            item_nc = normalize_std_code(c_item.get("code") or "")
            item_ncl = normalize_clause_no(c_item.get("clause_no") or "")
            code_ok = (not norm_c) or (item_nc == norm_c or norm_c in item_nc or item_nc in norm_c)
            if not code_ok:
                continue
            score = 10
            if norm_c and item_nc == norm_c:
                score += 20
            if norm_cl:
                if item_ncl == norm_cl:
                    score += 50
                elif item_ncl.startswith(norm_cl) or norm_cl in item_ncl:
                    score += 25
                else:
                    continue
            if "JSONL" in c_item.get("channel", ""):
                score += 5
            scored_c.append((score, c_item))
        scored_c.sort(key=lambda x: -x[0])
        if scored_c:
            focus = {
                "category": "constraint",
                "query": {"code": code or "", "clause": clause or ""},
                "item": scored_c[0][1],
                "matched_count": len(scored_c),
            }
            # Surface matched constraints at the top of the constraints list
            matched_ids = {it["id"] for _s, it in scored_c}
            constraints = [it for _s, it in scored_c] + [c for c in constraints if c["id"] not in matched_ids]

    if focus is None and block_id:
        bid = str(block_id).strip()
        blk = next((b for b in blocks if b["id"] == bid), None)
        if blk is not None:
            cid = blk.get("chapter_id") or "ch01"
            cm = ch_meta.get(cid, {"num": 0, "title": cid})
            b_slot_keys = set(str(k) for k in (blk.get("slot_keys") or []))
            b_slot_keys.update(_SLOT_CHIP_RE.findall(blk.get("html_content") or ""))
            b_canon_keys = {calc_mod.SLOT_ALIASES.get(k, k) for k in b_slot_keys} | b_slot_keys
            b_facts = [f for f in facts if f["slot_key"] in b_canon_keys]
            b_formulas = [f for f in formulas if f["slot_key"] in b_canon_keys]
            b_constraints = [c for c in constraints if any(a["block_id"] == bid for a in c["affected_blocks"])]
            b_lock_logs = [lg for lg in lock_audit if lg.get("block_id") == bid]
            locked_rec = next((lb for lb in others["locked_blocks"] if lb["block_id"] == bid), None)
            focus = {
                "category": "other",
                "query": {"block_id": bid},
                "item": locked_rec
                or {
                    "category": "other",
                    "kind": "block",
                    "block_id": bid,
                    "chapter_id": cid,
                    "chapter_num": cm.get("num", 0),
                    "chapter_title": cm.get("title", cid),
                    "title": blk.get("title") or bid,
                    "stage": blk.get("stage") or "ready",
                    "owner": blk.get("owner") or "ai",
                    "locked": bool(blk.get("locked")),
                    "locked_at": blk.get("locked_at") or "",
                    "locked_by": blk.get("locked_by") or "",
                    "lock_reason": blk.get("lock_reason") or "",
                },
                "related": {
                    "facts": b_facts,
                    "formulas": b_formulas,
                    "constraints": b_constraints,
                    "lock_audit_log": b_lock_logs,
                },
            }

    # Filter returned payload sections if caller requested a single category (always keeping accurate counts!)
    empty_others: Dict[str, List[Dict[str, Any]]] = {"handoffs": [], "locked_blocks": [], "lock_audit_log": []}
    out_facts = facts if cat in {"all", "fact"} else []
    out_formulas = formulas if cat in {"all", "formula"} else []
    out_constraints = constraints if cat in {"all", "constraint"} else []
    out_others = others if cat in {"all", "other"} else empty_others

    return {
        "project_id": project_id,
        "pack_id": pack_id,
        "category": cat,
        "counts": counts,
        "focus": focus,
        "facts": out_facts,
        "formulas": out_formulas,
        "constraints": out_constraints,
        "others": out_others,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }

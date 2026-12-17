"""Audit-ready 7-sheet live-formula Excel (.xlsx) workbook generator for all 3 industry packs
(`edu-school`, `hospital`, `industrial-park`).

Every derived metric, subtotal, percentage share, compliance check (`=IF(...)`),
12-year cash flow, `=IRR(...)`, `=NPV(...)`, special-bond DSCR, and 2D sensitivity matrix
is written as a genuine Excel formula referencing editable blue input cells on Sheet 1.
"""
from __future__ import annotations

import io
import math
import re
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from . import calc as calc_mod
from .db import WorkbenchDB, parse_numeric

# ==================== CONSULTING WORKBOOK STYLES ====================

FONT_NAME = "Microsoft YaHei"

FILL_BANNER = PatternFill("solid", fgColor="1F3A4D")
FILL_SUBTITLE = PatternFill("solid", fgColor="F1F5F9")
FILL_HEADER = PatternFill("solid", fgColor="294654")
FILL_INPUT = PatternFill("solid", fgColor="EFF6FF")
FILL_MISSING = PatternFill("solid", fgColor="FEF9C3")
FILL_ZEBRA = PatternFill("solid", fgColor="F8FAFC")
FILL_WHITE = PatternFill("solid", fgColor="FFFFFF")
FILL_SUBTOTAL = PatternFill("solid", fgColor="E8F0F5")
FILL_TOTAL = PatternFill("solid", fgColor="D9E6EE")
FILL_SECTION = PatternFill("solid", fgColor="EDF2F7")

FONT_BANNER = Font(name=FONT_NAME, size=13, bold=True, color="FFFFFF")
FONT_SUBTITLE = Font(name=FONT_NAME, size=9.5, italic=True, color="475569")
FONT_HEADER = Font(name=FONT_NAME, size=10, bold=True, color="FFFFFF")
FONT_INPUT = Font(name=FONT_NAME, size=10, bold=True, color="0052CC")
FONT_MISSING = Font(name=FONT_NAME, size=10, bold=True, color="B45309")
FONT_FORMULA = Font(name=FONT_NAME, size=10, bold=False, color="111827")
FONT_BOLD = Font(name=FONT_NAME, size=10, bold=True, color="0F172A")
FONT_MUTED = Font(name=FONT_NAME, size=9.5, color="475569")

THIN_SIDE = Side(style="thin", color="CBD5E1")
MED_NAVY = Side(style="medium", color="294654")
DOUBLE_NAVY = Side(style="double", color="1F3A4D")

BORDER_CELL = Border(left=THIN_SIDE, right=THIN_SIDE, top=THIN_SIDE, bottom=THIN_SIDE)
BORDER_TOTAL = Border(left=THIN_SIDE, right=THIN_SIDE, top=THIN_SIDE, bottom=DOUBLE_NAVY)
BORDER_HEADER = Border(left=THIN_SIDE, right=THIN_SIDE, top=MED_NAVY, bottom=MED_NAVY)

ALIGN_LEFT = Alignment(horizontal="left", vertical="center", wrap_text=True)
ALIGN_CENTER = Alignment(horizontal="center", vertical="center", wrap_text=True)
ALIGN_RIGHT = Alignment(horizontal="right", vertical="center", wrap_text=True)

FMT_MONEY = "#,##0.00"
FMT_AREA = "#,##0"
FMT_INT = "#,##0"
FMT_DEC2 = "0.00"
FMT_PCT = "0.00%"
FMT_DSCR = '0.00"×"'


def _sref(sheet_name: str, coord: str) -> str:
    return f"'{sheet_name}'!{coord}"


def _abs_sref(sheet_name: str, col_letter: str, row_idx: int) -> str:
    return f"'{sheet_name}'!${col_letter}${row_idx}"


def _visual_width(val: Any) -> int:
    if val is None:
        return 4
    s = str(val)
    if s.startswith("="):
        return 14
    lines = s.splitlines() or [s]
    best = 4
    for ln in lines:
        w = sum(2 if ord(ch) > 127 else 1 for ch in ln)
        if w > best:
            best = w
    return best


def _auto_fit_columns(ws: Any, min_w: int = 10, max_w: int = 44, overrides: Optional[Dict[int, float]] = None) -> None:
    ov = overrides or {}
    for col_idx in range(1, ws.max_column + 1):
        col_letter = get_column_letter(col_idx)
        if col_idx in ov:
            ws.column_dimensions[col_letter].width = ov[col_idx]
            continue
        best = min_w
        for row_idx in range(3, ws.max_row + 1):
            cell = ws.cell(row=row_idx, column=col_idx)
            if cell.value is None:
                continue
            vw = _visual_width(cell.value) + 3
            if vw > best:
                best = vw
        ws.column_dimensions[col_letter].width = min(max_w, max(min_w, best))


def _style_banner(ws: Any, ncols: int, title: str, subtitle: str) -> None:
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=ncols)
    ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=ncols)
    c1 = ws.cell(row=1, column=1, value=title)
    c1.font = FONT_BANNER
    c1.fill = FILL_BANNER
    c1.alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[1].height = 28

    c2 = ws.cell(row=2, column=1, value=subtitle)
    c2.font = FONT_SUBTITLE
    c2.fill = FILL_SUBTITLE
    c2.alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[2].height = 20


def _write_table_headers(ws: Any, row_idx: int, headers: List[str]) -> None:
    ws.row_dimensions[row_idx].height = 25
    for idx, h in enumerate(headers, start=1):
        cell = ws.cell(row=row_idx, column=idx, value=h)
        cell.font = FONT_HEADER
        cell.fill = FILL_HEADER
        cell.alignment = ALIGN_CENTER
        cell.border = BORDER_HEADER


def _style_row(
    ws: Any,
    row_idx: int,
    ncols: int,
    kind: str = "data",  # data | input | missing | subtotal | total
    right_cols: Optional[set] = None,
    center_cols: Optional[set] = None,
    height: float = 21.0,
) -> None:
    ws.row_dimensions[row_idx].height = height
    rcols = right_cols or set()
    ccols = center_cols or set()
    for c in range(1, ncols + 1):
        cell = ws.cell(row=row_idx, column=c)
        if kind == "total":
            cell.fill = FILL_TOTAL
            cell.font = FONT_BOLD
            cell.border = BORDER_TOTAL
        elif kind == "subtotal":
            cell.fill = FILL_SUBTOTAL
            cell.font = FONT_BOLD
            cell.border = BORDER_CELL
        elif kind == "input":
            cell.fill = FILL_INPUT if c == 3 else (FILL_ZEBRA if row_idx % 2 == 0 else FILL_WHITE)
            cell.font = FONT_INPUT if c == 3 else FONT_FORMULA
            cell.border = BORDER_CELL
        elif kind == "missing":
            cell.fill = FILL_MISSING if c == 3 else (FILL_ZEBRA if row_idx % 2 == 0 else FILL_WHITE)
            cell.font = FONT_MISSING if c == 3 else FONT_FORMULA
            cell.border = BORDER_CELL
        else:
            cell.fill = FILL_ZEBRA if row_idx % 2 == 0 else FILL_WHITE
            cell.font = FONT_FORMULA
            cell.border = BORDER_CELL

        if c in rcols:
            cell.alignment = ALIGN_RIGHT
        elif c in ccols:
            cell.alignment = ALIGN_CENTER
        else:
            cell.alignment = ALIGN_LEFT


def _slot_val(smap: Dict[str, Dict[str, Any]], key: str, default: Optional[float] = None) -> Tuple[Optional[float], bool]:
    """Return (numeric_value_or_None, is_present)."""
    s = smap.get(key)
    if s and s.get("status") != "missing":
        nv = parse_numeric(s.get("value"))
        if nv is not None:
            return nv, True
    if default is not None:
        return float(default), False
    return None, False


# ==================== MAIN WORKBOOK BUILDER ====================


def build_financial_xlsx(db: WorkbenchDB, project_id: str) -> Tuple[str, bytes]:
    """Build a 7-sheet live-formula .xlsx financial & engineering workbook for any of the 3 packs."""
    proj = db.get_project(project_id)
    if not proj:
        raise KeyError(f"Project not found: {project_id}")

    # Ensure derived slots & vitals are fresh
    recalc_res = calc_mod.recalc_project(db, project_id, create_suggestions_for_locked=False)
    slots = recalc_res["slots"]
    smap = {s["slot_key"]: s for s in slots}
    pack_id = proj.get("pack_id") or "edu-school"
    bj1309 = calc_mod._is_bj1309_adopted(db, project_id) if pack_id == "edu-school" else False

    wb = openpyxl.Workbook()
    ws1 = wb.active
    ws1.title = "01_项目参数总览"
    ws2 = wb.create_sheet("02_T1_指标对标表")
    ws3 = wb.create_sheet("03_T2_功能面积分配表")
    ws4 = wb.create_sheet("04_T3_投资估算表")
    ws5 = wb.create_sheet("05_T4_资金筹措与分年计划")
    ws6 = wb.create_sheet("06_T5_12年现金流与财务评价")
    ws7 = wb.create_sheet("07_敏感性分析矩阵")

    S1 = ws1.title
    S4 = ws4.title
    S6 = ws6.title

    pack_cn = {
        "edu-school": "教育建筑（中小学/高校）可研模型",
        "hospital": "综合医院（医疗卫生）可研模型",
        "industrial-park": "产业园区及标准厂房专项债可研模型",
    }.get(pack_id, pack_id)

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    banner_sub = (
        f"行业包：{pack_cn}  |  建设地点：{proj.get('location') or '—'}  |  生成时间：{now_str}  |  "
        f"提示：蓝色底纹单元格为可编辑假设参数，黑色单元格为实时联动公式"
    )

    # =========================================================================
    # SHEET 1: 01_项目参数总览 (Input Registry + Live Derived KPIs)
    # =========================================================================
    _style_banner(ws1, 6, f"{proj['name']} — 项目参数总览（活公式底稿）", banner_sub)
    _write_table_headers(ws1, 4, ["参数分组", "指标名称", "当前数值", "单位", "类型", "来源 / 计算公式说明"])
    ws1.cell(row=4, column=7, value="_semantic_key")
    ws1.freeze_panes = "A5"

    p_ref: Dict[str, str] = {}   # key -> "'01_项目参数总览'!$C$<row>"
    p_row: Dict[str, int] = {}   # key -> row_idx on Sheet 1
    r1 = 5

    def add_input(
        key: str,
        group: str,
        label: str,
        val: Optional[float],
        unit: str,
        num_fmt: str,
        present: bool,
        note: str = "",
    ) -> int:
        nonlocal r1
        row_i = r1
        r1 += 1
        src_obj = smap.get(key) or {}
        src_desc = note or f"{src_obj.get('source_file', '')} {src_obj.get('source_page', '')}".strip() or ("项目已确认输入参数" if present else "项目待补充（空白占位，录入后全表公式自动联动）")
        ws1.cell(row=row_i, column=1, value=group)
        ws1.cell(row=row_i, column=2, value=label)
        c_val = ws1.cell(row=row_i, column=3, value=val)
        c_val.number_format = num_fmt
        ws1.cell(row=row_i, column=4, value=unit)
        ws1.cell(row=row_i, column=5, value="可编辑输入" if present else "待补充输入")
        ws1.cell(row=row_i, column=6, value=src_desc)
        ws1.cell(row=row_i, column=7, value=key)
        _style_row(ws1, row_i, 6, kind=("input" if present else "missing"), right_cols={3}, center_cols={4, 5})
        p_ref[key] = _abs_sref(S1, "C", row_i)
        p_row[key] = row_i
        return row_i

    def add_derived(
        key: str,
        group: str,
        label: str,
        formula: str,
        unit: str,
        num_fmt: str,
        note: str,
    ) -> int:
        nonlocal r1
        row_i = r1
        r1 += 1
        ws1.cell(row=row_i, column=1, value=group)
        ws1.cell(row=row_i, column=2, value=label)
        c_val = ws1.cell(row=row_i, column=3, value=formula)
        c_val.number_format = num_fmt
        ws1.cell(row=row_i, column=4, value=unit)
        ws1.cell(row=row_i, column=5, value="公式联动")
        ws1.cell(row=row_i, column=6, value=note)
        ws1.cell(row=row_i, column=7, value=key)
        _style_row(ws1, row_i, 6, kind="subtotal", right_cols={3}, center_cols={4, 5})
        p_ref[key] = _abs_sref(S1, "C", row_i)
        p_row[key] = row_i
        return row_i

    # Pack-specific Sheet 1 inputs & derived formulas (ZERO fake non-zero defaults when slots are missing!)
    months_v, months_ok = _slot_val(smap, "duration_months", None)
    if not months_ok:
        months_v, months_ok = _slot_val(smap, "construction_period_months", None)
    n_build_years = max(1, min(5, int(math.ceil(max(1.0, months_v or 24.0) / 12.0))))
    is_nine_year_school = False

    if pack_id == "industrial-park":
        mu_v, mu_ok = _slot_val(smap, "site_area_mu", None)
        ab_v, ab_ok = _slot_val(smap, "above_ground_area", None)
        un_v, un_ok = _slot_val(smap, "underground_area", None)
        fac_v, fac_ok = _slot_val(smap, "factory_area", round(ab_v * 0.75, 2) if ab_v else None)
        rd_v, rd_ok = _slot_val(smap, "rd_office_area", round(ab_v * 0.1875, 2) if ab_v else None)
        sup_v, sup_ok = _slot_val(smap, "support_area", round(max(0.0, ab_v - (fac_v or 0.0) - (rd_v or 0.0)), 2) if ab_v else None)
        adm_v, adm_ok = _slot_val(smap, "admin_land_ratio_pct", None)
        fl_v, fl_ok = _slot_val(smap, "building_floors", None)
        ht_v, ht_ok = _slot_val(smap, "building_height", None)
        pk_v, pk_ok = _slot_val(smap, "parking_spaces", None)
        eng_v, eng_ok = _slot_val(smap, "eng_cost", None)
        inf_v, inf_ok = _slot_val(smap, "infra_cost", None)
        oth_v, oth_ok = _slot_val(smap, "other_cost", None)
        bnd_v, bnd_ok = _slot_val(smap, "special_bond_amount", None)
        br_v, br_ok = _slot_val(smap, "bond_interest_rate_pct", None)
        bt_v, bt_ok = _slot_val(smap, "bond_term_years", None)
        rnt_v, rnt_ok = _slot_val(smap, "annual_rent_revenue", None)
        svc_v, svc_ok = _slot_val(smap, "annual_service_revenue", None)
        op_v, op_ok = _slot_val(smap, "annual_operating_cost", None)
        occ_v, occ_ok = _slot_val(smap, "occupancy_rate_pct", None)

        add_input("site_area_mu", "用地与规模", "项目规划占地面积", mu_v, "亩", FMT_DEC2, mu_ok)
        add_input("above_ground_area", "用地与规模", "地上建筑面积", ab_v, "m²", FMT_AREA, ab_ok)
        add_input("underground_area", "用地与规模", "地下建筑面积", un_v, "m²", FMT_AREA, un_ok)
        add_input("factory_area", "建筑功能分配", "丙类标准厂房建筑面积", fac_v, "m²", FMT_AREA, fac_ok)
        add_input("rd_office_area", "建筑功能分配", "研发中试及办公面积", rd_v, "m²", FMT_AREA, rd_ok)
        add_input("support_area", "建筑功能分配", "园区配套服务设施面积", sup_v, "m²", FMT_AREA, sup_ok)
        add_input("admin_land_ratio_pct", "用地控制红线", "行政办公及配套用地占比", (adm_v / 100.0) if adm_v is not None else None, "%", FMT_PCT, adm_ok, "自然资发〔2023〕72号刚性红线 ≤7.00%" if adm_ok else "项目待补充（空白，自然资发〔2023〕72号刚性红线 ≤7.00%）")
        add_input("building_floors", "用地控制红线", "标准厂房地上层数", fl_v, "层", FMT_INT, fl_ok)
        add_input("building_height", "用地控制红线", "建筑控制高度", ht_v, "m", FMT_DEC2, ht_ok)
        add_input("parking_spaces", "用地控制红线", "机动车停车位", pk_v, "个", FMT_INT, pk_ok)
        add_input("duration_months", "工期与投资", "建设工期", months_v, "个月", FMT_INT, months_ok)
        add_input("eng_cost", "工期与投资", "建安工程费用", eng_v, "万元", FMT_MONEY, eng_ok)
        add_input("infra_cost", "工期与投资", "市政管网及园区配套费", inf_v, "万元", FMT_MONEY, inf_ok)
        add_input("other_cost", "工期与投资", "工程建设其他费用", oth_v, "万元", FMT_MONEY, oth_ok)
        add_input("contingency_rate", "工期与投资", "基本预备费费率", 0.05, "%", FMT_PCT, True, "CECA/GC 1-2015 常规取 5.00%")
        add_input("special_bond_amount", "专项债与收益", "拟申请地方政府专项债额度", bnd_v, "万元", FMT_MONEY, bnd_ok)
        add_input("bond_interest_rate_pct", "专项债与收益", "专项债发行利率", (br_v / 100.0) if br_v is not None else None, "%", FMT_PCT, br_ok)
        add_input("bond_term_years", "专项债与收益", "专项债存续期限", bt_v, "年", FMT_INT, bt_ok)
        add_input("annual_rent_revenue", "专项债与收益", "满租年租金收入", rnt_v, "万元/年", FMT_MONEY, rnt_ok)
        add_input("annual_service_revenue", "专项债与收益", "年物业及增值服务收入", svc_v, "万元/年", FMT_MONEY, svc_ok)
        add_input("annual_operating_cost", "专项债与收益", "达产年运营维护成本", op_v, "万元/年", FMT_MONEY, op_ok)
        add_input("occupancy_rate_pct", "专项债与收益", "稳定期出租率", (occ_v / 100.0) if occ_v is not None else None, "%", FMT_PCT, occ_ok)
        add_input("discount_rate", "财务基准参数", "基准折现率 (ic)", 0.05, "%", FMT_PCT, True, "政府基建/产业园评价基准 5.00%")
        add_input("residual_rate", "财务基准参数", "第12年固定资产余值回收率", 0.35, "%", FMT_PCT, True, "CIECC 10年运营期余值口径 35%")

        # Live derived formulas on Sheet 1
        add_derived("site_area", "派生核心指标", "总用地面积（折算）", f"=ROUND(C{p_row['site_area_mu']}*666.67,2)", "m²", FMT_MONEY, "= 占地亩数 × 666.67")
        add_derived("total_area", "派生核心指标", "总建筑面积", f"=C{p_row['above_ground_area']}+C{p_row['underground_area']}", "m²", FMT_AREA, "= 地上建筑面积 + 地下建筑面积")
        add_derived("leasable_area", "派生核心指标", "可租赁产业面积", f"=C{p_row['factory_area']}+C{p_row['rd_office_area']}", "m²", FMT_AREA, "= 标准厂房 + 研发办公面积")
        add_derived("far", "派生核心指标", "容积率", f"=IF(C{p_row['site_area']}>0,ROUND(C{p_row['above_ground_area']}/C{p_row['site_area']},2),0)", "—", FMT_DEC2, "= 地上建筑面积 / 总用地面积")
        add_derived("contingency_cost", "派生核心指标", "基本预备费", f"=ROUND((C{p_row['eng_cost']}+C{p_row['infra_cost']}+C{p_row['other_cost']})*C{p_row['contingency_rate']},2)", "万元", FMT_MONEY, "= (建安 + 市政配套 + 其他费) × 5%")
        add_derived("total_investment", "派生核心指标", "估算总投资", f"=C{p_row['eng_cost']}+C{p_row['infra_cost']}+C{p_row['other_cost']}+C{p_row['contingency_cost']}", "万元", FMT_MONEY, "= 建安 + 市政配套 + 其他费 + 基本预备费")
        add_derived("investment_intensity", "派生核心指标", "亩均投资强度", f"=IF(C{p_row['site_area_mu']}>0,ROUND(C{p_row['total_investment']}/C{p_row['site_area_mu']},2),0)", "万元/亩", FMT_MONEY, "= 估算总投资 / 占地亩数")
        # Placeholders filled after Sheet 6 rows are created
        r_s1_dscr = add_derived("dscr", "派生财务评价", "专项债本息覆盖倍数 (DSCR)", "=0", "倍", FMT_DSCR, "联动 Sheet 6 运营期纯净现金流 ÷ 专项债本息合计")
        r_s1_firr = add_derived("firr", "派生财务评价", "财务内部收益率 (FIRR)", "=0", "%", FMT_PCT, "联动 Sheet 6 12年期全投资现金流 =IRR(...)")
        r_s1_fnpv = add_derived("fnpv", "派生财务评价", "财务净现值 FNPV(5%)", "=0", "万元", FMT_MONEY, "联动 Sheet 6 12年期全投资现金流 =NPV(5%,...)")

    elif pack_id == "hospital":
        bed_v, bed_ok = _slot_val(smap, "bed_count", None)
        out_v, out_ok = _slot_val(smap, "outpatient_daily", None)
        site_v, site_ok = _slot_val(smap, "site_area", None)
        ab_v, ab_ok = _slot_val(smap, "above_ground_area", None)
        un_v, un_ok = _slot_val(smap, "underground_area", None)
        fl_v, fl_ok = _slot_val(smap, "building_floors", None)
        ht_v, ht_ok = _slot_val(smap, "building_height", None)
        pk_v, pk_ok = _slot_val(smap, "parking_spaces", None)
        eng_v, eng_ok = _slot_val(smap, "eng_cost", None)
        med_v, med_ok = _slot_val(smap, "medical_equip_cost", None)
        oth_v, oth_ok = _slot_val(smap, "other_cost", None)
        rev_v, rev_ok = _slot_val(smap, "annual_medical_revenue", None)
        op_v, op_ok = _slot_val(smap, "annual_operating_cost", None)

        add_input("bed_count", "医疗规模", "规划总床位数", bed_v, "床", FMT_INT, bed_ok)
        add_input("outpatient_daily", "医疗规模", "设计日门急诊量", out_v, "人次/日", FMT_INT, out_ok)
        add_input("site_area", "用地与建筑", "总用地面积", site_v, "m²", FMT_AREA, site_ok)
        add_input("above_ground_area", "用地与建筑", "地上建筑面积", ab_v, "m²", FMT_AREA, ab_ok)
        add_input("underground_area", "用地与建筑", "地下建筑面积", un_v, "m²", FMT_AREA, un_ok)
        add_input("building_floors", "用地与建筑", "主楼地上层数", fl_v, "层", FMT_INT, fl_ok)
        add_input("building_height", "用地与建筑", "建筑控制高度", ht_v, "m", FMT_DEC2, ht_ok)
        add_input("parking_spaces", "用地与建筑", "机动车停车位", pk_v, "个", FMT_INT, pk_ok)
        add_input("duration_months", "工期与投资", "建设工期", months_v, "个月", FMT_INT, months_ok)
        add_input("eng_cost", "工期与投资", "建安工程费用", eng_v, "万元", FMT_MONEY, eng_ok)
        add_input("medical_equip_cost", "工期与投资", "大型医疗设备购置费（单列）", med_v, "万元", FMT_MONEY, med_ok)
        add_input("other_cost", "工期与投资", "工程建设其他费用", oth_v, "万元", FMT_MONEY, oth_ok)
        add_input("contingency_rate", "工期与投资", "基本预备费费率", 0.05, "%", FMT_PCT, True, "CECA/GC 1-2015 常规取 5.00%")
        add_input("annual_medical_revenue", "运营与财务", "达产年医疗业务收入", rev_v, "万元/年", FMT_MONEY, rev_ok)
        add_input("annual_operating_cost", "运营与财务", "达产年运营成本费用", op_v, "万元/年", FMT_MONEY, op_ok)
        add_input("discount_rate", "财务基准参数", "基准折现率 (ic)", 0.05, "%", FMT_PCT, True, "医院基建财务评价基准 5.00%")
        add_input("residual_rate", "财务基准参数", "第12年固定资产余值回收率", 0.35, "%", FMT_PCT, True, "CIECC 10年运营期余值口径 35%")

        add_derived("total_area", "派生核心指标", "总建筑面积", f"=C{p_row['above_ground_area']}+C{p_row['underground_area']}", "m²", FMT_AREA, "= 地上 + 地下建筑面积")
        add_derived("far", "派生核心指标", "容积率", f"=IF(C{p_row['site_area']}>0,ROUND(C{p_row['above_ground_area']}/C{p_row['site_area']},2),0)", "—", FMT_DEC2, "= 地上建筑面积 / 总用地面积")
        add_derived("area_per_bed", "派生核心指标", "床均建筑面积", f"=IF(C{p_row['bed_count']}>0,ROUND(C{p_row['total_area']}/C{p_row['bed_count']},2),0)", "m²/床", FMT_DEC2, "= 总建筑面积 / 床位数（建标 110-2021）")
        add_derived("civil_defense_area", "派生核心指标", "配建人防工程面积", f"=ROUND(C{p_row['above_ground_area']}*0.09,2)", "m²", FMT_MONEY, "= 地上建筑面积 × 9%（京人防发〔2020〕106号）")
        add_derived("contingency_cost", "派生核心指标", "基本预备费", f"=ROUND((C{p_row['eng_cost']}+C{p_row['medical_equip_cost']}+C{p_row['other_cost']})*C{p_row['contingency_rate']},2)", "万元", FMT_MONEY, "= (建安 + 大型医疗设备 + 其他费) × 5%")
        add_derived("total_investment", "派生核心指标", "估算总投资", f"=C{p_row['eng_cost']}+C{p_row['medical_equip_cost']}+C{p_row['other_cost']}+C{p_row['contingency_cost']}", "万元", FMT_MONEY, "= 建安 + 大型医疗设备 + 其他费 + 基本预备费")
        r_s1_firr = add_derived("firr", "派生财务评价", "财务内部收益率 (FIRR)", "=0", "%", FMT_PCT, "联动 Sheet 6 12年期全投资现金流 =IRR(...)")
        r_s1_fnpv = add_derived("fnpv", "派生财务评价", "财务净现值 FNPV(5%)", "=0", "万元", FMT_MONEY, "联动 Sheet 6 12年期全投资现金流 =NPV(5%,...)")

    else:  # edu-school
        p_cls_v, p_cls_ok = _slot_val(smap, "primary_classes", None)
        m_cls_v, m_cls_ok = _slot_val(smap, "middle_classes", None)
        is_nine_year_school = p_cls_ok or m_cls_ok
        cls_v, cls_ok = _slot_val(smap, "class_count", None)
        spc_v, spc_ok = _slot_val(smap, "students_per_class", None)
        site_v, site_ok = _slot_val(smap, "site_area", None)
        ab_v, ab_ok = _slot_val(smap, "above_ground_area", None)
        un_v, un_ok = _slot_val(smap, "underground_area", None)
        ht_v, ht_ok = _slot_val(smap, "building_height", None)
        pk_v, pk_ok = _slot_val(smap, "air_defense_parking", None)
        eng_v, eng_ok = _slot_val(smap, "eng_cost", None)
        if not eng_ok:
            eng_v, eng_ok = _slot_val(smap, "construction_cost", None)
        oth_v, oth_ok = _slot_val(smap, "other_cost", None)
        ren_v, ren_ok = _slot_val(smap, "renewable_energy_cost", None)
        real_op_v, real_op_ok = _slot_val(smap, "annual_operating_cost", None)
        real_sav_v, real_sav_ok = _slot_val(smap, "annual_energy_saving", None)
        use_real_op = bool(real_op_ok and real_op_v is not None and real_op_v > 0)
        use_real_sav = bool(real_sav_ok and real_sav_v is not None and real_sav_v >= 0)

        if is_nine_year_school:
            p_per_v, p_per_ok = _slot_val(smap, "primary_per_class", 40.0)
            m_per_v, m_per_ok = _slot_val(smap, "middle_per_class", 45.0)
            add_input("primary_classes", "办学规模（九年一贯制）", "小学部班数", p_cls_v, "班", FMT_INT, p_cls_ok)
            add_input("primary_per_class", "办学规模（九年一贯制）", "小学部每班人数", p_per_v, "人/班", FMT_INT, p_per_ok, "北京市小学班额标准（40人/班）" if not p_per_ok else "")
            add_input("middle_classes", "办学规模（九年一贯制）", "初中部班数", m_cls_v, "班", FMT_INT, m_cls_ok)
            add_input("middle_per_class", "办学规模（九年一贯制）", "初中部每班人数", m_per_v, "人/班", FMT_INT, m_per_ok, "北京市初中班额标准（45人/班）" if not m_per_ok else "")
            add_derived("class_count", "办学规模（九年一贯制）", "办学总规模", f"=C{p_row['primary_classes']}+C{p_row['middle_classes']}", "班", FMT_INT, "= 小学部班数 + 初中部班数")
        else:
            add_input("class_count", "办学规模", "办学规模", cls_v, "班", FMT_INT, cls_ok)
            add_input("students_per_class", "办学规模", "每班人数上限", spc_v, "人/班", FMT_INT, spc_ok)
        add_input("site_area", "用地与建筑", "总用地面积", site_v, "m²", FMT_AREA, site_ok)
        add_input("above_ground_area", "用地与建筑", "地上建筑面积", ab_v, "m²", FMT_AREA, ab_ok)
        add_input("underground_area", "用地与建筑", "地下建筑面积", un_v, "m²", FMT_AREA, un_ok)
        add_input("building_height", "用地与建筑", "建筑控制高度", ht_v, "m", FMT_DEC2, ht_ok)
        add_input("air_defense_parking", "用地与建筑", "人防停车位", pk_v, "个", FMT_INT, pk_ok)
        add_input("duration_months", "工期与投资", "建设工期", months_v, "个月", FMT_INT, months_ok)
        add_input("eng_cost", "工期与投资", "工程费用", eng_v, "万元", FMT_MONEY, eng_ok)
        add_input("other_cost", "工期与投资", "工程建设其他费", oth_v, "万元", FMT_MONEY, oth_ok)
        add_input("contingency_rate", "工期与投资", "基本预备费费率", 0.05, "%", FMT_PCT, True, "CECA/GC 1-2015 常规取 5.00%")
        add_input("renewable_energy_cost", "新能源与财政", "新能源建设投资", ren_v, "万元", FMT_MONEY, ren_ok)
        add_input("renewable_subsidy_rate", "新能源与财政", "市级新能源补助比例", 0.30 if bj1309 else 0.0, "%", FMT_PCT, True, "京发改〔2023〕1309号（采纳后为 30%）")
        add_input("public_grant_per_student", "新能源与财政", "生均公用经费基准", 0.28, "万元/生·年", FMT_DEC2, True, "北京市公办中学财政运维基准")
        if use_real_op:
            add_input("annual_operating_cost", "新能源与财政", "实测年运维经费", real_op_v, "万元/年", FMT_MONEY, True, "优先采用项目实测年运维经费（与财务现金流测算表口径一致）")
        add_input("energy_saving_rate", "新能源与财政", "新能源年综合节费率", 0.12, "%", FMT_PCT, True, "地源热泵/光伏年节电节费率 12%")
        if use_real_sav:
            add_input("annual_energy_saving", "新能源与财政", "实测新能源年节电节费", real_sav_v, "万元/年", FMT_MONEY, True, "优先采用项目实测年节电节费（与财务现金流测算表口径一致）")
        add_input("discount_rate", "财务基准参数", "基准折现率 (ic)", 0.05, "%", FMT_PCT, True, "政府投资项目折现基准 5.00%")

        if is_nine_year_school:
            stu_fml = f"=ROUND(C{p_row['primary_classes']}*C{p_row['primary_per_class']}+C{p_row['middle_classes']}*C{p_row['middle_per_class']},0)"
            stu_note = "= 小学部班数×小学班额 + 初中部班数×初中班额（九年一贯制精确加权）"
        else:
            stu_fml = f"=ROUND(C{p_row['class_count']}*C{p_row['students_per_class']},0)"
            stu_note = "= 办学班数 × 每班人数"
        add_derived("total_students", "派生核心指标", "在校生总人数", stu_fml, "人", FMT_INT, stu_note)
        add_derived("staff_count", "派生核心指标", "教职工编制", f"=ROUND((2.9+0.6)*C{p_row['class_count']},0)", "人", FMT_INT, "= (2.9 + 0.6) × 班数")
        add_derived("total_area", "派生核心指标", "总建筑面积", f"=C{p_row['above_ground_area']}+C{p_row['underground_area']}", "m²", FMT_AREA, "= 地上 + 地下建筑面积")
        add_derived("far", "派生核心指标", "容积率", f"=IF(C{p_row['site_area']}>0,ROUND(C{p_row['above_ground_area']}/C{p_row['site_area']},2),0)", "—", FMT_DEC2, "= 地上建筑面积 / 总用地面积")
        add_derived("land_per_student", "派生核心指标", "生均用地面积", f"=IF(C{p_row['total_students']}>0,ROUND(C{p_row['site_area']}/C{p_row['total_students']},2),0)", "m²/人", FMT_DEC2, "= 总用地面积 / 在校生人数")
        add_derived("area_per_student", "派生核心指标", "生均地上建筑面积", f"=IF(C{p_row['total_students']}>0,ROUND(C{p_row['above_ground_area']}/C{p_row['total_students']},2),0)", "m²/人", FMT_DEC2, "= 地上建筑面积 / 在校生人数")
        add_derived("civil_defense_area", "派生核心指标", "配建人防工程面积", f"=ROUND(C{p_row['above_ground_area']}*0.09,2)", "m²", FMT_MONEY, "= 地上建筑面积 × 9%（京人防发〔2020〕106号）")
        add_derived("contingency_cost", "派生核心指标", "基本预备费", f"=ROUND((C{p_row['eng_cost']}+C{p_row['other_cost']})*C{p_row['contingency_rate']},2)", "万元", FMT_MONEY, "= (工程费用 + 其他费) × 5%")
        add_derived("total_investment", "派生核心指标", "估算总投资", f"=C{p_row['eng_cost']}+C{p_row['other_cost']}+C{p_row['contingency_cost']}", "万元", FMT_MONEY, "= 工程费用 + 其他费 + 基本预备费")
        add_derived("renewable_subsidy", "派生核心指标", "新能源30%市级补助", f"=ROUND(C{p_row['renewable_energy_cost']}*C{p_row['renewable_subsidy_rate']},2)", "万元", FMT_MONEY, "= 新能源投资 × 30%（京发改〔2023〕1309号）")
        r_s1_epv = add_derived("energy_saving_pv", "派生财务评价", "新能源节费与补助折现净效益(5%)", "=0", "万元", FMT_MONEY, "联动 Sheet 6 12年期折现效益 =NPV(5%,...)")

    # =========================================================================
    # SHEET 3: 03_T2_功能面积分配表
    # =========================================================================
    _style_banner(ws3, 7, f"{proj['name']} — 表 3-1 各类功能用房建筑面积分配表", "所有分项、小计、合计及占比均由 Excel 实时公式联动计算，严格闭合。")
    scale_col_hdr = "亩均建面 (m²/亩)" if pack_id == "industrial-park" else ("床均面积 (m²/床)" if pack_id == "hospital" else "生均面积 (m²/人)")
    _write_table_headers(ws3, 4, ["序号", "功能用房类别", "地上/地下", "建筑面积 (m²)", "分类占比", scale_col_hdr, "主要功能与对标说明"])
    ws3.freeze_panes = "A5"

    scale_ref = p_ref["site_area_mu"] if pack_id == "industrial-park" else (p_ref["bed_count"] if pack_id == "hospital" else p_ref["total_students"])
    ab_ref = p_ref["above_ground_area"]
    un_ref = p_ref["underground_area"]

    r3 = 5
    ab_start = r3
    if pack_id == "industrial-park":
        ab_items = [
            ("1", "丙类多层标准厂房", "地上", f"={p_ref['factory_area']}", "首层高≥7.2m、活荷载≥8kN/m²，大柱网预留吊装（GB 55001/55037）"),
            ("2", "研发中试与产业办公楼", "地上", f"={p_ref['rd_office_area']}", "高精尖企业研发中试与总部办公空间（纳入可租赁面积）"),
            ("3", "园区配套服务设施", "地上", f"={p_ref['support_area']}", "员工餐厅、展厅、物业服务中心（严控 ≤7% 行政配套红线）"),
            ("4", "其他产业辅助用房（差额闭合项）", "地上", f"=MAX(0,{ab_ref}-{p_ref['factory_area']}-{p_ref['rd_office_area']}-{p_ref['support_area']})", "危废暂存库、连廊及公用工程地上用房（与地上建面合计一致）"),
        ]
    elif pack_id == "hospital":
        weights_h = [
            ("1", "急诊部用房", 0.05, "抢救室、留观病房、急诊影像检验与独立救护入口（GB 51039-2014）"),
            ("2", "门诊部用房", 0.14, "标准诊室、挂号大厅、发热门诊独立三区两通道"),
            ("3", "医技科室用房", 0.20, "洁净手术部（GB 50333-2013）、ICU、影像中心与检验科"),
            ("4", "住院部用房", 0.37, "标准护理单元（含负压隔离病房及医护办公区）"),
            ("5", "保障系统用房", 0.08, "消毒供应中心（CSSD）、中心药房、医用气体站及营养食堂"),
            ("6", "行政管理用房", 0.04, "院务管理、病案信息中心与医保结算办公"),
            ("7", "院内生活与科研教学用房", None, "值班宿舍、规培教室、学术报告厅与科研实验室（残差项确保精确闭合）"),
        ]
        ab_items = []
        for idx_h, (sq, nm, w, desc) in enumerate(weights_h):
            if w is not None:
                ab_items.append((sq, nm, "地上", f"=ROUND({ab_ref}*{w},2)", desc))
            else:
                ab_items.append((sq, nm, "地上", f"={ab_ref}-SUM(D{ab_start}:D{ab_start + idx_h - 1})", desc))
    else:
        weights_s = [
            ("1", "普通教室及教学用房", 0.32, "普通教室、年级教师备课室与合班教室（对标 GB 50099-2011）"),
            ("2", "专用教室与理化生实验室", 0.24, "物理/化学/生物实验室、科创中心、音美及信息教室"),
            ("3", "公共教学与图书阅览用房", 0.20, "图书馆、报告厅、录播教室及室内体育活动辅助用房"),
            ("4", "行政办公与教研用房", 0.09, "行政办公、教研室、档案室、卫生保健室与心理咨询室"),
            ("5", "生活服务、食堂与交通连廊", None, "师生食堂、配餐间、风雨连廊交通核及卫生间（残差闭合）"),
        ]
        ab_items = []
        for idx_s, (sq, nm, w, desc) in enumerate(weights_s):
            if w is not None:
                ab_items.append((sq, nm, "地上", f"=ROUND({ab_ref}*{w},2)", desc))
            else:
                ab_items.append((sq, nm, "地上", f"={ab_ref}-SUM(D{ab_start}:D{ab_start + idx_s - 1})", desc))

    ab_sub_row = ab_start + len(ab_items)
    for sq, nm, loc, fml, desc in ab_items:
        ws3.cell(row=r3, column=1, value=sq)
        ws3.cell(row=r3, column=2, value=nm)
        ws3.cell(row=r3, column=3, value=loc)
        c_a = ws3.cell(row=r3, column=4, value=fml)
        c_a.number_format = FMT_MONEY
        c_p = ws3.cell(row=r3, column=5, value=f"=IF($D${ab_sub_row}>0,D{r3}/$D${ab_sub_row},0)")
        c_p.number_format = FMT_PCT
        c_s = ws3.cell(row=r3, column=6, value=f"=IF({scale_ref}>0,D{r3}/{scale_ref},0)")
        c_s.number_format = FMT_DEC2
        ws3.cell(row=r3, column=7, value=desc)
        _style_row(ws3, r3, 7, kind="data", right_cols={4, 5, 6}, center_cols={1, 3})
        r3 += 1

    # Above-ground subtotal
    ws3.cell(row=r3, column=1, value="小计")
    ws3.cell(row=r3, column=2, value="地上建筑面积小计")
    ws3.cell(row=r3, column=3, value="地上")
    ws3.cell(row=r3, column=4, value=f"=SUM(D{ab_start}:D{r3 - 1})").number_format = FMT_MONEY
    ws3.cell(row=r3, column=5, value=f"=IF($D${r3}>0,D{r3}/$D${r3},0)").number_format = FMT_PCT
    ws3.cell(row=r3, column=6, value=f"=IF({scale_ref}>0,D{r3}/{scale_ref},0)").number_format = FMT_DEC2
    ws3.cell(row=r3, column=7, value="与规划地上计容建筑面积一致")
    _style_row(ws3, r3, 7, kind="subtotal", right_cols={4, 5, 6}, center_cols={1, 3})
    r3 += 1

    un_start = r3
    if pack_id == "industrial-park":
        un_items = [
            (str(len(ab_items) + 1), "地下机动车库与货运物流区", "地下", f"=ROUND({un_ref}*0.72,2)", "园区通勤车库与装卸缓冲区"),
            (str(len(ab_items) + 2), "地下设备机房与消防/人防用房", "地下", f"={un_ref}-D{un_start}", "10kV开闭站、消防水池泵房及中水站（残差闭合）"),
        ]
    elif pack_id == "hospital":
        cd_ref = p_ref["civil_defense_area"]
        un_items = [
            ("8", "平战结合人防工程（医疗救护/车库）", "地下", f"=MIN({cd_ref},{un_ref})", "按地上建面 9% 配建，平时作地下车库使用"),
            ("9", "非人防地下机动车库与物流通道", "地下", f"=ROUND(MAX(0,{un_ref}-D{un_start})*0.65,2)", "医患分流停车与洁污物流通道"),
            ("10", "地下设备机房与污水处理/医废间", "地下", f"={un_ref}-SUM(D{un_start}:D{un_start + 1})", "变配电、柴油发电机房、医用气体与污水处理站（残差闭合）"),
        ]
    else:
        cd_ref = p_ref["civil_defense_area"]
        un_items = [
            ("6", "人防工程（平战结合车库）", "地下", f"=MIN({cd_ref},{un_ref})", "平战结合防空地下室（按京人防发〔2020〕106号 9% 配建）"),
            ("7", "地下风雨操场与文体拓展空间", "地下", f"=ROUND(MAX(0,{un_ref}-D{un_start})*0.42,2)", "半地下/地下风雨操场、健身活动与社团空间"),
            ("8", "非人防地下车库与设备机房", "地下", f"={un_ref}-SUM(D{un_start}:D{un_start + 1})", "地源热泵机房、消防水池、变配电室及雨水调蓄（残差闭合）"),
        ]

    un_sub_row = un_start + len(un_items)
    for sq, nm, loc, fml, desc in un_items:
        ws3.cell(row=r3, column=1, value=sq)
        ws3.cell(row=r3, column=2, value=nm)
        ws3.cell(row=r3, column=3, value=loc)
        ws3.cell(row=r3, column=4, value=fml).number_format = FMT_MONEY
        ws3.cell(row=r3, column=5, value=f"=IF($D${un_sub_row}>0,D{r3}/$D${un_sub_row},0)").number_format = FMT_PCT
        ws3.cell(row=r3, column=6, value=f"=IF({scale_ref}>0,D{r3}/{scale_ref},0)").number_format = FMT_DEC2
        ws3.cell(row=r3, column=7, value=desc)
        _style_row(ws3, r3, 7, kind="data", right_cols={4, 5, 6}, center_cols={1, 3})
        r3 += 1

    ws3.cell(row=r3, column=1, value="小计")
    ws3.cell(row=r3, column=2, value="地下建筑面积小计")
    ws3.cell(row=r3, column=3, value="地下")
    ws3.cell(row=r3, column=4, value=f"=SUM(D{un_start}:D{r3 - 1})").number_format = FMT_MONEY
    ws3.cell(row=r3, column=5, value=f"=IF($D${r3}>0,D{r3}/$D${r3},0)").number_format = FMT_PCT
    ws3.cell(row=r3, column=6, value=f"=IF({scale_ref}>0,D{r3}/{scale_ref},0)").number_format = FMT_DEC2
    ws3.cell(row=r3, column=7, value="与方案设计地下建筑面积一致")
    _style_row(ws3, r3, 7, kind="subtotal", right_cols={4, 5, 6}, center_cols={1, 3})
    r3 += 1

    ws3.cell(row=r3, column=1, value="合计")
    ws3.cell(row=r3, column=2, value="项目总建筑面积合计")
    ws3.cell(row=r3, column=3, value="总计")
    ws3.cell(row=r3, column=4, value=f"=D{ab_sub_row}+D{un_sub_row}").number_format = FMT_MONEY
    ws3.cell(row=r3, column=5, value=f"=IF($D${r3}>0,D{r3}/$D${r3},0)").number_format = FMT_PCT
    ws3.cell(row=r3, column=6, value=f"=IF({scale_ref}>0,D{r3}/{scale_ref},0)").number_format = FMT_DEC2
    ws3.cell(row=r3, column=7, value="地上小计与地下小计之和与总建筑面积一致")
    _style_row(ws3, r3, 7, kind="total", right_cols={4, 5, 6}, center_cols={1, 3})

    # =========================================================================
    # SHEET 4: 04_T3_投资估算表 (100% Live Formulas)
    # =========================================================================
    _style_banner(ws4, 7, f"{proj['name']} — 表 7-1 建设投资估算总表（活公式版）", "所有子项汇总、5% 基本预备费、总投资、占比及单方/单位规模造价均为动态 Excel 公式。")
    unit_scale_hdr = "亩均投资 (万元/亩)" if pack_id == "industrial-park" else ("床均投资 (万元/床)" if pack_id == "hospital" else "生均投资 (万元/人)")
    _write_table_headers(ws4, 4, ["序号", "工程或费用名称", "估算金额 (万元)", "占总投资比例", "单方造价 (元/m²)", unit_scale_hdr, "编制依据与口径说明"])
    ws4.cell(row=4, column=8, value="_semantic_key")
    ws4.freeze_panes = "A5"

    tot_area_ref = p_ref["total_area"]
    cont_rate_ref = p_ref["contingency_rate"]

    if pack_id == "industrial-park":
        t3_groups = [
            ("一", "第一部分 建安工程费用（小计）", p_ref["eng_cost"], [
                ("1.1", "标准厂房主体土建与钢结构工程费", 0.64, "大跨度框架/预应力结构、高荷载楼板及耐磨地坪"),
                ("1.2", "研发办公与配套服务建筑工程费", 0.20, "研发中试楼、公共服务配套与外立面节能幕墙"),
                ("1.3", "机电安装、工业消防与屋顶光伏工程费", None, "10kV配电、自动喷淋、载货电梯及屋顶分布式光伏（GB 55015）"),
            ], "含丙类标准厂房、研发办公、消防机电及屋顶光伏"),
            ("二", "第二部分 市政管网及园区配套费（单列）", p_ref["infra_cost"], [
                ("2.1", "园区主干道、货运广场及雨污管网", 0.45, "重型货运道路、雨污分流管网及初期雨水弃流调蓄"),
                ("2.2", "10kV外部电力引入与智慧园区管沟", 0.35, "双回路高压引入、综合通信管沟及能管物联网"),
                ("2.3", "工业废水预处理站与生态绿化工程", None, "预处理监测井、中水回用及海绵下凹绿地"),
            ], "园区道路、雨污管网、电力排管及海绵配套单列"),
            ("三", "第三部分 工程建设其他费用（小计）", p_ref["other_cost"], [
                ("3.1", "前期咨询、地勘与施工图设计费", 0.42, "可研、专项债财务评估、详勘与施工图设计"),
                ("3.2", "工程监理、全过程造价与招标代理费", 0.28, "施工监理、全过程造价控制及招标代理"),
                ("3.3", "环评/能评/交评专项评估及管理费", None, "区域环评、节能审查、消防查验及管理费"),
            ], "按发改价格〔2015〕299号市场调节价测算"),
        ]
        cont_seq = "四"
        cont_lbl = "第四部分 基本预备费 (5%)"
    elif pack_id == "hospital":
        t3_groups = [
            ("一", "第一部分 建安工程费用（小计）", p_ref["eng_cost"], [
                ("1.1", "主体土建与装配式建筑工程费", 0.58, "基础、框架/剪力墙、减隔震支座及防辐射屏蔽"),
                ("1.2", "医疗专项净化、气体及强弱电安装费", 0.30, "洁净手术部、ICU净化空调、医用气体及双电源"),
                ("1.3", "室外管网、污水处理及景观工程费", None, "医疗污水处理站、海绵调蓄及救护通道"),
            ], "含主体结构、减隔震、医疗净化及机电安装"),
            ("二", "第二部分 大型医疗设备购置费（单列）", p_ref["medical_equip_cost"], [
                ("2.1", "大型影像及放疗核心设备", 0.55, "高端螺旋CT、3.0T MRI、DSA 血管造影机等"),
                ("2.2", "手术室、ICU及检验中心成套设备", 0.30, "数字化手术室、呼吸麻醉、全自动生化免疫流水线"),
                ("2.3", "医院信息化（HIS/EMR/PACS）及通用设备", None, "智慧医院信息平台与消毒供应成套设备"),
            ], "按卫健委乙类大型医用设备配置许可口径单列"),
            ("三", "第三部分 工程建设其他费用（小计）", p_ref["other_cost"], [
                ("3.1", "前期咨询、地勘及医疗工艺设计费", 0.42, "可研、详勘、一二三级医疗工艺与施工图设计"),
                ("3.2", "工程监理、造价咨询与招标代理费", 0.26, "全过程造价控制与专业医疗工程监理"),
                ("3.3", "环评/辐射安全评估、检测及管理费", None, "放射诊疗预评价、洁净室检测及管理费"),
            ], "按发改价格〔2015〕299号市场调节价测算"),
        ]
        cont_seq = "四"
        cont_lbl = "第四部分 基本预备费 (5%)"
    else:
        t3_groups = [
            ("一", "第一部分 工程费用（小计）", p_ref["eng_cost"], [
                ("1.1", "建筑工程费", 0.72, "主体结构、装配式预制构件、外墙A级保温及精装"),
                ("1.2", "安装工程费", 0.18, "给排水海绵、强弱电智能化、地源热泵暖通及消防"),
                ("1.3", "设备购置及室外工程费", None, "热泵主机、阻尼器、变配电设备及室外管网"),
            ], "含绿建三星、8度减隔震及装配式构件增量"),
            ("二", "第二部分 工程建设其他费用（小计）", p_ref["other_cost"], [
                ("2.1", "前期工作及勘察设计费", 0.42, "可研咨询、工程地勘、岩土热响应测试及设计"),
                ("2.2", "工程监理、造价与招标代理费", 0.26, "施工监理、全过程造价咨询及招标代理服务"),
                ("2.3", "专项评估、检测及建设单位管理费", None, "环评/交评/水评/绿建/抗震专项审查及管理费"),
            ], "按发改价格〔2015〕299号市场调节价测算"),
        ]
        cont_seq = "三"
        cont_lbl = "第三部分 基本预备费 (5%)"

    # Pre-calculate exact total row index on Sheet 4 so % column can reference $C$<t3_tot_row>
    t3_data_rows = sum(1 + len(g[3]) for g in t3_groups)
    t3_cont_row = 5 + t3_data_rows
    t3_tot_row = t3_cont_row + 1

    r4 = 5
    part_subtotal_rows: List[int] = []
    for g_seq, g_name, base_ref, children, g_note in t3_groups:
        sub_r = r4
        part_subtotal_rows.append(sub_r)
        first_child = sub_r + 1
        last_child = sub_r + len(children)

        ws4.cell(row=sub_r, column=1, value=g_seq)
        ws4.cell(row=sub_r, column=2, value=g_name)
        ws4.cell(row=sub_r, column=3, value=f"=SUM(C{first_child}:C{last_child})").number_format = FMT_MONEY
        ws4.cell(row=sub_r, column=4, value=f"=IF($C${t3_tot_row}>0,C{sub_r}/$C${t3_tot_row},0)").number_format = FMT_PCT
        ws4.cell(row=sub_r, column=5, value=f"=IF({tot_area_ref}>0,C{sub_r}*10000/{tot_area_ref},0)").number_format = FMT_MONEY
        ws4.cell(row=sub_r, column=6, value=f"=IF({scale_ref}>0,C{sub_r}/{scale_ref},0)").number_format = FMT_MONEY
        ws4.cell(row=sub_r, column=7, value=g_note)
        # Hidden semantic key for zero-latency roundtrip mapping on re-import
        g_skey = next((k for k, ref in p_ref.items() if ref == base_ref), "")
        ws4.cell(row=sub_r, column=8, value=g_skey)
        _style_row(ws4, sub_r, 7, kind="subtotal", right_cols={3, 4, 5, 6}, center_cols={1})
        r4 += 1

        for c_idx, (c_seq, c_name, w, c_note) in enumerate(children):
            if w is not None:
                c_fml = f"=ROUND({base_ref}*{w},2)"
            else:
                c_fml = f"={base_ref}-SUM(C{first_child}:C{r4 - 1})"
            ws4.cell(row=r4, column=1, value=c_seq)
            ws4.cell(row=r4, column=2, value=c_name)
            ws4.cell(row=r4, column=3, value=c_fml).number_format = FMT_MONEY
            ws4.cell(row=r4, column=4, value=f"=IF($C${t3_tot_row}>0,C{r4}/$C${t3_tot_row},0)").number_format = FMT_PCT
            ws4.cell(row=r4, column=5, value=f"=IF({tot_area_ref}>0,C{r4}*10000/{tot_area_ref},0)").number_format = FMT_MONEY
            ws4.cell(row=r4, column=6, value=f"=IF({scale_ref}>0,C{r4}/{scale_ref},0)").number_format = FMT_MONEY
            ws4.cell(row=r4, column=7, value=c_note)
            ws4.cell(row=r4, column=8, value=f"{g_skey}.{c_seq}" if g_skey else c_seq)
            _style_row(ws4, r4, 7, kind="data", right_cols={3, 4, 5, 6}, center_cols={1})
            r4 += 1

    # Contingency row (5%)
    parts_sum_expr = "+".join(f"C{pr}" for pr in part_subtotal_rows)
    ws4.cell(row=t3_cont_row, column=1, value=cont_seq)
    ws4.cell(row=t3_cont_row, column=2, value=cont_lbl)
    ws4.cell(row=t3_cont_row, column=3, value=f"=ROUND(({parts_sum_expr})*{cont_rate_ref},2)").number_format = FMT_MONEY
    ws4.cell(row=t3_cont_row, column=4, value=f"=IF($C${t3_tot_row}>0,C{t3_cont_row}/$C${t3_tot_row},0)").number_format = FMT_PCT
    ws4.cell(row=t3_cont_row, column=5, value=f"=IF({tot_area_ref}>0,C{t3_cont_row}*10000/{tot_area_ref},0)").number_format = FMT_MONEY
    ws4.cell(row=t3_cont_row, column=6, value=f"=IF({scale_ref}>0,C{t3_cont_row}/{scale_ref},0)").number_format = FMT_MONEY
    ws4.cell(row=t3_cont_row, column=7, value="按前期各部分工程及费用之和 × 5% 计取")
    ws4.cell(row=t3_cont_row, column=8, value="contingency_cost")
    _style_row(ws4, t3_cont_row, 7, kind="subtotal", right_cols={3, 4, 5, 6}, center_cols={1})

    # Total investment row
    tot_inv_expr = parts_sum_expr + f"+C{t3_cont_row}"
    ws4.cell(row=t3_tot_row, column=1, value="合计")
    ws4.cell(row=t3_tot_row, column=2, value="项目估算总投资合计")
    ws4.cell(row=t3_tot_row, column=3, value=f"={tot_inv_expr}").number_format = FMT_MONEY
    ws4.cell(row=t3_tot_row, column=4, value=f"=IF($C${t3_tot_row}>0,C{t3_tot_row}/$C${t3_tot_row},0)").number_format = FMT_PCT
    ws4.cell(row=t3_tot_row, column=5, value=f"=IF({tot_area_ref}>0,C{t3_tot_row}*10000/{tot_area_ref},0)").number_format = FMT_MONEY
    ws4.cell(row=t3_tot_row, column=6, value=f"=IF({scale_ref}>0,C{t3_tot_row}/{scale_ref},0)").number_format = FMT_MONEY
    ws4.cell(row=t3_tot_row, column=7, value="依据 CECA/GC 1-2015 汇总，与 Sheet 1 参数总览及全篇报告一致")
    ws4.cell(row=t3_tot_row, column=8, value="total_investment")
    _style_row(ws4, t3_tot_row, 7, kind="total", right_cols={3, 4, 5, 6}, center_cols={1})

    t3_tot_ref = _abs_sref(S4, "C", t3_tot_row)

    # =========================================================================
    # SHEET 5: 05_T4_资金筹措与分年计划
    # =========================================================================
    year_weights_map = {
        1: [1.0],
        2: [0.45, 0.55],
        3: [0.25, 0.45, 0.30],
        4: [0.15, 0.35, 0.35, 0.15],
        5: [0.10, 0.25, 0.30, 0.25, 0.10],
    }
    w_list = year_weights_map[n_build_years]
    t4_headers = ["序号", "资金支出 / 筹措项", "合计 (万元)"] + [f"第{i}年 (万元)" for i in range(1, n_build_years + 1)] + ["占总投资比例", "平衡与合规说明"]
    n_t4_cols = len(t4_headers)
    months_banner = (
        f"按建设工期 {int(round(months_v))} 个月（{n_build_years} 个建设年度）自动展开，横纵向 =SUM(...) 交叉校验 0 缺口。"
        if months_v is not None
        else f"建设工期待补充（暂按 {n_build_years} 个建设年度骨架展开，录入工期后可按实调整），横纵向 =SUM(...) 交叉校验 0 缺口。"
    )
    _style_banner(ws5, n_t4_cols, f"{proj['name']} — 表 7-2 分年资金使用计划与筹措平衡表", months_banner)
    _write_table_headers(ws5, 4, t4_headers)
    ws5.freeze_panes = "A5"

    yr_start_col = 4
    yr_end_col = 3 + n_build_years
    pct_col = yr_end_col + 1
    note_col = yr_end_col + 2
    yr_s_let = get_column_letter(yr_start_col)
    yr_e_let = get_column_letter(yr_end_col)
    right_t4 = set(range(3, pct_col + 1))

    # Row 5: Use of funds
    ws5.cell(row=5, column=1, value="1")
    ws5.cell(row=5, column=2, value="资金使用：建设投资支出计划")
    ws5.cell(row=5, column=3, value=f"=SUM({yr_s_let}5:{yr_e_let}5)").number_format = FMT_MONEY
    for yi, w in enumerate(w_list):
        col_i = yr_start_col + yi
        if yi < n_build_years - 1:
            fml = f"=ROUND({t3_tot_ref}*{w},2)"
        elif n_build_years == 1:
            fml = f"={t3_tot_ref}"
        else:
            prev_let = get_column_letter(col_i - 1)
            fml = f"={t3_tot_ref}-SUM({yr_s_let}5:{prev_let}5)"
        ws5.cell(row=5, column=col_i, value=fml).number_format = FMT_MONEY
    ws5.cell(row=5, column=pct_col, value=f"=IF({t3_tot_ref}>0,C5/{t3_tot_ref},0)").number_format = FMT_PCT
    ws5.cell(row=5, column=note_col, value="联动表 7-1 估算总投资")
    _style_row(ws5, 5, n_t4_cols, kind="subtotal", right_cols=right_t4, center_cols={1})

    # Row 6: Total funding (= Row 7 + Row 8)
    ws5.cell(row=6, column=1, value="2")
    ws5.cell(row=6, column=2, value="资金筹措合计")
    ws5.cell(row=6, column=3, value=f"=SUM({yr_s_let}6:{yr_e_let}6)").number_format = FMT_MONEY
    for yi in range(n_build_years):
        col_i = yr_start_col + yi
        cl = get_column_letter(col_i)
        ws5.cell(row=6, column=col_i, value=f"=SUM({cl}7:{cl}8)").number_format = FMT_MONEY
    ws5.cell(row=6, column=pct_col, value=f"=IF(C5>0,C6/C5,0)").number_format = FMT_PCT
    ws5.cell(row=6, column=note_col, value="100% 资金来源闭环落实")
    _style_row(ws5, 6, n_t4_cols, kind="subtotal", right_cols=right_t4, center_cols={1})

    # Rows 7 & 8: Pack-specific two funding sources
    if pack_id == "industrial-park":
        src2_lbl = "其中：地方政府专项债券资金"
        src1_lbl = "其中：项目资本金（财政/实施主体自有）"
        src2_note = "财预〔2020〕94号地方政府专项债"
        src1_note = "资本金占比须 ≥20%"
        # Row 8: Special bond split by weights (capped at total investment)
        ws5.cell(row=8, column=1, value="2.2")
        ws5.cell(row=8, column=2, value=src2_lbl)
        ws5.cell(row=8, column=3, value=f"=SUM({yr_s_let}8:{yr_e_let}8)").number_format = FMT_MONEY
        bond_eff_expr = f"MIN({p_ref['special_bond_amount']},{t3_tot_ref})"
        for yi, w in enumerate(w_list):
            col_i = yr_start_col + yi
            if yi < n_build_years - 1:
                fml = f"=ROUND({bond_eff_expr}*{w},2)"
            elif n_build_years == 1:
                fml = f"={bond_eff_expr}"
            else:
                prev_let = get_column_letter(col_i - 1)
                fml = f"={bond_eff_expr}-SUM({yr_s_let}8:{prev_let}8)"
            ws5.cell(row=8, column=col_i, value=fml).number_format = FMT_MONEY
        ws5.cell(row=8, column=pct_col, value="=IF(C5>0,C8/C5,0)").number_format = FMT_PCT
        ws5.cell(row=8, column=note_col, value=src2_note)
        _style_row(ws5, 8, n_t4_cols, kind="data", right_cols=right_t4, center_cols={1})

        # Row 7: Capital fills exact annual balance
        ws5.cell(row=7, column=1, value="2.1")
        ws5.cell(row=7, column=2, value=src1_lbl)
        ws5.cell(row=7, column=3, value=f"=SUM({yr_s_let}7:{yr_e_let}7)").number_format = FMT_MONEY
        for yi in range(n_build_years):
            col_i = yr_start_col + yi
            cl = get_column_letter(col_i)
            ws5.cell(row=7, column=col_i, value=f"={cl}5-{cl}8").number_format = FMT_MONEY
        ws5.cell(row=7, column=pct_col, value="=IF(C5>0,C7/C5,0)").number_format = FMT_PCT
        ws5.cell(row=7, column=note_col, value=src1_note)
        _style_row(ws5, 7, n_t4_cols, kind="data", right_cols=right_t4, center_cols={1})
    elif pack_id == "hospital":
        ws5.cell(row=7, column=1, value="2.1")
        ws5.cell(row=7, column=2, value="其中：市/区财政基本建设资金 (60%)")
        ws5.cell(row=7, column=3, value=f"=SUM({yr_s_let}7:{yr_e_let}7)").number_format = FMT_MONEY
        for yi in range(n_build_years):
            col_i = yr_start_col + yi
            cl = get_column_letter(col_i)
            ws5.cell(row=7, column=col_i, value=f"=ROUND({cl}5*0.60,2)").number_format = FMT_MONEY
        ws5.cell(row=7, column=pct_col, value="=IF(C5>0,C7/C5,0)").number_format = FMT_PCT
        ws5.cell(row=7, column=note_col, value="政府卫生健康基建拨款")
        _style_row(ws5, 7, n_t4_cols, kind="data", right_cols=right_t4, center_cols={1})

        ws5.cell(row=8, column=1, value="2.2")
        ws5.cell(row=8, column=2, value="其中：医疗专项债 / 医院自筹资金 (40%)")
        ws5.cell(row=8, column=3, value=f"=SUM({yr_s_let}8:{yr_e_let}8)").number_format = FMT_MONEY
        for yi in range(n_build_years):
            col_i = yr_start_col + yi
            cl = get_column_letter(col_i)
            ws5.cell(row=8, column=col_i, value=f"={cl}5-{cl}7").number_format = FMT_MONEY
        ws5.cell(row=8, column=pct_col, value="=IF(C5>0,C8/C5,0)").number_format = FMT_PCT
        ws5.cell(row=8, column=note_col, value="以医疗净收益覆盖还本付息")
        _style_row(ws5, 8, n_t4_cols, kind="data", right_cols=right_t4, center_cols={1})
    else:  # edu-school
        sub_ref = p_ref["renewable_subsidy"]
        ws5.cell(row=8, column=1, value="2.2")
        ws5.cell(row=8, column=2, value="其中：市级新能源供热 30% 专项补助")
        ws5.cell(row=8, column=3, value=f"=SUM({yr_s_let}8:{yr_e_let}8)").number_format = FMT_MONEY
        for yi in range(n_build_years):
            col_i = yr_start_col + yi
            if yi == n_build_years - 1:
                ws5.cell(row=8, column=col_i, value=f"=MIN({sub_ref},{t3_tot_ref})").number_format = FMT_MONEY
            else:
                ws5.cell(row=8, column=col_i, value=0.0).number_format = FMT_MONEY
        ws5.cell(row=8, column=pct_col, value="=IF(C5>0,C8/C5,0)").number_format = FMT_PCT
        ws5.cell(row=8, column=note_col, value="京发改〔2023〕1309号（竣工调试年度拨付）")
        _style_row(ws5, 8, n_t4_cols, kind="data", right_cols=right_t4, center_cols={1})

        ws5.cell(row=7, column=1, value="2.1")
        ws5.cell(row=7, column=2, value="其中：市/区级财政基本建设资金")
        ws5.cell(row=7, column=3, value=f"=SUM({yr_s_let}7:{yr_e_let}7)").number_format = FMT_MONEY
        for yi in range(n_build_years):
            col_i = yr_start_col + yi
            cl = get_column_letter(col_i)
            ws5.cell(row=7, column=col_i, value=f"={cl}5-{cl}8").number_format = FMT_MONEY
        ws5.cell(row=7, column=pct_col, value="=IF(C5>0,C7/C5,0)").number_format = FMT_PCT
        ws5.cell(row=7, column=note_col, value="政府教育基建财政统筹保障")
        _style_row(ws5, 7, n_t4_cols, kind="data", right_cols=right_t4, center_cols={1})

    # Row 9: Annual Surplus / Deficit (=0.00 check)
    ws5.cell(row=9, column=1, value="3")
    ws5.cell(row=9, column=2, value="年度资金盈余（缺口）校验")
    ws5.cell(row=9, column=3, value="=C6-C5").number_format = FMT_MONEY
    for yi in range(n_build_years):
        col_i = yr_start_col + yi
        cl = get_column_letter(col_i)
        ws5.cell(row=9, column=col_i, value=f"={cl}6-{cl}5").number_format = FMT_MONEY
    ws5.cell(row=9, column=pct_col, value='=IF(ABS(C9)<0.01,"平衡","缺口")')
    ws5.cell(row=9, column=note_col, value="公式自动校验：各年度 0 缺口")
    _style_row(ws5, 9, n_t4_cols, kind="total", right_cols=set(range(3, yr_end_col + 1)), center_cols={1, pct_col})

    # =========================================================================
    # SHEET 6: 06_T5_12年现金流与财务评价 (Live =IRR / =NPV / DSCR Formulas)
    # =========================================================================
    disc_ref = p_ref["discount_rate"]
    ws6.freeze_panes = "A5"

    if pack_id == "industrial-park":
        t5_headers = [
            "年份", "建设/运营阶段", "出租率", "现金流入 (万元)", "现金流出 (万元)",
            "全投资净现金流 (万元)", "累计净现金流 (万元)", "专项债还本 (万元)",
            "专项债付息 (万元)", "本息合计 (万元)", "运营净收益(不含余值)",
        ]
        _style_banner(ws6, 11, f"{proj['name']} — 表 7-3 全投资现金流与专项债本息覆盖倍数 (DSCR) 测算表", "12 年期（2年建设 + 10年运营）全活公式测算：含 =IRR、=NPV(5%)、静态回收期及财预〔2020〕94号 DSCR 判定。")
        _write_table_headers(ws6, 4, t5_headers)

        rent_r = p_ref["annual_rent_revenue"]
        svc_r = p_ref["annual_service_revenue"]
        op_r = p_ref["annual_operating_cost"]
        occ_r = p_ref["occupancy_rate_pct"]
        bnd_r = p_ref["special_bond_amount"]
        br_r = p_ref["bond_interest_rate_pct"]
        bt_r = p_ref["bond_term_years"]
        res_r = p_ref["residual_rate"]

        for yr in range(1, 13):
            row_i = 4 + yr  # rows 5..16
            ws6.cell(row=row_i, column=1, value=f"第{yr}年")
            if yr == 1:
                ws6.cell(row=row_i, column=2, value="建设期第1年")
                ws6.cell(row=row_i, column=3, value=0.0).number_format = FMT_PCT
                ws6.cell(row=row_i, column=4, value=0.0).number_format = FMT_MONEY
                ws6.cell(row=row_i, column=5, value=f"=ROUND({t3_tot_ref}*0.45,2)").number_format = FMT_MONEY
                ws6.cell(row=row_i, column=6, value=f"=D{row_i}-E{row_i}").number_format = FMT_MONEY
                ws6.cell(row=row_i, column=7, value=f"=F{row_i}").number_format = FMT_MONEY
                ws6.cell(row=row_i, column=8, value=0.0).number_format = FMT_MONEY
                ws6.cell(row=row_i, column=9, value=0.0).number_format = FMT_MONEY
                ws6.cell(row=row_i, column=10, value=f"=H{row_i}+I{row_i}").number_format = FMT_MONEY
                ws6.cell(row=row_i, column=11, value=0.0).number_format = FMT_MONEY
            elif yr == 2:
                ws6.cell(row=row_i, column=2, value="建设期第2年")
                ws6.cell(row=row_i, column=3, value=0.0).number_format = FMT_PCT
                ws6.cell(row=row_i, column=4, value=0.0).number_format = FMT_MONEY
                ws6.cell(row=row_i, column=5, value=f"={t3_tot_ref}-E5").number_format = FMT_MONEY
                ws6.cell(row=row_i, column=6, value=f"=D{row_i}-E{row_i}").number_format = FMT_MONEY
                ws6.cell(row=row_i, column=7, value=f"=G{row_i - 1}+F{row_i}").number_format = FMT_MONEY
                ws6.cell(row=row_i, column=8, value=0.0).number_format = FMT_MONEY
                ws6.cell(row=row_i, column=9, value=0.0).number_format = FMT_MONEY
                ws6.cell(row=row_i, column=10, value=f"=H{row_i}+I{row_i}").number_format = FMT_MONEY
                ws6.cell(row=row_i, column=11, value=0.0).number_format = FMT_MONEY
            else:
                op_idx = yr - 2  # 1..10
                ws6.cell(row=row_i, column=2, value=f"运营期第{op_idx}年")
                if op_idx == 1:
                    occ_fml = f"=MIN(0.75,{occ_r})"
                elif op_idx == 2:
                    occ_fml = f"=MIN(0.85,{occ_r})"
                else:
                    occ_fml = f"={occ_r}"
                ws6.cell(row=row_i, column=3, value=occ_fml).number_format = FMT_PCT
                op_inflow_expr = f"ROUND(({rent_r}+{svc_r})*C{row_i},2)"
                if yr == 12:
                    inflow_fml = f"={op_inflow_expr}+ROUND({t3_tot_ref}*{res_r},2)"
                else:
                    inflow_fml = f"={op_inflow_expr}"
                ws6.cell(row=row_i, column=4, value=inflow_fml).number_format = FMT_MONEY
                ws6.cell(row=row_i, column=5, value=f"=ROUND({op_r}*(0.65+0.35*C{row_i}),2)").number_format = FMT_MONEY
                ws6.cell(row=row_i, column=6, value=f"=D{row_i}-E{row_i}").number_format = FMT_MONEY
                ws6.cell(row=row_i, column=7, value=f"=G{row_i - 1}+F{row_i}").number_format = FMT_MONEY

                # Equal-principal repayment dynamically bound to Sheet 1 bond_term_years (exact closure at maturity)
                if op_idx == 1:
                    prin_fml = f"=IF({bt_r}>0,IF(1<{bt_r},ROUND({bnd_r}/{bt_r},2),{bnd_r}),0)"
                    int_fml = f"=IF({bt_r}>0,ROUND({bnd_r}*{br_r},2),0)"
                else:
                    prin_fml = (
                        f"=IF({bt_r}>0,IF({op_idx}<{bt_r},ROUND({bnd_r}/{bt_r},2),"
                        f"IF({op_idx}={bt_r},MAX(0,{bnd_r}-SUM($H$7:H{row_i - 1})),0)),0)"
                    )
                    int_fml = f"=IF(AND({bt_r}>0,{op_idx}<={bt_r}),ROUND(MAX(0,{bnd_r}-SUM($H$7:H{row_i - 1}))*{br_r},2),0)"
                ws6.cell(row=row_i, column=8, value=prin_fml).number_format = FMT_MONEY
                ws6.cell(row=row_i, column=9, value=int_fml).number_format = FMT_MONEY
                ws6.cell(row=row_i, column=10, value=f"=H{row_i}+I{row_i}").number_format = FMT_MONEY
                # Pure operational net cash flow during bond term (excludes Year-12 asset residual value)
                ws6.cell(
                    row=row_i,
                    column=11,
                    value=f"=IF({bt_r}>0,IF({op_idx}<={bt_r},{op_inflow_expr}-E{row_i},0),{op_inflow_expr}-E{row_i})",
                ).number_format = FMT_MONEY
            _style_row(ws6, row_i, 11, kind="data", right_cols=set(range(3, 12)), center_cols={1, 2})

        # Row 17: 12-year totals
        ws6.cell(row=17, column=1, value="合计")
        ws6.cell(row=17, column=2, value="12年计算期汇总")
        ws6.cell(row=17, column=3, value="—")
        for col_i in (4, 5, 6, 8, 9, 10, 11):
            cl = get_column_letter(col_i)
            ws6.cell(row=17, column=col_i, value=f"=SUM({cl}5:{cl}16)").number_format = FMT_MONEY
        ws6.cell(row=17, column=7, value="=G16").number_format = FMT_MONEY
        _style_row(ws6, 17, 11, kind="total", right_cols=set(range(4, 12)), center_cols={1, 2, 3})

        # Summary Financial KPI Block (rows 19..24)
        ws6.cell(row=19, column=1, value="核心财务评价与专项债平衡指标（实时公式）").font = FONT_BOLD
        ws6.merge_cells("A19:K19")
        ws6.cell(row=19, column=1).fill = FILL_SECTION

        kpi_rows = [
            (20, "财务内部收益率 (FIRR)", "=IFERROR(IRR(F5:F16),0)", FMT_PCT, "全投资 12 年净现金流 =IRR(F5:F16)"),
            (21, "财务净现值 FNPV (5%) (万元)", f"=NPV({disc_ref},F5:F16)", FMT_MONEY, "全投资 12 年净现金流 =NPV(5%, F5:F16)"),
            (22, "静态投资回收期 (年)", '=IFERROR(IF(MAX(G5:G16)<0,12,IF(COUNTIF(G5:G16,"<0")=0,1,COUNTIF(G5:G16,"<0")+ABS(INDEX(G5:G16,COUNTIF(G5:G16,"<0")))/INDEX(F5:F16,COUNTIF(G5:G16,"<0")+1))),12)', FMT_DEC2, "含 2 年建设期累计现金流转正精确插值"),
            (
                23,
                "专项债本息覆盖倍数 (DSCR)",
                (
                    f"=IF({bt_r}<=10,IF(SUM(J7:J16)>0,SUM(K7:K16)/SUM(J7:J16),0),"
                    f"IF(({bnd_r}+ROUND({bnd_r}*{br_r}*({bt_r}+1)/2,2))>0,"
                    f"(SUM(K7:K16)+({bt_r}-10)*K16)/({bnd_r}+ROUND({bnd_r}*{br_r}*({bt_r}+1)/2,2)),0))"
                ),
                FMT_DSCR,
                "专项债存续期运营纯净收益合计 ÷ 专项债还本付息合计（不含资产余值，动态联动 bond_term_years）",
            ),
            (24, "专项债自求平衡合规判定", '=IF(C23>=1.2,"达标 (≥1.20×，符合财预〔2020〕94号)","未达标 (<1.20× 预警)")', "@", "财政部 财预〔2020〕94号 专项债覆盖红线 ≥1.20×"),
        ]
        for kr, klbl, kfml, kfmt, knote in kpi_rows:
            ws6.merge_cells(start_row=kr, start_column=1, end_row=kr, end_column=2)
            ws6.merge_cells(start_row=kr, start_column=4, end_row=kr, end_column=11)
            ws6.cell(row=kr, column=1, value=klbl)
            c_k = ws6.cell(row=kr, column=3, value=kfml)
            c_k.number_format = kfmt
            ws6.cell(row=kr, column=4, value=knote)
            _style_row(ws6, kr, 11, kind=("total" if kr in {23, 24} else "subtotal"), right_cols={3}, center_cols=set())

        # Link Sheet 1 KPIs back to Sheet 6
        ws1.cell(row=r_s1_firr, column=3, value=f"='{S6}'!C20")
        ws1.cell(row=r_s1_fnpv, column=3, value=f"='{S6}'!C21")
        ws1.cell(row=r_s1_dscr, column=3, value=f"='{S6}'!C23")

    elif pack_id == "hospital":
        t5_headers = ["年份", "建设/运营阶段", "业务负荷率", "现金流入 (万元)", "现金流出 (万元)", "净现金流量 (万元)", "累计净现金流量 (万元)", "测算口径说明"]
        _style_banner(ws6, 8, f"{proj['name']} — 表 7-3 项目全投资财务现金流量与效益测算表", "12 年期（2年建设 + 10年运营）全活公式测算：含 =IRR、=NPV(5%) 及静态回收期。")
        _write_table_headers(ws6, 4, t5_headers)

        rev_r = p_ref["annual_medical_revenue"]
        op_r = p_ref["annual_operating_cost"]
        res_r = p_ref["residual_rate"]
        ramp = [0.85, 0.95] + [1.0] * 8

        for yr in range(1, 13):
            row_i = 4 + yr
            ws6.cell(row=row_i, column=1, value=f"第{yr}年")
            if yr == 1:
                ws6.cell(row=row_i, column=2, value="建设期第1年")
                ws6.cell(row=row_i, column=3, value=0.0).number_format = FMT_PCT
                ws6.cell(row=row_i, column=4, value=0.0).number_format = FMT_MONEY
                ws6.cell(row=row_i, column=5, value=f"=ROUND({t3_tot_ref}*0.45,2)").number_format = FMT_MONEY
                ws6.cell(row=row_i, column=6, value=f"=D{row_i}-E{row_i}").number_format = FMT_MONEY
                ws6.cell(row=row_i, column=7, value=f"=F{row_i}").number_format = FMT_MONEY
                ws6.cell(row=row_i, column=8, value="首期基建与土建投资支出（45%）")
            elif yr == 2:
                ws6.cell(row=row_i, column=2, value="建设期第2年")
                ws6.cell(row=row_i, column=3, value=0.0).number_format = FMT_PCT
                ws6.cell(row=row_i, column=4, value=0.0).number_format = FMT_MONEY
                ws6.cell(row=row_i, column=5, value=f"={t3_tot_ref}-E5").number_format = FMT_MONEY
                ws6.cell(row=row_i, column=6, value=f"=D{row_i}-E{row_i}").number_format = FMT_MONEY
                ws6.cell(row=row_i, column=7, value=f"=G{row_i - 1}+F{row_i}").number_format = FMT_MONEY
                ws6.cell(row=row_i, column=8, value="二期建设与大型医疗设备安装调试（55%）")
            else:
                op_idx = yr - 2
                rf = ramp[op_idx - 1]
                ws6.cell(row=row_i, column=2, value=f"运营期第{op_idx}年")
                ws6.cell(row=row_i, column=3, value=rf).number_format = FMT_PCT
                if yr == 12:
                    inflow_fml = f"=ROUND({rev_r}*C{row_i},2)+ROUND({t3_tot_ref}*{res_r},2)"
                    note_txt = "满负荷运营 + 回收第 12 年固定资产余值（35%）"
                else:
                    inflow_fml = f"=ROUND({rev_r}*C{row_i},2)"
                    note_txt = f"负荷率 {int(rf * 100)}% 医疗业务收入与运营成本"
                ws6.cell(row=row_i, column=4, value=inflow_fml).number_format = FMT_MONEY
                ws6.cell(row=row_i, column=5, value=f"=ROUND({op_r}*(0.65+0.35*C{row_i}),2)").number_format = FMT_MONEY
                ws6.cell(row=row_i, column=6, value=f"=D{row_i}-E{row_i}").number_format = FMT_MONEY
                ws6.cell(row=row_i, column=7, value=f"=G{row_i - 1}+F{row_i}").number_format = FMT_MONEY
                ws6.cell(row=row_i, column=8, value=note_txt)
            _style_row(ws6, row_i, 8, kind="data", right_cols={3, 4, 5, 6, 7}, center_cols={1, 2})

        ws6.cell(row=17, column=1, value="合计")
        ws6.cell(row=17, column=2, value="12年计算期汇总")
        ws6.cell(row=17, column=3, value="—")
        for col_i in (4, 5, 6):
            cl = get_column_letter(col_i)
            ws6.cell(row=17, column=col_i, value=f"=SUM({cl}5:{cl}16)").number_format = FMT_MONEY
        ws6.cell(row=17, column=7, value="=G16").number_format = FMT_MONEY
        ws6.cell(row=17, column=8, value="12年期全投资净现金流汇总")
        _style_row(ws6, 17, 8, kind="total", right_cols={4, 5, 6, 7}, center_cols={1, 2, 3})

        ws6.cell(row=19, column=1, value="核心财务评价指标（实时公式）").font = FONT_BOLD
        ws6.merge_cells("A19:H19")
        ws6.cell(row=19, column=1).fill = FILL_SECTION

        kpi_rows_h = [
            (20, "财务内部收益率 (FIRR)", "=IFERROR(IRR(F5:F16),0)", FMT_PCT, "全投资 12 年净现金流 =IRR(F5:F16)"),
            (21, "财务净现值 FNPV (5%) (万元)", f"=NPV({disc_ref},F5:F16)", FMT_MONEY, "全投资 12 年净现金流 =NPV(5%, F5:F16)"),
            (22, "静态投资回收期 (年)", '=IFERROR(IF(MAX(G5:G16)<0,12,IF(COUNTIF(G5:G16,"<0")=0,1,COUNTIF(G5:G16,"<0")+ABS(INDEX(G5:G16,COUNTIF(G5:G16,"<0")))/INDEX(F5:F16,COUNTIF(G5:G16,"<0")+1))),12)', FMT_DEC2, "含 2 年建设期静态投资回收期"),
            (23, "财务可行性判定", '=IF(C20>=0.05,"财务可行 (FIRR ≥ 5.00%)","公益性医院项目，建议配置财政补助兜底")', "@", "对照行业基准折现率 5.00%"),
        ]
        for kr, klbl, kfml, kfmt, knote in kpi_rows_h:
            ws6.merge_cells(start_row=kr, start_column=1, end_row=kr, end_column=2)
            ws6.merge_cells(start_row=kr, start_column=4, end_row=kr, end_column=8)
            ws6.cell(row=kr, column=1, value=klbl)
            ws6.cell(row=kr, column=3, value=kfml).number_format = kfmt
            ws6.cell(row=kr, column=4, value=knote)
            _style_row(ws6, kr, 8, kind=("total" if kr == 23 else "subtotal"), right_cols={3}, center_cols=set())

        ws1.cell(row=r_s1_firr, column=3, value=f"='{S6}'!C20")
        ws1.cell(row=r_s1_fnpv, column=3, value=f"='{S6}'!C21")

    else:  # edu-school public fiscal lifecycle
        t5_headers = ["年份", "建设/运营阶段", "财政拨款/收入 (万元)", "基建/运维支出 (万元)", "财政收支结余 (万元)", "新能源节费与补助 (万元)", "累计节能/补助 (万元)", "公办教育平衡说明"]
        _style_banner(ws6, 8, f"{proj['name']} — 表 7-3 12年期财政运维平衡与新能源节能效益测算表", "非营利公办教育不虚构商业学费收益；实时联动财政公用经费收支平衡及京发改〔2023〕1309号节能折现效益。")
        _write_table_headers(ws6, 4, t5_headers)

        stu_r = p_ref["total_students"]
        gr_r = p_ref["public_grant_per_student"]
        ren_r = p_ref["renewable_energy_cost"]
        sav_r = p_ref["energy_saving_rate"]
        sub_r = p_ref["renewable_subsidy"]
        real_op_r = p_ref.get("annual_operating_cost")
        real_sav_r = p_ref.get("annual_energy_saving")
        op_grant_fml = f"={real_op_r}" if real_op_r else f"=ROUND({stu_r}*{gr_r},2)"
        op_sav_fml = f"={real_sav_r}" if real_sav_r else f"=ROUND({ren_r}*{sav_r},2)"
        op_note_txt = (
            "项目实测年运维经费财政托底平衡"
            if real_op_r
            else "生均公用经费财政托底平衡"
        ) + (
            " + 项目实测新能源年节电节费"
            if real_sav_r
            else " + 地源热泵/光伏年节电节费（按12%参考）"
        )

        for yr in range(1, 13):
            row_i = 4 + yr
            ws6.cell(row=row_i, column=1, value=f"第{yr}年")
            if yr == 1:
                ws6.cell(row=row_i, column=2, value="建设期第1年")
                ws6.cell(row=row_i, column=3, value=f"=D{row_i}").number_format = FMT_MONEY
                ws6.cell(row=row_i, column=4, value=f"=ROUND({t3_tot_ref}*0.45,2)").number_format = FMT_MONEY
                ws6.cell(row=row_i, column=5, value=f"=C{row_i}-D{row_i}").number_format = FMT_MONEY
                ws6.cell(row=row_i, column=6, value=0.0).number_format = FMT_MONEY
                ws6.cell(row=row_i, column=7, value=f"=F{row_i}").number_format = FMT_MONEY
                ws6.cell(row=row_i, column=8, value="市区财政基建拨款与建设支出平衡（45%）")
            elif yr == 2:
                ws6.cell(row=row_i, column=2, value="建设期第2年")
                ws6.cell(row=row_i, column=3, value=f"=D{row_i}").number_format = FMT_MONEY
                ws6.cell(row=row_i, column=4, value=f"={t3_tot_ref}-D5").number_format = FMT_MONEY
                ws6.cell(row=row_i, column=5, value=f"=C{row_i}-D{row_i}").number_format = FMT_MONEY
                ws6.cell(row=row_i, column=6, value=f"={sub_r}").number_format = FMT_MONEY
                ws6.cell(row=row_i, column=7, value=f"=G{row_i - 1}+F{row_i}").number_format = FMT_MONEY
                ws6.cell(row=row_i, column=8, value="基建投入（55%），含新能源 30% 市级专项补助")
            else:
                op_idx = yr - 2
                ws6.cell(row=row_i, column=2, value=f"运营期第{op_idx}年")
                ws6.cell(row=row_i, column=3, value=op_grant_fml).number_format = FMT_MONEY
                ws6.cell(row=row_i, column=4, value=f"=C{row_i}").number_format = FMT_MONEY
                ws6.cell(row=row_i, column=5, value=f"=C{row_i}-D{row_i}").number_format = FMT_MONEY
                ws6.cell(row=row_i, column=6, value=op_sav_fml).number_format = FMT_MONEY
                ws6.cell(row=row_i, column=7, value=f"=G{row_i - 1}+F{row_i}").number_format = FMT_MONEY
                ws6.cell(row=row_i, column=8, value=op_note_txt)
            _style_row(ws6, row_i, 8, kind="data", right_cols={3, 4, 5, 6, 7}, center_cols={1, 2})

        ws6.cell(row=17, column=1, value="合计")
        ws6.cell(row=17, column=2, value="12年全生命周期汇总")
        for col_i in (3, 4, 5, 6):
            cl = get_column_letter(col_i)
            ws6.cell(row=17, column=col_i, value=f"=SUM({cl}5:{cl}16)").number_format = FMT_MONEY
        ws6.cell(row=17, column=7, value="=G16").number_format = FMT_MONEY
        ws6.cell(row=17, column=8, value="公办教育全生命周期财政收支平衡")
        _style_row(ws6, 17, 8, kind="total", right_cols={3, 4, 5, 6, 7}, center_cols={1, 2})

        ws6.cell(row=19, column=1, value="公办教育财政可持续性与绿色节能评价（实时公式）").font = FONT_BOLD
        ws6.merge_cells("A19:H19")
        ws6.cell(row=19, column=1).fill = FILL_SECTION

        kpi_rows_s = [
            (20, "12年全生命周期财政总支出 (万元)", "=SUM(D5:D16)", FMT_MONEY, "含建设期总投资 + 10年运营期生均公用经费"),
            (21, "新能源节费与补助折现净效益 NPV(5%) (万元)", f"=NPV({disc_ref},F5:F16)", FMT_MONEY, "10年期节电节费 + 1309号30%市级补助按 5% 折现"),
            (22, "财政收支平衡校验结论", '=IF(ABS(SUM(E5:E16))<0.01,"平衡 (全生命周期 0 财政缺口)","存在收支缺口需核查")', "@", "验证非营利公办教育财政托底平衡"),
        ]
        for kr, klbl, kfml, kfmt, knote in kpi_rows_s:
            ws6.merge_cells(start_row=kr, start_column=1, end_row=kr, end_column=2)
            ws6.merge_cells(start_row=kr, start_column=4, end_row=kr, end_column=8)
            ws6.cell(row=kr, column=1, value=klbl)
            ws6.cell(row=kr, column=3, value=kfml).number_format = kfmt
            ws6.cell(row=kr, column=4, value=knote)
            _style_row(ws6, kr, 8, kind=("total" if kr == 22 else "subtotal"), right_cols={3}, center_cols=set())

        ws1.cell(row=r_s1_epv, column=3, value=f"='{S6}'!C21")

    # =========================================================================
    # SHEET 2: 02_T1_指标对标表 (Linked to Sheet 1 & Sheet 6 with Live =IF(...))
    # =========================================================================
    _style_banner(ws2, 7, f"{proj['name']} — 表 1-1 主要技术经济指标与规范对标表", "本项目指标实时引用 Sheet 1 参数总览，合规结论由 Excel =IF(...) 公式自动判定。")
    _write_table_headers(ws2, 4, ["序号", "指标名称", "单位", "本项目指标", "规范/政策对标值", "对标依据", "自动合规结论 (=IF)"])
    ws2.freeze_panes = "A5"

    if pack_id == "industrial-park":
        t1_defs = [
            ("1", "项目规划占地面积", "亩", f"={p_ref['site_area_mu']}", FMT_DEC2, "工业用地（M1/M2）", "土地出让/用地预审", '=IF(D5>0,"已确认","待补充")'),
            ("2", "总用地面积", "m²", f"={p_ref['site_area']}", FMT_MONEY, "1 亩 = 666.67 m² 折算", "自然资发〔2023〕72号", '=IF(D6>0,"已核算","待补充")'),
            ("3", "总建筑面积", "m²", f"={p_ref['total_area']}", FMT_AREA, "地上 + 地下合计", "公式汇总", '=IF(D7>0,"已核算","待补充")'),
            ("4", "地上建筑面积", "m²", f"={p_ref['above_ground_area']}", FMT_AREA, "标准厂房 + 研发 + 配套", "规划计容上限", '=IF(D8>0,"已确认","待补充")'),
            ("5", "可租赁产业面积", "m²", f"={p_ref['leasable_area']}", FMT_AREA, "标准厂房 + 研发办公", "专项债收益基数", '=IF(D9>0,"已核算","待补充")'),
            ("6", "容积率", "—", f"={p_ref['far']}", FMT_DEC2, "工业项目一般 ≥1.20", "自然资发〔2023〕72号", '=IF(D10>=1.2,"符合 (≥1.20集约)","低于1.20下限需复核")'),
            ("7", "行政办公及配套用地占比", "%", f"=IF(ISBLANK({p_ref['admin_land_ratio_pct']}),\"\",{p_ref['admin_land_ratio_pct']})", FMT_PCT, "刚性红线 ≤7.00%", "自然资发〔2023〕72号", f'=IF(ISBLANK({p_ref["admin_land_ratio_pct"]}),"待补充",IF(D11<=0.07,"符合 (≤7%红线)","超7%红线不合规"))'),
            ("8", "建筑控制高度", "m", f"=IF(ISBLANK({p_ref['building_height']}),\"\",{p_ref['building_height']})", FMT_DEC2, "丙类多层厂房控高 ≤24m", "GB 55037-2022", f'=IF(ISBLANK({p_ref["building_height"]}),"待补充",IF(D12<=24,"符合 (≤24m)","高层厂房需加强防火"))'),
            ("9", "估算总投资", "万元", f"={t3_tot_ref}", FMT_MONEY, "建安+市政配套+其他+5%预备费", "CECA/GC 1-2015", '=IF(D13>0,"已核算","待补充")'),
            ("10", "亩均投资强度", "万元/亩", f"={p_ref['investment_intensity']}", FMT_MONEY, "一线/先进制造园区 ≥300", "自然资发〔2023〕72号", '=IF(D14>=300,"达标 (≥300万/亩)","低于300万/亩需复核")'),
            ("11", "拟申请地方政府专项债", "万元", f"={p_ref['special_bond_amount']}", FMT_MONEY, "资本金比例 ≥20%", "财预〔2020〕94号", '=IF(D15<=D13*0.8,"资本金比例合规","资本金不足20%")'),
            ("12", "专项债本息覆盖倍数 (DSCR)", "倍", f"={p_ref['dscr']}", FMT_DSCR, "刚性要求 ≥1.20×", "财预〔2020〕94号", '=IF(D16>=1.2,"达标 (≥1.20×)","未达标 (<1.20×预警)")'),
            ("13", "财务内部收益率 (FIRR)", "%", f"={p_ref['firr']}", FMT_PCT, "基准折现率 5.00%", "全投资现金流测算", '=IF(D17>=0.05,"财务稳健 (≥5%)","准公益基建需兼顾产业税收")'),
            ("14", "财务净现值 FNPV(5%)", "万元", f"={p_ref['fnpv']}", FMT_MONEY, "≥0 万元", "12年期全投资现金流", '=IF(D18>=0,"净现值为正","结合园区税收综合平衡")'),
        ]
    elif pack_id == "hospital":
        t1_defs = [
            ("1", "规划总床位数", "床", f"={p_ref['bed_count']}", FMT_INT, "三级综合医院规划规模", "建标 110-2021", '=IF(D5>0,"已确认","待补充")'),
            ("2", "设计日门急诊量", "人次/日", f"={p_ref['outpatient_daily']}", FMT_INT, "按床位 3–4 倍配比", "GB 51039-2014", '=IF(D6>=D5*3,"符合配比","偏低需复核")'),
            ("3", "总用地面积", "m²", f"={p_ref['site_area']}", FMT_AREA, "医疗卫生用地（A51）", "规划红线", '=IF(D7>0,"已确认","待补充")'),
            ("4", "总建筑面积", "m²", f"={p_ref['total_area']}", FMT_AREA, "地上 + 地下合计", "公式汇总", '=IF(D8>0,"已核算","待补充")'),
            ("5", "床均建筑面积", "m²/床", f"={p_ref['area_per_bed']}", FMT_DEC2, "≥110 m²/床", "建标 110-2021", '=IF(D9>=110,"符合建标 (≥110m²/床)","低于建标110-2021下限")'),
            ("6", "容积率", "—", f"={p_ref['far']}", FMT_DEC2, "常规 1.0–2.5", "规划条件", '=IF(D10<=0,"待补充",IF(D10<=2.5,"符合","高密度需院感交通论证"))'),
            ("7", "配建人防工程面积", "m²", f"={p_ref['civil_defense_area']}", FMT_MONEY, "≥地上建面 × 9%", "京人防发〔2020〕106号", f'=IF(D11>={p_ref["above_ground_area"]}*0.09-0.1,"符合 (9%达标)","不足9%红线")'),
            ("8", "大型医疗设备购置费", "万元", f"={p_ref['medical_equip_cost']}", FMT_MONEY, "乙类设备许可单列", "投资估算单列口径", '=IF(D12>0,"已单列","待补充")'),
            ("9", "估算总投资", "万元", f"={t3_tot_ref}", FMT_MONEY, "建安+设备+其他+5%预备费", "CECA/GC 1-2015", '=IF(D13>0,"已核算","待补充")'),
            ("10", "财务内部收益率 (FIRR)", "%", f"={p_ref['firr']}", FMT_PCT, "基准折现率 5.00%", "12年期全投资现金流", '=IF(D14>=0.05,"财务可行 (≥5%)","公益性需财政补助")'),
            ("11", "财务净现值 FNPV(5%)", "万元", f"={p_ref['fnpv']}", FMT_MONEY, "≥0 万元", "12年期全投资现金流", '=IF(D15>=0,"净现值为正","需财政补助兜底")'),
        ]
    else:  # edu-school
        t1_defs = [
            ("1", "办学规模", "班", f"={p_ref['class_count']}", FMT_INT, "按区域学位缺口核定", "发改投资规〔2023〕304号", '=IF(D5>0,"已确认","待补充")'),
            ("2", "在校生总人数", "人", f"={p_ref['total_students']}", FMT_INT, "九年一贯制小学≤40/初中≤45" if is_nine_year_school else "中学 ≤45 人/班", "GB 50099-2011 §3.2.1", (f'=IF(D6<=0,"待补充",IF(AND({p_ref["primary_per_class"]}<=45,{p_ref["middle_per_class"]}<=45),"符合 (九年一贯制班额)","超班额需核查"))' if is_nine_year_school else f'=IF(ISBLANK({p_ref["students_per_class"]}),"待补充",IF({p_ref["students_per_class"]}<=45,"符合 (≤45人/班)","超班额需核查"))')),
            ("3", "教职工编制", "人", f"={p_ref['staff_count']}", FMT_INT, "(2.9+0.6) 人/班", "北京市中小学定编标准", '=IF(D7>0,"已核算","待补充")'),
            ("4", "总用地面积", "m²", f"={p_ref['site_area']}", FMT_AREA, "教育用地规划红线", "规划条件", '=IF(D8>0,"已确认","待补充")'),
            ("5", "生均用地面积", "m²/人", f"={p_ref['land_per_student']}", FMT_DEC2, "中学 ≥23.0 m²/人", "京教建〔2018〕11号", '=IF(D9>=23,"达标 (≥23m²/人)","紧凑集约（地下复合弥补）")'),
            ("6", "总建筑面积", "m²", f"={p_ref['total_area']}", FMT_AREA, "地上 + 地下合计", "公式汇总", '=IF(D10>0,"已核算","待补充")'),
            ("7", "生均地上建筑面积", "m²/人", f"={p_ref['area_per_student']}", FMT_DEC2, "中学 ≥11.2 m²/人", "京教建〔2018〕11号", '=IF(D11>=11.2,"符合 (≥11.2m²/人)","偏紧待核查")'),
            ("8", "容积率", "—", f"={p_ref['far']}", FMT_DEC2, "教育用地常规 ≤1.20", "规划条件", '=IF(D12<=0,"待补充",IF(D12<=1.2,"符合","超常规需专题论证"))'),
            ("9", "建筑控制高度", "m", f"=IF(ISBLANK({p_ref['building_height']}),\"\",{p_ref['building_height']})", FMT_DEC2, "中学教学用房 ≤5层/24m", "GB 50099-2011 §4.3.2", f'=IF(ISBLANK({p_ref["building_height"]}),"待补充",IF(D13<=24,"符合 (≤24m)","超控高需核查"))'),
            ("10", "配建人防工程面积", "m²", f"={p_ref['civil_defense_area']}", FMT_MONEY, "≥地上建面 × 9%", "京人防发〔2020〕106号", f'=IF(D14>={p_ref["above_ground_area"]}*0.09-0.1,"符合 (9%达标)","不足9%红线")'),
            ("11", "估算总投资", "万元", f"={t3_tot_ref}", FMT_MONEY, "工程费+其他费+5%预备费", "CECA/GC 1-2015", '=IF(D15>0,"已核算","待补充")'),
            ("12", "新能源 30% 市级补助", "万元", f"={p_ref['renewable_subsidy']}", FMT_MONEY, "新能源投资 × 30%", "京发改〔2023〕1309号", '=IF(D16>0,"可申报30%市级补助","未触发或待补投资")'),
        ]

    for idx_t1, (sq, nm, unit, fml, nfmt, bench, basis, check_fml) in enumerate(t1_defs, start=5):
        ws2.cell(row=idx_t1, column=1, value=sq)
        ws2.cell(row=idx_t1, column=2, value=nm)
        ws2.cell(row=idx_t1, column=3, value=unit)
        c_v = ws2.cell(row=idx_t1, column=4, value=fml)
        c_v.number_format = nfmt
        ws2.cell(row=idx_t1, column=5, value=bench)
        ws2.cell(row=idx_t1, column=6, value=basis)
        ws2.cell(row=idx_t1, column=7, value=check_fml)
        _style_row(ws2, idx_t1, 7, kind="data", right_cols={4}, center_cols={1, 3})

    # =========================================================================
    # SHEET 7: 07_敏感性分析矩阵 (Two Live 5×5 Formula Matrices)
    # =========================================================================
    _style_banner(ws7, 7, f"{proj['name']} — 双因素动态敏感性分析矩阵（活公式）", "全部矩阵单元格均由实时公式联动 Sheet 1 / Sheet 4 / Sheet 6，修改蓝字假设参数后自动刷新压力测试结果。")
    ws7.freeze_panes = "C6"

    shocks = [-0.20, -0.10, 0.0, 0.10, 0.20]

    def _write_matrix_frame(start_r: int, title: str, row_dim_lbl: str, col_dim_lbl: str) -> Tuple[int, int]:
        ws7.merge_cells(start_row=start_r, start_column=1, end_row=start_r, end_column=7)
        ct = ws7.cell(row=start_r, column=1, value=title)
        ct.font = FONT_BOLD
        ct.fill = FILL_SECTION
        ct.alignment = ALIGN_LEFT
        ws7.row_dimensions[start_r].height = 22

        hdr_r = start_r + 1
        ws7.cell(row=hdr_r, column=1, value=f"{row_dim_lbl} \\ {col_dim_lbl}")
        ws7.cell(row=hdr_r, column=2, value="变动幅度")
        for idx_s, sh in enumerate(shocks):
            c = ws7.cell(row=hdr_r, column=3 + idx_s, value=sh)
            c.number_format = "+0%;-0%;0%"
        ws7.row_dimensions[hdr_r].height = 24
        for col_i in range(1, 8):
            cell = ws7.cell(row=hdr_r, column=col_i)
            cell.font = FONT_HEADER
            cell.fill = FILL_HEADER
            cell.alignment = ALIGN_CENTER
            cell.border = BORDER_HEADER
        return hdr_r, hdr_r + 1

    if pack_id == "industrial-park":
        # Matrix A: DSCR sensitivity (Bond/Investment scale vs Rent & Service Revenue)
        h_r1, d_r1 = _write_matrix_frame(4, "矩阵一：专项债本息覆盖倍数 (DSCR) 双因素压力测试矩阵（基准红线 ≥ 1.20×）", "专项债/投资变动", "园区租金及服务收入变动")
        op_rev_expr = f"(SUM('{S6}'!$D$7:$D$16)-ROUND({t3_tot_ref}*{p_ref['residual_rate']},2))"
        op_cost_expr = f"SUM('{S6}'!$E$7:$E$16)"
        debt_expr = f"SUM('{S6}'!$J$7:$J$16)"
        for ri, rsh in enumerate(shocks):
            cur_r = d_r1 + ri
            ws7.cell(row=cur_r, column=1, value="专项债本息规模")
            c_sh = ws7.cell(row=cur_r, column=2, value=rsh)
            c_sh.number_format = "+0%;-0%;0%"
            for ci in range(5):
                col_i = 3 + ci
                cl = get_column_letter(col_i)
                fml = f"=IF(({debt_expr}*(1+$B{cur_r}))>0,({op_rev_expr}*(1+{cl}${h_r1})-{op_cost_expr})/({debt_expr}*(1+$B{cur_r})),0)"
                cell = ws7.cell(row=cur_r, column=col_i, value=fml)
                cell.number_format = FMT_DSCR
            _style_row(ws7, cur_r, 7, kind=("subtotal" if rsh == 0.0 else "data"), right_cols=set(range(3, 8)), center_cols={1, 2})

        # Matrix B: FNPV(5%) sensitivity (Total Investment vs Revenue)
        # First place exact NPV decomposition helper cells on row 12 (transparent audit trail!)
        ws7.cell(row=12, column=1, value="FNPV(5%) 现值分解辅助行").font = FONT_MUTED
        ws7.cell(row=12, column=2, value="投资现值:")
        ws7.cell(row=12, column=3, value=f"=NPV({disc_ref},'{S6}'!E5:E6)").number_format = FMT_MONEY
        ws7.cell(row=12, column=4, value="运营收入现值:")
        # Discount operational revenue (years 3..12 = total D5:D16 minus Yr12 residual discounted by (1+r)^12)
        ws7.cell(row=12, column=5, value=f"=NPV({disc_ref},'{S6}'!D5:D16)-ROUND({t3_tot_ref}*{p_ref['residual_rate']},2)/((1+{disc_ref})^12)").number_format = FMT_MONEY
        ws7.cell(row=12, column=6, value="运营成本现值:")
        ws7.cell(row=12, column=7, value=f"=NPV({disc_ref},'{S6}'!E5:E16)-C12").number_format = FMT_MONEY
        _style_row(ws7, 12, 7, kind="subtotal", right_cols={3, 5, 7}, center_cols={2, 4, 6})

        h_r2, d_r2 = _write_matrix_frame(14, "矩阵二：财务净现值 FNPV(5%) 双因素敏感性矩阵（单位：万元）", "估算总投资变动", "园区营业收入变动")
        res_pv_expr = f"(ROUND({t3_tot_ref}*{p_ref['residual_rate']},2)/((1+{disc_ref})^12))"
        for ri, rsh in enumerate(shocks):
            cur_r = d_r2 + ri
            ws7.cell(row=cur_r, column=1, value="估算总投资")
            ws7.cell(row=cur_r, column=2, value=rsh).number_format = "+0%;-0%;0%"
            for ci in range(5):
                col_i = 3 + ci
                cl = get_column_letter(col_i)
                fml = f"=ROUND($E$12*(1+{cl}${h_r2})-$G$12-($C$12-{res_pv_expr})*(1+$B{cur_r}),2)"
                ws7.cell(row=cur_r, column=col_i, value=fml).number_format = FMT_MONEY
            _style_row(ws7, cur_r, 7, kind=("subtotal" if rsh == 0.0 else "data"), right_cols=set(range(3, 8)), center_cols={1, 2})

    elif pack_id == "hospital":
        # Helper row 4 for exact NPV decomposition, then Matrix A (FNPV) & Matrix B (Total Investment)
        ws7.cell(row=4, column=1, value="FNPV(5%) 现值分解辅助行").font = FONT_MUTED
        ws7.cell(row=4, column=2, value="投资现值:")
        ws7.cell(row=4, column=3, value=f"=NPV({disc_ref},'{S6}'!E5:E6)").number_format = FMT_MONEY
        ws7.cell(row=4, column=4, value="医疗收入现值:")
        ws7.cell(row=4, column=5, value=f"=NPV({disc_ref},'{S6}'!D5:D16)-ROUND({t3_tot_ref}*{p_ref['residual_rate']},2)/((1+{disc_ref})^12)").number_format = FMT_MONEY
        ws7.cell(row=4, column=6, value="运营成本现值:")
        ws7.cell(row=4, column=7, value=f"=NPV({disc_ref},'{S6}'!E5:E16)-C4").number_format = FMT_MONEY
        _style_row(ws7, 4, 7, kind="subtotal", right_cols={3, 5, 7}, center_cols={2, 4, 6})

        h_r1, d_r1 = _write_matrix_frame(6, "矩阵一：财务净现值 FNPV(5%) 双因素敏感性矩阵（单位：万元）", "估算总投资变动", "医疗业务收入变动")
        res_pv_expr = f"(ROUND({t3_tot_ref}*{p_ref['residual_rate']},2)/((1+{disc_ref})^12))"
        for ri, rsh in enumerate(shocks):
            cur_r = d_r1 + ri
            ws7.cell(row=cur_r, column=1, value="估算总投资")
            ws7.cell(row=cur_r, column=2, value=rsh).number_format = "+0%;-0%;0%"
            for ci in range(5):
                col_i = 3 + ci
                cl = get_column_letter(col_i)
                fml = f"=ROUND($E$4*(1+{cl}${h_r1})-$G$4-($C$4-{res_pv_expr})*(1+$B{cur_r}),2)"
                ws7.cell(row=cur_r, column=col_i, value=fml).number_format = FMT_MONEY
            _style_row(ws7, cur_r, 7, kind=("subtotal" if rsh == 0.0 else "data"), right_cols=set(range(3, 8)), center_cols={1, 2})

        h_r2, d_r2 = _write_matrix_frame(14, "矩阵二：医院估算总投资双因素敏感性矩阵（建安工程费 × 医疗设备费，万元）", "建安工程费变动", "大型医疗设备费变动")
        for ri, rsh in enumerate(shocks):
            cur_r = d_r2 + ri
            ws7.cell(row=cur_r, column=1, value="建安工程费")
            ws7.cell(row=cur_r, column=2, value=rsh).number_format = "+0%;-0%;0%"
            for ci in range(5):
                col_i = 3 + ci
                cl = get_column_letter(col_i)
                fml = f"=ROUND(({p_ref['eng_cost']}*(1+$B{cur_r})+{p_ref['medical_equip_cost']}*(1+{cl}${h_r2})+{p_ref['other_cost']})*(1+{cont_rate_ref}),2)"
                ws7.cell(row=cur_r, column=col_i, value=fml).number_format = FMT_MONEY
            _style_row(ws7, cur_r, 7, kind=("subtotal" if rsh == 0.0 else "data"), right_cols=set(range(3, 8)), center_cols={1, 2})

    else:  # edu-school
        h_r1, d_r1 = _write_matrix_frame(4, "矩阵一：估算总投资双因素敏感性矩阵（工程费用 × 其他费用，万元）", "工程费用变动", "工程建设其他费变动")
        for ri, rsh in enumerate(shocks):
            cur_r = d_r1 + ri
            ws7.cell(row=cur_r, column=1, value="工程费用")
            ws7.cell(row=cur_r, column=2, value=rsh).number_format = "+0%;-0%;0%"
            for ci in range(5):
                col_i = 3 + ci
                cl = get_column_letter(col_i)
                fml = f"=ROUND(({p_ref['eng_cost']}*(1+$B{cur_r})+{p_ref['other_cost']}*(1+{cl}${h_r1}))*(1+{cont_rate_ref}),2)"
                ws7.cell(row=cur_r, column=col_i, value=fml).number_format = FMT_MONEY
            _style_row(ws7, cur_r, 7, kind=("subtotal" if rsh == 0.0 else "data"), right_cols=set(range(3, 8)), center_cols={1, 2})

        h_r2, d_r2 = _write_matrix_frame(12, "矩阵二：12年全生命周期财政净投入敏感性矩阵（总投资 × 运营期公用经费，万元）", "基建总投资变动", "生均公用经费变动")
        for ri, rsh in enumerate(shocks):
            cur_r = d_r2 + ri
            ws7.cell(row=cur_r, column=1, value="基建总投资")
            ws7.cell(row=cur_r, column=2, value=rsh).number_format = "+0%;-0%;0%"
            for ci in range(5):
                col_i = 3 + ci
                cl = get_column_letter(col_i)
                fml = f"=ROUND({t3_tot_ref}*(1+$B{cur_r})+SUM('{S6}'!$D$7:$D$16)*(1+{cl}${h_r2})-{p_ref['renewable_subsidy']},2)"
                ws7.cell(row=cur_r, column=col_i, value=fml).number_format = FMT_MONEY
            _style_row(ws7, cur_r, 7, kind=("subtotal" if rsh == 0.0 else "data"), right_cols=set(range(3, 8)), center_cols={1, 2})

    # =========================================================================
    # OPTIONAL SHEET 8 (v0.8.0): 08_多方案比选分析 (when project_schemes has >= 1 scheme)
    # =========================================================================
    all_sheets = [ws1, ws2, ws3, ws4, ws5, ws6, ws7]
    saved_schemes = db.list_schemes(project_id) if hasattr(db, "list_schemes") else []
    if saved_schemes:
        from . import schemes as schemes_mod

        ev = schemes_mod.evaluate_schemes(db, project_id)
        ws8 = wb.create_sheet("08_多方案比选分析")
        all_sheets.append(ws8)

        sch_list = ev.get("schemes") or []
        cmp_rows = (ev.get("comparison_table") or {}).get("rows") or []
        s8_headers = ["技术经济指标", "单位", "基准方案（当前口径）"]
        for sc in sch_list:
            star = " ★推荐" if sc.get("is_recommended") else ""
            s8_headers.extend([f"{sc['name']}{star}", "较基准差值", "较基准变动率"])
        n8 = len(s8_headers)

        _style_banner(
            ws8,
            n8,
            f"{proj['name']} — 多方案技术经济比选分析表（What-If 沙盘）",
            "基准方案联动 Sheet 1 基准参数口径，各比选方案差值与变动率全部采用活公式（=D5-C5 / =IF(C5<>0,(D5-C5)/C5,0)）自动核算。",
        )
        _write_table_headers(ws8, 4, s8_headers)
        ws8.freeze_panes = "A5"

        fmt_by_unit = {
            "万元": FMT_MONEY,
            "万元/亩": FMT_MONEY,
            "m²": FMT_AREA,
            "m²/人": FMT_DEC2,
            "m²/床": FMT_DEC2,
            "班": FMT_INT,
            "人": FMT_INT,
            "床": FMT_INT,
            "人次/日": FMT_INT,
            "亩": FMT_DEC2,
            "倍": FMT_DSCR,
            "%": FMT_DEC2,
            "": FMT_DEC2,
        }
        right_s8 = set(range(3, n8 + 1))

        for r_idx, row_obj in enumerate(cmp_rows, start=5):
            mk = row_obj["key"]
            unit_s = row_obj.get("unit") or ""
            num_fmt = fmt_by_unit.get(unit_s, FMT_DEC2)
            ws8.cell(row=r_idx, column=1, value=row_obj["label"])
            ws8.cell(row=r_idx, column=2, value=unit_s or "—")

            # Column C (3): Baseline (link directly to Sheet 1 p_ref when available!)
            base_val = row_obj.get("baseline_value")
            if mk in p_ref and base_val is not None:
                c_base = ws8.cell(row=r_idx, column=3, value=f"={p_ref[mk]}")
            else:
                c_base = ws8.cell(row=r_idx, column=3, value=base_val if base_val is not None else "待补充")
            if base_val is not None:
                c_base.number_format = num_fmt

            # Scheme columns: [Value, Delta formula, Delta % formula]
            sch_vals = [v for v in (row_obj.get("values") or []) if not v.get("is_baseline")]
            for si, sv_obj in enumerate(sch_vals):
                v_col = 4 + si * 3
                d_col = v_col + 1
                p_col = v_col + 2
                v_let = get_column_letter(v_col)
                sv = sv_obj.get("value")

                cv = ws8.cell(row=r_idx, column=v_col, value=sv if sv is not None else "待补充")
                if sv is not None:
                    cv.number_format = num_fmt
                    cv.font = FONT_INPUT

                cd = ws8.cell(
                    row=r_idx,
                    column=d_col,
                    value=f'=IF(AND(ISNUMBER({v_let}{r_idx}),ISNUMBER($C{r_idx})),{v_let}{r_idx}-$C{r_idx},"—")',
                )
                cd.number_format = num_fmt

                cp = ws8.cell(
                    row=r_idx,
                    column=p_col,
                    value=f'=IF(AND(ISNUMBER({v_let}{r_idx}),ISNUMBER($C{r_idx}),$C{r_idx}<>0),({v_let}{r_idx}-$C{r_idx})/$C{r_idx},0)',
                )
                cp.number_format = "+0.00%;-0.00%;0.00%"

            row_kind = "subtotal" if mk in {"total_area", "total_investment", "dscr", "firr"} else "data"
            _style_row(ws8, r_idx, n8, kind=row_kind, right_cols=right_s8, center_cols={2})

        # Recommendation summary banner row
        rec_r = 5 + len(cmp_rows) + 1
        ws8.merge_cells(start_row=rec_r, start_column=1, end_row=rec_r, end_column=n8)
        rec_txt = (ev.get("comparison_table") or {}).get("recommendation_text") or ""
        c_rec = ws8.cell(row=rec_r, column=1, value=f"比选推荐意见：{rec_txt}")
        c_rec.font = FONT_BOLD
        c_rec.fill = FILL_SUBTOTAL
        c_rec.alignment = ALIGN_LEFT
        ws8.row_dimensions[rec_r].height = 28

        _auto_fit_columns(ws8, min_w=12, max_w=34, overrides={1: 28, 2: 10, 3: 18})

    # Auto-fit column widths on all 7 base sheets
    _auto_fit_columns(ws1, overrides={1: 16, 2: 28, 3: 16, 4: 12, 5: 14, 6: 44})
    ws1.column_dimensions["G"].hidden = True
    _auto_fit_columns(ws2, overrides={1: 8, 2: 26, 3: 10, 4: 16, 5: 24, 6: 22, 7: 30})
    _auto_fit_columns(ws3, overrides={1: 8, 2: 28, 3: 10, 4: 16, 5: 12, 6: 16, 7: 44})
    _auto_fit_columns(ws4, overrides={1: 8, 2: 32, 3: 18, 4: 14, 5: 16, 6: 16, 7: 42})
    ws4.column_dimensions["H"].hidden = True
    _auto_fit_columns(ws5)
    _auto_fit_columns(ws6)
    _auto_fit_columns(ws7, overrides={1: 24, 2: 14, 3: 15, 4: 15, 5: 15, 6: 15, 7: 15})

    # Clean print/page setup
    for ws in all_sheets:
        ws.views.sheetView[0].showGridLines = True
        ws.page_setup.orientation = ws.ORIENTATION_LANDSCAPE
        ws.page_setup.fitToWidth = 1
        ws.page_setup.fitToHeight = 0

    buf = io.BytesIO()
    wb.save(buf)
    safe_proj = re.sub(r'[\\/:*?"<>|\s]+', "_", proj["name"])
    filename = f"{safe_proj}_投资估算与财务评价底稿_公式版.xlsx"
    return filename, buf.getvalue()

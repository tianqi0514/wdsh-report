"""Universal customer Excel (.xlsx) semantic ingestion, diff preview, and atomic commit engine.

Features:
- ZIP/OOXML bomb & XXE safety via doc_parser._validate_office_zip_safe()
- Dual-read openpyxl (data_only=False for formulas + data_only=True for evaluated values)
- Full merged-cell unrolling across all ws.merged_cells.ranges
- Subtotal / total row detection (合计/小计/总计/汇总/subtotal/total) with leaf-sum reconciliation
  and strict exclusion from leaf SUMs to prevent double counting
- Two-tier header mapping:
  * Tier 1 (0ms): explicit overrides -> excel_header_mappings cache -> hidden _semantic_key col -> pack/alias rules
  * Tier 2 (optional, blocked in air_gapped): headers + 3 sanitized sample rows via AI
- Primary-key semantic diff (ADDED / MODIFIED / REMOVED / FORMULA_CHANGED) with target_scope filtering
- Automatic scalar slot extraction -> dag_engine.simulate_change() / commit_change() blast_radius
"""
from __future__ import annotations

import hashlib
import io
import re
from typing import Any, Dict, List, Optional, Set, Tuple

import openpyxl

from . import calc as calc_mod
from . import dag_engine
from . import doc_parser
from . import docx_roundtrip
from . import query_sanitizer
from .db import VersionConflictError, WorkbenchDB, make_id

_SUBTOTAL_LABEL_RE = re.compile(
    r"(?:^|[\s（(\[\-—])(?:合计|小计|总计|汇总|总合计|分项小计|费用合计|投资合计|面积合计|subtotal|total|grand\s*total)(?:$|[\s）)\]:：—\-])",
    re.IGNORECASE,
)
_SUBTOTAL_PART_RE = re.compile(r"(?:小计|合计|总计|汇总)\s*[）)]?$")
_FORMULA_SUM_RE = re.compile(r"^\s*=\s*(?:SUM|SUBTOTAL)\s*\(", re.IGNORECASE)

# Canonical semantic column roles & Chinese/English header aliases
_HEADER_ROLE_ALIASES: Dict[str, Tuple[str, ...]] = {
    "_semantic_key": ("_semantic_key", "semantic_key"),
    "seq_no": ("序号", "编号", "代号", "item_no", "no", "no.", "id"),
    "group_name": ("参数分组", "分组", "分类", "大类", "类别", "费用类别", "category", "group"),
    "item_name": (
        "工程或费用名称",
        "工程名称",
        "费用名称",
        "指标名称",
        "项目名称",
        "功能用房",
        "用房名称",
        "科目名称",
        "科目",
        "分项名称",
        "名称",
        "项目要素",
        "name",
        "item",
        "metric",
        "label",
    ),
    "value": ("当前数值", "当前值", "数值", "指标值", "面积", "建筑面积", "数量", "规模", "value", "area", "qty"),
    "amount": (
        "估算金额",
        "投资金额",
        "建安费",
        "金额",
        "造价",
        "费用",
        "总价",
        "估算投资",
        "投资估算",
        "amount",
        "cost",
        "budget",
    ),
    "unit": ("单位", "计量单位", "unit"),
    "ratio": ("占总投资比例", "占比", "比例", "权重", "ratio", "share", "pct"),
    "unit_cost": ("单方造价", "单价", "综合单价", "unit_cost", "price"),
    "scale_cost": ("生均投资", "床均投资", "亩均投资", "单位规模造价"),
    "row_type": ("类型", "属性", "状态", "type", "status"),
    "note": ("备注", "说明", "编制依据", "来源", "计算公式", "口径说明", "note", "remark", "source"),
}

_NUMERIC_ROLES: Set[str] = {"amount", "value", "unit_cost", "scale_cost", "ratio"}


def _norm_header(text: Any) -> str:
    s = str(text or "").strip().lower()
    s = re.sub(r"[\s\n\r\t]+", "", s)
    return s


def _strip_header_unit(text: str) -> str:
    s = re.sub(r"[（(][^）)]*[）)]", "", text or "")
    return _norm_header(s)


def _to_number(val: Any) -> Optional[float]:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val).strip()
    if not s or s.startswith("="):
        return None
    s = s.replace(",", "").replace("，", "").replace("¥", "").replace("￥", "").strip()
    is_pct = s.endswith("%") or s.endswith("％")
    if is_pct:
        s = s[:-1].strip()
    try:
        n = float(s)
        return n / 100.0 if is_pct else n
    except ValueError:
        return None


def _unroll_sheet_dual(
    ws_f: Any,
    ws_v: Any,
    max_rows: int = 500,
    max_cols: int = 40,
) -> Tuple[List[List[Any]], List[List[str]], int]:
    """Read a worksheet into dense (values_grid, formulas_grid) with ALL merged cells unrolled."""
    n_rows = min(int(ws_f.max_row or 0), max_rows)
    n_cols = min(int(ws_f.max_column or 0), max_cols)
    if n_rows <= 0 or n_cols <= 0:
        return [], [], 0

    values: List[List[Any]] = [[None for _ in range(n_cols)] for _ in range(n_rows)]
    formulas: List[List[str]] = [["" for _ in range(n_cols)] for _ in range(n_rows)]

    for r in range(1, n_rows + 1):
        for c in range(1, n_cols + 1):
            fv = ws_f.cell(row=r, column=c).value
            vv = ws_v.cell(row=r, column=c).value
            if isinstance(fv, str) and fv.startswith("="):
                formulas[r - 1][c - 1] = fv.strip()
                values[r - 1][c - 1] = vv
            else:
                values[r - 1][c - 1] = vv if vv is not None else fv

    merged_count = 0
    for rng in list(ws_f.merged_cells.ranges):
        r1 = max(1, min(rng.min_row, n_rows))
        r2 = max(1, min(rng.max_row, n_rows))
        c1 = max(1, min(rng.min_col, n_cols))
        c2 = max(1, min(rng.max_col, n_cols))
        if r1 == r2 and c1 == c2:
            continue
        merged_count += 1
        top_val = values[r1 - 1][c1 - 1]
        top_fml = formulas[r1 - 1][c1 - 1]
        for r in range(r1, r2 + 1):
            for c in range(c1, c2 + 1):
                values[r - 1][c - 1] = top_val
                formulas[r - 1][c - 1] = top_fml

    return values, formulas, merged_count


def _locate_header_row(values: List[List[Any]]) -> Tuple[int, List[str]]:
    """Locate the table header row in top 15 rows, avoiding full-width merged title banners."""
    known_tokens: Set[str] = set()
    for aliases in _HEADER_ROLE_ALIASES.values():
        for a in aliases:
            known_tokens.add(_norm_header(a))

    best_idx = 0
    best_score = -1.0
    scan_limit = min(len(values), 15)

    for r_idx in range(scan_limit):
        row = values[r_idx]
        non_empty = [str(v).strip() for v in row if v is not None and str(v).strip() != ""]
        if not non_empty:
            continue
        distinct = set(non_empty)
        # Skip single merged title banner (1 unique text repeated across the row)
        if len(distinct) <= 1:
            continue
        str_cells = [s for s in non_empty if _to_number(s) is None]
        if len(str_cells) < 2:
            continue
        kw_hits = 0
        for cell in distinct:
            nh = _strip_header_unit(cell)
            if any(tok and (tok == nh or tok in nh) for tok in known_tokens if len(tok) >= 2):
                kw_hits += 1
        score = kw_hits * 4.0 + len(distinct) * 1.2 + (len(str_cells) / max(1, len(non_empty))) * 2.0
        if score > best_score:
            best_score = score
            best_idx = r_idx

    raw_hdrs = values[best_idx] if values else []
    headers: List[str] = []
    # Check if immediately preceding row is a grouped parent header (multi-column span over distinct sub-headers)
    parent_row = values[best_idx - 1] if best_idx > 0 else None
    parent_distinct = set(str(v).strip() for v in (parent_row or []) if v is not None and str(v).strip())
    use_parent = bool(parent_row and 2 <= len(parent_distinct) < len(set(str(v).strip() for v in raw_hdrs if v is not None and str(v).strip())))

    for c_idx, cell in enumerate(raw_hdrs):
        h = str(cell or "").strip()
        if not h and use_parent and parent_row and c_idx < len(parent_row):
            h = str(parent_row[c_idx] or "").strip()
        headers.append(h or f"列{c_idx + 1}")

    # Trim trailing empty synthetic columns
    while headers and headers[-1].startswith("列") and all(
        (values[r][len(headers) - 1] is None or str(values[r][len(headers) - 1]).strip() == "")
        for r in range(best_idx, len(values))
    ):
        headers.pop()

    return best_idx, headers


def _infer_table_name(sheet_title: str, headers: List[str], explicit_name: Optional[str]) -> str:
    if explicit_name and str(explicit_name).strip():
        return str(explicit_name).strip()
    hay = f"{sheet_title} {' '.join(headers)}"
    if "参数总览" in hay or ("参数分组" in hay and "当前数值" in hay):
        return "project_parameters"
    if any(k in hay for k in ("投资估算", "建安", "估算金额", "费用名称", "T3")):
        return "capex_items"
    if any(k in hay for k in ("功能面积", "用房", "面积分配", "T2")):
        return "area_allocation"
    if any(k in hay for k in ("指标对标", "T1", "规划指标")):
        return "kpi_benchmark"
    if any(k in hay for k in ("现金流", "财务评价", "T5")):
        return "cashflow_schedule"
    if any(k in hay for k in ("资金筹措", "分年", "T4")):
        return "funding_plan"
    clean = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff_]+", "_", sheet_title).strip("_")
    return clean or "custom_table"


def _compute_header_fingerprint(table_name: str, headers: List[str]) -> str:
    sig = f"{table_name}|" + "|".join(_norm_header(h) for h in headers)
    return hashlib.sha256(sig.encode("utf-8")).hexdigest()[:16]


def _resolve_header_mapping(
    db: WorkbenchDB,
    project_id: str,
    table_name: str,
    headers: List[str],
    sample_rows: List[List[Any]],
    header_overrides: Optional[Dict[str, str]] = None,
    ai_engine: Any = None,
) -> Dict[str, Any]:
    """Two-tier header mapping (Tier 1: override -> cache -> hidden key -> alias; Tier 2: sanitized AI)."""
    fingerprint = _compute_header_fingerprint(table_name, headers)
    mapping: Dict[str, str] = {}
    sources: Dict[str, str] = {}
    used_roles: Set[str] = set()
    tier = "tier1_rules"

    # 1. Explicit overrides from caller
    overrides = header_overrides if isinstance(header_overrides, dict) else {}
    for raw_h in headers:
        if raw_h in overrides and str(overrides[raw_h]).strip():
            role = str(overrides[raw_h]).strip()
            mapping[raw_h] = role
            sources[raw_h] = "override"
            used_roles.add(role)
            tier = "tier1_override"

    # 2. Cached human-confirmed header mapping from SQLite excel_header_mappings
    cached_rec = db.get_excel_header_mapping(project_id, fingerprint)
    cached_hit = False
    if cached_rec and isinstance(cached_rec.get("mapping"), dict):
        cached_hit = True
        for raw_h in headers:
            if raw_h not in mapping and raw_h in cached_rec["mapping"]:
                role = str(cached_rec["mapping"][raw_h]).strip()
                if role:
                    mapping[raw_h] = role
                    sources[raw_h] = "cache"
                    used_roles.add(role)
        if tier == "tier1_rules":
            tier = "tier1_cache"

    # 3. Deterministic hidden _semantic_key & pack/alias matching
    has_hidden_semantic_key = False
    for raw_h in headers:
        if raw_h in mapping:
            if mapping[raw_h] == "_semantic_key":
                has_hidden_semantic_key = True
            continue
        nh = _norm_header(raw_h)
        nh_no_unit = _strip_header_unit(raw_h)
        if nh in {"_semantic_key", "semantic_key"}:
            mapping[raw_h] = "_semantic_key"
            sources[raw_h] = "hidden_key"
            used_roles.add("_semantic_key")
            has_hidden_semantic_key = True
            continue

        matched_role: Optional[str] = None
        # Exact match first
        for role, aliases in _HEADER_ROLE_ALIASES.items():
            if role in used_roles and role not in {"note"}:
                continue
            for a in aliases:
                na = _norm_header(a)
                if nh == na or nh_no_unit == na:
                    matched_role = role
                    break
            if matched_role:
                break
        # Substring match second (longest alias first)
        if not matched_role:
            best_len = 0
            for role, aliases in _HEADER_ROLE_ALIASES.items():
                if role in used_roles and role not in {"note"}:
                    continue
                for a in aliases:
                    na = _norm_header(a)
                    if len(na) >= 2 and (na in nh_no_unit or na in nh):
                        if len(na) > best_len:
                            best_len = len(na)
                            matched_role = role
        if matched_role:
            mapping[raw_h] = matched_role
            sources[raw_h] = "alias"
            used_roles.add(matched_role)

    unmapped = [h for h in headers if h not in mapping]

    # 4. Tier 2: Optional LLM fallback (STRICTLY skipped in air_gapped mode; sends ONLY headers + 3 sanitized rows)
    tier2_attempted = False
    tier2_blocked_reason = ""
    if unmapped and ai_engine is not None and hasattr(ai_engine, "map_excel_headers"):
        eff_mode = db.get_effective_security_mode(project_id) if hasattr(db, "get_effective_security_mode") else "cloud_sanitized"
        if eff_mode == "air_gapped":
            tier2_blocked_reason = "air_gapped"
        else:
            tier2_attempted = True
            sanitized_samples: List[List[str]] = []
            for srow in sample_rows[:3]:
                cleaned_row: List[str] = []
                for cell in srow[: len(headers)]:
                    txt = str(cell or "")
                    # Scrub precise numbers/names before optional Tier-2 LLM call
                    res = query_sanitizer.sanitize_outbound_query(txt)
                    cleaned_row.append(res.get("sanitized_query") or re.sub(r"\d+(?:\.\d+)?", "<NUM>", txt))
                sanitized_samples.append(cleaned_row)
            try:
                ai_map = ai_engine.map_excel_headers(
                    project_id=project_id,
                    table_name=table_name,
                    headers=unmapped,
                    sample_rows=sanitized_samples,
                )
                if isinstance(ai_map, dict):
                    for uh in list(unmapped):
                        proposed = str(ai_map.get(uh) or "").strip()
                        if proposed:
                            mapping[uh] = proposed
                            sources[uh] = "tier2_ai"
                    unmapped = [h for h in headers if h not in mapping]
                    tier = "tier2_ai"
            except Exception:
                pass

    return {
        "header_fingerprint": fingerprint,
        "mapping": mapping,
        "sources": sources,
        "unmapped_headers": unmapped,
        "tier": "tier1_hidden_key" if has_hidden_semantic_key and not unmapped else tier,
        "cache_hit": cached_hit,
        "has_hidden_semantic_key": has_hidden_semantic_key,
        "tier2_attempted": tier2_attempted,
        "tier2_blocked_reason": tier2_blocked_reason,
    }


def _is_subtotal_row(
    row_dict: Dict[str, Any],
    formulas_dict: Dict[str, str],
) -> Tuple[bool, str]:
    """Detect subtotal / grand-total rows so they are reconciled but NEVER double-counted in leaf SUMs."""
    seq_txt = str(row_dict.get("seq_no") or "").strip()
    name_txt = str(row_dict.get("item_name") or "").strip()
    grp_txt = str(row_dict.get("group_name") or "").strip()
    combined = f"{seq_txt} {name_txt} {grp_txt}".strip()

    if _SUBTOTAL_LABEL_RE.search(seq_txt) or _SUBTOTAL_LABEL_RE.search(name_txt) or _SUBTOTAL_PART_RE.search(name_txt):
        kind = "grand_total" if any(k in combined.lower() for k in ("总计", "总合计", "合计", "grand total", "total")) and "小计" not in combined else "subtotal"
        return True, kind

    # Also detect Excel =SUM(...) / =SUBTOTAL(...) rows on amount column when label indicates a group header
    amt_fml = formulas_dict.get("amount") or formulas_dict.get("value") or ""
    if amt_fml and _FORMULA_SUM_RE.match(amt_fml):
        if any(k in name_txt for k in ("部分", "汇总", "小计", "合计", "总计")) or re.match(r"^[一二三四五六七八九十]+$", seq_txt):
            kind = "grand_total" if any(k in combined for k in ("合计", "总计", "汇总")) else "subtotal"
            return True, kind

    return False, ""


def _parse_sheet_records(
    ws_f: Any,
    ws_v: Any,
    db: WorkbenchDB,
    project_id: str,
    explicit_table_name: Optional[str],
    header_overrides: Optional[Dict[str, str]],
    ai_engine: Any,
) -> Dict[str, Any]:
    values, formulas, merged_count = _unroll_sheet_dual(ws_f, ws_v)
    if not values:
        return {
            "sheet_name": ws_f.title,
            "table_name": explicit_table_name or ws_f.title,
            "empty": True,
            "headers": [],
            "leaf_rows": [],
            "subtotal_rows": [],
            "subtotal_checks": [],
            "leaf_sums": {},
            "merged_cells_unrolled": merged_count,
        }

    header_row_idx, headers = _locate_header_row(values)
    table_name = _infer_table_name(ws_f.title, headers, explicit_table_name)
    data_start = header_row_idx + 1
    sample_rows = [values[r] for r in range(data_start, min(len(values), data_start + 5))]

    hmap_res = _resolve_header_mapping(
        db=db,
        project_id=project_id,
        table_name=table_name,
        headers=headers,
        sample_rows=sample_rows,
        header_overrides=header_overrides,
        ai_engine=ai_engine,
    )
    col_map = hmap_res["mapping"]

    leaf_rows: List[Dict[str, Any]] = []
    subtotal_rows: List[Dict[str, Any]] = []
    subtotal_checks: List[Dict[str, Any]] = []
    seen_pks: Dict[str, int] = {}

    # Track running leaf sums for subtotal reconciliation
    # Note: top-down sheets (subtotal BEFORE children, e.g. T3 Excel export) AND bottom-up sheets (children BEFORE subtotal)
    all_parsed_rows: List[Dict[str, Any]] = []

    for r_idx in range(data_start, len(values)):
        raw_vals = values[r_idx]
        raw_fmls = formulas[r_idx]
        if all((v is None or str(v).strip() == "") for v in raw_vals[: len(headers)]):
            continue

        row_dict: Dict[str, Any] = {}
        fml_dict: Dict[str, str] = {}
        for c_idx, hdr in enumerate(headers):
            role = col_map.get(hdr) or hdr
            val = raw_vals[c_idx] if c_idx < len(raw_vals) else None
            fml = raw_fmls[c_idx] if c_idx < len(raw_fmls) else ""
            if role in _NUMERIC_ROLES:
                num = _to_number(val)
                row_dict[role] = num if num is not None else val
            else:
                row_dict[role] = str(val).strip() if val is not None else ""
            if fml:
                fml_dict[role] = fml

        # Skip decorative footer/note lines that have only 1 populated text cell and no numeric/key data
        non_empty_vals = [v for v in row_dict.values() if v not in (None, "")]
        if len(non_empty_vals) <= 1 and not any(isinstance(row_dict.get(k), (int, float)) for k in _NUMERIC_ROLES):
            continue

        is_sub, sub_kind = _is_subtotal_row(row_dict, fml_dict)
        sem_key = str(row_dict.get("_semantic_key") or "").strip()
        item_name = str(row_dict.get("item_name") or "").strip()
        seq_no = str(row_dict.get("seq_no") or "").strip()

        base_pk = sem_key or (f"{seq_no}_{item_name}" if (seq_no and item_name) else (item_name or seq_no or f"row_{r_idx + 1}"))
        base_pk = re.sub(r"\s+", "_", base_pk).strip("_")[:120]
        cnt = seen_pks.get(base_pk, 0) + 1
        seen_pks[base_pk] = cnt
        row_pk = base_pk if cnt == 1 else f"{base_pk}__{cnt}"

        rec = {
            "row_pk": row_pk,
            "excel_row": r_idx + 1,
            "seq": len(all_parsed_rows) + 1,
            "semantic_key": sem_key,
            "is_subtotal": is_sub,
            "subtotal_kind": sub_kind,
            "row": row_dict,
            "formulas": fml_dict,
        }
        all_parsed_rows.append(rec)
        if is_sub:
            subtotal_rows.append(rec)
        else:
            leaf_rows.append(rec)

    # Compute strict leaf-only sums (NEVER including is_subtotal rows!)
    leaf_sums: Dict[str, float] = {}
    for num_role in ("amount", "value"):
        nums = [
            float(r["row"][num_role])
            for r in leaf_rows
            if isinstance(r["row"].get(num_role), (int, float))
        ]
        if nums:
            leaf_sums[num_role] = round(sum(nums), 4)

    # Reconcile every subtotal/total row against its group's leaf rows (bottom-up OR top-down)
    primary_num_col = "amount" if "amount" in leaf_sums else ("value" if "value" in leaf_sums else "")
    if primary_num_col and subtotal_rows:
        for idx_pos, rec in enumerate(all_parsed_rows):
            if not rec["is_subtotal"]:
                continue
            rep = rec["row"].get(primary_num_col)
            if not isinstance(rep, (int, float)):
                continue
            if rec["subtotal_kind"] == "grand_total":
                comp_sum = leaf_sums.get(primary_num_col, 0.0)
            else:
                # Try preceding leaf rows since last subtotal (standard bottom-up customer Excel)
                prev_leaves: List[float] = []
                for j in range(idx_pos - 1, -1, -1):
                    if all_parsed_rows[j]["is_subtotal"]:
                        break
                    v = all_parsed_rows[j]["row"].get(primary_num_col)
                    if isinstance(v, (int, float)):
                        prev_leaves.append(float(v))
                if prev_leaves:
                    comp_sum = round(sum(prev_leaves), 4)
                else:
                    # Try following leaf rows until next subtotal (top-down T3 format)
                    next_leaves: List[float] = []
                    for j in range(idx_pos + 1, len(all_parsed_rows)):
                        if all_parsed_rows[j]["is_subtotal"]:
                            break
                        v = all_parsed_rows[j]["row"].get(primary_num_col)
                        if isinstance(v, (int, float)):
                            next_leaves.append(float(v))
                    comp_sum = round(sum(next_leaves), 4)
            delta = round(float(rep) - comp_sum, 4)
            tol = max(0.05, abs(float(rep)) * 1e-4)
            subtotal_checks.append(
                {
                    "row_pk": rec["row_pk"],
                    "excel_row": rec["excel_row"],
                    "label": rec["row"].get("item_name") or rec["row"].get("seq_no") or rec["row_pk"],
                    "row_label": rec["row"].get("item_name") or rec["row"].get("seq_no") or rec["row_pk"],
                    "subtotal_kind": rec["subtotal_kind"],
                    "column": primary_num_col,
                    "reported_value": round(float(rep), 4),
                    "computed_leaf_sum": comp_sum,
                    "computed_value": comp_sum,
                    "delta": delta,
                    "ok": abs(delta) <= tol,
                    "matched": abs(delta) <= tol,
                }
            )

    return {
        "sheet_name": ws_f.title,
        "table_name": table_name,
        "empty": False,
        "header_row": header_row_idx + 1,
        "headers": headers,
        "header_mapping": hmap_res,
        "merged_cells_unrolled": merged_count,
        "leaf_rows": leaf_rows,
        "subtotal_rows": subtotal_rows,
        "subtotal_checks": subtotal_checks,
        "leaf_sums": leaf_sums,
    }


def _diff_leaf_rows(
    existing_rows: List[Dict[str, Any]],
    new_leaf_rows: List[Dict[str, Any]],
    target_scope: Optional[Dict[str, Any]] = None,
) -> Tuple[List[Dict[str, Any]], int]:
    """Compute primary-key semantic diff (ADDED / MODIFIED / REMOVED / FORMULA_CHANGED) with scope filtering."""
    existing_by_pk: Dict[str, Dict[str, Any]] = {
        str(r["row_pk"]): r for r in existing_rows if not r.get("is_subtotal")
    }
    new_by_pk: Dict[str, Dict[str, Any]] = {str(r["row_pk"]): r for r in new_leaf_rows}

    scope_mode = str((target_scope or {}).get("mode") or "all").strip().lower()
    allowed_pks: Set[str] = set(str(x) for x in ((target_scope or {}).get("row_pks") or []) if str(x).strip())
    allowed_groups: Set[str] = set(str(x) for x in ((target_scope or {}).get("groups") or []) if str(x).strip())

    def _in_scope(pk: str, row_obj: Dict[str, Any]) -> bool:
        if scope_mode != "selected" and not allowed_pks and not allowed_groups:
            return True
        if allowed_pks and pk not in allowed_pks:
            return False
        if allowed_groups:
            grp = str(row_obj.get("group_name") or "").strip()
            if grp not in allowed_groups:
                return False
        return True

    diffs: List[Dict[str, Any]] = []
    filtered_out = 0

    for pk, new_rec in new_by_pk.items():
        if not _in_scope(pk, new_rec["row"]):
            filtered_out += 1
            continue
        old_rec = existing_by_pk.get(pk)
        if old_rec is None:
            lbl = new_rec["row"].get("item_name") or pk
            first_fml = next(iter((new_rec.get("formulas") or {}).values()), "")
            diffs.append(
                {
                    "id": make_id("xdiff"),
                    "change_type": "ADDED",
                    "row_pk": pk,
                    "semantic_key": new_rec.get("semantic_key") or "",
                    "label": lbl,
                    "row_label": lbl,
                    "old_row": None,
                    "new_row": new_rec["row"],
                    "old_formulas": {},
                    "new_formulas": new_rec["formulas"],
                    "formula": first_fml,
                    "changed_fields": list(new_rec["row"].keys()),
                    "field_changes": [
                        {"field": k, "old": None, "new": v}
                        for k, v in new_rec["row"].items()
                        if k in _NUMERIC_ROLES and v is not None
                    ],
                    "summary": f"新增语义行「{lbl}」",
                }
            )
            continue

        old_row = old_rec.get("row") or {}
        new_row = new_rec["row"]
        old_fml = old_rec.get("formulas") or {}
        new_fml = new_rec["formulas"]

        formula_changed = old_fml != new_fml
        changed_fields: List[str] = []
        field_changes: List[Dict[str, Any]] = []
        for k in set(old_row.keys()) | set(new_row.keys()):
            ov = old_row.get(k)
            nv = new_row.get(k)
            if isinstance(ov, (int, float)) and isinstance(nv, (int, float)):
                if abs(float(ov) - float(nv)) > 1e-6:
                    changed_fields.append(k)
                    field_changes.append({"field": k, "old": ov, "new": nv})
            elif str(ov or "").strip() != str(nv or "").strip():
                changed_fields.append(k)
                field_changes.append({"field": k, "old": ov, "new": nv})

        lbl = new_row.get("item_name") or pk
        first_fml = next(iter(new_fml.values()), "")
        if formula_changed:
            diffs.append(
                {
                    "id": make_id("xdiff"),
                    "change_type": "FORMULA_CHANGED",
                    "row_pk": pk,
                    "semantic_key": new_rec.get("semantic_key") or "",
                    "label": lbl,
                    "row_label": lbl,
                    "old_row": old_row,
                    "new_row": new_row,
                    "old_formulas": old_fml,
                    "new_formulas": new_fml,
                    "formula": first_fml,
                    "changed_fields": changed_fields,
                    "field_changes": field_changes,
                    "summary": f"公式变更：{first_fml}" if first_fml else "公式已变更",
                }
            )
        elif changed_fields:
            diffs.append(
                {
                    "id": make_id("xdiff"),
                    "change_type": "MODIFIED",
                    "row_pk": pk,
                    "semantic_key": new_rec.get("semantic_key") or "",
                    "label": lbl,
                    "row_label": lbl,
                    "old_row": old_row,
                    "new_row": new_row,
                    "old_formulas": old_fml,
                    "new_formulas": new_fml,
                    "formula": first_fml,
                    "changed_fields": changed_fields,
                    "field_changes": field_changes,
                    "summary": f"变更 {len(changed_fields)} 项字段",
                }
            )

    for pk, old_rec in existing_by_pk.items():
        if pk in new_by_pk:
            continue
        if not _in_scope(pk, old_rec.get("row") or {}):
            filtered_out += 1
            continue
        lbl = (old_rec.get("row") or {}).get("item_name") or pk
        diffs.append(
            {
                "id": make_id("xdiff"),
                "change_type": "REMOVED",
                "row_pk": pk,
                "semantic_key": str((old_rec.get("row") or {}).get("_semantic_key") or ""),
                "label": lbl,
                "row_label": lbl,
                "old_row": old_rec.get("row") or {},
                "new_row": None,
                "old_formulas": old_rec.get("formulas") or {},
                "new_formulas": {},
                "formula": "",
                "changed_fields": [],
                "field_changes": [],
                "summary": f"移除行「{lbl}」",
            }
        )

    return diffs, filtered_out


def _extract_scalar_updates(
    parsed_sheets: List[Dict[str, Any]],
    slots_map: Dict[str, Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Map numeric Excel rows (via hidden _semantic_key or label match) to project scalar slot updates."""
    label_map = docx_roundtrip._build_label_to_slot_map(slots_map, {})
    updates_by_key: Dict[str, Dict[str, Any]] = {}

    for sh in parsed_sheets:
        if sh.get("empty"):
            continue
        # Check leaf rows first (and subtotal rows ONLY if they carry an explicit editable _semantic_key like eng_cost/other_cost)
        candidates = list(sh.get("leaf_rows") or [])
        for sr in (sh.get("subtotal_rows") or []):
            skey = str(sr.get("semantic_key") or "").strip()
            if skey and skey in slots_map and not (slots_map[skey].get("formula") or slots_map[skey].get("status") == "derived"):
                candidates.append(sr)

        for rec in candidates:
            rdict = rec["row"]
            rfml = rec.get("formulas") or {}
            skey = str(rec.get("semantic_key") or "").strip()
            if not skey or skey not in slots_map:
                skey = docx_roundtrip._match_label_to_slot_key(str(rdict.get("item_name") or ""), label_map) or ""
            if not skey or skey not in slots_map:
                continue
            slot = slots_map[skey]
            # Skip formula-derived slots when reading an Excel sheet so inputs drive DAG cleanly
            if slot.get("formula") or slot.get("status") == "derived":
                continue
            # Also skip Excel formula cells that are pure derived links unless no static value exists
            raw_num = rdict.get("value") if isinstance(rdict.get("value"), (int, float)) else rdict.get("amount")
            if not isinstance(raw_num, (int, float)):
                continue
            if (rfml.get("value") or rfml.get("amount")) and rec.get("is_subtotal"):
                continue

            new_val = float(raw_num)
            unit = calc_mod.clean_unit(slot.get("unit"))
            old_val = _to_number(slot.get("value"))
            # Handle *_pct stored as percentage points (e.g. 6.2) vs Excel FMT_PCT decimal (0.062)
            if unit == "%" and skey.endswith("_pct") and 0 < abs(new_val) < 1 and (old_val is None or abs(old_val) >= 1):
                new_val = round(new_val * 100.0, 4)
            if old_val is not None and abs(new_val - old_val) <= max(1e-4, abs(old_val) * 1e-6):
                continue

            updates_by_key[skey] = {
                "slot_key": skey,
                "label": str(slot.get("label") or skey),
                "unit": unit,
                "old_value": old_val,
                "new_value": round(new_val, 4),
                "delta": round(new_val - old_val, 4) if old_val is not None else None,
                "source_sheet": sh["sheet_name"],
                "excel_row": rec["excel_row"],
                "via_hidden_key": bool(rec.get("semantic_key")),
                "current_version": int(slot.get("version") or 1),
            }

    return list(updates_by_key.values())


def preview_excel_diff(
    db: WorkbenchDB,
    project_id: str,
    xlsx_bytes: bytes,
    filename: str = "customer.xlsx",
    target_scope: Optional[Dict[str, Any]] = None,
    header_overrides: Optional[Dict[str, str]] = None,
    table_name: Optional[str] = None,
    sheet_name: Optional[str] = None,
    ai_engine: Any = None,
) -> Dict[str, Any]:
    """Dual-read customer Excel, unroll merged cells, isolate subtotals, map headers, diff & simulate DAG."""
    proj = db.get_project(project_id)
    if not proj:
        raise KeyError(f"Project not found: {project_id}")
    if not xlsx_bytes:
        raise ValueError("无法解析空 Excel 文件（0 字节），请上传有效的 .xlsx 文件。")

    doc_parser._validate_office_zip_safe(xlsx_bytes, label="客户 Excel 表格")
    try:
        wb_f = openpyxl.load_workbook(io.BytesIO(xlsx_bytes), data_only=False)
        wb_v = openpyxl.load_workbook(io.BytesIO(xlsx_bytes), data_only=True)
    except Exception as exc:
        raise ValueError(f"无法解析 Excel (.xlsx) 文件：{exc}") from exc

    selected_sheets = [sheet_name] if (sheet_name and sheet_name in wb_f.sheetnames) else list(wb_f.sheetnames)
    if target_scope and isinstance(target_scope.get("sheets"), list) and target_scope["sheets"]:
        allowed_sh = set(str(s) for s in target_scope["sheets"])
        filtered = [s for s in selected_sheets if s in allowed_sh]
        if filtered:
            selected_sheets = filtered

    parsed_sheets: List[Dict[str, Any]] = []
    for sname in selected_sheets:
        parsed = _parse_sheet_records(
            ws_f=wb_f[sname],
            ws_v=wb_v[sname],
            db=db,
            project_id=project_id,
            explicit_table_name=table_name if len(selected_sheets) == 1 else None,
            header_overrides=header_overrides,
            ai_engine=ai_engine,
        )
        parsed_sheets.append(parsed)

    # Pick primary sheet (prefer explicit table_name match, or sheet with _semantic_key, or sheet with most leaf rows)
    non_empty = [s for s in parsed_sheets if not s.get("empty")]
    primary_sheet = non_empty[0] if non_empty else (parsed_sheets[0] if parsed_sheets else None)
    if non_empty and len(non_empty) > 1:
        primary_sheet = max(
            non_empty,
            key=lambda s: (
                2 if (table_name and s["table_name"] == table_name) else 0,
                1 if (s.get("header_mapping") or {}).get("has_hidden_semantic_key") else 0,
                len(s.get("leaf_rows") or []),
            ),
        )

    eff_table_name = (primary_sheet or {}).get("table_name") or table_name or "custom_table"
    existing_rows = db.list_semantic_table_rows(project_id, table_name=eff_table_name)
    semantic_diffs, scope_filtered_count = _diff_leaf_rows(
        existing_rows=existing_rows,
        new_leaf_rows=(primary_sheet or {}).get("leaf_rows") or [],
        target_scope=target_scope,
    )

    slots_map = {str(s["slot_key"]): s for s in db.list_slots(project_id)}
    scalar_updates_list = _extract_scalar_updates(parsed_sheets, slots_map)

    blast_radius: Optional[Dict[str, Any]] = None
    if scalar_updates_list:
        scalar_patch = {u["slot_key"]: u["new_value"] for u in scalar_updates_list}
        sim_res = dag_engine.simulate_change(
            db,
            project_id,
            {"scalars": scalar_patch},
        )
        blast_radius = sim_res.get("blast_radius") if isinstance(sim_res, dict) and isinstance(sim_res.get("blast_radius"), dict) else sim_res

    total_merged = sum(int(s.get("merged_cells_unrolled") or 0) for s in parsed_sheets)
    total_subtotals = sum(len(s.get("subtotal_rows") or []) for s in parsed_sheets)
    primary_hmap = (primary_sheet or {}).get("header_mapping") or {}

    return {
        "ok": True,
        "filename": filename,
        "table_name": eff_table_name,
        "primary_sheet": (primary_sheet or {}).get("sheet_name") or "",
        "sheets": [
            {
                "sheet_name": s["sheet_name"],
                "table_name": s["table_name"],
                "headers": s.get("headers") or [],
                "header_mapping": s.get("header_mapping") or {},
                "merged_cells_unrolled": s.get("merged_cells_unrolled") or 0,
                "leaf_rows_count": len(s.get("leaf_rows") or []),
                "subtotal_rows_count": len(s.get("subtotal_rows") or []),
                "leaf_sums": s.get("leaf_sums") or {},
                "subtotal_checks": s.get("subtotal_checks") or [],
            }
            for s in parsed_sheets
        ],
        "header_fingerprint": primary_hmap.get("header_fingerprint") or "",
        "header_mapping": primary_hmap.get("mapping") or {},
        "cached_headers": [h for h, src in (primary_hmap.get("sources") or {}).items() if src == "cache"],
        "header_mapping_tier": primary_hmap.get("tier") or "tier1_rules",
        "header_mapping_cache_hit": bool(primary_hmap.get("cache_hit")),
        "has_hidden_semantic_key": bool(primary_hmap.get("has_hidden_semantic_key")),
        "unmapped_headers": primary_hmap.get("unmapped_headers") or [],
        "leaf_rows": (primary_sheet or {}).get("leaf_rows") or [],
        "subtotal_rows": (primary_sheet or {}).get("subtotal_rows") or [],
        "subtotal_checks": (primary_sheet or {}).get("subtotal_checks") or [],
        "leaf_sums": (primary_sheet or {}).get("leaf_sums") or {},
        "semantic_diffs": semantic_diffs,
        "scope_filtered_count": scope_filtered_count,
        "scalar_updates": scalar_updates_list,
        "blast_radius": blast_radius,
        "summary": {
            "sheets_count": len(parsed_sheets),
            "merged_cells_unrolled": total_merged,
            "leaf_rows_count": len((primary_sheet or {}).get("leaf_rows") or []),
            "subtotal_rows_isolated": total_subtotals,
            "added_count": sum(1 for d in semantic_diffs if d["change_type"] == "ADDED"),
            "modified_count": sum(1 for d in semantic_diffs if d["change_type"] == "MODIFIED"),
            "removed_count": sum(1 for d in semantic_diffs if d["change_type"] == "REMOVED"),
            "formula_changed_count": sum(1 for d in semantic_diffs if d["change_type"] == "FORMULA_CHANGED"),
            "scalar_updates_count": len(scalar_updates_list),
        },
    }


def commit_excel_diff(
    db: WorkbenchDB,
    project_id: str,
    payload: Dict[str, Any],
) -> Dict[str, Any]:
    """Persist confirmed Excel header mapping, non-subtotal leaf rows, and scalar slot updates atomically."""
    proj = db.get_project(project_id)
    if not proj:
        raise KeyError(f"Project not found: {project_id}")

    filename = str(payload.get("filename") or payload.get("reason") or "customer.xlsx")
    actor = str(payload.get("actor") or "human")
    table_name = str(payload.get("table_name") or "custom_table").strip() or "custom_table"
    header_mapping = payload.get("header_mapping") if isinstance(payload.get("header_mapping"), dict) else None
    header_fingerprint = str(payload.get("header_fingerprint") or "").strip()
    if not header_fingerprint and header_mapping:
        header_fingerprint = _compute_header_fingerprint(table_name, list(header_mapping.keys()))
    base_versions = payload.get("base_versions") if isinstance(payload.get("base_versions"), dict) else {}

    # Support frontend `accepted_diffs` payload in addition to direct `leaf_rows` / `removed_row_pks`
    accepted_diffs = payload.get("accepted_diffs") if isinstance(payload.get("accepted_diffs"), list) else []
    raw_leaf_rows = list(payload.get("leaf_rows") if isinstance(payload.get("leaf_rows"), list) else [])
    removed_pks = list(payload.get("removed_row_pks") if isinstance(payload.get("removed_row_pks"), list) else [])
    if accepted_diffs and not raw_leaf_rows:
        for idx, d in enumerate(accepted_diffs):
            if not isinstance(d, dict):
                continue
            ctype = str(d.get("change_type") or d.get("kind") or "MODIFIED").upper()
            rpk = str(d.get("row_pk") or f"r_{idx + 1}")
            if ctype == "REMOVED":
                removed_pks.append(rpk)
            elif isinstance(d.get("new_row"), dict):
                raw_leaf_rows.append(
                    {
                        "row_pk": rpk,
                        "seq": idx + 1,
                        "semantic_key": str(d.get("semantic_key") or d["new_row"].get("_semantic_key") or ""),
                        "row": d["new_row"],
                        "formulas": d.get("new_formulas") if isinstance(d.get("new_formulas"), dict) else {},
                        "is_subtotal": bool(d.get("is_subtotal", False)),
                    }
                )

    # Normalize scalar_updates (supports dict {slot_key: val}, list [{slot_key, new_value, base_version?}],
    # or auto-derived from accepted_diffs rows matching known editable project slots)
    slots_map = {str(s["slot_key"]): s for s in db.list_slots(project_id)}
    scalar_patch: Dict[str, Any] = {}
    slot_base_versions: Dict[str, int] = {}
    raw_su = payload.get("scalar_updates")
    if isinstance(raw_su, dict):
        scalar_patch = dict(raw_su)
    elif isinstance(raw_su, list):
        for item in raw_su:
            if isinstance(item, dict) and item.get("slot_key") and "new_value" in item:
                sk = str(item["slot_key"]).strip()
                scalar_patch[sk] = item["new_value"]
                if item.get("base_version") is not None:
                    slot_base_versions[sk] = int(item["base_version"])
    elif accepted_diffs:
        label_map = docx_roundtrip._build_label_to_slot_map(slots_map, {})
        for d in accepted_diffs:
            if not isinstance(d, dict) or not isinstance(d.get("new_row"), dict):
                continue
            nrow = d["new_row"]
            sk = str(d.get("semantic_key") or nrow.get("_semantic_key") or "").strip()
            if not sk or sk not in slots_map:
                sk = docx_roundtrip._match_label_to_slot_key(str(nrow.get("item_name") or ""), label_map) or ""
            if not sk or sk not in slots_map:
                continue
            sl = slots_map[sk]
            if sl.get("formula") or sl.get("status") == "derived":
                continue
            rv = nrow.get("value") if isinstance(nrow.get("value"), (int, float)) else nrow.get("amount")
            if isinstance(rv, (int, float)):
                scalar_patch[sk] = float(rv)

    # Only enforce optimistic lock checks on slots that are actually being updated (or explicitly passed if no scalar_patch)
    target_lock_keys = set(scalar_patch.keys()) if scalar_patch else set(base_versions.keys())
    for k, v in base_versions.items():
        ks = str(k)
        if v is not None and ks in target_lock_keys:
            slot_base_versions[ks] = int(v)

    # Pre-validate slot optimistic locks BEFORE mutating anything
    for sk, expected_v in slot_base_versions.items():
        existing_s = slots_map.get(sk)
        if existing_s and int(existing_s.get("version") or 1) != int(expected_v):
            raise VersionConflictError(
                "slot",
                sk,
                int(expected_v),
                int(existing_s.get("version") or 1),
                existing_s,
            )

    # 1. Persist confirmed header mapping cache for future 0ms Tier-1 recognition
    cached_mapping = None
    if header_fingerprint and header_mapping:
        cached_mapping = db.upsert_excel_header_mapping(
            project_id,
            header_fingerprint=header_fingerprint,
            table_name=table_name,
            mapping=header_mapping,
            confirmed_by=actor,
        )

    # 2. Persist strictly non-subtotal leaf rows to semantic_table_rows (prevent double counting!)
    clean_leaf_rows: List[Dict[str, Any]] = []
    ignored_subtotals = 0
    for idx, r in enumerate(raw_leaf_rows):
        if not isinstance(r, dict):
            continue
        if bool(r.get("is_subtotal")):
            ignored_subtotals += 1
            continue
        clean_leaf_rows.append(
            {
                "row_pk": str(r.get("row_pk") or f"r_{idx + 1}"),
                "seq": int(r.get("seq") if r.get("seq") is not None else idx + 1),
                "row": r.get("row") if isinstance(r.get("row"), dict) else {},
                "formulas": r.get("formulas") if isinstance(r.get("formulas"), dict) else {},
                "source_ref": filename,
                "is_subtotal": False,
            }
        )

    persisted_rows: List[Dict[str, Any]] = []
    if clean_leaf_rows:
        persisted_rows = db.upsert_semantic_table_rows(project_id, table_name, clean_leaf_rows)

    # Optionally delete removed row_pks if explicitly confirmed
    if removed_pks:
        db_path = db.project_db_path(project_id)
        with db._get_lock(db_path):
            with db._connect(db_path) as conn:
                for rpk in removed_pks:
                    conn.execute(
                        "DELETE FROM semantic_table_rows WHERE table_name = ? AND row_pk = ?",
                        (table_name, str(rpk)),
                    )
        persisted_rows = db.list_semantic_table_rows(project_id, table_name=table_name)

    # 3. Commit scalar slot updates atomically via DAG engine (triggers recalc + assertions + snapshot)
    dag_commit: Optional[Dict[str, Any]] = None
    if scalar_patch:
        dag_commit = dag_engine.commit_change(
            db,
            project_id,
            {"scalars": scalar_patch},
            base_versions=slot_base_versions or None,
            actor=actor,
            reason=f"Excel摄入:{filename}",
        )

    # Recompute authoritative leaf sums from persisted rows
    leaf_sums: Dict[str, float] = {}
    for num_role in ("amount", "value"):
        nums = [
            float((r.get("row") or {})[num_role])
            for r in persisted_rows
            if not r.get("is_subtotal") and isinstance((r.get("row") or {}).get(num_role), (int, float))
        ]
        if nums:
            leaf_sums[num_role] = round(sum(nums), 4)

    db.log_decision(
        project_id,
        action="excel_ingest_commit",
        entity_type="semantic_table",
        entity_id=table_name,
        detail={
            "filename": filename,
            "header_fingerprint": header_fingerprint,
            "persisted_leaf_rows": len(clean_leaf_rows),
            "ignored_subtotals": ignored_subtotals,
            "removed_rows": len(removed_pks),
            "scalar_updates_count": len(scalar_patch),
        },
        actor=actor,
    )

    return {
        "ok": True,
        "filename": filename,
        "table_name": table_name,
        "header_mapping_cached": cached_mapping is not None,
        "header_mapping": cached_mapping,
        "persisted_leaf_rows_count": len(clean_leaf_rows),
        "total_table_rows_count": len(persisted_rows),
        "ignored_subtotals_count": ignored_subtotals,
        "leaf_sums": leaf_sums,
        "dag_commit": dag_commit,
    }

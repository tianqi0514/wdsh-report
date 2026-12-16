"""Fast (<20ms) in-memory `STANDARD_JSONL_RUNTIME_V1` Clause Graph & Precedence Engine (DERIVED_NOT_STORED).

Loads pack-scoped JSONL standard directories (`packs/<pack_id>/jsonl_standards/*/`) and
`packs/<pack_id>/standard_precedence.yaml`, builds normalized code & clause indices in memory,
and expands clause neighbors (`EXPLAINS`, `USES_TABLE`, `USES_FORMULA`, `CONDITIONAL_ON`,
`HAS_EXCEPTION`, `SUPPORTS_REPORT_SECTION`) without mutating source JSONL files.
"""
from __future__ import annotations

import ast
import io
import json
import math
import re
import shutil
import threading
import time
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

import yaml

MODALITY_LABELS: Dict[str, str] = {
    "MANDATORY": "强制条文",
    "PROHIBITED": "严禁",
    "REQUIRED": "应（要求）",
    "SHOULD_NOT": "不应",
    "RECOMMENDED": "宜（推荐）",
    "PERMITTED": "可（允许）",
    "INFORMATIVE": "说明性条文",
}

MODALITY_WEIGHT: Dict[str, float] = {
    "MANDATORY": 12.0,
    "PROHIBITED": 11.0,
    "REQUIRED": 6.0,
    "SHOULD_NOT": 5.0,
    "RECOMMENDED": 3.0,
    "PERMITTED": 1.5,
    "INFORMATIVE": 0.5,
}


def normalize_std_code(code: str) -> str:
    """Normalize standard/policy codes so 'GB 50099-2011', 'GB50099—2011', 'GB 50099-2011' match identically."""
    if not code:
        return ""
    s = str(code).strip().upper()
    s = s.replace("—", "-").replace("–", "-").replace("−", "-").replace("－", "-").replace("_", "-")
    s = s.replace("〔", "[").replace("〕", "]").replace("【", "[").replace("】", "]")
    s = s.replace("（", "(").replace("）", ")")
    s = re.sub(r"\s+", "", s)
    return s


def normalize_clause_no(clause_no: str) -> str:
    """Normalize clause numbers so '§4.3.2', '第4.3.2条', '4.3.2' all resolve to '4.3.2'."""
    if not clause_no:
        return ""
    s = str(clause_no).strip()
    s = re.sub(r"^[§第\s]+", "", s)
    s = re.sub(r"[条款项\s]+$", "", s)
    return s.strip()


def _extract_tokens(text: str) -> Set[str]:
    """Extract lowercase alphanumeric tokens and CJK bigrams for fast sub-millisecond scoring."""
    if not text:
        return set()
    out: Set[str] = set()
    for m in re.findall(r"[A-Za-z0-9][A-Za-z0-9.\-]*", text):
        low = m.lower()
        out.add(low)
        for p in re.split(r"[.\-]+", low):
            if p:
                out.add(p)
    for run in re.findall(r"[\u4e00-\u9fff]+", text):
        if len(run) == 1:
            out.add(run)
        else:
            for i in range(len(run) - 1):
                out.add(run[i : i + 2])
            if len(run) <= 6:
                out.add(run)
    return out


def _read_json(path: Path) -> Dict[str, Any]:
    if not path.exists():
        return {}
    try:
        with path.open("r", encoding="utf-8") as f:
            obj = json.load(f)
            return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


def _read_jsonl(path: Path) -> List[Dict[str, Any]]:
    if not path.exists():
        return []
    rows: List[Dict[str, Any]] = []
    try:
        with path.open("r", encoding="utf-8") as f:
            for line in f:
                s = line.strip()
                if not s:
                    continue
                try:
                    obj = json.loads(s)
                    if isinstance(obj, dict):
                        rows.append(obj)
                except Exception:
                    continue
    except Exception:
        return []
    return rows


def _read_yaml(path: Path) -> Dict[str, Any]:
    if not path.exists():
        return {}
    try:
        with path.open("r", encoding="utf-8") as f:
            obj = yaml.safe_load(f)
            return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


def _as_page_list(raw: Any) -> List[Any]:
    if raw is None or raw == "":
        return []
    if isinstance(raw, list):
        return raw
    return [raw]


def _pick_first(d: Dict[str, Any], *keys: str, default: Any = "") -> Any:
    for k in keys:
        if k in d and d[k] not in (None, ""):
            return d[k]
    return default


def _normalize_chapter_id(raw: str) -> str:
    s = str(raw or "").strip().lower()
    m = re.match(r"^ch0?(\d{1,2})$", s)
    if m:
        return f"ch{int(m.group(1)):02d}"
    m2 = re.search(r"第\s*(\d{1,2})\s*章", s)
    if m2:
        return f"ch{int(m2.group(1)):02d}"
    return s


_SLOT_CN_ALIASES: Dict[str, str] = {
    "规划净用地面积": "site_area",
    "总用地面积": "site_area",
    "用地面积": "site_area",
    "地上总建筑面积": "above_ground_area",
    "地上建筑面积": "above_ground_area",
    "地上非免建民用总建筑面积": "above_ground_area",
    "地下总建筑面积": "underground_area",
    "地下建筑面积": "underground_area",
    "总建筑面积": "total_area",
    "人防面积": "civil_defense_area",
    "应配建人防面积": "civil_defense_area",
    "应配建防空地下室建筑面积": "civil_defense_area",
    "核定在校生总人数": "total_students",
    "在校生人数": "total_students",
    "学生总数": "total_students",
    "办学规模": "class_count",
    "班数": "class_count",
    "容积率": "far",
    "规划容积率": "far",
    "总投资": "total_investment",
    "估算总投资": "total_investment",
    "生均用地面积": "land_per_student",
    "生均校舍建筑面积": "area_per_student",
    "硬化面积": "site_area",
}

_SAFE_AST_FUNCS: Dict[str, Any] = {
    "min": min,
    "max": max,
    "abs": abs,
    "round": round,
    "ceil": math.ceil,
    "floor": math.floor,
    "sqrt": math.sqrt,
}

_SAFE_BINOPS: Dict[type, Any] = {
    ast.Add: lambda a, b: a + b,
    ast.Sub: lambda a, b: a - b,
    ast.Mult: lambda a, b: a * b,
    ast.Div: lambda a, b: a / b,
    ast.Mod: lambda a, b: a % b,
}

_SAFE_CMPOPS: Dict[type, Any] = {
    ast.Eq: lambda a, b: abs(a - b) <= 1e-6,
    ast.NotEq: lambda a, b: abs(a - b) > 1e-6,
    ast.Lt: lambda a, b: a < b - 1e-9,
    ast.LtE: lambda a, b: a <= b + 1e-6,
    ast.Gt: lambda a, b: a > b + 1e-9,
    ast.GtE: lambda a, b: a >= b - 1e-6,
}

_CMP_OP_SYMBOLS: Dict[type, str] = {
    ast.Eq: "=",
    ast.NotEq: "≠",
    ast.Lt: "<",
    ast.LtE: "≤",
    ast.Gt: ">",
    ast.GtE: "≥",
}


def _parse_slot_float(slot: Optional[Dict[str, Any]]) -> Optional[float]:
    if not isinstance(slot, dict):
        return None
    if str(slot.get("status") or "").lower() == "missing":
        return None
    val = slot.get("value")
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        fval = float(val)
        return fval if math.isfinite(fval) else None
    s = str(val).strip().replace(",", "")
    if not s:
        return None
    try:
        fval = float(s)
        return fval if math.isfinite(fval) else None
    except ValueError:
        return None


def _fmt_num_hint(val: float) -> str:
    if abs(val - round(val)) < 1e-6:
        return f"{int(round(val)):,}"
    return f"{val:,.2f}"


def _normalize_math_expr(expr: str) -> str:
    s = str(expr or "").strip()
    s = (
        s.replace("×", "*")
        .replace("·", "*")
        .replace("÷", "/")
        .replace("≥", ">=")
        .replace("≤", "<=")
        .replace("≠", "!=")
        .replace("＝", "=")
        .replace("（", "(")
        .replace("）", ")")
        .replace("；", ";")
        .replace("−", "-")
        .replace("—", "-")
        .replace("–", "-")
    )
    # Convert numeric percentages like 50% or 9.5% -> (50/100.0)
    s = re.sub(r"(\d+(?:\.\d+)?)\s*%", r"(\1/100.0)", s)
    return s


def _safe_eval_ast_node(node: ast.AST, env: Dict[str, float], counter: List[int]) -> float:
    counter[0] += 1
    if counter[0] > 64:
        raise ValueError("AST node limit exceeded")
    if isinstance(node, ast.Expression):
        return _safe_eval_ast_node(node.body, env, counter)
    if isinstance(node, ast.Constant):
        if isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
            fv = float(node.value)
            if not math.isfinite(fv):
                raise ValueError("Non-finite constant")
            return fv
        raise ValueError("Unsupported constant type")
    if isinstance(node, ast.Name):
        if node.id not in env:
            raise KeyError(node.id)
        return float(env[node.id])
    if isinstance(node, ast.UnaryOp):
        v = _safe_eval_ast_node(node.operand, env, counter)
        if isinstance(node.op, ast.UAdd):
            return +v
        if isinstance(node.op, ast.USub):
            return -v
        raise ValueError("Unsupported unary op")
    if isinstance(node, ast.BinOp):
        left = _safe_eval_ast_node(node.left, env, counter)
        right = _safe_eval_ast_node(node.right, env, counter)
        op_t = type(node.op)
        if op_t is ast.Pow:
            if abs(right) > 6:
                raise ValueError("Exponent out of bounds")
            res = left**right
        elif op_t in _SAFE_BINOPS:
            if op_t in (ast.Div, ast.Mod) and abs(right) < 1e-12:
                raise ValueError("Division by zero")
            res = _SAFE_BINOPS[op_t](left, right)
        else:
            raise ValueError("Unsupported binary op")
        if not math.isfinite(res):
            raise ValueError("Non-finite result")
        return float(res)
    if isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name) or node.func.id not in _SAFE_AST_FUNCS:
            raise ValueError("Function not in whitelist")
        if node.keywords:
            raise ValueError("Keyword args disallowed")
        args = [_safe_eval_ast_node(a, env, counter) for a in node.args]
        res = float(_SAFE_AST_FUNCS[node.func.id](*args))
        if not math.isfinite(res):
            raise ValueError("Non-finite call result")
        return res
    raise ValueError(f"Disallowed AST node: {type(node).__name__}")


def _safe_eval_numeric_expr(expr: str, env: Dict[str, float]) -> Optional[float]:
    if not expr or len(expr) > 400:
        return None
    try:
        tree = ast.parse(expr, mode="eval")
        return _safe_eval_ast_node(tree, env, [0])
    except Exception:
        return None


def evaluate_formula_hint(formula: Dict[str, Any], slots_map: Optional[Dict[str, Dict[str, Any]]]) -> str:
    """Safely evaluate a formula against confirmed project slots using AST whitelist (ZERO eval())."""
    if not isinstance(formula, dict) or not slots_map:
        return ""
    raw_expr = str(formula.get("linear_expression") or "").strip()
    if not raw_expr or len(raw_expr) > 400:
        return ""
    norm_expr = _normalize_math_expr(raw_expr)

    # Build variable value & metadata bindings strictly from confirmed/derived slots (NEVER fill 0 for missing!)
    env: Dict[str, float] = {}
    var_meta: Dict[str, Dict[str, str]] = {}
    used_slot_labels: Dict[str, Tuple[str, float, str]] = {}

    # Seed direct slot_key numeric values first
    for sk, s_obj in slots_map.items():
        fv = _parse_slot_float(s_obj)
        if fv is not None:
            env[sk] = fv
            used_slot_labels[sk] = (str(s_obj.get("label") or sk), fv, str(s_obj.get("unit") or "").strip())

    # Bind declared formula variables (list of dicts OR dict)
    raw_vars = formula.get("variables")
    var_list: List[Dict[str, Any]] = []
    if isinstance(raw_vars, list):
        var_list = [v for v in raw_vars if isinstance(v, dict)]
    elif isinstance(raw_vars, dict):
        for sym, desc in raw_vars.items():
            if isinstance(desc, dict):
                var_list.append({"symbol": sym, **desc})
            else:
                var_list.append({"symbol": sym, "meaning": str(desc), "unit": "", "slot_key": ""})

    for v in var_list:
        sym = str(v.get("symbol") or "").strip()
        if not sym:
            continue
        sk = str(v.get("slot_key") or "").strip()
        meaning = str(v.get("meaning") or sym).strip()
        unit = str(v.get("unit") or "").strip()
        var_meta[sym] = {"meaning": meaning, "unit": unit, "slot_key": sk}
        cand_sk = sk or (sym if sym in slots_map else "") or _SLOT_CN_ALIASES.get(sym, "") or _SLOT_CN_ALIASES.get(meaning, "")
        if cand_sk and cand_sk in slots_map:
            fv = _parse_slot_float(slots_map[cand_sk])
            if fv is not None:
                env[sym] = fv
                s_obj = slots_map[cand_sk]
                used_slot_labels[sym] = (
                    str(s_obj.get("label") or meaning),
                    fv,
                    str(s_obj.get("unit") or unit).strip(),
                )

    # Also bind Chinese alias names directly when referenced in expression
    for alias_cn, sk in _SLOT_CN_ALIASES.items():
        if alias_cn in norm_expr and alias_cn not in env and sk in slots_map:
            fv = _parse_slot_float(slots_map[sk])
            if fv is not None:
                env[alias_cn] = fv
                s_obj = slots_map[sk]
                used_slot_labels[alias_cn] = (
                    str(s_obj.get("label") or alias_cn),
                    fv,
                    str(s_obj.get("unit") or "").strip(),
                )

    def _referenced_inputs(expr_str: str) -> List[str]:
        try:
            tree = ast.parse(expr_str, mode="eval")
        except Exception:
            return []
        names: List[str] = []
        seen_n: Set[str] = set()
        for n in ast.walk(tree):
            if isinstance(n, ast.Name) and n.id not in _SAFE_AST_FUNCS and n.id not in seen_n:
                seen_n.add(n.id)
                names.append(n.id)
        return names

    def _format_inputs_prefix(expr_str: str) -> str:
        parts: List[str] = []
        for nm in _referenced_inputs(expr_str):
            if nm in used_slot_labels:
                lbl, val, u = used_slot_labels[nm]
                parts.append(f"{lbl} {_fmt_num_hint(val)}{(' ' + u) if u else ''}")
        if not parts:
            return "按本项目已确认参数"
        return "按当前" + "、".join(parts[:2])

    stmts = [st.strip() for st in norm_expr.split(";") if st.strip()]
    best_hint = ""
    for st in stmts:
        # Check comparison statement (e.g. civil_defense_area >= above_ground_area * 0.09)
        m_cmp = re.match(r"^(.+?)\s*(>=|<=|!=|==|>|<)\s*(.+)$", st)
        if m_cmp:
            lhs_s, op_s, rhs_s = m_cmp.group(1).strip(), m_cmp.group(2), m_cmp.group(3).strip()
            rhs_val = _safe_eval_numeric_expr(rhs_s, env)
            if rhs_val is None:
                continue
            lhs_val = _safe_eval_numeric_expr(lhs_s, env)
            out_unit = (var_meta.get(lhs_s, {}).get("unit") or (used_slot_labels.get(lhs_s, ("", 0.0, ""))[2])).strip()
            u_sfx = f" {out_unit}" if out_unit else ""
            op_disp = {">=": "≥", "<=": "≤", "!=": "≠", "==": "=", ">": ">", "<": "<"}.get(op_s, op_s)
            prefix = _format_inputs_prefix(rhs_s)
            if lhs_val is not None:
                op_fn = {
                    ">=": lambda a, b: a >= b - 1e-6,
                    "<=": lambda a, b: a <= b + 1e-6,
                    "!=": lambda a, b: abs(a - b) > 1e-6,
                    "==": lambda a, b: abs(a - b) <= 1e-6,
                    ">": lambda a, b: a > b + 1e-9,
                    "<": lambda a, b: a < b - 1e-9,
                }[op_s]
                ok = op_fn(lhs_val, rhs_val)
                if ok:
                    best_hint = f"{prefix}估算参考阈值 {op_disp} {_fmt_num_hint(rhs_val)}{u_sfx}（当前值 {_fmt_num_hint(lhs_val)}{u_sfx}，满足）"
                else:
                    delta = lhs_val - rhs_val
                    best_hint = f"{prefix}估算参考阈值 {op_disp} {_fmt_num_hint(rhs_val)}{u_sfx}（当前值 {_fmt_num_hint(lhs_val)}{u_sfx}，差额 {delta:+,.2f}{u_sfx}）"
            else:
                best_hint = f"{prefix}估算参考阈值 {op_disp} {_fmt_num_hint(rhs_val)}{u_sfx}"
            continue

        # Check assignment statement (e.g. A_rf = A_above_non_exempt * 0.09)
        m_asgn = re.match(r"^([^\s=<>!]+)\s*=\s*(.+)$", st)
        if m_asgn:
            lhs_var, rhs_s = m_asgn.group(1).strip(), m_asgn.group(2).strip()
            rhs_val = _safe_eval_numeric_expr(rhs_s, env)
            if rhs_val is not None:
                env[lhs_var] = rhs_val
                out_unit = (var_meta.get(lhs_var, {}).get("unit") or (used_slot_labels.get(lhs_var, ("", 0.0, ""))[2])).strip()
                u_sfx = f" {out_unit}" if out_unit else ""
                prefix = _format_inputs_prefix(rhs_s)
                if not best_hint:
                    best_hint = f"{prefix}估算参考值 ≈ {_fmt_num_hint(rhs_val)}{u_sfx}"
    return best_hint


class _PackGraphCache:
    """In-memory derived index for one industry pack (DERIVED_NOT_STORED)."""

    def __init__(self, pack_id: str, pack_dir: Path, mtime_sig: float) -> None:
        self.pack_id = pack_id
        self.pack_dir = pack_dir
        self.mtime_sig = mtime_sig
        self.checked_at = time.monotonic()
        self.standards: Dict[str, Dict[str, Any]] = {}          # std_key -> standard metadata
        self.code_aliases: Dict[str, str] = {}                 # normalized_code -> std_key
        self.clauses: List[Dict[str, Any]] = []                # pre-expanded clause cards
        self.clauses_by_std: Dict[str, List[Dict[str, Any]]] = {}
        self.clause_tokens: List[Set[str]] = []
        self.precedence: Dict[str, Any] = {
            "pack_id": pack_id,
            "supersedes": [],
            "local_overrides_national": [],
            "chapter_pruning_map": {},
        }


class StandardsGraphEngine:
    """Millisecond-latency Clause Graph & Precedence Engine over `STANDARD_JSONL_RUNTIME_V1` packs."""

    def __init__(self, packs_dir: Optional[Path] = None) -> None:
        self._packs_dir = Path(packs_dir) if packs_dir is not None else (Path(__file__).resolve().parent.parent / "packs")
        self._repo_packs_dir = Path(__file__).resolve().parent.parent / "packs"
        self._cache: Dict[Any, _PackGraphCache] = {}
        self._graph_rev: int = 0
        self._lock = threading.RLock()

    def get_graph_rev(self) -> int:
        with self._lock:
            return self._graph_rev

    def bump_graph_rev(self) -> int:
        with self._lock:
            self._graph_rev += 1
            return self._graph_rev

    def invalidate_cache(self, pack_id: Optional[str] = None) -> None:
        """Immediately invalidate cached pack graphs and bump global graph_rev."""
        with self._lock:
            self._graph_rev += 1
            if pack_id is None:
                self._cache.clear()
            else:
                keys = [k for k in self._cache.keys() if k == pack_id or (isinstance(k, tuple) and k and k[0] == pack_id)]
                for k in keys:
                    self._cache.pop(k, None)

    @staticmethod
    def _infer_dir_scope(p: Path) -> str:
        parts = {str(x).lower() for x in p.parts}
        if "shared_standards" in parts or "standard_library" in parts:
            return "global"
        return "project"

    @classmethod
    def _normalize_extra_dirs(cls, extra_dirs: Optional[Sequence[Any]]) -> Tuple[Tuple[str, Path], ...]:
        if not extra_dirs:
            return ()
        out: List[Tuple[str, Path]] = []
        seen: Set[str] = set()
        for raw in extra_dirs:
            if not raw:
                continue
            if isinstance(raw, tuple) and len(raw) == 2:
                scope_raw, path_raw = raw
                scope = str(scope_raw or "project").strip().lower()
                p = Path(path_raw)
            else:
                p = Path(raw)
                scope = cls._infer_dir_scope(p)
            if scope not in {"builtin", "global", "project"}:
                scope = "project"
            if p.exists() and p.is_dir():
                rp = str(p.resolve())
                if rp not in seen:
                    seen.add(rp)
                    out.append((scope, p))
        return tuple(out)

    def _resolve_pack_dir(self, pack_id: str) -> Path:
        cand = self._packs_dir / pack_id
        if cand.exists() and ((cand / "jsonl_standards").exists() or (cand / "standard_precedence.yaml").exists()):
            return cand
        fallback = self._repo_packs_dir / pack_id
        if fallback.exists():
            return fallback
        return cand

    @staticmethod
    def _stat_jsonl_root(jdir: Path) -> float:
        sig = 0.0
        if not jdir.exists() or not jdir.is_dir():
            return sig
        try:
            sig += jdir.stat().st_mtime
            for child in jdir.iterdir():
                if child.is_dir():
                    sig += child.stat().st_mtime
                    for f in child.iterdir():
                        if f.is_file():
                            sig += f.stat().st_mtime
                elif child.is_file():
                    sig += child.stat().st_mtime
        except OSError:
            pass
        return sig

    def _compute_mtime_sig(self, pack_dir: Path, extra_dirs: Tuple[Tuple[str, Path], ...] = ()) -> float:
        sig = 0.0
        prec_p = pack_dir / "standard_precedence.yaml"
        if prec_p.exists():
            try:
                sig += prec_p.stat().st_mtime
            except OSError:
                pass
        sig += self._stat_jsonl_root(pack_dir / "jsonl_standards")
        for _scope, ed in extra_dirs:
            sig += self._stat_jsonl_root(ed)
        return sig

    def _load_pack_cache(self, pack_id: str, extra_dirs: Optional[Sequence[Any]] = None) -> _PackGraphCache:
        norm_extras = self._normalize_extra_dirs(extra_dirs)
        cache_key: Any = (pack_id, tuple((sc, str(p.resolve())) for sc, p in norm_extras)) if norm_extras else pack_id
        now = time.monotonic()
        with self._lock:
            cached = self._cache.get(cache_key)
            if cached is not None and (now - cached.checked_at) < 2.0:
                return cached
        pack_dir = self._resolve_pack_dir(pack_id)
        sig = self._compute_mtime_sig(pack_dir, norm_extras)
        with self._lock:
            cached = self._cache.get(cache_key)
            if cached is not None and cached.pack_dir == pack_dir and abs(cached.mtime_sig - sig) < 1e-6:
                cached.checked_at = now
                return cached
            built = self._build_pack_cache(pack_id, pack_dir, sig, extra_dirs=norm_extras)
            self._cache[cache_key] = built
            return built

    def _normalize_precedence(self, pack_id: str, raw: Dict[str, Any]) -> Dict[str, Any]:
        supersedes: List[Dict[str, Any]] = []
        raw_sup = raw.get("supersedes") or []
        if isinstance(raw_sup, list):
            for it in raw_sup:
                if not isinstance(it, dict):
                    continue
                new_c = str(_pick_first(it, "new_code", "current_code", "replacement", "preferred_code", "code"))
                old_list: List[str] = []
                single_old = _pick_first(it, "old_code", "superseded_code", "replaces_code")
                if single_old:
                    old_list.append(str(single_old))
                for extra_k in ("old_codes", "old_aliases", "replaces", "superseded_codes"):
                    raw_arr = it.get(extra_k)
                    if isinstance(raw_arr, list):
                        for x in raw_arr:
                            sx = str(x)
                            if sx and sx not in old_list:
                                old_list.append(sx)
                supersedes.append(
                    {
                        "old_code": str(single_old or (old_list[0] if old_list else "")),
                        "old_codes": old_list,
                        "old_title": str(_pick_first(it, "old_title")),
                        "new_code": new_c,
                        "new_ref_id": str(_pick_first(it, "new_ref_id")),
                        "new_title": str(_pick_first(it, "new_title", "title")),
                        "scope": str(_pick_first(it, "scope", "domain", default="强制性条文")),
                        "severity": str(_pick_first(it, "severity", default="major")),
                        "reason": str(_pick_first(it, "reason", "note", default="现行全文强制规范替代旧版")),
                    }
                )

        local_overrides: List[Dict[str, Any]] = []
        raw_loc = raw.get("local_overrides_national") or raw.get("local_overrides") or []
        if isinstance(raw_loc, list):
            for it in raw_loc:
                if not isinstance(it, dict):
                    continue
                local_c = str(_pick_first(it, "local_code", "priority_code", "override_code", "code"))
                nat_raw = it.get("national_codes") or it.get("overrides")
                nat_list: List[str] = []
                if isinstance(nat_raw, list):
                    nat_list = [str(x) for x in nat_raw if x]
                else:
                    single_nat = _pick_first(it, "national_code", "overridden_code", "base_code")
                    if single_nat:
                        nat_list = [str(single_nat)]
                ch_raw = it.get("chapter_scope") or it.get("chapters") or []
                local_overrides.append(
                    {
                        "id": str(_pick_first(it, "id")),
                        "region": str(_pick_first(it, "region")),
                        "local_code": local_c,
                        "local_ref_id": str(_pick_first(it, "local_ref_id")),
                        "local_title": str(_pick_first(it, "local_title", "title")),
                        "national_code": nat_list[0] if nat_list else "",
                        "national_codes": nat_list,
                        "national_title": str(_pick_first(it, "national_title")),
                        "override_type": str(_pick_first(it, "override_type", default="overrides")),
                        "alert_badge": str(_pick_first(it, "alert_badge")),
                        "topic": str(_pick_first(it, "topic", "scope", "subject", "local_title")),
                        "rule": str(_pick_first(it, "rule_summary", "rule", "summary", "reason", "note")),
                        "formula_expression": str(_pick_first(it, "formula_expression")),
                        "key_clauses": [str(x) for x in (it.get("key_clauses") or [])],
                        "chapters": [_normalize_chapter_id(c) for c in ch_raw],
                    }
                )

        ch_map: Dict[str, Dict[str, Any]] = {}
        raw_ch = raw.get("chapter_pruning_map") or {}
        if isinstance(raw_ch, dict):
            for ck, cv in raw_ch.items():
                cid = _normalize_chapter_id(ck)
                if isinstance(cv, dict):
                    stds = cv.get("priority_standards") or cv.get("standards") or cv.get("active_standards") or []
                    norm_stds: List[Dict[str, Any]] = []
                    for s in stds:
                        if isinstance(s, str):
                            norm_stds.append({"code": s, "ref_id": "", "title": "", "tier": "", "role": "优先适用", "reason": "", "key_clauses": []})
                        elif isinstance(s, dict):
                            norm_stds.append(
                                {
                                    "code": str(_pick_first(s, "code", "standard_code", "id")),
                                    "ref_id": str(_pick_first(s, "ref_id")),
                                    "title": str(_pick_first(s, "title", "name")),
                                    "tier": str(_pick_first(s, "tier")),
                                    "role": str(_pick_first(s, "role", "priority", "reason", default="优先适用")),
                                    "reason": str(_pick_first(s, "reason", "role")),
                                    "key_clauses": [str(x) for x in (s.get("key_clauses") or s.get("clauses") or [])],
                                }
                            )
                    ch_map[cid] = {
                        "chapter_id": cid,
                        "chapter_title": str(_pick_first(cv, "chapter_title", "title")),
                        "reason": str(_pick_first(cv, "pruning_summary", "reason", "summary", "note")),
                        "pruning_summary": str(_pick_first(cv, "pruning_summary", "reason", "summary", "note")),
                        "priority_standards": norm_stds,
                        "key_clauses": [str(x) for x in (cv.get("key_clauses") or [])],
                        "superseded_watch": [str(x) for x in (cv.get("superseded_watch") or [])],
                        "local_overrides": [str(x) for x in (cv.get("local_overrides") or [])],
                    }
                elif isinstance(cv, list):
                    ch_map[cid] = {
                        "chapter_id": cid,
                        "chapter_title": "",
                        "reason": "",
                        "pruning_summary": "",
                        "priority_standards": [
                            {"code": str(x), "ref_id": "", "title": "", "tier": "", "role": "优先适用", "reason": "", "key_clauses": []}
                            if isinstance(x, str)
                            else {
                                "code": str(_pick_first(x, "code", "standard_code", "id")),
                                "ref_id": str(_pick_first(x, "ref_id")),
                                "title": str(_pick_first(x, "title", "name")),
                                "tier": str(_pick_first(x, "tier")),
                                "role": str(_pick_first(x, "role", "reason", default="优先适用")),
                                "reason": str(_pick_first(x, "reason", "role")),
                                "key_clauses": [str(k) for k in (x.get("key_clauses") or [])],
                            }
                            for x in cv
                        ],
                        "key_clauses": [],
                        "superseded_watch": [],
                        "local_overrides": [],
                    }

        return {
            "pack_id": pack_id,
            "version": str(raw.get("version") or "0.6.0"),
            "precedence_hierarchy": list(raw.get("precedence_hierarchy") or []),
            "supersedes": supersedes,
            "local_overrides_national": local_overrides,
            "chapter_pruning_map": ch_map,
        }

    def _precedence_notes_for_code(self, precedence: Dict[str, Any], std_code: str) -> List[Dict[str, Any]]:
        norm_target = normalize_std_code(std_code)
        notes: List[Dict[str, Any]] = []
        for lo in precedence.get("local_overrides_national") or []:
            loc_n = normalize_std_code(lo.get("local_code", ""))
            nat_ns = [normalize_std_code(x) for x in (lo.get("national_codes") or [])]
            if norm_target == loc_n or norm_target in nat_ns:
                nats_str = " / ".join(lo.get("national_codes") or [])
                rule_txt = lo.get("rule") or lo.get("topic") or ""
                badge = lo.get("alert_badge") or ""
                if badge:
                    msg = badge
                else:
                    msg = f"{lo['local_code']} 优先于 {nats_str}" if nats_str else lo["local_code"]
                    if rule_txt:
                        msg = f"{msg}（{rule_txt}）"
                notes.append(
                    {
                        "kind": "local_override",
                        "id": lo.get("id") or "",
                        "priority_code": lo["local_code"],
                        "overridden_codes": lo.get("national_codes") or [],
                        "topic": lo.get("topic") or "",
                        "formula_expression": lo.get("formula_expression") or "",
                        "rule": rule_txt,
                        "text": msg,
                    }
                )
        for sp in precedence.get("supersedes") or []:
            new_n = normalize_std_code(sp.get("new_code", ""))
            old_ns = [normalize_std_code(x) for x in (sp.get("old_codes") or [])]
            if norm_target == new_n or norm_target in old_ns:
                old_main = sp.get("old_code") or (sp.get("old_codes") or [""])[0]
                msg = f"{sp['new_code']} 已替代 {old_main}" if old_main else sp["new_code"]
                if sp.get("reason"):
                    msg = f"{msg}（{sp['reason']}）"
                notes.append(
                    {
                        "kind": "supersedes",
                        "priority_code": sp["new_code"],
                        "overridden_codes": sp.get("old_codes") or [],
                        "topic": sp.get("scope") or "",
                        "text": msg,
                    }
                )
        return notes

    @staticmethod
    def _infer_standard_tier(std_code: str, std_meta: Dict[str, Any], precedence: Dict[str, Any]) -> str:
        meta_block = std_meta.get("metadata") if isinstance(std_meta.get("metadata"), dict) else {}
        explicit = str(_pick_first(meta_block, "tier") or _pick_first(std_meta, "tier")).strip()
        if explicit:
            return explicit
        norm = normalize_std_code(std_code)
        for sp in precedence.get("supersedes") or []:
            if norm in {normalize_std_code(c) for c in (sp.get("old_codes") or [])}:
                return "superseded"
        if re.match(r"^GB55\d{3}", norm):
            return "gb55_full_mandatory"
        for lo in precedence.get("local_overrides_national") or []:
            if normalize_std_code(lo.get("local_code") or "") == norm:
                return "local_mandatory"
        if any(tok in std_code for tok in ("发改", "国务院", "财预", "国发", "建标")):
            return "national_law_policy" if "建标" not in std_code else "national_standard"
        if re.match(r"^(?:DB\d+|京|沪|粤|津|渝)", std_code):
            return "local_mandatory"
        if re.match(r"^(?:GB|JGJ|CJJ|JTJ|SL|DL)", norm):
            return "national_standard"
        return "local_guideline"

    def _build_pack_cache(
        self,
        pack_id: str,
        pack_dir: Path,
        mtime_sig: float,
        extra_dirs: Tuple[Tuple[str, Path], ...] = (),
    ) -> _PackGraphCache:
        cache = _PackGraphCache(pack_id, pack_dir, mtime_sig)
        prec_raw = _read_yaml(pack_dir / "standard_precedence.yaml")
        cache.precedence = self._normalize_precedence(pack_id, prec_raw)

        # Strict ascending precedence: builtin -> global -> project (later layers cleanly override earlier std_key)
        roots: List[Tuple[str, Path]] = []
        jdir = pack_dir / "jsonl_standards"
        if jdir.exists() and jdir.is_dir():
            roots.append(("builtin", jdir))
        scope_order = {"builtin": 0, "global": 1, "project": 2}
        for scope, ed in sorted(extra_dirs, key=lambda x: scope_order.get(x[0], 2)):
            if ed.exists() and ed.is_dir():
                roots.append((scope, ed))

        for scope, root in roots:
            # Support both root/<std_slug>/standard.json AND direct root/standard.json
            if (root / "standard.json").exists() or (root / "sources.jsonl").exists():
                std_meta = _read_json(root / "standard.json")
                self._ingest_standard_dir(cache, root, std_meta, scope=scope)
            for std_dir in sorted(root.iterdir()):
                if not std_dir.is_dir():
                    continue
                std_meta = _read_json(std_dir / "standard.json")
                if not std_meta and not (std_dir / "sources.jsonl").exists():
                    continue
                self._ingest_standard_dir(cache, std_dir, std_meta, scope=scope)

        return cache

    def _ingest_standard_dir(
        self,
        cache: _PackGraphCache,
        std_dir: Path,
        std_meta: Dict[str, Any],
        scope: str = "builtin",
    ) -> None:
        meta_block = std_meta.get("metadata") if isinstance(std_meta.get("metadata"), dict) else {}
        std_code = str(
            _pick_first(meta_block, "standard_code", "code")
            or _pick_first(std_meta, "standard_code", "code")
            or std_dir.name
        )
        std_title = str(
            _pick_first(meta_block, "standard_title", "title", "name")
            or _pick_first(std_meta, "standard_title", "title", "name")
            or std_code
        )
        std_id = str(_pick_first(meta_block, "standard_id", "id") or _pick_first(std_meta, "standard_id", "id") or std_dir.name)
        std_key = normalize_std_code(std_code) or std_dir.name.upper()

        # If a higher-precedence layer overrides an existing standard_key, purge old clauses first so 0 duplicates exist
        if std_key in cache.standards:
            kept_clauses: List[Dict[str, Any]] = []
            kept_tokens: List[Set[str]] = []
            for c_obj, c_tok in zip(cache.clauses, cache.clause_tokens):
                if c_obj.get("standard_key") != std_key:
                    kept_clauses.append(c_obj)
                    kept_tokens.append(c_tok)
            cache.clauses = kept_clauses
            cache.clause_tokens = kept_tokens
            cache.clauses_by_std.pop(std_key, None)

        aliases = list(meta_block.get("aliases") or std_meta.get("aliases") or [])
        aliases.extend([std_code, std_code.replace("/", "-"), std_code.replace("-", "/"), std_id, std_dir.name])
        # Also register base code without year (e.g. GB50099 for GB50099-2011) if not already claimed
        base_no_year = re.sub(r"-\d{4}$", "", std_key)
        tier = self._infer_standard_tier(std_code, std_meta, cache.precedence)
        std_status = str(_pick_first(meta_block, "status") or _pick_first(std_meta, "status") or ("superseded" if tier == "superseded" else "current"))

        mind_map_rows = _read_jsonl(std_dir / "mind_map.jsonl")
        source_rows = _read_jsonl(std_dir / "sources.jsonl")
        rule_rows = _read_jsonl(std_dir / "rules.jsonl")
        table_rows = _read_jsonl(std_dir / "tables.jsonl")
        formula_rows = _read_jsonl(std_dir / "formulas.jsonl")
        rel_rows = _read_jsonl(std_dir / "relations.jsonl")

        cache.standards[std_key] = {
            "standard_key": std_key,
            "standard_id": std_id,
            "standard_code": std_code,
            "standard_title": std_title,
            "title": std_title,
            "slug": std_dir.name,
            "dir_name": std_dir.name,
            "dir_path": str(std_dir),
            "scope": scope,
            "tier": tier,
            "status": std_status,
            "can_delete": scope != "builtin",
            "rules_count": len(rule_rows),
            "tables_count": len(table_rows),
            "formulas_count": len(formula_rows),
            "relations_count": len(rel_rows),
            "mandatory_count": 0,
            "retrieval_contract": std_meta.get("retrieval_contract") or {},
            "report_contract": std_meta.get("report_contract") or {},
            "runtime_contract": std_meta.get("runtime_contract") or {"database": "DERIVED_NOT_STORED"},
        }
        for al in aliases:
            nal = normalize_std_code(str(al))
            if nal:
                cache.code_aliases[nal] = std_key
        if base_no_year and base_no_year not in cache.code_aliases:
            cache.code_aliases[base_no_year] = std_key

        # Index mind_map by node_id and normalized clause_no
        mm_by_id: Dict[str, Dict[str, Any]] = {}
        mm_by_clause: Dict[str, Dict[str, Any]] = {}
        for mm in mind_map_rows:
            mid = str(_pick_first(mm, "node_id", "id", "mind_map_id"))
            if mid:
                mm_by_id[mid] = mm
            cno = normalize_clause_no(str(_pick_first(mm, "clause_no", "clause")))
            if cno and cno not in mm_by_clause:
                mm_by_clause[cno] = mm

        # Index sources by source_text_id and categorize by source_kind
        src_by_id: Dict[str, Dict[str, Any]] = {}
        clause_sources: List[Dict[str, Any]] = []
        explains_by_clause: Dict[str, List[Dict[str, Any]]] = {}
        for sr in source_rows:
            sid = str(_pick_first(sr, "source_text_id", "id"))
            if sid:
                src_by_id[sid] = sr
            skind = str(_pick_first(sr, "source_kind", "kind", "source_part", default="clause")).lower()
            cno = normalize_clause_no(str(_pick_first(sr, "clause_no", "clause")))
            if skind in {"clause", "body_clause", "body", "article"}:
                clause_sources.append(sr)
            elif skind in {"explanation", "commentary", "explains"}:
                if cno:
                    explains_by_clause.setdefault(cno, []).append(sr)

        # Index rules by id, source_text_id, and clause_no
        rule_by_id: Dict[str, Dict[str, Any]] = {}
        rules_by_src: Dict[str, List[Dict[str, Any]]] = {}
        rules_by_clause: Dict[str, List[Dict[str, Any]]] = {}
        for rl in rule_rows:
            rid = str(_pick_first(rl, "rule_id", "id"))
            if rid:
                rule_by_id[rid] = rl
            stid = str(_pick_first(rl, "source_text_id", "source_id"))
            if stid:
                rules_by_src.setdefault(stid, []).append(rl)
            cno = normalize_clause_no(str(_pick_first(rl, "clause_no", "clause")))
            if cno:
                rules_by_clause.setdefault(cno, []).append(rl)

        # Index tables & formulas by id and source_text_id
        tbl_by_id: Dict[str, Dict[str, Any]] = {}
        for tb in table_rows:
            tid = str(_pick_first(tb, "table_id", "id", "table_no"))
            if tid:
                tbl_by_id[tid] = tb
            for stid in (tb.get("source_text_ids") or []):
                if stid:
                    tbl_by_id[str(stid)] = tb
            single_st = _pick_first(tb, "source_text_id")
            if single_st:
                tbl_by_id[str(single_st)] = tb

        frm_by_id: Dict[str, Dict[str, Any]] = {}
        for fr in formula_rows:
            fid = str(_pick_first(fr, "formula_id", "id", "formula_name"))
            if fid:
                frm_by_id[fid] = fr
            for stid in (fr.get("source_text_ids") or []):
                if stid:
                    frm_by_id[str(stid)] = fr
            single_st = _pick_first(fr, "source_text_id")
            if single_st:
                frm_by_id[str(single_st)] = fr

        # Build adjacency lists (outgoing AND incoming) over relations.jsonl
        outgoing: Dict[str, List[Tuple[str, str, Dict[str, Any]]]] = {}
        incoming: Dict[str, List[Tuple[str, str, Dict[str, Any]]]] = {}
        for rel in rel_rows:
            rtype = str(_pick_first(rel, "relation_type", "type", "edge_type", "predicate")).upper()
            src_id = str(_pick_first(rel, "source_id", "from_id", "src_id", "head_id", "head", "subject"))
            dst_id = str(_pick_first(rel, "target_id", "to_id", "dst_id", "tail_id", "tail", "object"))
            if not rtype or not src_id or not dst_id:
                continue
            outgoing.setdefault(src_id, []).append((rtype, dst_id, rel))
            incoming.setdefault(dst_id, []).append((rtype, src_id, rel))
            # If rule DERIVED_FROM source_text_id, link rule to source so all rule edges bubble up to clause!
            if rtype == "DERIVED_FROM" and src_id in rule_by_id:
                rules_by_src.setdefault(dst_id, []).append(rule_by_id[src_id])

        prec_notes = self._precedence_notes_for_code(cache.precedence, std_code)

        def _extract_source_text(obj: Dict[str, Any]) -> str:
            return str(
                _pick_first(
                    obj,
                    "normalized_text_candidate",
                    "text",
                    "body_text",
                    "content",
                    "statement",
                    "description",
                )
            ).strip()

        def _resolve_node_text(nid: str, rel: Dict[str, Any]) -> Tuple[str, str, List[Any]]:
            """Return (text, clause_no, pdf_pages) for any graph neighbor ID or inline edge note."""
            if nid in src_by_id:
                s = src_by_id[nid]
                return _extract_source_text(s), normalize_clause_no(str(_pick_first(s, "clause_no", "clause"))), _as_page_list(s.get("pdf_pages"))
            if nid in rule_by_id:
                r = rule_by_id[nid]
                stid = str(_pick_first(r, "source_text_id", "source_id"))
                if stid and stid in src_by_id:
                    s = src_by_id[stid]
                    return _extract_source_text(s), normalize_clause_no(str(_pick_first(s, "clause_no", "clause"))), _as_page_list(s.get("pdf_pages"))
                return _extract_source_text(r), normalize_clause_no(str(_pick_first(r, "clause_no", "clause"))), _as_page_list(r.get("pdf_pages"))
            if nid in mm_by_id:
                m = mm_by_id[nid]
                return str(_pick_first(m, "business_path", "title", "label", default=nid)), normalize_clause_no(str(_pick_first(m, "clause_no", "clause"))), []
            note_txt = str(_pick_first(rel, "condition_text", "exception_text", "note", "description", "label", default=nid))
            return note_txt, "", []

        # Materialize one expanded graph card per authoritative clause source
        for sr in clause_sources:
            sid = str(_pick_first(sr, "source_text_id", "id"))
            cno = normalize_clause_no(str(_pick_first(sr, "clause_no", "clause")))
            text = _extract_source_text(sr)
            if not text:
                continue

            # Collect all IDs representing this clause (source_text_id, mind_map node, attached rules)
            anchor_ids: List[str] = []
            if sid:
                anchor_ids.append(sid)
            mm_node = mm_by_clause.get(cno)
            if mm_node:
                mm_id = str(_pick_first(mm_node, "node_id", "id", "mind_map_id"))
                if mm_id and mm_id not in anchor_ids:
                    anchor_ids.append(mm_id)

            attached_rules: List[Dict[str, Any]] = []
            seen_rids: Set[str] = set()
            for r in (rules_by_src.get(sid, []) + rules_by_clause.get(cno, [])):
                rid = str(_pick_first(r, "rule_id", "id"))
                if rid and rid in seen_rids:
                    continue
                if rid:
                    seen_rids.add(rid)
                    anchor_ids.append(rid)
                attached_rules.append(r)

            # Determine highest-severity modality across attached rules (or source fallback)
            modality = str(_pick_first(sr, "modality", default="")).upper()
            best_w = MODALITY_WEIGHT.get(modality, -1.0)
            for r in attached_rules:
                rm = str(_pick_first(r, "modality", default="")).upper()
                rw = MODALITY_WEIGHT.get(rm, 0.0)
                if rm and rw > best_w:
                    modality = rm
                    best_w = rw
            if not modality:
                modality = "INFORMATIVE"

            business_path = str(
                _pick_first(sr, "business_path")
                or (mm_node.get("business_path") if mm_node else "")
                or f"{std_code} → §{cno}"
            )
            title = str(
                _pick_first(sr, "title", "heading")
                or (mm_node.get("title") if mm_node else "")
                or (business_path.split("→")[-1].strip() if "→" in business_path else f"第 {cno} 条")
            )
            pdf_pages = _as_page_list(sr.get("pdf_pages"))

            # Expand graph neighbors across ALL anchor IDs
            explains: List[Dict[str, Any]] = []
            seen_exp: Set[str] = set()
            tables: List[Dict[str, Any]] = []
            seen_tbl: Set[str] = set()
            formulas: List[Dict[str, Any]] = []
            seen_frm: Set[str] = set()
            conditions: List[Dict[str, Any]] = []
            seen_cond: Set[str] = set()
            exceptions: List[Dict[str, Any]] = []
            seen_exc: Set[str] = set()
            report_sections: List[str] = []

            def _add_explain(exp_id: str, exp_text: str, exp_cno: str, exp_pages: List[Any]) -> None:
                key = exp_id or exp_text[:40]
                if not exp_text or key in seen_exp:
                    return
                seen_exp.add(key)
                explains.append(
                    {
                        "source_text_id": exp_id,
                        "clause_no": exp_cno or cno,
                        "text": exp_text,
                        "pdf_pages": exp_pages,
                    }
                )

            def _add_table(tid: str) -> None:
                tb = tbl_by_id.get(tid)
                sr_t = src_by_id.get(tid)
                if not tb and not sr_t:
                    return
                key = str(_pick_first(tb or {}, "table_id", "id", "table_no") or tid)
                if key in seen_tbl:
                    return
                seen_tbl.add(key)
                if tb:
                    raw_text = ""
                    for st_ref in (tb.get("source_text_ids") or []):
                        if st_ref in src_by_id:
                            raw_text = _extract_source_text(src_by_id[st_ref])
                            break
                    tables.append(
                        {
                            "id": key,
                            "table_no": str(_pick_first(tb, "table_no", "code", default=key)),
                            "title": str(_pick_first(tb, "title", "table_title", "name")),
                            "headers": list(tb.get("headers") or []),
                            "rows": list(tb.get("rows") or []),
                            "text": str(_pick_first(tb, "summary", "text", default=raw_text)),
                            "pdf_pages": _as_page_list(tb.get("pdf_pages") or (sr_t.get("pdf_pages") if sr_t else None)),
                        }
                    )
                elif sr_t:
                    tables.append(
                        {
                            "id": key,
                            "table_no": str(_pick_first(sr_t, "table_no", "clause_no", default=key)),
                            "title": str(_pick_first(sr_t, "title", default="规范附表")),
                            "headers": list(sr_t.get("headers") or []),
                            "rows": list(sr_t.get("rows") or []),
                            "text": _extract_source_text(sr_t),
                            "pdf_pages": _as_page_list(sr_t.get("pdf_pages")),
                        }
                    )

            def _add_formula(fid: str) -> None:
                fr = frm_by_id.get(fid)
                sr_f = src_by_id.get(fid)
                if not fr and not sr_f:
                    return
                key = str(_pick_first(fr or {}, "formula_id", "id", "formula_name") or fid)
                if key in seen_frm:
                    return
                seen_frm.add(key)
                if fr:
                    raw_text = ""
                    for st_ref in (fr.get("source_text_ids") or []):
                        if st_ref in src_by_id:
                            raw_text = _extract_source_text(src_by_id[st_ref])
                            break
                    formulas.append(
                        {
                            "id": key,
                            "formula_no": str(_pick_first(fr, "formula_no")),
                            "formula_name": str(_pick_first(fr, "formula_name", "name", "title", default=key)),
                            "linear_expression": str(_pick_first(fr, "linear_expression", "expression", "formula")),
                            "variables": fr.get("variables") or [],
                            "applicable_condition": str(_pick_first(fr, "applicable_condition")),
                            "description": str(_pick_first(fr, "description", "note", "text", default=raw_text)),
                            "pdf_pages": _as_page_list(fr.get("pdf_pages") or (sr_f.get("pdf_pages") if sr_f else None)),
                        }
                    )
                elif sr_f:
                    formulas.append(
                        {
                            "id": key,
                            "formula_name": str(_pick_first(sr_f, "formula_name", "title", default="计算公式")),
                            "linear_expression": str(_pick_first(sr_f, "linear_expression", default=_extract_source_text(sr_f))),
                            "variables": {},
                            "description": _extract_source_text(sr_f),
                            "pdf_pages": _as_page_list(sr_f.get("pdf_pages")),
                        }
                    )

            # Collect edges across all anchors
            for aid in anchor_ids:
                for rtype, dst_id, rel in outgoing.get(aid, []):
                    if rtype == "EXPLAINS":
                        et, ec, ep = _resolve_node_text(dst_id, rel)
                        _add_explain(dst_id, et, ec, ep)
                    elif rtype == "USES_TABLE":
                        _add_table(dst_id)
                    elif rtype == "USES_FORMULA":
                        _add_formula(dst_id)
                    elif rtype == "CONDITIONAL_ON":
                        ct, cc, _cp = _resolve_node_text(dst_id, rel)
                        note_s = str(_pick_first(rel, "note", "condition", "description"))
                        disp = f"{ct}（{note_s}）" if (note_s and note_s not in ct) else (ct or note_s)
                        if disp and disp not in seen_cond:
                            seen_cond.add(disp)
                            conditions.append({"id": dst_id, "clause_no": cc, "text": disp})
                    elif rtype == "HAS_EXCEPTION":
                        xt, xc, _xp = _resolve_node_text(dst_id, rel)
                        note_s = str(_pick_first(rel, "note", "exception", "description"))
                        disp = f"{xt}（{note_s}）" if (note_s and note_s not in xt) else (xt or note_s)
                        if disp and disp not in seen_exc:
                            seen_exc.add(disp)
                            exceptions.append({"id": dst_id, "clause_no": xc, "text": disp})
                    elif rtype == "SUPPORTS_REPORT_SECTION":
                        sec = _normalize_chapter_id(dst_id)
                        if sec and sec not in report_sections:
                            report_sections.append(sec)

                for rtype, src_nb, rel in incoming.get(aid, []):
                    if rtype == "EXPLAINS":
                        et, ec, ep = _resolve_node_text(src_nb, rel)
                        _add_explain(src_nb, et, ec, ep)
                    elif rtype == "USES_TABLE":
                        _add_table(src_nb)
                    elif rtype == "USES_FORMULA":
                        _add_formula(src_nb)

            # Fallback: also attach same-clause_no commentary from sources.jsonl if not already linked via edge
            for exp_sr in explains_by_clause.get(cno, []):
                _add_explain(
                    str(_pick_first(exp_sr, "source_text_id", "id")),
                    _extract_source_text(exp_sr),
                    cno,
                    _as_page_list(exp_sr.get("pdf_pages")),
                )

            # Also merge inline conditions/exceptions declared directly on attached rules
            for r in attached_rules:
                for cond_item in (r.get("conditions") or []):
                    ct = cond_item if isinstance(cond_item, str) else str(_pick_first(cond_item, "text", "description", "condition"))
                    if ct and ct not in seen_cond:
                        seen_cond.add(ct)
                        conditions.append({"id": str(_pick_first(r, "rule_id", "id")), "clause_no": cno, "text": ct})
                for exc_item in (r.get("exceptions") or []):
                    xt = exc_item if isinstance(exc_item, str) else str(_pick_first(exc_item, "text", "description", "exception"))
                    if xt and xt not in seen_exc:
                        seen_exc.add(xt)
                        exceptions.append({"id": str(_pick_first(r, "rule_id", "id")), "clause_no": cno, "text": xt})

            check_slots: List[str] = []
            seen_cs: Set[str] = set()
            for r in attached_rules:
                for sk in (r.get("check_slots") or []):
                    sk_s = str(sk).strip()
                    if sk_s and sk_s not in seen_cs:
                        seen_cs.add(sk_s)
                        check_slots.append(sk_s)
                for sec_r in (r.get("report_sections") or []):
                    sec_n = _normalize_chapter_id(str(sec_r))
                    if sec_n and sec_n not in report_sections:
                        report_sections.append(sec_n)

            card = {
                "standard_code": std_code,
                "standard_title": std_title,
                "standard_id": std_id,
                "standard_key": std_key,
                "scope": scope,
                "tier": tier,
                "clause_no": cno,
                "source_text_id": sid,
                "business_path": business_path,
                "title": title,
                "modality": modality,
                "modality_label": MODALITY_LABELS.get(modality, modality),
                "text": text,
                "pdf_pages": pdf_pages,
                "formal_citation_status": str(_pick_first(sr, "formal_citation_status", default="CANDIDATE_REQUIRES_HUMAN_VERIFICATION")),
                "report_sections": report_sections,
                "check_slots": check_slots,
                "explains": explains,
                "tables": tables,
                "formulas": formulas,
                "conditions": conditions,
                "exceptions": exceptions,
                "precedence_notes": prec_notes,
            }

            if modality in {"MANDATORY", "PROHIBITED"}:
                cache.standards[std_key]["mandatory_count"] = int(cache.standards[std_key].get("mandatory_count") or 0) + 1

            blob_parts = [
                std_code, std_title, cno, business_path, title, text,
                " ".join(e["text"] for e in explains),
                " ".join(f"{t['table_no']} {t['title']} {t['text']}" for t in tables),
                " ".join(f"{f['formula_name']} {f['linear_expression']} {f['description']}" for f in formulas),
                " ".join(c["text"] for c in conditions),
                " ".join(x["text"] for x in exceptions),
            ]
            toks = _extract_tokens("\n".join(blob_parts))

            cache.clauses.append(card)
            cache.clauses_by_std.setdefault(std_key, []).append(card)
            cache.clause_tokens.append(toks)

    # ==================== HOT-IMPORT EXTERNAL JSONL .ZIP PACK (v0.8.0) ====================

    def import_jsonl_zip(self, zip_bytes: bytes, target_root_dir: Path) -> Dict[str, Any]:
        """Validate & hot-import an external STANDARD_JSONL_RUNTIME_V1 `.zip` pack with strict zip-slip protection."""
        t0 = time.perf_counter()
        if not zip_bytes:
            raise ValueError("上传的 .zip 标准图谱包为空")

        max_uncompressed = 20 * 1024 * 1024  # 20 MB hard limit
        max_members = 200
        allowed_files = {
            "standard.json",
            "mind_map.jsonl",
            "sources.jsonl",
            "rules.jsonl",
            "tables.jsonl",
            "formulas.jsonl",
            "relations.jsonl",
        }
        required_files = {"standard.json", "sources.jsonl", "rules.jsonl", "relations.jsonl"}

        try:
            zf = zipfile.ZipFile(io.BytesIO(zip_bytes), "r")
        except Exception as exc:
            raise ValueError(f"无效的 .zip 压缩包: {exc}")

        with zf:
            infos = zf.infolist()
            if not infos:
                raise ValueError("压缩包为空")
            if len(infos) > max_members:
                raise ValueError(f"压缩包文件数量超限（>{max_members}）")

            total_size = 0
            clean_members: List[Tuple[str, zipfile.ZipInfo]] = []
            for info in infos:
                raw_name = info.filename
                # Reject macOS resource forks cleanly without failing
                if raw_name.startswith("__MACOSX/") or "/__MACOSX/" in raw_name or Path(raw_name).name.startswith("._"):
                    continue
                # Strict zip-slip & symlink defense
                if raw_name.startswith("/") or raw_name.startswith("\\") or re.match(r"^[A-Za-z]:", raw_name):
                    raise ValueError(f"安全拦截：检测到绝对路径成员 {raw_name}")
                norm_posix = raw_name.replace("\\", "/")
                parts = [p for p in norm_posix.split("/") if p]
                if any(p == ".." for p in parts):
                    raise ValueError(f"安全拦截：检测到路径穿越成员 {raw_name}")
                unix_mode = (info.external_attr >> 16) & 0o170000
                if unix_mode == 0o120000:
                    raise ValueError(f"安全拦截：禁止导入符号链接 {raw_name}")
                if info.is_dir():
                    continue
                total_size += int(info.file_size or 0)
                if total_size > max_uncompressed:
                    raise ValueError("安全拦截：解压体积超过 20MB 上限")
                clean_members.append((norm_posix, info))

            # Locate standard.json (root or single nested directory)
            std_json_candidates = [(p, inf) for p, inf in clean_members if p.split("/")[-1] == "standard.json"]
            if not std_json_candidates:
                raise ValueError("标准图谱包缺少必需文件 standard.json")
            std_json_candidates.sort(key=lambda x: len(x[0].split("/")))
            std_json_path, std_json_info = std_json_candidates[0]
            prefix = std_json_path.rsplit("/", 1)[0] + "/" if "/" in std_json_path else ""

            pack_files: Dict[str, bytes] = {}
            for norm_posix, info in clean_members:
                if prefix and not norm_posix.startswith(prefix):
                    continue
                rel = norm_posix[len(prefix) :] if prefix else norm_posix
                if "/" in rel:
                    continue
                if rel in allowed_files:
                    pack_files[rel] = zf.read(info)

            missing_req = sorted(required_files - set(pack_files.keys()))
            if missing_req:
                raise ValueError(f"标准图谱包缺少必需文件: {', '.join(missing_req)}")

        # Validate JSON & JSONL integrity BEFORE writing anything to disk
        try:
            std_meta = json.loads(pack_files["standard.json"].decode("utf-8"))
            if not isinstance(std_meta, dict):
                raise ValueError("standard.json 必须是 JSON 对象")
        except Exception as exc:
            raise ValueError(f"standard.json 解析失败: {exc}")

        parsed_counts: Dict[str, int] = {}
        for fname, raw_b in pack_files.items():
            if not fname.endswith(".jsonl"):
                continue
            cnt = 0
            try:
                text = raw_b.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise ValueError(f"{fname} 必须为 UTF-8 编码: {exc}")
            for line_no, line in enumerate(text.splitlines(), start=1):
                s = line.strip()
                if not s:
                    continue
                try:
                    obj = json.loads(s)
                    if not isinstance(obj, dict):
                        raise ValueError("每行必须为 JSON 对象")
                    cnt += 1
                except Exception as exc:
                    raise ValueError(f"{fname} 第 {line_no} 行 JSON 无效: {exc}")
            parsed_counts[fname] = cnt

        meta_block = std_meta.get("metadata") if isinstance(std_meta.get("metadata"), dict) else {}
        std_code = str(
            _pick_first(meta_block, "standard_code", "code")
            or _pick_first(std_meta, "standard_code", "code")
            or prefix.strip("/")
            or "IMPORTED-STANDARD"
        ).strip()
        std_title = str(
            _pick_first(meta_block, "standard_title", "title", "name")
            or _pick_first(std_meta, "standard_title", "title", "name")
            or std_code
        ).strip()
        std_id = str(
            _pick_first(meta_block, "standard_id", "id")
            or _pick_first(std_meta, "standard_id", "id")
            or std_code
        ).strip()

        safe_slug = re.sub(r"[^A-Za-z0-9._\-\u4e00-\u9fff]+", "-", std_code).strip("-") or "imported-standard"
        root_resolved = Path(target_root_dir).resolve()
        root_resolved.mkdir(parents=True, exist_ok=True)
        dest_dir = (root_resolved / safe_slug).resolve()
        if root_resolved not in dest_dir.parents:
            raise ValueError("安全拦截：目标提取路径越界")

        # Extract cleanly into dest_dir
        if dest_dir.exists():
            shutil.rmtree(dest_dir, ignore_errors=True)
        dest_dir.mkdir(parents=True, exist_ok=True)
        for fname, raw_b in pack_files.items():
            (dest_dir / fname).write_bytes(raw_b)

        # Immediately invalidate cache & test-ingest into a temporary cache to report exact clause count
        self.invalidate_cache()
        probe_cache = _PackGraphCache("imported", dest_dir.parent, 0.0)
        self._ingest_standard_dir(probe_cache, dest_dir, std_meta)

        return {
            "standard_code": std_code,
            "title": std_title,
            "standard_title": std_title,
            "standard_id": std_id,
            "slug": safe_slug,
            "clauses_count": len(probe_cache.clauses),
            "rules_count": parsed_counts.get("rules.jsonl", 0),
            "tables_count": parsed_counts.get("tables.jsonl", 0),
            "formulas_count": parsed_counts.get("formulas.jsonl", 0),
            "relations_count": parsed_counts.get("relations.jsonl", 0),
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    # ==================== PACK GOVERNANCE: LIST / EXPORT / DELETE / ATLAS ====================

    def list_loaded_standards(self, pack_id: str, extra_dirs: Optional[Sequence[Any]] = None) -> List[Dict[str, Any]]:
        cache = self._load_pack_cache(pack_id, extra_dirs=extra_dirs)
        return [
            {
                "standard_code": s["standard_code"],
                "standard_title": s["standard_title"],
                "standard_id": s["standard_id"],
                "slug": s.get("slug") or s.get("dir_name") or "",
                "scope": s.get("scope") or "builtin",
                "tier": s.get("tier") or "national_standard",
                "can_delete": bool(s.get("can_delete", False)),
                "clauses_count": len(cache.clauses_by_std.get(k, [])),
            }
            for k, s in cache.standards.items()
        ]

    def list_loaded_packs(self, pack_id: str, extra_dirs: Optional[Sequence[Any]] = None) -> List[Dict[str, Any]]:
        cache = self._load_pack_cache(pack_id, extra_dirs=extra_dirs)
        out: List[Dict[str, Any]] = []
        for k, s in cache.standards.items():
            clauses = cache.clauses_by_std.get(k, [])
            mandatory_cnt = int(s.get("mandatory_count") or sum(1 for c in clauses if c.get("modality") in {"MANDATORY", "PROHIBITED"}))
            out.append(
                {
                    "slug": s.get("slug") or s.get("dir_name") or k,
                    "standard_code": s["standard_code"],
                    "title": s.get("title") or s["standard_title"],
                    "scope": s.get("scope") or "builtin",
                    "tier": s.get("tier") or "national_standard",
                    "status": s.get("status") or "current",
                    "clauses_count": len(clauses),
                    "rules_count": int(s.get("rules_count") or 0),
                    "mandatory_count": mandatory_cnt,
                    "formulas_count": int(s.get("formulas_count") or 0),
                    "tables_count": int(s.get("tables_count") or 0),
                    "relations_count": int(s.get("relations_count") or 0),
                    "can_delete": bool(s.get("can_delete", (s.get("scope") or "builtin") != "builtin")),
                }
            )
        scope_rank = {"project": 0, "global": 1, "builtin": 2}
        out.sort(key=lambda x: (scope_rank.get(x["scope"], 2), x["standard_code"]))
        return out

    def export_jsonl_pack_zip(
        self,
        pack_id: str,
        slug: str,
        extra_dirs: Optional[Sequence[Any]] = None,
        scope: Optional[str] = None,
    ) -> Tuple[str, bytes]:
        """Export any loaded JSONL standard pack directory into a clean STANDARD_JSONL_RUNTIME_V1 .zip."""
        clean_slug = str(slug or "").strip()
        if not clean_slug or "/" in clean_slug or "\\" in clean_slug or ".." in clean_slug:
            raise ValueError(f"非法的标准包标识: {slug}")

        cache = self._load_pack_cache(pack_id, extra_dirs=extra_dirs)
        target_dir: Optional[Path] = None
        norm_req = normalize_std_code(clean_slug)
        for _k, s in cache.standards.items():
            if scope and s.get("scope") != scope:
                continue
            if (
                s.get("slug") == clean_slug
                or s.get("dir_name") == clean_slug
                or normalize_std_code(s.get("standard_code") or "") == norm_req
            ):
                cand = Path(s.get("dir_path") or "")
                if cand.exists() and cand.is_dir():
                    target_dir = cand.resolve()
                    clean_slug = s.get("slug") or cand.name
                    break

        if target_dir is None:
            raise KeyError(f"标准图谱包不存在: {slug}")

        allowed_files = {
            "standard.json",
            "mind_map.jsonl",
            "sources.jsonl",
            "rules.jsonl",
            "tables.jsonl",
            "formulas.jsonl",
            "relations.jsonl",
            "manifest.json",
        }
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for fname in sorted(allowed_files):
                fpath = target_dir / fname
                if fpath.exists() and fpath.is_file():
                    zf.writestr(f"{clean_slug}/{fname}", fpath.read_bytes())
        return f"{clean_slug}.zip", buf.getvalue()

    def delete_jsonl_pack(
        self,
        pack_id: str,
        slug: str,
        *,
        project_jsonl_dir: Optional[Path] = None,
        shared_jsonl_dir: Optional[Path] = None,
        scope: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Safely delete a user-imported/extracted standard pack (strictly protects built-in packs)."""
        clean_slug = str(slug or "").strip()
        if not clean_slug or "/" in clean_slug or "\\" in clean_slug or ".." in clean_slug:
            raise ValueError(f"非法的标准包标识: {slug}")
        req_scope = str(scope or "").strip().lower()
        if req_scope == "builtin":
            raise PermissionError("内置默认标准图谱包受保护，不可删除")

        def _find_in_root(root: Optional[Path]) -> Optional[Path]:
            if not root or not root.exists() or not root.is_dir():
                return None
            root_res = root.resolve()
            direct = (root_res / clean_slug).resolve()
            if root_res in direct.parents and direct.exists() and direct.is_dir():
                return direct
            norm_req = normalize_std_code(clean_slug)
            for child in sorted(root_res.iterdir()):
                if not child.is_dir():
                    continue
                if child.name == clean_slug or normalize_std_code(child.name) == norm_req:
                    return child.resolve()
                meta = _read_json(child / "standard.json")
                mb = meta.get("metadata") if isinstance(meta.get("metadata"), dict) else {}
                sc = str(_pick_first(mb, "standard_code", "code") or _pick_first(meta, "standard_code", "code"))
                if sc and normalize_std_code(sc) == norm_req:
                    return child.resolve()
            return None

        candidates: List[Tuple[str, Path]] = []
        if req_scope == "global":
            if shared_jsonl_dir:
                candidates.append(("global", shared_jsonl_dir))
        elif req_scope == "project":
            if project_jsonl_dir:
                candidates.append(("project", project_jsonl_dir))
        else:
            if project_jsonl_dir:
                candidates.append(("project", project_jsonl_dir))
            if shared_jsonl_dir:
                candidates.append(("global", shared_jsonl_dir))

        for sc, root in candidates:
            found = _find_in_root(root)
            if found is not None:
                root_res = root.resolve()
                if root_res not in found.parents:
                    raise ValueError("安全拦截：删除路径越界")
                meta = _read_json(found / "standard.json")
                mb = meta.get("metadata") if isinstance(meta.get("metadata"), dict) else {}
                std_code = str(_pick_first(mb, "standard_code", "code") or _pick_first(meta, "standard_code", "code") or found.name)
                actual_slug = found.name
                shutil.rmtree(found)
                self.invalidate_cache()
                return {
                    "deleted": True,
                    "slug": actual_slug,
                    "scope": sc,
                    "standard_code": std_code,
                }

        # Check if user attempted to delete a built-in pack
        builtin_root = self._resolve_pack_dir(pack_id) / "jsonl_standards"
        if _find_in_root(builtin_root) is not None:
            raise PermissionError("内置默认标准图谱包受保护，不可删除")

        raise KeyError(f"未找到可删除的标准图谱包: {slug}")

    @staticmethod
    def enrich_clauses_with_eval_hints(
        clauses: List[Dict[str, Any]],
        slots_map: Optional[Dict[str, Dict[str, Any]]],
    ) -> List[Dict[str, Any]]:
        """Return shallow-cloned clauses with safe AST project_eval_hint attached on each formula."""
        if not clauses:
            return []
        enriched: List[Dict[str, Any]] = []
        for c in clauses:
            c_copy = dict(c)
            raw_f = c.get("formulas") or []
            if raw_f:
                f_out = []
                for fm in raw_f:
                    fm_copy = dict(fm)
                    fm_copy["project_eval_hint"] = evaluate_formula_hint(fm_copy, slots_map)
                    f_out.append(fm_copy)
                c_copy["formulas"] = f_out
            enriched.append(c_copy)
        return enriched

    def build_atlas(
        self,
        pack_id: str,
        *,
        project_meta: Optional[Dict[str, Any]] = None,
        vitals: Optional[Dict[str, Any]] = None,
        slots_map: Optional[Dict[str, Dict[str, Any]]] = None,
        chapters: Optional[List[Dict[str, Any]]] = None,
        extra_dirs: Optional[Sequence[Any]] = None,
    ) -> Dict[str, Any]:
        """Build complete panoramic SVG knowledge-graph payload for Standard Graph Atlas."""
        cache = self._load_pack_cache(pack_id, extra_dirs=extra_dirs)
        proj = project_meta or {}
        vit = vitals or {}

        scale_lbl = str(vit.get("primary_scale_label") or "").strip()
        if not scale_lbl and vit.get("class_count"):
            scale_lbl = f"{vit['class_count']} 班"
        inv = vit.get("total_investment")
        inv_lbl = f"总投资 {inv:,.0f} 万元" if isinstance(inv, (int, float)) else ""
        subtitle = " · ".join(x for x in (scale_lbl, inv_lbl, str(proj.get("location") or "").strip()) if x) or pack_id
        project_node_id = f"proj:{proj.get('id') or pack_id}"
        project_node = {
            "id": project_node_id,
            "label": str(proj.get("name") or "当前可研项目"),
            "subtitle": subtitle,
            "pack_id": pack_id,
        }

        standards_out: List[Dict[str, Any]] = []
        clauses_out: List[Dict[str, Any]] = []
        formulas_out: List[Dict[str, Any]] = []
        tables_out: List[Dict[str, Any]] = []
        edges: List[Dict[str, Any]] = []
        edge_seq = 0

        def _add_edge(src: str, dst: str, etype: str, label: str) -> None:
            nonlocal edge_seq
            edge_seq += 1
            edges.append({"id": f"e_{edge_seq}", "source": src, "target": dst, "type": etype, "label": label})

        chapter_clause_counts: Dict[str, int] = {}
        seen_formula_ids: Set[str] = set()
        seen_table_ids: Set[str] = set()
        std_id_by_norm_code: Dict[str, str] = {}

        scope_rank = {"project": 0, "global": 1, "builtin": 2}
        sorted_stds = sorted(
            cache.standards.items(),
            key=lambda kv: (scope_rank.get(kv[1].get("scope") or "builtin", 2), kv[1]["standard_code"]),
        )

        for std_key, s in sorted_stds:
            std_nid = f"std:{std_key}"
            std_id_by_norm_code[std_key] = std_nid
            std_clauses = cache.clauses_by_std.get(std_key, [])
            mandatory_cnt = sum(1 for c in std_clauses if c.get("modality") in {"MANDATORY", "PROHIBITED"})
            standards_out.append(
                {
                    "id": std_nid,
                    "slug": s.get("slug") or s.get("dir_name") or std_key,
                    "standard_key": std_key,
                    "standard_code": s["standard_code"],
                    "title": s.get("title") or s["standard_title"],
                    "scope": s.get("scope") or "builtin",
                    "tier": s.get("tier") or "national_standard",
                    "status": s.get("status") or "current",
                    "clauses_count": len(std_clauses),
                    "rules_count": int(s.get("rules_count") or 0),
                    "mandatory_count": mandatory_cnt,
                    "formulas_count": int(s.get("formulas_count") or 0),
                    "tables_count": int(s.get("tables_count") or 0),
                    "relations_count": int(s.get("relations_count") or 0),
                    "can_delete": bool(s.get("can_delete", False)),
                }
            )
            _add_edge(project_node_id, std_nid, "ADOPTS_STANDARD", "采用依据")

            for idx_c, c in enumerate(std_clauses):
                cno = str(c.get("clause_no") or idx_c)
                cls_nid = f"cls:{std_key}:{cno}:{idx_c}"
                is_mand = c.get("modality") in {"MANDATORY", "PROHIBITED"}
                c_formulas = []
                for fm in c.get("formulas") or []:
                    fid_raw = str(fm.get("id") or fm.get("formula_name") or "f")
                    frm_nid = f"frm:{std_key}:{fid_raw}"
                    hint = evaluate_formula_hint(fm, slots_map)
                    fm_item = {
                        "id": frm_nid,
                        "formula_id": fid_raw,
                        "clause_id": cls_nid,
                        "standard_id": std_nid,
                        "standard_code": s["standard_code"],
                        "clause_no": cno,
                        "formula_no": fm.get("formula_no") or "",
                        "formula_name": fm.get("formula_name") or fid_raw,
                        "linear_expression": fm.get("linear_expression") or "",
                        "variables": fm.get("variables") or [],
                        "applicable_condition": fm.get("applicable_condition") or "",
                        "description": fm.get("description") or "",
                        "pdf_pages": fm.get("pdf_pages") or [],
                        "project_eval_hint": hint,
                    }
                    c_formulas.append(fm_item)
                    if frm_nid not in seen_formula_ids:
                        seen_formula_ids.add(frm_nid)
                        formulas_out.append(fm_item)
                    _add_edge(cls_nid, frm_nid, "USES_FORMULA", "计算公式")

                c_tables = []
                for tb in c.get("tables") or []:
                    tid_raw = str(tb.get("id") or tb.get("table_no") or "t")
                    tbl_nid = f"tbl:{std_key}:{tid_raw}"
                    tb_item = {
                        "id": tbl_nid,
                        "table_id": tid_raw,
                        "clause_id": cls_nid,
                        "standard_id": std_nid,
                        "standard_code": s["standard_code"],
                        "clause_no": cno,
                        "table_no": tb.get("table_no") or tid_raw,
                        "title": tb.get("title") or "规范附表",
                        "headers": tb.get("headers") or [],
                        "rows": tb.get("rows") or [],
                        "text": tb.get("text") or "",
                        "pdf_pages": tb.get("pdf_pages") or [],
                    }
                    c_tables.append(tb_item)
                    if tbl_nid not in seen_table_ids:
                        seen_table_ids.add(tbl_nid)
                        tables_out.append(tb_item)
                    _add_edge(cls_nid, tbl_nid, "USES_TABLE", "引用附表")

                rep_secs = list(c.get("report_sections") or [])
                clauses_out.append(
                    {
                        "id": cls_nid,
                        "standard_id": std_nid,
                        "standard_code": s["standard_code"],
                        "standard_title": s["standard_title"],
                        "clause_no": cno,
                        "source_text_id": c.get("source_text_id") or "",
                        "title": c.get("title") or f"第 {cno} 条",
                        "business_path": c.get("business_path") or "",
                        "modality": c.get("modality") or "INFORMATIVE",
                        "modality_label": c.get("modality_label") or "",
                        "is_mandatory": is_mand,
                        "text": c.get("text") or "",
                        "pdf_pages": c.get("pdf_pages") or [],
                        "formal_citation_status": c.get("formal_citation_status") or "",
                        "report_sections": rep_secs,
                        "check_slots": c.get("check_slots") or [],
                        "explains": c.get("explains") or [],
                        "conditions": c.get("conditions") or [],
                        "exceptions": c.get("exceptions") or [],
                        "formulas": c_formulas,
                        "tables": c_tables,
                        "explains_count": len(c.get("explains") or []),
                        "tables_count": len(c_tables),
                        "formulas_count": len(c_formulas),
                    }
                )
                _add_edge(std_nid, cls_nid, "HAS_CLAUSE", "强制条文" if is_mand else "核心条款")

                for sec in rep_secs:
                    ch_nid = f"ch:{sec}"
                    chapter_clause_counts[sec] = chapter_clause_counts.get(sec, 0) + 1
                    _add_edge(cls_nid, ch_nid, "SUPPORTS_REPORT_SECTION", "适用章节")

        # Chapters constellation
        chapters_out: List[Dict[str, Any]] = []
        seen_ch_ids: Set[str] = set()
        for ch in chapters or []:
            cid = str(ch.get("id") or "").strip()
            if not cid or cid in seen_ch_ids:
                continue
            seen_ch_ids.add(cid)
            cnum = int(ch.get("num") or 0)
            ctitle = str(ch.get("title") or cid)
            chapters_out.append(
                {
                    "id": f"ch:{cid}",
                    "chapter_id": cid,
                    "num": cnum,
                    "title": ctitle,
                    "label": f"第{cnum}章 {ctitle}" if cnum else ctitle,
                    "clause_count": chapter_clause_counts.get(cid, 0),
                }
            )
        for sec, cnt in sorted(chapter_clause_counts.items()):
            if sec not in seen_ch_ids:
                chapters_out.append(
                    {"id": f"ch:{sec}", "chapter_id": sec, "num": 0, "title": sec, "label": sec, "clause_count": cnt}
                )

        # Supersedes & local overrides arcs
        supersedes_out: List[Dict[str, Any]] = []
        for idx_sp, sp in enumerate(cache.precedence.get("supersedes") or []):
            old_c = str(sp.get("old_code") or "").strip()
            new_c = str(sp.get("new_code") or "").strip()
            if not old_c or not new_c:
                continue
            sup_nid = f"sup:{idx_sp}:{normalize_std_code(old_c)}"
            new_norm = normalize_std_code(new_c)
            new_target = std_id_by_norm_code.get(new_norm) or f"std:{new_norm}"
            supersedes_out.append(
                {
                    "id": sup_nid,
                    "old_code": old_c,
                    "old_title": str(sp.get("old_title") or ""),
                    "new_code": new_c,
                    "new_title": str(sp.get("new_title") or ""),
                    "new_standard_id": new_target,
                    "scope": str(sp.get("scope") or ""),
                    "severity": str(sp.get("severity") or "major"),
                    "reason": str(sp.get("reason") or ""),
                }
            )
            if new_norm in std_id_by_norm_code:
                _add_edge(sup_nid, new_target, "SUPERSEDES", "替代旧标")

        local_overrides_out = list(cache.precedence.get("local_overrides_national") or [])
        for lo in local_overrides_out:
            loc_n = normalize_std_code(lo.get("local_code") or "")
            if loc_n in std_id_by_norm_code:
                for nat_c in lo.get("national_codes") or []:
                    nat_n = normalize_std_code(nat_c)
                    if nat_n in std_id_by_norm_code:
                        _add_edge(std_id_by_norm_code[loc_n], std_id_by_norm_code[nat_n], "LOCAL_OVERRIDE", "地方优先")

        total_mandatory = sum(1 for c in clauses_out if c["is_mandatory"])
        return {
            "project_node": project_node,
            "standards": standards_out,
            "clauses": clauses_out,
            "formulas": formulas_out,
            "tables": tables_out,
            "chapters": chapters_out,
            "supersedes": supersedes_out,
            "local_overrides": local_overrides_out,
            "edges": edges,
            "stats": {
                "standards": len(standards_out),
                "clauses": len(clauses_out),
                "mandatory": total_mandatory,
                "formulas": len(formulas_out),
                "tables": len(tables_out),
                "supersedes": len(supersedes_out),
                "edges": len(edges),
            },
        }

    def get_precedence(self, pack_id: str, extra_dirs: Optional[Sequence[Any]] = None) -> Dict[str, Any]:
        cache = self._load_pack_cache(pack_id, extra_dirs=extra_dirs)
        return dict(cache.precedence)

    def prune_standards_for_chapter(
        self,
        pack_id: str,
        chapter_id: str,
        extra_dirs: Optional[Sequence[Any]] = None,
    ) -> Dict[str, Any]:
        cache = self._load_pack_cache(pack_id, extra_dirs=extra_dirs)
        cid = _normalize_chapter_id(chapter_id)
        ch_entry = (cache.precedence.get("chapter_pruning_map") or {}).get(cid) or {}
        priority_stds = list(ch_entry.get("priority_standards") or [])
        priority_norms = {normalize_std_code(s.get("code", "")) for s in priority_stds}
        watch_norms = {normalize_std_code(x) for x in (ch_entry.get("superseded_watch") or [])}
        ov_ids = set(ch_entry.get("local_overrides") or [])

        superseded_warnings = [
            sp
            for sp in (cache.precedence.get("supersedes") or [])
            if (
                (not priority_norms and not watch_norms)
                or normalize_std_code(sp.get("new_code", "")) in priority_norms
                or any(normalize_std_code(oc) in watch_norms for oc in (sp.get("old_codes") or []))
            )
        ]
        local_overrides = [
            lo
            for lo in (cache.precedence.get("local_overrides_national") or [])
            if (lo.get("id") and lo["id"] in ov_ids)
            or (cid in (lo.get("chapters") or []))
            or (not lo.get("chapters") and not ov_ids and (not priority_norms or normalize_std_code(lo.get("local_code", "")) in priority_norms))
        ]
        return {
            "pack_id": pack_id,
            "chapter_id": cid,
            "chapter_title": ch_entry.get("chapter_title") or "",
            "reason": ch_entry.get("reason") or "",
            "pruning_summary": ch_entry.get("pruning_summary") or ch_entry.get("reason") or "",
            "priority_standards": priority_stds,
            "key_clauses": list(ch_entry.get("key_clauses") or []),
            "superseded_warnings": superseded_warnings,
            "local_overrides": local_overrides,
        }

    def _resolve_std_key(self, cache: _PackGraphCache, standard_code: Optional[str]) -> Optional[str]:
        if not standard_code:
            return None
        nc = normalize_std_code(standard_code)
        if nc in cache.code_aliases:
            return cache.code_aliases[nc]
        # Substring fallback (e.g. "GB 50099" -> "GB50099-2011", "106号" -> "京人防发[2020]106号")
        for alias_k, std_k in cache.code_aliases.items():
            if nc and (nc in alias_k or alias_k in nc):
                return std_k
        return None

    def get_clause_graph(
        self,
        pack_id: str,
        standard_code: str,
        clause_no: Optional[str] = None,
        extra_dirs: Optional[Sequence[Any]] = None,
    ) -> Dict[str, Any]:
        t0 = time.perf_counter()
        cache = self._load_pack_cache(pack_id, extra_dirs=extra_dirs)
        std_key = self._resolve_std_key(cache, standard_code)
        if not std_key:
            return {
                "pack_id": pack_id,
                "standard_code": standard_code,
                "standard_title": "",
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "total_packs_loaded": len(cache.standards),
                "precedence_notes": self._precedence_notes_for_code(cache.precedence, standard_code),
                "clauses": [],
            }

        std_meta = cache.standards[std_key]
        candidates = list(cache.clauses_by_std.get(std_key, []))
        norm_cl = normalize_clause_no(clause_no or "")
        if norm_cl:
            exact = [c for c in candidates if c["clause_no"] == norm_cl]
            if exact:
                candidates = exact
            else:
                prefix = [c for c in candidates if c["clause_no"].startswith(norm_cl) or norm_cl in c["clause_no"]]
                candidates = prefix

        return {
            "pack_id": pack_id,
            "standard_code": std_meta["standard_code"],
            "standard_title": std_meta["standard_title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "total_packs_loaded": len(cache.standards),
            "precedence_notes": self._precedence_notes_for_code(cache.precedence, std_meta["standard_code"]),
            "clauses": candidates,
        }

    def search_clauses(
        self,
        pack_id: str,
        query: str = "",
        standard_code: Optional[str] = None,
        clause_no: Optional[str] = None,
        chapter_id: Optional[str] = None,
        modality: Optional[str] = None,
        limit: int = 12,
        extra_dirs: Optional[Sequence[Any]] = None,
    ) -> Dict[str, Any]:
        t0 = time.perf_counter()
        cache = self._load_pack_cache(pack_id, extra_dirs=extra_dirs)

        pruned_info = self.prune_standards_for_chapter(pack_id, chapter_id, extra_dirs=extra_dirs) if chapter_id else None
        pruned_stds = pruned_info["priority_standards"] if pruned_info else []
        pruned_norms = {normalize_std_code(s.get("code", "")) for s in pruned_stds}

        target_std_key = self._resolve_std_key(cache, standard_code) if standard_code else None
        norm_cl = normalize_clause_no(clause_no or "")
        mod_filter = str(modality or "").strip().upper()
        q_clean = str(query or "").strip()
        q_toks = _extract_tokens(q_clean)
        q_norm_code = normalize_std_code(q_clean)
        norm_ch = _normalize_chapter_id(chapter_id) if chapter_id else ""

        scored: List[Tuple[float, Dict[str, Any]]] = []
        for idx, card in enumerate(cache.clauses):
            if standard_code:
                if target_std_key is not None:
                    if card["standard_key"] != target_std_key:
                        continue
                else:
                    # Unknown standard_code requested explicitly -> zero match
                    continue

            if mod_filter and card["modality"] != mod_filter:
                continue

            if norm_cl:
                if card["clause_no"] != norm_cl and not card["clause_no"].startswith(norm_cl):
                    continue

            score = 0.0
            if norm_cl and card["clause_no"] == norm_cl:
                score += 60.0
            if target_std_key and card["standard_key"] == target_std_key:
                score += 20.0
            if norm_ch:
                if norm_ch in (card.get("report_sections") or []):
                    score += 18.0
                if card["standard_key"] in pruned_norms:
                    score += 12.0

            if q_clean:
                if q_norm_code and (q_norm_code in card["standard_key"] or card["standard_key"] in q_norm_code):
                    score += 35.0
                if q_clean in card["text"] or q_clean in card["business_path"] or q_clean in card["title"]:
                    score += 28.0
                overlap = q_toks & cache.clause_tokens[idx]
                if overlap:
                    score += len(overlap) * 4.0
                elif score == 0.0:
                    continue

            # Gentle boost for authoritative mandatory clauses and graph richness
            score += MODALITY_WEIGHT.get(card["modality"], 0.0) * 0.6
            if card.get("tables") or card.get("formulas"):
                score += 2.0

            if not q_clean and not standard_code and not norm_cl and norm_ch:
                # Chapter-pruned browsing: keep clauses relevant to the chapter or its priority standards
                if norm_ch not in (card.get("report_sections") or []) and card["standard_key"] not in pruned_norms:
                    continue

            scored.append((score, card))

        scored.sort(key=lambda x: (-x[0], x[1]["standard_code"], x[1]["clause_no"]))
        lim = max(1, min(50, int(limit or 12)))
        results = [c for _s, c in scored[:lim]]

        # Aggregate precedence notes relevant to the requested standard or chapter
        prec_notes: List[Dict[str, Any]] = []
        seen_p: Set[str] = set()
        if standard_code:
            for pn in self._precedence_notes_for_code(cache.precedence, standard_code):
                if pn["text"] not in seen_p:
                    seen_p.add(pn["text"])
                    prec_notes.append(pn)
        for c in results:
            for pn in c.get("precedence_notes") or []:
                if pn["text"] not in seen_p:
                    seen_p.add(pn["text"])
                    prec_notes.append(pn)

        return {
            "pack_id": pack_id,
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "total_packs_loaded": len(cache.standards),
            "loaded_standards": self.list_loaded_standards(pack_id, extra_dirs=extra_dirs),
            "pruned_standards": pruned_stds,
            "precedence_notes": prec_notes,
            "clauses": results,
        }

"""Deterministic Semantic DAG Calculation, Assertion & BlastRadius Engine (Plan C v1.0).

Design guarantees:
1. Strict AST whitelist evaluator — zero eval()/exec(), zero attribute access, zero arbitrary code execution.
2. decimal.Decimal (ROUND_HALF_UP) arithmetic — zero IEEE-754 floating-point drift (0.1 + 0.2 == 0.3).
3. Strict MISSING propagation — None / missing / waived inputs never silently coerce to 0.
4. Native enum/boolean comparison support (e.g. heating_type != '独立燃气锅炉', 0.03 <= reserve_rate <= 0.10).
5. Kahn topological sort with cycle detection (CyclicFormulaError).
6. In-memory simulate_change() -> BlastRadiusReport (<30ms) & atomic commit_change() with 409 optimistic locking.
"""
from __future__ import annotations

import ast
import copy
import html as html_lib
import math
import re
import time
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import TYPE_CHECKING, Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple, Union

from .db import VersionConflictError, WorkbenchDB, format_slot_value, make_id, utc_now

if TYPE_CHECKING:
    from .pack_registry import NormalizedPack


class CyclicFormulaError(ValueError):
    """Raised when a pack's formula dependency graph contains a cycle."""

    def __init__(self, cycle_path: Sequence[str]):
        self.cycle_path: List[str] = [str(x) for x in cycle_path]
        chain = " -> ".join(self.cycle_path)
        super().__init__(f"检测到公式循环依赖 (CyclicFormulaError): {chain}")


class UnsafeExpressionError(ValueError):
    """Raised when a formula or assertion expression uses disallowed AST syntax or functions."""


_ALLOWED_FUNC_NAMES: Set[str] = {
    "sum",
    "min",
    "max",
    "round",
    "abs",
    "len",
    "col",
    "delta_pct",
    "coalesce",
}

_ALLOWED_BIN_OPS = (ast.Add, ast.Sub, ast.Mult, ast.Div)
_ALLOWED_UNARY_OPS = (ast.UAdd, ast.USub, ast.Not)
_ALLOWED_CMP_OPS = (ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE, ast.In, ast.NotIn)
_ALLOWED_BOOL_OPS = (ast.And, ast.Or)


def _parse_expr_ast(expr: str) -> ast.Expression:
    src = str(expr or "").strip()
    if not src:
        raise UnsafeExpressionError("公式表达式不能为空")
    try:
        tree = ast.parse(src, mode="eval")
    except SyntaxError as exc:
        raise UnsafeExpressionError(f"表达式语法错误: {src!r} ({exc})") from exc
    _validate_ast_node(tree)
    return tree


def _validate_ast_node(node: ast.AST) -> None:
    if isinstance(node, ast.Expression):
        _validate_ast_node(node.body)
        return
    if isinstance(node, ast.Constant):
        if not isinstance(node.value, (int, float, str, bool, type(None))):
            raise UnsafeExpressionError(f"不允许的常量类型: {type(node.value).__name__}")
        return
    if isinstance(node, ast.Name):
        if node.id.startswith("__") or node.id.endswith("__"):
            raise UnsafeExpressionError(f"禁止访问保留标识符: {node.id}")
        return
    if isinstance(node, (ast.List, ast.Tuple)):
        for elt in node.elts:
            _validate_ast_node(elt)
        return
    if isinstance(node, ast.BinOp):
        if not isinstance(node.op, _ALLOWED_BIN_OPS):
            raise UnsafeExpressionError(f"不允许的二元运算符: {type(node.op).__name__}")
        _validate_ast_node(node.left)
        _validate_ast_node(node.right)
        return
    if isinstance(node, ast.UnaryOp):
        if not isinstance(node.op, _ALLOWED_UNARY_OPS):
            raise UnsafeExpressionError(f"不允许的一元运算符: {type(node.op).__name__}")
        _validate_ast_node(node.operand)
        return
    if isinstance(node, ast.BoolOp):
        if not isinstance(node.op, _ALLOWED_BOOL_OPS):
            raise UnsafeExpressionError(f"不允许的布尔运算符: {type(node.op).__name__}")
        for v in node.values:
            _validate_ast_node(v)
        return
    if isinstance(node, ast.Compare):
        _validate_ast_node(node.left)
        for op in node.ops:
            if not isinstance(op, _ALLOWED_CMP_OPS):
                raise UnsafeExpressionError(f"不允许的比较运算符: {type(op).__name__}")
        for comp in node.comparators:
            _validate_ast_node(comp)
        return
    if isinstance(node, ast.IfExp):
        _validate_ast_node(node.test)
        _validate_ast_node(node.body)
        _validate_ast_node(node.orelse)
        return
    if isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name):
            raise UnsafeExpressionError("禁止属性调用或动态可调用对象")
        fn_name = node.func.id
        if fn_name not in _ALLOWED_FUNC_NAMES:
            raise UnsafeExpressionError(f"禁止调用白名单外的函数: {fn_name}")
        if node.keywords:
            raise UnsafeExpressionError(f"函数 {fn_name} 不允许关键字参数")
        for arg in node.args:
            if isinstance(arg, ast.Starred):
                raise UnsafeExpressionError("不允许星号解包参数")
            _validate_ast_node(arg)
        return
    raise UnsafeExpressionError(f"禁止使用 AST 节点类型: {type(node).__name__}")


def extract_ast_names(expr: str) -> List[str]:
    """Extract all referenced variable names (excluding whitelisted function names) from an expression."""
    tree = _parse_expr_ast(expr)
    names: List[str] = []
    seen: Set[str] = set()

    def _walk(node: ast.AST) -> None:
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id == "delta_pct" and node.args:
                first = node.args[0]
                if isinstance(first, ast.Constant) and isinstance(first.value, str) and first.value not in seen:
                    seen.add(first.value)
                    names.append(first.value)
            for arg in node.args:
                _walk(arg)
            return
        if isinstance(node, ast.Name):
            if node.id not in _ALLOWED_FUNC_NAMES and node.id not in seen:
                seen.add(node.id)
                names.append(node.id)
            return
        for child in ast.iter_child_nodes(node):
            _walk(child)

    _walk(tree)
    return names


def topological_order(formulas: Dict[str, Any]) -> List[str]:
    """Kahn topological sort over formula targets; raises CyclicFormulaError if a cycle exists."""
    targets: List[str] = list(formulas.keys())
    target_set: Set[str] = set(targets)
    deps_map: Dict[str, Set[str]] = {}
    dependents: Dict[str, List[str]] = {t: [] for t in targets}
    in_degree: Dict[str, int] = {t: 0 for t in targets}

    for target, spec in formulas.items():
        if isinstance(spec, dict):
            expr = str(spec.get("expr") or "")
        else:
            expr = str(getattr(spec, "expr", "") or "")
        names = extract_ast_names(expr) if expr else []
        f_deps = {n for n in names if n in target_set}
        deps_map[target] = f_deps
        if target in f_deps:
            raise CyclicFormulaError([target, target])
        in_degree[target] = len(f_deps)
        for d in sorted(f_deps):
            dependents[d].append(target)

    queue: List[str] = sorted(t for t in targets if in_degree[t] == 0)
    order: List[str] = []
    while queue:
        cur = queue.pop(0)
        order.append(cur)
        for nxt in sorted(dependents.get(cur, [])):
            in_degree[nxt] -= 1
            if in_degree[nxt] == 0:
                queue.append(nxt)
                queue.sort()

    if len(order) < len(targets):
        remaining = [t for t in targets if t not in set(order)]
        cycle = _find_cycle_path(remaining, deps_map)
        raise CyclicFormulaError(cycle)
    return order


def _find_cycle_path(nodes: Sequence[str], deps_map: Dict[str, Set[str]]) -> List[str]:
    node_set = set(nodes)
    visited: Set[str] = set()
    stack: List[str] = []
    on_stack: Dict[str, int] = {}

    def _dfs(u: str) -> Optional[List[str]]:
        visited.add(u)
        on_stack[u] = len(stack)
        stack.append(u)
        for v in sorted(deps_map.get(u, set())):
            if v not in node_set:
                continue
            if v in on_stack:
                return stack[on_stack[v] :] + [v]
            if v not in visited:
                found = _dfs(v)
                if found:
                    return found
        stack.pop()
        on_stack.pop(u, None)
        return None

    for n in sorted(nodes):
        if n not in visited:
            found = _dfs(n)
            if found:
                return found
    return list(nodes) + ([nodes[0]] if nodes else [])


def _to_decimal(val: Any) -> Optional[Decimal]:
    """Convert numeric scalars to Decimal without coercing bools or invalid values."""
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, Decimal):
        return val if val.is_finite() else None
    if isinstance(val, int):
        return Decimal(val)
    if isinstance(val, float):
        if not math.isfinite(val):
            return None
        return Decimal(str(val))
    if isinstance(val, str):
        s = val.strip().replace(",", "").replace("，", "")
        if not s:
            return None
        try:
            d = Decimal(s)
            return d if d.is_finite() else None
        except InvalidOperation:
            return None
    return None


def _round_decimal(val: Decimal, ndigits: int = 2) -> Decimal:
    q = Decimal(1) if ndigits <= 0 else Decimal(10) ** (-int(ndigits))
    return val.quantize(q, rounding=ROUND_HALF_UP)


def _decimal_to_py(val: Any, precision: int = 2) -> Any:
    if val is None or isinstance(val, (bool, str)):
        return val
    if isinstance(val, Decimal):
        if not val.is_finite():
            return None
        rounded = _round_decimal(val, precision)
        if rounded == rounded.to_integral_value():
            return int(rounded)
        return float(rounded)
    if isinstance(val, (int, float)):
        d = _to_decimal(val)
        return _decimal_to_py(d, precision=precision) if d is not None else None
    return val


class _SafeASTEvaluator:
    """Whitelisted AST evaluator with Decimal precision and strict MISSING propagation."""

    def __init__(
        self,
        env: Dict[str, Any],
        tables: Optional[Dict[str, List[Dict[str, Any]]]] = None,
        baseline_env: Optional[Dict[str, Any]] = None,
    ):
        self.env = env
        self.tables = tables or {}
        self.baseline_env = baseline_env or {}

    def eval_expr(self, expr: str) -> Any:
        tree = _parse_expr_ast(expr)
        return self._eval(tree.body)

    def _eval(self, node: ast.AST) -> Any:
        if isinstance(node, ast.Constant):
            v = node.value
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                return _to_decimal(v)
            return v

        if isinstance(node, ast.Name):
            return self.env.get(node.id, None)

        if isinstance(node, (ast.List, ast.Tuple)):
            return [self._eval(e) for e in node.elts]

        if isinstance(node, ast.UnaryOp):
            operand = self._eval(node.operand)
            if isinstance(node.op, ast.Not):
                return None if operand is None else (not bool(operand))
            d = _to_decimal(operand)
            if d is None:
                return None
            if isinstance(node.op, ast.UAdd):
                return +d
            if isinstance(node.op, ast.USub):
                return -d
            raise UnsafeExpressionError(f"Unsupported unary op: {type(node.op).__name__}")

        if isinstance(node, ast.BinOp):
            lv = self._eval(node.left)
            rv = self._eval(node.right)
            ld = _to_decimal(lv)
            rd = _to_decimal(rv)
            if ld is None or rd is None:
                return None
            if isinstance(node.op, ast.Add):
                return ld + rd
            if isinstance(node.op, ast.Sub):
                return ld - rd
            if isinstance(node.op, ast.Mult):
                return ld * rd
            if isinstance(node.op, ast.Div):
                if rd == 0:
                    return None
                return ld / rd
            raise UnsafeExpressionError(f"Unsupported binary op: {type(node.op).__name__}")

        if isinstance(node, ast.BoolOp):
            vals = [self._eval(v) for v in node.values]
            if isinstance(node.op, ast.And):
                if any(v is False for v in vals):
                    return False
                if any(v is None for v in vals):
                    return None
                return all(bool(v) for v in vals)
            if isinstance(node.op, ast.Or):
                if any(v is True for v in vals):
                    return True
                if any(v is None for v in vals):
                    return None
                return any(bool(v) for v in vals)
            raise UnsafeExpressionError(f"Unsupported bool op: {type(node.op).__name__}")

        if isinstance(node, ast.Compare):
            left = self._eval(node.left)
            for op, comp_node in zip(node.ops, node.comparators):
                right = self._eval(comp_node)
                res = self._apply_compare(op, left, right)
                if res is None:
                    return None
                if not res:
                    return False
                left = right
            return True

        if isinstance(node, ast.IfExp):
            cond = self._eval(node.test)
            if cond is None:
                return None
            return self._eval(node.body) if bool(cond) else self._eval(node.orelse)

        if isinstance(node, ast.Call):
            assert isinstance(node.func, ast.Name)
            fn = node.func.id
            args = [self._eval(a) for a in node.args]
            return self._apply_call(fn, args)

        raise UnsafeExpressionError(f"Unsupported AST node: {type(node).__name__}")

    def _apply_compare(self, op: ast.cmpop, left: Any, right: Any) -> Optional[bool]:
        if isinstance(op, (ast.In, ast.NotIn)):
            if left is None or right is None:
                return None
            if not isinstance(right, (list, tuple, set, str)):
                return None
            if isinstance(right, str):
                hit = str(left) in right
            else:
                ld = _to_decimal(left)
                hit = False
                for item in right:
                    id_ = _to_decimal(item)
                    if ld is not None and id_ is not None:
                        if ld == id_:
                            hit = True
                            break
                    elif left == item:
                        hit = True
                        break
            return hit if isinstance(op, ast.In) else (not hit)

        if left is None or right is None:
            return None

        ld = _to_decimal(left)
        rd = _to_decimal(right)
        a: Any
        b: Any
        if ld is not None and rd is not None:
            a, b = ld, rd
        elif isinstance(left, bool) or isinstance(right, bool):
            if isinstance(op, ast.Eq):
                return bool(left) == bool(right)
            if isinstance(op, ast.NotEq):
                return bool(left) != bool(right)
            return None
        elif isinstance(left, str) or isinstance(right, str):
            a, b = str(left).strip(), str(right).strip()
        else:
            a, b = left, right

        if isinstance(op, ast.Eq):
            return a == b
        if isinstance(op, ast.NotEq):
            return a != b
        if isinstance(op, ast.Lt):
            return a < b
        if isinstance(op, ast.LtE):
            return a <= b
        if isinstance(op, ast.Gt):
            return a > b
        if isinstance(op, ast.GtE):
            return a >= b
        return None

    def _apply_call(self, fn: str, args: List[Any]) -> Any:
        if fn == "coalesce":
            for a in args:
                if a is not None:
                    return a
            return None

        if fn == "col":
            if len(args) != 2 or not isinstance(args[0], str) or not isinstance(args[1], str):
                return None
            rows = self.tables.get(args[0]) or []
            col_name = args[1]
            out: List[Decimal] = []
            for r in rows:
                if isinstance(r, dict) and not r.get("is_subtotal"):
                    row_data = r.get("row") if isinstance(r.get("row"), dict) else r
                    dv = _to_decimal(row_data.get(col_name))
                    if dv is not None:
                        out.append(dv)
            return out

        if fn == "delta_pct":
            if len(args) != 1 or not isinstance(args[0], str):
                return None
            key = args[0]
            cur = _to_decimal(self.env.get(key))
            base = _to_decimal(self.baseline_env.get(key))
            if cur is None or base is None or base == 0:
                return None
            return (cur - base) / base

        if fn == "len":
            if len(args) != 1 or args[0] is None:
                return None
            if isinstance(args[0], (list, tuple, str, dict)):
                return Decimal(len(args[0]))
            return None

        if fn == "abs":
            if len(args) != 1:
                return None
            d = _to_decimal(args[0])
            return abs(d) if d is not None else None

        if fn == "round":
            if not (1 <= len(args) <= 2):
                return None
            d = _to_decimal(args[0])
            if d is None:
                return None
            nd = 2
            if len(args) == 2:
                nd_dec = _to_decimal(args[1])
                if nd_dec is None:
                    return None
                nd = int(nd_dec)
            return _round_decimal(d, nd)

        if fn in {"sum", "min", "max"}:
            flat: List[Any] = []
            if len(args) == 1 and isinstance(args[0], (list, tuple)):
                flat = list(args[0])
            else:
                for a in args:
                    if isinstance(a, (list, tuple)):
                        flat.extend(a)
                    else:
                        flat.append(a)
            if not flat:
                return Decimal(0) if fn == "sum" else None
            decs: List[Decimal] = []
            for item in flat:
                d = _to_decimal(item)
                if d is None:
                    return None
                decs.append(d)
            if fn == "sum":
                total = Decimal(0)
                for d in decs:
                    total += d
                return total
            if fn == "min":
                return min(decs)
            return max(decs)

        raise UnsafeExpressionError(f"Unknown function: {fn}")


@dataclass
class EvalResult:
    pack_id: str
    values: Dict[str, Any] = field(default_factory=dict)
    derived_values: Dict[str, Any] = field(default_factory=dict)
    assertions: List[Dict[str, Any]] = field(default_factory=list)
    formula_traces: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    topo_order: List[str] = field(default_factory=list)
    eval_time_ms: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "pack_id": self.pack_id,
            "values": dict(self.values),
            "derived_values": dict(self.derived_values),
            "assertions": list(self.assertions),
            "formula_traces": dict(self.formula_traces),
            "topo_order": list(self.topo_order),
            "eval_time_ms": self.eval_time_ms,
        }


def _coerce_scalar_for_env(val: Any, value_type: str = "number") -> Any:
    if val is None:
        return None
    if isinstance(val, bool):
        return val if value_type == "boolean" else None
    if value_type == "boolean":
        if isinstance(val, str):
            low = val.strip().lower()
            if low in {"true", "1", "yes", "是"}:
                return True
            if low in {"false", "0", "no", "否"}:
                return False
            return None
        return bool(val)
    if value_type in {"text", "enum"}:
        s = str(val).strip()
        return s if s else None
    # Numeric or int
    d = _to_decimal(val)
    if d is not None:
        return d
    # Preserve non-numeric string (for enum/text assertions on untyped keys)
    if isinstance(val, str):
        s = val.strip()
        return s if s else None
    return None


def evaluate(
    pack: Union["NormalizedPack", str],
    scalars: Dict[str, Any],
    tables: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    baseline_scalars: Optional[Dict[str, Any]] = None,
    overrides: Optional[Dict[str, Any]] = None,
) -> EvalResult:
    """Evaluate all pack formulas (in Kahn topo order) and assertions strictly in memory using Decimal."""
    t0 = time.perf_counter()
    if isinstance(pack, str):
        from . import pack_registry

        pack_obj = pack_registry.get_pack(pack)
    else:
        pack_obj = pack

    precision = int(getattr(pack_obj, "precision", 2) or 2)
    scalar_specs = getattr(pack_obj, "scalars", {}) or {}
    formulas = getattr(pack_obj, "formulas", {}) or {}
    assertions = getattr(pack_obj, "assertions", {}) or {}
    order = list(getattr(pack_obj, "topo_order", None) or topological_order(formulas))

    merged_raw: Dict[str, Any] = {}
    # Seed explicit scalar defaults first (e.g. reserve_rate=0.05 in thin plugins)
    for sk, spec in scalar_specs.items():
        if getattr(spec, "default", None) is not None:
            merged_raw[sk] = spec.default

    # Overlay live scalar inputs
    for sk, sv in (scalars or {}).items():
        if isinstance(sv, dict) and "value" in sv:
            if sv.get("status") in {"missing", "waived"} and sv.get("value") is None:
                merged_raw[sk] = None
            else:
                merged_raw[sk] = sv.get("value")
        else:
            merged_raw[sk] = sv

    # Overlay explicit overrides
    for sk, sv in (overrides or {}).items():
        merged_raw[sk] = sv

    env: Dict[str, Any] = {}
    for sk, raw_v in merged_raw.items():
        vtype = scalar_specs[sk].value_type if sk in scalar_specs else ("boolean" if isinstance(raw_v, bool) else "number")
        env[sk] = _coerce_scalar_for_env(raw_v, value_type=vtype)

    base_env: Dict[str, Any] = {}
    for sk, raw_v in (baseline_scalars or {}).items():
        val = raw_v.get("value") if isinstance(raw_v, dict) and "value" in raw_v else raw_v
        vtype = scalar_specs[sk].value_type if sk in scalar_specs else "number"
        base_env[sk] = _coerce_scalar_for_env(val, value_type=vtype)

    evaluator = _SafeASTEvaluator(env=env, tables=tables or {}, baseline_env=base_env)

    derived_py: Dict[str, Any] = {}
    traces: Dict[str, Dict[str, Any]] = {}
    for target in order:
        f_spec = formulas.get(target)
        if f_spec is None:
            continue
        expr = f_spec.expr if hasattr(f_spec, "expr") else str(f_spec.get("expr") or "")
        f_prec = int(getattr(f_spec, "precision", precision) or precision)
        deps = list(getattr(f_spec, "depends_on", None) or extract_ast_names(expr))
        dep_vals = {d: _decimal_to_py(env.get(d), precision=precision) for d in deps}
        raw_res = evaluator.eval_expr(expr)
        if isinstance(raw_res, Decimal):
            raw_res = _round_decimal(raw_res, f_prec)
        env[target] = raw_res
        py_res = _decimal_to_py(raw_res, precision=f_prec)
        derived_py[target] = py_res
        traces[target] = {
            "target": target,
            "expr": expr,
            "inputs": dep_vals,
            "result": py_res,
            "unit": str(getattr(f_spec, "unit", "") or ""),
            "std_refs": list(getattr(f_spec, "std_refs", []) or []),
        }

    eval_assertions: List[Dict[str, Any]] = []
    for aid, a_spec in assertions.items():
        expr = a_spec.expr if hasattr(a_spec, "expr") else str(a_spec.get("expr") or "")
        watched = list(getattr(a_spec, "watched_keys", None) or extract_ast_names(expr))
        res_val = evaluator.eval_expr(expr)
        passed: Optional[bool] = None if res_val is None else bool(res_val)
        watched_vals = {k: _decimal_to_py(env.get(k), precision=precision) for k in watched}
        eval_assertions.append(
            {
                "id": aid,
                "assertion_id": aid,
                "label": str(getattr(a_spec, "label", "") or aid),
                "expr": expr,
                "severity": str(getattr(a_spec, "severity", "error") or "error"),
                "std_ref": str(getattr(a_spec, "std_ref", "") or ""),
                "passed": passed,
                "message": str(getattr(a_spec, "message", "") or ""),
                "watched_keys": watched,
                "values": watched_vals,
            }
        )

    out_values: Dict[str, Any] = {k: _decimal_to_py(v, precision=precision) for k, v in env.items()}
    elapsed = round((time.perf_counter() - t0) * 1000.0, 2)
    return EvalResult(
        pack_id=str(getattr(pack_obj, "pack_id", "edu-school")),
        values=out_values,
        derived_values=derived_py,
        assertions=eval_assertions,
        formula_traces=traces,
        topo_order=order,
        eval_time_ms=elapsed,
    )


def _strip_html_plain(html_str: str) -> str:
    txt = re.sub(r"<[^>]+>", "", html_str or "")
    return html_lib.unescape(re.sub(r"\s+", " ", txt)).strip()


def _detect_affected_tables(changed_keys: Set[str], changed_table_names: Set[str]) -> List[str]:
    out: List[str] = list(sorted(changed_table_names))
    if not changed_keys:
        return out
    t1_keys = {
        "class_count", "students_per_class", "total_students", "staff_count",
        "bed_count", "outpatient_daily", "area_per_bed", "site_area_mu",
        "site_area", "above_ground_area", "underground_area", "total_area",
        "far", "land_per_student", "area_per_student", "civil_defense_area",
        "admin_land_ratio_pct", "investment_intensity", "researcher_count",
        "area_per_researcher", "building_height", "duration_months",
    }
    t2_keys = {
        "above_ground_area", "underground_area", "total_area", "civil_defense_area",
        "factory_area", "rd_office_area", "support_area", "leasable_area",
        "class_count", "bed_count", "researcher_count",
    }
    t3_keys = {
        "eng_cost", "medical_equip_cost", "infra_cost", "other_cost",
        "contingency_cost", "reserve_cost", "reserve_rate", "total_investment",
        "total_inv", "renewable_energy_cost", "renewable_subsidy",
    }
    t4_keys = {
        "total_investment", "total_inv", "special_bond_amount", "bond_interest_rate_pct",
        "bond_term_years", "renewable_subsidy", "duration_months",
    }
    t5_keys = {
        "total_investment", "total_inv", "annual_medical_revenue", "annual_rent_revenue",
        "annual_service_revenue", "annual_operating_cost", "occupancy_rate_pct",
        "dscr", "special_bond_amount",
    }
    for tid, kset in (("T1", t1_keys), ("T2", t2_keys), ("T3", t3_keys), ("T4", t4_keys), ("T5", t5_keys)):
        if changed_keys & kset and tid not in out:
            out.append(tid)
    return out


def _normalize_patch(patch: Optional[Dict[str, Any]]) -> Tuple[Dict[str, Any], Dict[str, List[Dict[str, Any]]]]:
    if not isinstance(patch, dict):
        return {}, {}
    if "scalars" in patch or "tables" in patch:
        scalars_patch = dict(patch.get("scalars") or {}) if isinstance(patch.get("scalars"), dict) else {}
        tables_patch = dict(patch.get("tables") or {}) if isinstance(patch.get("tables"), dict) else {}
        return scalars_patch, tables_patch
    return dict(patch), {}


def _load_project_tables(db: WorkbenchDB, project_id: str) -> Dict[str, List[Dict[str, Any]]]:
    rows = db.list_semantic_table_rows(project_id)
    grouped: Dict[str, List[Dict[str, Any]]] = {}
    for r in rows:
        grouped.setdefault(str(r["table_name"]), []).append(r)
    return grouped


def _merge_pack_extension_metrics(
    pack_id: str,
    slots_map: Dict[str, Dict[str, Any]],
    eval_res: EvalResult,
    bj1309_adopted: bool,
) -> Dict[str, Any]:
    """Blend pack-specific financial/legacy derived outputs (e.g. DSCR, 9-year class split) without breaking DAG."""
    merged = dict(eval_res.values)
    if pack_id in {"edu-school", "hospital", "industrial-park"}:
        from . import calc as calc_mod

        legacy_derived = calc_mod.compute_pack_derived(slots_map, pack_id=pack_id, bj1309_adopted=bj1309_adopted)
        for k, v in legacy_derived.items():
            if k not in eval_res.derived_values or (k in {"total_students", "renewable_subsidy", "dscr"} and v is not None):
                merged[k] = format_slot_value(v) if v is not None else None
    return merged


def _build_sim_slots_map(
    base_slots_map: Dict[str, Dict[str, Any]],
    scalars_patch: Dict[str, Any],
    pack: "NormalizedPack",
) -> Dict[str, Dict[str, Any]]:
    sim = copy.deepcopy(base_slots_map)
    for k, v in scalars_patch.items():
        is_empty = v is None or (isinstance(v, str) and v.strip() == "")
        clean_v = None if is_empty else (v.strip() if isinstance(v, str) else v)
        if k in sim:
            sim[k]["value"] = clean_v
            sim[k]["status"] = "missing" if is_empty else "confirmed"
            sim[k]["owner"] = "human"
        else:
            spec = pack.scalars.get(k)
            sim[k] = {
                "slot_key": k,
                "group_name": spec.group_name if spec else "扩展参数",
                "label": spec.label if spec else k,
                "value": clean_v,
                "unit": spec.unit if spec else "",
                "status": "missing" if is_empty else "confirmed",
                "owner": "human",
                "locked": False,
                "source_file": "人工调整",
                "source_page": "",
                "source_quote": "",
                "formula": spec.formula if spec else "",
                "value_type": spec.value_type if spec else ("boolean" if isinstance(clean_v, bool) else "number"),
                "version": 1,
            }
    return sim


def simulate_change(
    db: WorkbenchDB,
    project_id: str,
    patch: Dict[str, Any],
    scenario_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Pure in-memory impact & assertion simulation (<30ms, ZERO DB writes)."""
    t0 = time.perf_counter()
    from . import calc as calc_mod
    from . import pack_registry

    proj = db.get_project(project_id)
    if not proj:
        raise KeyError(f"Project not found: {project_id}")
    pack_id = str(proj.get("pack_id") or "edu-school")
    pack = pack_registry.get_pack(pack_id, config=db.config)

    slots_list = db.list_slots(project_id)
    before_slots_map = {s["slot_key"]: s for s in slots_list}
    scalars_patch, tables_patch = _normalize_patch(patch)

    # Optional scenario overrides merged before patch
    if scenario_id:
        sch = db.get_scheme(project_id, scenario_id)
        if sch and isinstance(sch.get("overrides"), dict):
            combined = dict(sch["overrides"])
            combined.update(scalars_patch)
            scalars_patch = combined

    before_tables = _load_project_tables(db, project_id)
    after_tables = copy.deepcopy(before_tables)
    changed_table_names: Set[str] = set()
    for tname, trows in tables_patch.items():
        if isinstance(trows, list):
            after_tables[tname] = trows
            changed_table_names.add(str(tname))

    bj1309_adopted = calc_mod._is_bj1309_adopted(db, project_id) if pack_id == "edu-school" else False
    before_eval = evaluate(pack, before_slots_map, tables=before_tables)
    before_vals = _merge_pack_extension_metrics(pack_id, before_slots_map, before_eval, bj1309_adopted)

    after_slots_map = _build_sim_slots_map(before_slots_map, scalars_patch, pack)
    # Seed extension metrics (e.g. dscr) before evaluating assertions so assertions on dscr/total_students see fresh values
    if pack_id in {"edu-school", "hospital", "industrial-park"}:
        ext_after = calc_mod.compute_pack_derived(after_slots_map, pack_id=pack_id, bj1309_adopted=bj1309_adopted)
        for ek, ev in ext_after.items():
            if ek not in pack.formulas and ev is not None:
                after_slots_map.setdefault(ek, {"slot_key": ek, "label": ek, "unit": "", "status": "derived"})
                after_slots_map[ek]["value"] = format_slot_value(ev)
                after_slots_map[ek]["status"] = "derived"
        # Also refresh before_eval assertions with legacy metrics (e.g. dscr)
        ext_before = calc_mod.compute_pack_derived(before_slots_map, pack_id=pack_id, bj1309_adopted=bj1309_adopted)
        before_with_ext = copy.deepcopy(before_slots_map)
        for ek, ev in ext_before.items():
            if ek not in pack.formulas and ev is not None:
                before_with_ext.setdefault(ek, {"slot_key": ek, "label": ek, "unit": "", "status": "derived"})
                before_with_ext[ek]["value"] = format_slot_value(ev)
                before_with_ext[ek]["status"] = "derived"
        before_eval = evaluate(pack, before_with_ext, tables=before_tables)
        before_vals = _merge_pack_extension_metrics(pack_id, before_with_ext, before_eval, bj1309_adopted)

    after_eval = evaluate(pack, after_slots_map, tables=after_tables, baseline_scalars=before_vals)
    after_vals = _merge_pack_extension_metrics(pack_id, after_slots_map, after_eval, bj1309_adopted)

    # 1. changed_scalars
    changed_scalars: List[Dict[str, Any]] = []
    changed_keys: Set[str] = set()
    changed_map: Dict[str, Tuple[Any, Any]] = {}
    all_keys = list(dict.fromkeys(list(scalars_patch.keys()) + list(after_vals.keys()) + list(before_vals.keys())))
    for k in all_keys:
        ov = before_vals.get(k)
        nv = after_vals.get(k)
        if ov == nv:
            continue
        # Compare numerically if both are numbers
        od = _to_decimal(ov)
        nd = _to_decimal(nv)
        if od is not None and nd is not None and od == nd:
            continue
        changed_keys.add(k)
        changed_map[k] = (ov, nv)
        delta_py: Optional[float] = None
        delta_pct_py: Optional[float] = None
        if od is not None and nd is not None:
            diff_d = _round_decimal(nd - od, 2)
            delta_py = float(diff_d)
            if od != 0:
                delta_pct_py = float(_round_decimal(((nd - od) / od) * Decimal(100), 2))
        s_meta = after_slots_map.get(k) or before_slots_map.get(k) or {}
        spec = pack.scalars.get(k)
        changed_scalars.append(
            {
                "key": k,
                "label": str(s_meta.get("label") or (spec.label if spec else k)),
                "unit": str(s_meta.get("unit") or (spec.unit if spec else "")),
                "old": ov,
                "new": nv,
                "delta": delta_py,
                "delta_pct": delta_pct_py,
                "is_derived": k in pack.formulas or bool(s_meta.get("formula")),
            }
        )

    # 2. changed_tables
    changed_tables = _detect_affected_tables(changed_keys, changed_table_names)

    # 3. flipped_assertions (True->False, None->False, False->True)
    before_assert_map = {a["assertion_id"]: a for a in before_eval.assertions}
    # Also incorporate persisted assertion_states if available
    for ps in db.list_assertion_states(project_id):
        aid = str(ps.get("assertion_id") or "")
        if aid and aid in before_assert_map and before_assert_map[aid]["passed"] is None and ps.get("passed") is not None:
            before_assert_map[aid] = {**before_assert_map[aid], "passed": bool(ps["passed"])}

    flipped_assertions: List[Dict[str, Any]] = []
    failed_assertion_ids: Set[str] = set()
    failed_assertion_keys: Set[str] = set()
    failed_assertions_by_id: Dict[str, Dict[str, Any]] = {}
    for after_a in after_eval.assertions:
        aid = after_a["assertion_id"]
        old_passed = before_assert_map.get(aid, {}).get("passed")
        new_passed = after_a["passed"]
        if new_passed is False:
            failed_assertion_ids.add(aid)
            failed_assertion_keys.update(after_a.get("watched_keys") or [])
            failed_assertions_by_id[aid] = after_a
        flipped_to_fail = (new_passed is False) and (old_passed is not False)
        recovered = (old_passed is False) and (new_passed is True)
        if flipped_to_fail or recovered or (new_passed is False and (set(after_a.get("watched_keys") or []) & changed_keys)):
            flipped_assertions.append(
                {
                    "id": aid,
                    "assertion_id": aid,
                    "label": after_a["label"],
                    "expr": after_a["expr"],
                    "old": old_passed,
                    "new": new_passed,
                    "flipped_to_fail": bool(new_passed is False),
                    "recovered": recovered,
                    "severity": after_a["severity"],
                    "std_ref": after_a["std_ref"],
                    "message": after_a["message"],
                    "watched_keys": after_a["watched_keys"],
                    "values": after_a["values"],
                }
            )

    # 4. invalidated_claims & locked_block_suggestions
    all_blocks = db.get_all_blocks(project_id)
    blocks_by_id = {b["id"]: b for b in all_blocks}
    bindings = db.list_claim_bindings(project_id)
    bindings_by_block: Dict[str, List[Dict[str, Any]]] = {}
    for cb in bindings:
        bindings_by_block.setdefault(str(cb["block_id"]), []).append(cb)

    # Build fresh after_slots_for_chips for accurate suggestion preview
    after_slots_for_chips = copy.deepcopy(after_slots_map)
    for k, nv in after_vals.items():
        if k in after_slots_for_chips:
            after_slots_for_chips[k]["value"] = nv
            if nv is not None and after_slots_for_chips[k].get("status") == "missing":
                after_slots_for_chips[k]["status"] = "derived" if k in pack.formulas else "confirmed"

    invalidated_claims: List[Dict[str, Any]] = []
    invalidated_block_ids: Set[str] = set()
    locked_block_suggestions: List[Dict[str, Any]] = []

    large_drift_keys: Set[str] = {
        cs["key"]
        for cs in changed_scalars
        if cs.get("delta_pct") is not None and abs(float(cs["delta_pct"])) >= 5.0
    }

    for blk in all_blocks:
        bid = blk["id"]
        referenced = set(blk.get("slot_keys") or [])
        referenced.update(
            calc_mod.SLOT_ALIASES.get(k, k)
            for k in re.findall(r'data-slot-key=["\']([a-zA-Z0-9_]+)["\']', blk.get("html_content") or "")
        )
        b_bindings = bindings_by_block.get(bid) or []
        hit_assertions: List[Dict[str, Any]] = []
        hit_reasons: List[str] = []

        # Explicit claim_bindings check
        for cb in b_bindings:
            cb_aids = set(cb.get("assertion_ids") or [])
            cb_wkeys = set(cb.get("watched_keys") or [])
            for aid in sorted(cb_aids & failed_assertion_ids):
                a_obj = failed_assertions_by_id[aid]
                if a_obj not in hit_assertions:
                    hit_assertions.append(a_obj)
                hit_reasons.append(f"绑定强条「{a_obj['label']}」翻红：{a_obj['message']}")
            if not hit_assertions and (cb_wkeys & large_drift_keys):
                drifted = sorted(cb_wkeys & large_drift_keys)
                hit_reasons.append(f"核心论证参数漂移超 5%（{', '.join(drifted)}）")

        # Implicit binding check: ready blocks directly referencing a failed assertion's watched_keys
        if not hit_assertions and blk.get("stage") == "ready" and failed_assertion_ids:
            for aid in sorted(failed_assertion_ids):
                a_obj = failed_assertions_by_id[aid]
                a_keys = set(a_obj.get("watched_keys") or [])
                if a_keys and (referenced & a_keys):
                    hit_assertions.append(a_obj)
                    hit_reasons.append(f"段落引用指标触发强条「{a_obj['label']}」翻红：{a_obj['message']}")

        if hit_reasons:
            invalidated_block_ids.add(bid)
            invalidated_claims.append(
                {
                    "block_id": bid,
                    "chapter_id": blk["chapter_id"],
                    "title": blk["title"],
                    "locked": bool(blk.get("locked")),
                    "reason": "；".join(dict.fromkeys(hit_reasons)),
                    "assertions": [
                        {
                            "id": a["assertion_id"],
                            "label": a["label"],
                            "std_ref": a["std_ref"],
                            "severity": a["severity"],
                            "message": a["message"],
                            "values": a["values"],
                        }
                        for a in hit_assertions
                    ],
                    "watched_keys": sorted(
                        (referenced & (changed_keys | failed_assertion_keys))
                        or (failed_assertion_keys & set().union(*(set(cb.get("watched_keys") or []) for cb in b_bindings)))
                    ),
                }
            )

        # Locked block non-destructive suggestion preview
        if blk.get("locked") and (referenced & changed_keys):
            new_html, chip_changed = calc_mod.render_slot_chips_in_html(
                blk.get("html_content") or "", after_slots_for_chips
            )
            touched = sorted((referenced & changed_keys) | set(chip_changed))
            if touched:
                locked_block_suggestions.append(
                    {
                        "block_id": bid,
                        "chapter_id": blk["chapter_id"],
                        "title": blk["title"],
                        "changed_keys": touched,
                        "old_excerpt": _strip_html_plain(blk.get("html_content") or "")[:200],
                        "new_excerpt": _strip_html_plain(new_html)[:200],
                        "proposed_html": new_html,
                    }
                )

    # 5. triggered_interfaces preview
    triggered_interfaces: List[Dict[str, Any]] = []
    if "hvac_load_kw" in changed_map:
        ov, nv = changed_map["hvac_load_kw"]
        if nv is not None:
            triggered_interfaces.append(
                {
                    "from_discipline": "暖通专业",
                    "to_discipline": "电气专业",
                    "to_chapter": "ch05",
                    "param_key": "hvac_load_kw",
                    "old_val": f"{ov} kW" if ov is not None else "待补",
                    "new_val": f"{nv} kW",
                    "impact_note": f"暖通负荷由 {ov} kW 变更至 {nv} kW，需电气专业复核变压器容量并签认。",
                }
            )
    if "civil_defense_area" in changed_map:
        ov, nv = changed_map["civil_defense_area"]
        if nv is not None and ov is not None:
            triggered_interfaces.append(
                {
                    "from_discipline": "建筑专业",
                    "to_discipline": "人防/结构专业",
                    "to_chapter": "ch05",
                    "param_key": "civil_defense_area",
                    "old_val": f"{ov} m²",
                    "new_val": f"{nv} m²",
                    "impact_note": f"配建人防面积由 {ov} m² 变更至 {nv} m²，需结构/人防专业复核人防分区。",
                }
            )

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    silent_ok = (
        len(flipped_assertions) == 0
        and len(invalidated_claims) == 0
        and len(locked_block_suggestions) == 0
        and len(changed_scalars) <= 2
    )
    blast_radius = {
        "changed_scalars": changed_scalars,
        "changed_tables": changed_tables,
        "flipped_assertions": flipped_assertions,
        "invalidated_claims": invalidated_claims,
        "locked_block_suggestions": locked_block_suggestions,
        "triggered_interfaces": triggered_interfaces,
        "silent_ok": silent_ok,
        "eval_time_ms": elapsed_ms,
    }
    return {
        "eval_result": after_eval.to_dict(),
        "blast_radius": blast_radius,
    }


def commit_change(
    db: WorkbenchDB,
    project_id: str,
    patch: Dict[str, Any],
    *,
    base_versions: Optional[Dict[str, int]] = None,
    actor: str = "human",
    reason: str = "",
) -> Dict[str, Any]:
    """Verify base_versions (409 on conflict), snapshot, commit slots/tables/assertions/claim_invalidated atomically."""
    from . import calc as calc_mod
    from . import pack_registry

    proj = db.get_project(project_id)
    if not proj:
        raise KeyError(f"Project not found: {project_id}")
    pack_id = str(proj.get("pack_id") or "edu-school")
    pack = pack_registry.get_pack(pack_id, config=db.config)

    scalars_patch, tables_patch = _normalize_patch(patch)

    # 1. Optimistic lock check on all supplied base_versions BEFORE mutating anything
    if base_versions:
        for sk, expected_ver in base_versions.items():
            if expected_ver is None:
                continue
            cur = db.get_slot(project_id, str(sk))
            if cur is not None:
                cur_ver = int(cur.get("version") or 1)
                if cur_ver != int(expected_ver):
                    raise VersionConflictError("slot", str(sk), int(expected_ver), cur_ver, cur)

    # 2. Pre-simulate to obtain complete BlastRadiusReport & assertions
    sim = simulate_change(db, project_id, patch)
    blast = sim["blast_radius"]
    eval_res_dict = sim["eval_result"]

    # 3. Automatic rollback snapshot prior to mutation
    snap_label = reason.strip() or (
        f"参数联动提交（{', '.join(list(scalars_patch.keys())[:3])}）" if scalars_patch else "计算图联动提交"
    )
    snap = db.create_snapshot(project_id, label=snap_label, trigger_type="dag_commit")
    snapshot_id = snap["id"]

    # 4. Persist scalar updates + semantic table rows
    updated_slots: List[Dict[str, Any]] = []
    explicit_changed: Dict[str, Tuple[Any, Any]] = {}
    for sk, raw_v in scalars_patch.items():
        cur = db.get_slot(project_id, sk)
        old_val = cur["value"] if cur else None
        is_empty = raw_v is None or (isinstance(raw_v, str) and raw_v.strip() == "")
        clean_val = None if is_empty else (raw_v.strip() if isinstance(raw_v, str) else raw_v)
        spec = pack.scalars.get(sk)
        upd_kwargs: Dict[str, Any] = {
            "value": clean_val,
            "status": "missing" if is_empty else "confirmed",
            "owner": actor or "human",
            "source_file": reason.strip() or "计算图联动提交",
            "_touch": False,
        }
        if cur is None and spec is not None:
            upd_kwargs["label"] = spec.label
            upd_kwargs["unit"] = spec.unit
            upd_kwargs["group_name"] = spec.group_name
            upd_kwargs["value_type"] = spec.value_type
        if base_versions and sk in base_versions and base_versions[sk] is not None:
            upd_kwargs["base_version"] = int(base_versions[sk])
        saved_slot = db.upsert_slot(project_id, sk, **upd_kwargs)
        updated_slots.append(saved_slot)
        explicit_changed[sk] = (old_val, clean_val)

    for tname, trows in tables_patch.items():
        if isinstance(trows, list):
            db.upsert_semantic_table_rows(project_id, str(tname), trows)

    # 5. Run full deterministic recalculation (which updates derived slots, refreshes unlocked chips, creates locked suggestions & interfaces)
    recalc = calc_mod.recalc_project(
        db,
        project_id,
        explicit_changed=explicit_changed,
        create_suggestions_for_locked=True,
    )

    # 6. Persist assertion_states
    persisted_assertions = db.upsert_assertion_states(project_id, eval_res_dict.get("assertions") or [])

    # 7. Persist claim_bindings & document_blocks.claim_status for invalidated claims (and auto-recover previously invalidated blocks if all assertions now pass)
    inv_by_bid = {ic["block_id"]: ic for ic in blast.get("invalidated_claims") or []}
    failed_aids = {
        a["assertion_id"] for a in (eval_res_dict.get("assertions") or []) if a.get("passed") is False
    }
    now = utc_now()
    for bid, ic in inv_by_bid.items():
        aids = [a["id"] for a in ic.get("assertions") or []]
        wkeys = list(ic.get("watched_keys") or [])
        db.upsert_claim_binding(
            project_id,
            {
                "id": f"cb_{bid}",
                "block_id": bid,
                "chapter_id": ic["chapter_id"],
                "assertion_ids": aids,
                "watched_keys": wkeys,
                "status": "claim_invalidated",
                "last_eval": {
                    "reason": ic["reason"],
                    "assertions": ic.get("assertions") or [],
                    "watched_keys": wkeys,
                    "evaluated_at": now,
                },
            },
        )
        db.set_block_claim_status(project_id, bid, "claim_invalidated")

    # Recover any previously claim_invalidated block whose bound assertions are no longer failing
    for blk in db.get_all_blocks(project_id):
        bid = blk["id"]
        if bid in inv_by_bid:
            continue
        if blk.get("claim_status") == "claim_invalidated":
            cbs = [c for c in db.list_claim_bindings(project_id, block_id=bid)]
            still_bad = any(bool(set(c.get("assertion_ids") or []) & failed_aids) for c in cbs)
            if not still_bad:
                db.set_block_claim_status(project_id, bid, "pending_suggestion" if blk.get("suggestion") else "clean")
                for c in cbs:
                    db.upsert_claim_binding(project_id, {**c, "status": "clean"})

    db.touch_project(project_id)
    db.log_decision(
        project_id,
        "dag_commit",
        "project",
        project_id,
        {
            "snapshot_id": snapshot_id,
            "changed_keys": sorted(explicit_changed.keys()),
            "flipped_assertions": [a["id"] for a in blast.get("flipped_assertions") or []],
            "invalidated_blocks": sorted(inv_by_bid.keys()),
            "reason": reason,
        },
        actor=actor or "human",
    )

    suggestions = [
        {
            "block_id": b["id"],
            "chapter_id": b["chapter_id"],
            "title": b["title"],
            "suggestion": b.get("suggestion"),
        }
        for b in db.get_all_blocks(project_id)
        if b.get("suggestion")
    ]
    return {
        "snapshot_id": snapshot_id,
        "updated_slots": updated_slots,
        "assertion_states": persisted_assertions,
        "invalidated_claims": blast.get("invalidated_claims") or [],
        "suggestions": suggestions,
        "blast_radius": blast,
        "recalc": recalc,
        "vitals": calc_mod.compute_vitals(db, project_id),
    }


def compare_scenarios(
    pack: Union["NormalizedPack", str],
    baseline_scalars: Dict[str, Any],
    scenarios: Sequence[Dict[str, Any]],
    tables: Optional[Dict[str, List[Dict[str, Any]]]] = None,
) -> Dict[str, Any]:
    """Evaluate baseline + multiple What-If scenarios purely in memory via DAG evaluate()."""
    base_eval = evaluate(pack, baseline_scalars, tables=tables)
    base_assert_map = {a["assertion_id"]: a["passed"] for a in base_eval.assertions}
    out_scenarios: List[Dict[str, Any]] = []
    for sc in scenarios:
        ov = sc.get("overrides") if isinstance(sc.get("overrides"), dict) else {}
        sc_eval = evaluate(pack, baseline_scalars, tables=tables, baseline_scalars=base_eval.values, overrides=ov)
        scalar_deltas: Dict[str, Dict[str, Any]] = {}
        for k, nv in sc_eval.values.items():
            ov_v = base_eval.values.get(k)
            od = _to_decimal(ov_v)
            nd = _to_decimal(nv)
            if od is not None and nd is not None:
                diff_d = _round_decimal(nd - od, 2)
                pct = float(_round_decimal(((nd - od) / od) * Decimal(100), 2)) if od != 0 else None
                scalar_deltas[k] = {"old": ov_v, "new": nv, "delta": float(diff_d), "delta_pct": pct}
        assertion_diffs: List[Dict[str, Any]] = []
        for a in sc_eval.assertions:
            aid = a["assertion_id"]
            old_p = base_assert_map.get(aid)
            if old_p != a["passed"] or a["passed"] is False:
                assertion_diffs.append(
                    {
                        "assertion_id": aid,
                        "label": a["label"],
                        "std_ref": a["std_ref"],
                        "severity": a["severity"],
                        "baseline_passed": old_p,
                        "scenario_passed": a["passed"],
                        "message": a["message"],
                    }
                )
        out_scenarios.append(
            {
                "id": str(sc.get("id") or ""),
                "name": str(sc.get("name") or ""),
                "eval_result": sc_eval.to_dict(),
                "scalar_deltas": scalar_deltas,
                "assertion_diffs": assertion_diffs,
            }
        )
    return {
        "baseline": base_eval.to_dict(),
        "scenarios": out_scenarios,
    }

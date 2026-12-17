"""Single Source of Truth Pack Registry supporting both v1 industry packs and v2.3 thin vertical plugins.

Eliminates duplicate slot/chapter/alias definitions across db.py, server.py, calc.py, and ai_engine.py,
provides mtime-cached NormalizedPack objects, Kahn cycle validation at load time, and zero-restart hot-reload.
"""
from __future__ import annotations

import json
import os
import re
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

import yaml

from .config import WorkbenchConfig, load_config
from .dag_engine import CyclicFormulaError, extract_ast_names, topological_order

# Friendly Chinese labels for derived formula targets that omit explicit label in thin-plugin pack.yaml
_DERIVED_LABEL_FALLBACKS: Dict[str, Tuple[str, str]] = {
    "total_area": ("总建筑面积", "用地与建筑"),
    "far": ("容积率", "用地与建筑"),
    "total_students": ("在校生总数", "办学规模"),
    "staff_count": ("教职工编制", "办学规模"),
    "land_per_student": ("生均用地面积", "用地与建筑"),
    "area_per_student": ("生均地上建筑面积", "用地与建筑"),
    "area_per_bed": ("床均建筑面积", "用地与建筑"),
    "area_per_researcher": ("人均科研用房面积", "用地与建筑"),
    "civil_defense_area": ("配建人防面积", "用地与建筑"),
    "leasable_area": ("可出租经营面积", "用地与规模"),
    "contingency_cost": ("基本预备费", "投资估算"),
    "reserve_cost": ("基本预备费", "投资估算"),
    "total_investment": ("估算总投资", "投资估算"),
    "total_inv": ("估算总投资", "投资估算"),
    "investment_intensity": ("固定资产投资强度", "控制指标"),
    "renewable_subsidy": ("新能源30%市级补助", "投资与补助"),
    "dscr": ("专项债本息覆盖倍数(DSCR)", "专项债与财务"),
}

_BASE_TEXT_SLOT_KEYS: Set[str] = {
    "project_unit_name",
    "project_unit_nature",
    "project_name",
    "location",
    "site_location",
    "school_type",
    "green_star",
    "seismic_category",
    "renewable_energy_type",
    "heating_type",
    "land_nature",
    "funding_source",
    "construction_nature",
    "hospital_level",
    "park_industry_type",
    "owner_unit",
    "design_unit",
    "remarks",
    "note",
}

_DEFAULT_WAVE_META: Dict[int, Tuple[str, str]] = {
    1: ("基础方案层", "第一阶段 · 基础方案"),
    2: ("测算与评估层", "第二阶段 · 评估测算"),
    3: ("总纲收口层", "第三阶段 · 总纲收口"),
}

_PACK_SORT_PRIORITY: Dict[str, int] = {
    "edu-school": 0,
    "hospital": 1,
    "industrial-park": 2,
}


@dataclass
class ScalarSpec:
    slot_key: str
    label: str
    group_name: str = "基础参数"
    unit: str = ""
    value_type: str = "number"  # number|int|text|enum|boolean
    required: bool = True
    derived: bool = False
    formula: str = ""
    default: Any = None
    min_val: Optional[float] = None
    max_val: Optional[float] = None
    options: List[str] = field(default_factory=list)
    aliases: List[str] = field(default_factory=list)
    precision: int = 2
    std_refs: List[str] = field(default_factory=list)

    def to_slot_dict(self) -> Dict[str, Any]:
        return {
            "slot_key": self.slot_key,
            "group_name": self.group_name,
            "label": self.label,
            "type": "text" if self.value_type == "text" else ("number" if self.value_type in {"number", "int"} else self.value_type),
            "value_type": self.value_type,
            "unit": self.unit,
            "formula": self.formula,
            "derived": self.derived,
            "required": self.required,
            "default": self.default,
            "meta": {
                k: v
                for k, v in (
                    ("min", self.min_val),
                    ("max", self.max_val),
                    ("options", self.options or None),
                    ("default", self.default),
                    ("precision", self.precision),
                    ("std_refs", self.std_refs or None),
                )
                if v is not None
            },
        }


@dataclass
class FormulaSpec:
    target: str
    expr: str
    unit: str = ""
    precision: int = 2
    std_refs: List[str] = field(default_factory=list)
    label: str = ""
    group_name: str = "派生指标"
    depends_on: List[str] = field(default_factory=list)


@dataclass
class AssertionSpec:
    assertion_id: str
    expr: str
    severity: str = "error"  # error|warn
    std_ref: str = ""
    message: str = ""
    label: str = ""
    watched_keys: List[str] = field(default_factory=list)


@dataclass
class TableSpec:
    name: str
    label: str = ""
    primary_key: str = "id"
    columns: List[Dict[str, Any]] = field(default_factory=list)
    aliases: Dict[str, List[str]] = field(default_factory=dict)


@dataclass
class NormalizedPack:
    pack_id: str
    format_version: str  # "v1" or "v2.3"
    version: str
    display_name: str
    description: str
    outline_standard: str
    vitals_primary_slot: str
    vitals_primary_unit: str
    context_token_budget: int
    pack_dir: Path
    precision: int = 2
    scalars: Dict[str, ScalarSpec] = field(default_factory=dict)
    formulas: Dict[str, FormulaSpec] = field(default_factory=dict)
    topo_order: List[str] = field(default_factory=list)
    assertions: Dict[str, AssertionSpec] = field(default_factory=dict)
    tables: Dict[str, TableSpec] = field(default_factory=dict)
    chapters: List[Dict[str, Any]] = field(default_factory=list)
    chapter_specs: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    chapter_slots: Dict[str, List[str]] = field(default_factory=dict)
    default_slots: List[Dict[str, Any]] = field(default_factory=list)
    text_slot_keys: Set[str] = field(default_factory=set)
    extraction_aliases: Dict[str, List[str]] = field(default_factory=dict)
    slot_meta_map: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    standards_kb: List[Dict[str, Any]] = field(default_factory=list)
    norms_registry: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    mandatory_clauses: List[Dict[str, Any]] = field(default_factory=list)
    superseded_standards: List[Dict[str, Any]] = field(default_factory=list)
    forbidden_terms: List[Dict[str, Any]] = field(default_factory=list)
    review_rubrics: List[Dict[str, Any]] = field(default_factory=list)
    liangma_demo: Optional[Dict[str, Any]] = None
    gold_snippets_dir: Optional[Path] = None
    knowledge_doc_path: Optional[Path] = None
    raw_pack: Dict[str, Any] = field(default_factory=dict)
    mtime_sig: str = ""

    def summary_dict(self) -> Dict[str, Any]:
        return {
            "pack_id": self.pack_id,
            "display_name": self.display_name,
            "description": self.description,
            "version": self.version,
            "format_version": self.format_version,
            "outline_standard": self.outline_standard,
            "vitals_primary_slot": self.vitals_primary_slot,
            "vitals_primary_unit": self.vitals_primary_unit,
            "standards_count": len(self.standards_kb),
            "rubrics_count": len(self.review_rubrics),
            "chapters_count": len(self.chapters),
            "formulas_count": len(self.formulas),
            "assertions_count": len(self.assertions),
        }

    def to_legacy_pack_dict(self) -> Dict[str, Any]:
        """Return 100%-compatible WorkbenchDB.load_pack() dictionary enriched with Plan C fields."""
        raw_with_specs = dict(self.raw_pack)
        if self.chapter_specs and "chapter_specs" not in raw_with_specs:
            raw_with_specs["chapter_specs"] = self.chapter_specs
        return {
            "pack_id": self.pack_id,
            "version": self.version,
            "format_version": self.format_version,
            "display_name": self.display_name,
            "description": self.description,
            "outline_standard": self.outline_standard,
            "vitals_primary_slot": self.vitals_primary_slot,
            "vitals_primary_unit": self.vitals_primary_unit,
            "default_slots": list(self.default_slots),
            "pack": raw_with_specs,
            "chapters": list(self.chapters),
            "chapter_specs": dict(self.chapter_specs),
            "chapter_slots": dict(self.chapter_slots),
            "mandatory_clauses": list(self.mandatory_clauses),
            "superseded_standards": list(self.superseded_standards),
            "forbidden_terms": list(self.forbidden_terms),
            "review_rubrics": list(self.review_rubrics),
            "standards_kb": list(self.standards_kb),
            "norms_registry": dict(self.norms_registry),
            "liangma_demo": self.liangma_demo,
            "context_token_budget": self.context_token_budget,
            "formulas": {k: vars(v) for k, v in self.formulas.items()},
            "assertions": {k: vars(v) for k, v in self.assertions.items()},
            "tables": {k: vars(v) for k, v in self.tables.items()},
            "gold_snippets_dir": str(self.gold_snippets_dir) if self.gold_snippets_dir else "",
            "knowledge_doc_path": str(self.knowledge_doc_path) if self.knowledge_doc_path else "",
            "normalized_pack": self,
        }


_REGISTRY_LOCK = threading.RLock()
_PACK_CACHE: Dict[Tuple[str, str], NormalizedPack] = {}


def _read_yaml_safe(path: Path) -> Any:
    if not path.is_file():
        return None
    try:
        with path.open("r", encoding="utf-8") as f:
            return yaml.safe_load(f)
    except Exception:
        return None


def _read_json_safe(path: Path) -> Any:
    if not path.is_file():
        return None
    try:
        with path.open("r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _dir_mtime_sig(pack_dir: Path, extra_files: Sequence[Path] = ()) -> str:
    parts: List[str] = []
    if pack_dir.exists() and pack_dir.is_dir():
        try:
            st = pack_dir.stat()
            parts.append(f"d:{st.st_mtime_ns}")
            for child in sorted(pack_dir.iterdir()):
                if child.name.startswith("."):
                    continue
                if child.is_file() and child.suffix.lower() in {".yaml", ".yml", ".json", ".md"}:
                    cst = child.stat()
                    parts.append(f"{child.name}:{cst.st_mtime_ns}:{cst.st_size}")
        except OSError:
            pass
    for ef in extra_files:
        try:
            if ef.is_file():
                est = ef.stat()
                parts.append(f"e:{ef.name}:{est.st_mtime_ns}:{est.st_size}")
        except OSError:
            pass
    return "|".join(parts)


def _search_roots(config: Optional[WorkbenchConfig] = None) -> List[Path]:
    cfg = config or load_config()
    roots: List[Path] = []
    seen: Set[str] = set()

    def _add(p: Optional[Path]) -> None:
        if p is None:
            return
        try:
            res = str(p.resolve())
        except Exception:
            res = str(p)
        if res not in seen:
            seen.add(res)
            roots.append(p)

    _add(cfg.packs_dir)
    plugins_env = os.environ.get("W1212_PLUGINS_DIR", "").strip()
    if plugins_env:
        _add(Path(plugins_env))
    repo_packs = Path(__file__).resolve().parent.parent / "packs"
    _add(repo_packs)
    return roots


def _is_pack_dir(d: Path) -> bool:
    if not d.is_dir():
        return False
    if d.name.startswith(".") or d.name.startswith("_"):
        return False
    return (d / "pack.yaml").is_file() or (d / "plugin.json").is_file()


def _discover_pack_dirs(config: Optional[WorkbenchConfig] = None) -> Dict[str, Path]:
    found: Dict[str, Path] = {}
    for root in _search_roots(config):
        if not root.exists() or not root.is_dir():
            continue
        for child in sorted(root.iterdir()):
            if not _is_pack_dir(child):
                continue
            pid = child.name
            if (child / "plugin.json").is_file():
                pmeta = _read_json_safe(child / "plugin.json") or {}
                if isinstance(pmeta, dict) and pmeta.get("vertical_id"):
                    pid = str(pmeta["vertical_id"]).strip() or pid
            if pid not in found:
                found[pid] = child
    return found


def get_pack_dir(pack_id: str, config: Optional[WorkbenchConfig] = None) -> Path:
    """Resolve the active filesystem directory for a pack_id (supports v1 & v2.3 thin plugins)."""
    discovered = _discover_pack_dirs(config)
    if pack_id in discovered:
        return discovered[pack_id]
    cfg = config or load_config()
    return cfg.pack_dir(pack_id)


def _derive_chapter_specs(chapters: List[Dict[str, Any]], raw_pack: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    raw_specs = raw_pack.get("chapter_specs")
    if isinstance(raw_specs, dict) and raw_specs:
        return dict(raw_specs)
    sub_groups_raw = raw_pack.get("subsection_groups") if isinstance(raw_pack.get("subsection_groups"), dict) else {}
    budget = int(raw_pack.get("context_token_budget") or 28000)
    out: Dict[str, Dict[str, Any]] = {}
    for ch in chapters:
        cid = str(ch.get("id") or "")
        if not cid:
            continue
        num = str(ch.get("num") or "")
        title = str(ch.get("title") or cid)
        groups = sub_groups_raw.get(cid) if isinstance(sub_groups_raw.get(cid), list) else []
        sections: List[str] = []
        if groups:
            for g in groups:
                if isinstance(g, dict):
                    for s in (g.get("subsections") or []):
                        if isinstance(s, str) and s.strip() and s.strip() not in sections:
                            sections.append(s.strip())
        elif isinstance(ch.get("subsections"), list):
            for s in ch["subsections"]:
                if isinstance(s, dict):
                    st = f"{s.get('id', '')} {s.get('title', '')}".strip()
                    if st:
                        sections.append(st)
                elif isinstance(s, str) and s.strip():
                    sections.append(s.strip())
        out[cid] = {
            "title": f"第{num}章 {title}" if num and not title.startswith("第") else title,
            "wave": int(ch.get("wave") or 1),
            "context_token_budget": budget,
            "sections": sections,
            "required_clauses": list(ch.get("required_clauses") or []),
            "subsection_groups": groups,
        }
    return out


def _derive_chapter_slots(
    pack_id: str,
    chapters: List[Dict[str, Any]],
    raw_pack: Dict[str, Any],
    scalars: Dict[str, ScalarSpec],
) -> Dict[str, List[str]]:
    from . import db as db_mod

    sub_groups_raw = raw_pack.get("subsection_groups") if isinstance(raw_pack.get("subsection_groups"), dict) else {}
    raw_chapters = raw_pack.get("chapters") if isinstance(raw_pack.get("chapters"), list) else []
    raw_ch_by_id = {str(c.get("id")): c for c in raw_chapters if isinstance(c, dict) and c.get("id")}

    # Start from any legacy map for the 3 built-in packs, then merge pack.yaml declared required_slots
    base_map = db_mod.PACK_CHAPTER_SLOTS.get(pack_id) or {}
    out: Dict[str, List[str]] = {}
    all_scalar_keys = list(scalars.keys())

    for ch in chapters:
        cid = str(ch.get("id") or "")
        if not cid:
            continue
        keys: List[str] = list(base_map.get(cid) or [])
        rc = raw_ch_by_id.get(cid) or {}
        for k in (rc.get("required_slot_keys") or rc.get("required_slots") or []):
            ks = str(k).strip()
            if ks and ks not in keys:
                keys.append(ks)
        for sec in (rc.get("sections") or []):
            if isinstance(sec, dict):
                for k in (sec.get("required_slot_keys") or []):
                    ks = str(k).strip()
                    if ks and ks not in keys:
                        keys.append(ks)
        for g in (sub_groups_raw.get(cid) or []):
            if isinstance(g, dict):
                for k in (g.get("required_slots") or []):
                    ks = str(k).strip()
                    if ks and ks not in keys:
                        keys.append(ks)
        # For new thin plugins without explicit chapter->slot mapping, assign sensible defaults by chapter role
        if not keys and all_scalar_keys:
            if cid in {"ch01", "ch10"}:
                keys = list(all_scalar_keys)
            elif cid in {"ch03", "ch04", "ch05"}:
                keys = [k for k in all_scalar_keys if not any(w in k for w in ("cost", "inv", "reserve", "bond", "revenue"))] or list(all_scalar_keys)
            elif cid == "ch07":
                keys = [k for k in all_scalar_keys if any(w in k for w in ("cost", "inv", "reserve", "rate", "bond", "revenue", "dscr"))] or list(all_scalar_keys)
            else:
                keys = list(all_scalar_keys[:6])
        out[cid] = keys
    return out


def _parse_formulas_and_assertions(
    pack_raw: Dict[str, Any],
    precision: int,
) -> Tuple[Dict[str, FormulaSpec], List[str], Dict[str, AssertionSpec]]:
    formulas: Dict[str, FormulaSpec] = {}
    raw_formulas = pack_raw.get("formulas")
    if isinstance(raw_formulas, dict):
        for target, fdef in raw_formulas.items():
            t = str(target).strip()
            if not t:
                continue
            if isinstance(fdef, str):
                expr = fdef.strip()
                unit, f_prec, std_refs, label, group_name = "", precision, [], "", ""
            elif isinstance(fdef, dict):
                expr = str(fdef.get("expr") or "").strip()
                unit = str(fdef.get("unit") or "")
                f_prec = int(fdef.get("precision") or precision)
                std_refs = [str(x) for x in (fdef.get("std_refs") or []) if str(x).strip()]
                label = str(fdef.get("label") or "")
                group_name = str(fdef.get("group_name") or "")
            else:
                continue
            if not expr:
                continue
            deps = extract_ast_names(expr)
            fb_label, fb_group = _DERIVED_LABEL_FALLBACKS.get(t, (t, "派生指标"))
            formulas[t] = FormulaSpec(
                target=t,
                expr=expr,
                unit=unit,
                precision=f_prec,
                std_refs=std_refs,
                label=label or fb_label,
                group_name=group_name or fb_group,
                depends_on=deps,
            )

    # Validate DAG acyclicity via Kahn topological sort right at load time!
    order = topological_order(formulas)

    assertions: Dict[str, AssertionSpec] = {}
    raw_assertions = pack_raw.get("assertions")
    if isinstance(raw_assertions, dict):
        for aid, adef in raw_assertions.items():
            a_key = str(aid).strip()
            if not a_key or not isinstance(adef, dict):
                continue
            expr = str(adef.get("expr") or "").strip()
            if not expr:
                continue
            watched = extract_ast_names(expr)
            assertions[a_key] = AssertionSpec(
                assertion_id=a_key,
                expr=expr,
                severity=str(adef.get("severity") or "error").strip().lower(),
                std_ref=str(adef.get("std_ref") or ""),
                message=str(adef.get("message") or a_key),
                label=str(adef.get("label") or adef.get("message") or a_key),
                watched_keys=watched,
            )
    return formulas, order, assertions


def _parse_tables(pack_raw: Dict[str, Any]) -> Dict[str, TableSpec]:
    tables: Dict[str, TableSpec] = {}
    raw_tables = pack_raw.get("tables")
    if isinstance(raw_tables, dict):
        for tname, tdef in raw_tables.items():
            if not isinstance(tdef, dict):
                continue
            cols = tdef.get("columns") if isinstance(tdef.get("columns"), list) else []
            aliases: Dict[str, List[str]] = {}
            for c in cols:
                if isinstance(c, dict) and c.get("key"):
                    ck = str(c["key"])
                    al = [str(x) for x in (c.get("aliases") or []) if str(x).strip()]
                    if c.get("label"):
                        al.insert(0, str(c["label"]))
                    aliases[ck] = list(dict.fromkeys(al))
            tables[str(tname)] = TableSpec(
                name=str(tname),
                label=str(tdef.get("label") or tname),
                primary_key=str(tdef.get("primary_key") or "id"),
                columns=cols,
                aliases=aliases,
            )
    return tables


def _parse_norms_registry(
    pack_id: str,
    pack_dir: Path,
    pack_raw: Dict[str, Any],
    standards_kb: List[Dict[str, Any]],
    plugin_meta: Optional[Dict[str, Any]] = None,
) -> Tuple[Dict[str, Dict[str, Any]], List[Dict[str, Any]]]:
    """Build normalized norms_registry (for norm_watcher) and merge into standards_kb when norms.yaml exists."""
    norms_file = "norms.yaml"
    if isinstance(plugin_meta, dict) and plugin_meta.get("norms_registry"):
        norms_file = str(plugin_meta["norms_registry"])
    norms_raw = _read_yaml_safe(pack_dir / norms_file)
    registry: Dict[str, Dict[str, Any]] = {}
    default_window = 90
    if isinstance(norms_raw, dict):
        meta = norms_raw.get("meta") if isinstance(norms_raw.get("meta"), dict) else {}
        default_window = int(meta.get("staleness_window_days") or 90)
        norms_map = norms_raw.get("norms") if isinstance(norms_raw.get("norms"), dict) else {}
        for nid, ndef in norms_map.items():
            if not isinstance(ndef, dict):
                continue
            verify_block = ndef.get("verify") if isinstance(ndef.get("verify"), dict) else {}
            code = str(ndef.get("code") or nid)
            title = str(ndef.get("title") or code)
            status = str(ndef.get("status") or "in_use_unverified").strip()
            verified_at = str(ndef.get("verified_at") or "").strip()
            verified_source = str(ndef.get("verified_source") or "").strip()
            superseded_by = str(ndef.get("superseded_by") or "").strip()
            issuer = str(ndef.get("issuer") or "").strip()
            role = ndef.get("role") if isinstance(ndef.get("role"), list) else []
            vol_class = "V2_policy_document" if ("policy" in str(role) or "号" in code) else "V1_norm_version"
            ttl = 120 if vol_class == "V2_policy_document" else default_window
            registry[str(nid)] = {
                "norm_id": str(nid),
                "pack_id": pack_id,
                "code": code,
                "title": title,
                "issuer": issuer,
                "volatility": "soft",
                "volatile_class": vol_class,
                "status": status,
                "superseded_by": superseded_by,
                "verified_at": verified_at,
                "verified_source": verified_source,
                "staleness_days": ttl,
                "search_hints": list(verify_block.get("search_hints") or []),
                "aliases": list(ndef.get("aliases_seen_in_practice") or []),
                "note": str(ndef.get("note") or ndef.get("correct_title_note") or "").strip(),
            }

    kb_list = list(standards_kb)
    existing_ids = {str(x.get("id") or "") for x in kb_list}
    existing_codes = {re.sub(r"[\s\-_/]+", "", str(x.get("code") or "")).upper() for x in kb_list}

    # Synthesize standards_kb entries from norms.yaml for thin plugins (so ref_sources + FTS5 work automatically!)
    for nid, nrec in registry.items():
        nc = re.sub(r"[\s\-_/]+", "", nrec["code"]).upper()
        if nid in existing_ids or nc in existing_codes:
            continue
        ref_type = "policy" if "号" in nrec["code"] or "条例" in nrec["title"] else "standard"
        kb_status = "superseded" if nrec["status"] in {"superseded", "repealed"} else "current"
        summary = nrec["note"] or f"{nrec['code']}《{nrec['title']}》"
        kb_list.append(
            {
                "id": nid,
                "ref_type": ref_type,
                "code": nrec["code"],
                "title": nrec["title"],
                "status": kb_status,
                "superseded_by": nrec["superseded_by"],
                "publisher": nrec["issuer"],
                "pub_date": nrec["verified_at"],
                "url": nrec["verified_source"],
                "adopted": True,
                "clauses": [],
                "summary": summary,
                "full_text": f"{nrec['code']} {nrec['title']} {summary}",
            }
        )
        existing_ids.add(nid)
        existing_codes.add(nc)

    # Also backfill norms_registry from v1 standards_kb items not already in norms.yaml
    for item in kb_list:
        rid = str(item.get("id") or "")
        code = str(item.get("code") or rid)
        if not rid or rid in registry:
            continue
        st_raw = str(item.get("status") or "current").strip().lower()
        sup_by = str(item.get("superseded_by") or "").strip()
        if st_raw in {"superseded", "obsolete", "repealed"} or sup_by:
            n_status = "superseded" if sup_by else "repealed"
        else:
            n_status = "verified_current" if item.get("verified_at") else "in_use_unverified"
        ref_t = str(item.get("ref_type") or "standard")
        vol_cls = "V2_policy_document" if ref_t in {"policy", "local"} else "V1_norm_version"
        ttl = 120 if vol_cls == "V2_policy_document" else default_window
        registry[rid] = {
            "norm_id": rid,
            "pack_id": pack_id,
            "code": code,
            "title": str(item.get("title") or code),
            "issuer": str(item.get("publisher") or ""),
            "volatility": "soft",
            "volatile_class": vol_cls,
            "status": n_status,
            "superseded_by": sup_by,
            "verified_at": str(item.get("verified_at") or ""),
            "verified_source": str(item.get("url") or ""),
            "staleness_days": ttl,
            "search_hints": [f"{code} {item.get('title', '')} 现行 废止 替代".strip()],
            "aliases": [],
            "note": str(item.get("summary") or ""),
        }

    return registry, kb_list


def _load_v23_thin_plugin(
    pack_id: str,
    pack_dir: Path,
    plugin_meta: Dict[str, Any],
    pack_raw: Dict[str, Any],
    mtime_sig: str,
) -> NormalizedPack:
    meta_yaml = _read_yaml_safe(pack_dir / "meta.yaml") or {}
    outline_yaml = _read_yaml_safe(pack_dir / "outline.yaml") or {}
    vertical_meta = meta_yaml.get("vertical") if isinstance(meta_yaml.get("vertical"), dict) else {}
    pack_meta = pack_raw.get("meta") if isinstance(pack_raw.get("meta"), dict) else {}

    version = str(pack_meta.get("version") or plugin_meta.get("version") or vertical_meta.get("version") or "2.0.0")
    precision = int(pack_meta.get("precision") or 2)
    display_name = str(
        plugin_meta.get("name")
        or (f"{vertical_meta.get('cn')}可行性研究报告" if vertical_meta.get("cn") else "")
        or pack_id
    )
    description = str(vertical_meta.get("description") or display_name).strip()
    outline_standard = "发改投资规〔2023〕304号"

    formulas, topo_order, assertions = _parse_formulas_and_assertions(pack_raw, precision)
    tables = _parse_tables(pack_raw)

    # Build ScalarSpec map from pack.yaml `scalars` + derived `formulas`
    scalars: Dict[str, ScalarSpec] = {}
    raw_scalars = pack_raw.get("scalars") if isinstance(pack_raw.get("scalars"), dict) else {}
    for sk, sdef in raw_scalars.items():
        if not isinstance(sdef, dict):
            continue
        k = str(sk).strip()
        vtype = str(sdef.get("type") or ("text" if k in _BASE_TEXT_SLOT_KEYS else "number")).strip().lower()
        group = "投资估算" if any(w in k for w in ("cost", "inv", "reserve", "rate", "fund")) else (
            "办学与科研规模" if any(w in k for w in ("researcher", "student", "staff", "count")) else "用地与建筑"
        )
        scalars[k] = ScalarSpec(
            slot_key=k,
            label=str(sdef.get("label") or k),
            group_name=str(sdef.get("group_name") or group),
            unit=str(sdef.get("unit") or ""),
            value_type=vtype,
            required=bool(sdef.get("required", sdef.get("default") is None)),
            derived=False,
            formula="",
            default=sdef.get("default"),
            min_val=float(sdef["min"]) if sdef.get("min") is not None else None,
            max_val=float(sdef["max"]) if sdef.get("max") is not None else None,
            options=[str(x) for x in (sdef.get("options") or [])],
            aliases=[str(x) for x in (sdef.get("aliases") or [])],
            precision=int(sdef.get("precision") or precision),
        )

    for target in topo_order:
        fspec = formulas[target]
        if target in scalars:
            scalars[target].derived = True
            scalars[target].required = False
            scalars[target].formula = fspec.expr
            if not scalars[target].unit and fspec.unit:
                scalars[target].unit = fspec.unit
        else:
            scalars[target] = ScalarSpec(
                slot_key=target,
                label=fspec.label or target,
                group_name=fspec.group_name or "派生指标",
                unit=fspec.unit,
                value_type="number",
                required=False,
                derived=True,
                formula=fspec.expr,
                precision=fspec.precision,
                std_refs=list(fspec.std_refs),
            )

    # Smart primary vitals slot selection
    vitals_primary_slot = str(pack_meta.get("vitals_primary_slot") or pack_raw.get("vitals_primary_slot") or "")
    vitals_primary_unit = str(pack_meta.get("vitals_primary_unit") or pack_raw.get("vitals_primary_unit") or "")
    if not vitals_primary_slot:
        int_scalar = next((s for s in scalars.values() if not s.derived and s.value_type == "int"), None)
        first_scalar = int_scalar or next((s for s in scalars.values() if not s.derived), None)
        if first_scalar:
            vitals_primary_slot = first_scalar.slot_key
            vitals_primary_unit = first_scalar.unit
        else:
            vitals_primary_slot = "site_area"
            vitals_primary_unit = "m²"

    # Build 10 chapters from outline.yaml `sections`
    chapters: List[Dict[str, Any]] = []
    raw_sections = outline_yaml.get("sections") if isinstance(outline_yaml.get("sections"), list) else []
    norm_refs_all = [str(x) for x in (pack_raw.get("norm_refs") or []) if str(x).strip()]
    for sec in raw_sections:
        if not isinstance(sec, dict):
            continue
        order = int(sec.get("order") or len(chapters) + 1)
        if order > 10:
            continue
        cid = f"ch{order:02d}"
        wave = 1 if 2 <= order <= 5 else (2 if 6 <= order <= 9 else 3)
        _wname, stage_label = _DEFAULT_WAVE_META.get(wave, ("基础方案层", "第一阶段 · 基础方案"))
        chapters.append(
            {
                "id": cid,
                "num": str(order),
                "title": str(sec.get("title") or f"第{order}章"),
                "wave": wave,
                "stage_label": stage_label,
                "weight": float(sec.get("weight") or 1.0),
                "required_clauses": norm_refs_all[:3] if order in {1, 3, 5, 7, 10} else norm_refs_all[:1],
                "subsections": list(sec.get("subsections") or []),
            }
        )
    if not chapters:
        from . import db as db_mod

        chapters = list(db_mod.DEFAULT_CHAPTERS)

    norms_registry, standards_kb = _parse_norms_registry(
        pack_id, pack_dir, pack_raw, [], plugin_meta=plugin_meta
    )

    # Load review rubrics if provided, else synthesize clean domain rubrics from assertions
    rubrics_raw = _read_yaml_safe(pack_dir / "review_rubric.yaml")
    review_rubrics: List[Dict[str, Any]] = []
    if isinstance(rubrics_raw, list) and rubrics_raw:
        for idx, r in enumerate(rubrics_raw, 1):
            if isinstance(r, dict) and r.get("question"):
                review_rubrics.append(
                    {
                        "id": str(r.get("id") or f"rub_{pack_id}_{idx}"),
                        "category": str(r.get("category") or "专家审校"),
                        "question": str(r["question"]),
                        "scope_chapters": r.get("scope_chapters") or "all",
                        "is_team_pinned": int(bool(r.get("is_team_pinned", True))),
                    }
                )
    if not review_rubrics:
        for idx, (aid, aspec) in enumerate(assertions.items(), 1):
            review_rubrics.append(
                {
                    "id": f"rub_{aid}",
                    "category": "强条与指标核验",
                    "question": f"核查「{aspec.label}」是否满足 {aspec.std_ref or '国家规范'} 要求：{aspec.message}",
                    "scope_chapters": "ch01,ch03,ch05,ch07,ch10",
                    "is_team_pinned": 1,
                }
            )

    forbidden_raw = _read_yaml_safe(pack_dir / "industry_forbidden_terms.yaml")
    forbidden_terms: List[Dict[str, Any]] = []
    if isinstance(forbidden_raw, list):
        forbidden_terms = [x for x in forbidden_raw if isinstance(x, dict)]
    elif isinstance(forbidden_raw, dict) and isinstance(forbidden_raw.get("terms"), list):
        forbidden_terms = [x for x in forbidden_raw["terms"] if isinstance(x, dict)]

    chapter_specs = _derive_chapter_specs(chapters, pack_raw)
    chapter_slots = _derive_chapter_slots(pack_id, chapters, pack_raw, scalars)
    default_slots = [s.to_slot_dict() for s in scalars.values()]
    text_keys = set(_BASE_TEXT_SLOT_KEYS) | {k for k, s in scalars.items() if s.value_type in {"text", "enum"}}
    aliases_map = {k: list(dict.fromkeys([s.label] + list(s.aliases))) for k, s in scalars.items()}
    slot_meta_map = {k: {"label": s.label, "unit": s.unit, "group_name": s.group_name, "value_type": s.value_type, "derived": s.derived} for k, s in scalars.items()}

    gs_rel = str(plugin_meta.get("gold_snippets_dir") or "gold_snippets")
    gs_dir = (pack_dir / gs_rel) if (pack_dir / gs_rel).is_dir() else None
    kd_rel = str(plugin_meta.get("knowledge_doc") or "knowledge.md")
    kd_path = (pack_dir / kd_rel) if (pack_dir / kd_rel).is_file() else None

    return NormalizedPack(
        pack_id=pack_id,
        format_version="v2.3",
        version=version,
        display_name=display_name,
        description=description,
        outline_standard=outline_standard,
        vitals_primary_slot=vitals_primary_slot,
        vitals_primary_unit=vitals_primary_unit,
        context_token_budget=int(pack_raw.get("context_token_budget") or 28000),
        pack_dir=pack_dir,
        precision=precision,
        scalars=scalars,
        formulas=formulas,
        topo_order=topo_order,
        assertions=assertions,
        tables=tables,
        chapters=chapters,
        chapter_specs=chapter_specs,
        chapter_slots=chapter_slots,
        default_slots=default_slots,
        text_slot_keys=text_keys,
        extraction_aliases=aliases_map,
        slot_meta_map=slot_meta_map,
        standards_kb=standards_kb,
        norms_registry=norms_registry,
        mandatory_clauses=[],
        superseded_standards=[],
        forbidden_terms=forbidden_terms,
        review_rubrics=review_rubrics,
        liangma_demo=None,
        gold_snippets_dir=gs_dir,
        knowledge_doc_path=kd_path,
        raw_pack=pack_raw,
        mtime_sig=mtime_sig,
    )


def _load_v1_pack(
    pack_id: str,
    pack_dir: Path,
    pack_raw: Dict[str, Any],
    cfg: WorkbenchConfig,
    mtime_sig: str,
) -> NormalizedPack:
    from . import db as db_mod

    mandatory_raw = _read_yaml_safe(pack_dir / "mandatory_official.yaml") or {}
    forbidden_raw = _read_yaml_safe(pack_dir / "industry_forbidden_terms.yaml")
    persisted_rubric = cfg.packs_dir / pack_id / "review_rubric.yaml"
    rubric_raw = _read_yaml_safe(persisted_rubric) if persisted_rubric.is_file() else None
    if rubric_raw is None:
        rubric_raw = _read_yaml_safe(pack_dir / "review_rubric.yaml")
    standards_raw = _read_json_safe(pack_dir / "standards_kb.json")
    demo_raw = _read_json_safe(pack_dir / "liangma_demo.json")

    is_hospital = pack_id == "hospital"
    is_park = pack_id == "industrial-park"
    default_display = (
        "产业园区及标准厂房基础设施可行性研究报告"
        if is_park
        else ("综合医院及医疗卫生建筑可行性研究报告" if is_hospital else "中小学及高校教育建筑可行性研究报告")
    )
    display_name = str(pack_raw.get("display_name") or default_display)
    version = str(pack_raw.get("version") or "1.0.0")
    precision = int(pack_raw.get("precision") or 2)
    outline_standard = str(pack_raw.get("outline_standard") or "发改投资规〔2023〕304号")
    default_pslot = "site_area_mu" if is_park else ("bed_count" if is_hospital else "class_count")
    default_punit = "亩" if is_park else ("床" if is_hospital else "班")
    vitals_primary_slot = str(pack_raw.get("vitals_primary_slot") or default_pslot)
    vitals_primary_unit = str(pack_raw.get("vitals_primary_unit") or default_punit)

    formulas, topo_order, assertions = _parse_formulas_and_assertions(pack_raw, precision)
    tables = _parse_tables(pack_raw)

    # Normalize default_slots -> ScalarSpec map
    raw_slots = pack_raw.get("default_slots")
    scalars: Dict[str, ScalarSpec] = {}
    if isinstance(raw_slots, list) and raw_slots:
        for item in raw_slots:
            if isinstance(item, dict) and item.get("slot_key"):
                sk = str(item["slot_key"]).strip()
                vtype = str(item.get("value_type") or item.get("type") or ("text" if sk in _BASE_TEXT_SLOT_KEYS else "number")).strip().lower()
                is_der = bool(item.get("derived", False)) or (sk in formulas)
                scalars[sk] = ScalarSpec(
                    slot_key=sk,
                    label=str(item.get("label") or sk),
                    group_name=str(item.get("group_name") or item.get("group") or "基础参数"),
                    unit=str(item.get("unit") or ""),
                    value_type=vtype,
                    required=bool(item.get("required", not bool(item.get("formula") or is_der))),
                    derived=is_der,
                    formula=str(item.get("formula") or (formulas[sk].expr if sk in formulas else "")),
                    default=item.get("default"),
                    options=[str(x) for x in (item.get("options") or [])],
                    aliases=[str(x) for x in (item.get("aliases") or [])],
                    precision=int(item.get("precision") or precision),
                )
    elif isinstance(raw_slots, dict) and raw_slots:
        for sk_raw, sv in raw_slots.items():
            if isinstance(sv, dict):
                sk = str(sk_raw).strip()
                vtype = str(sv.get("value_type") or sv.get("type") or ("text" if sk in _BASE_TEXT_SLOT_KEYS else "number")).strip().lower()
                is_der = bool(sv.get("derived", False)) or (sk in formulas)
                scalars[sk] = ScalarSpec(
                    slot_key=sk,
                    label=str(sv.get("label") or sk),
                    group_name=str(sv.get("group_name") or sv.get("group") or "基础参数"),
                    unit=str(sv.get("unit") or ""),
                    value_type=vtype,
                    required=bool(sv.get("required", not bool(sv.get("formula") or is_der))),
                    derived=is_der,
                    formula=str(sv.get("formula") or (formulas[sk].expr if sk in formulas else "")),
                    default=sv.get("default"),
                    precision=int(sv.get("precision") or precision),
                )
    if not scalars:
        fb_slots = (
            db_mod.DEFAULT_INDUSTRIAL_PARK_SLOT_SCHEMA
            if is_park
            else (db_mod.DEFAULT_HOSPITAL_SLOT_SCHEMA if is_hospital else db_mod.DEFAULT_SLOT_SCHEMA)
        )
        for item in fb_slots:
            sk = str(item["slot_key"])
            scalars[sk] = ScalarSpec(
                slot_key=sk,
                label=str(item["label"]),
                group_name=str(item["group_name"]),
                unit=str(item["unit"]),
                value_type="text" if sk in _BASE_TEXT_SLOT_KEYS else "number",
                required=not bool(item.get("formula")),
                derived=bool(item.get("formula")),
                formula=str(item.get("formula") or ""),
            )

    # Chapters
    chapters_src = pack_raw.get("chapters") or pack_raw.get("outline") or db_mod.DEFAULT_CHAPTERS
    chapters: List[Dict[str, Any]] = []
    for idx, ch in enumerate(chapters_src, start=1):
        if not isinstance(ch, dict):
            continue
        cid = str(ch.get("id") or f"ch{idx:02d}")
        num = int(ch.get("num") or idx)
        wave = int(ch.get("wave") or (1 if num in (2, 3, 4, 5) else (2 if num in (6, 7, 8, 9) else 3)))
        chapters.append(
            {
                "id": cid,
                "num": num,
                "title": str(ch.get("title") or ch.get("name") or f"第{num}章"),
                "wave": wave,
                "stage_label": str(ch.get("stage_label") or ch.get("stage") or _DEFAULT_WAVE_META.get(wave, ("", ""))[1]),
                "required_clauses": list(ch.get("required_clauses") or ch.get("mandatory_clauses") or []),
                "subsection_groups": list(ch.get("subsection_groups") or []),
            }
        )
    if not chapters:
        chapters = list(db_mod.DEFAULT_CHAPTERS)

    # Mandatory clauses & superseded standards
    mandatory_clauses: List[Dict[str, Any]] = []
    superseded: List[Dict[str, Any]] = []
    if isinstance(mandatory_raw, dict):
        sup_src = (
            mandatory_raw.get("superseded_standards")
            or mandatory_raw.get("superseded")
            or mandatory_raw.get("superseded_map")
            or []
        )
        if isinstance(sup_src, dict):
            for old_c, new_val in sup_src.items():
                if isinstance(new_val, dict):
                    superseded.append(
                        {
                            "old_code": str(old_c),
                            "new_code": str(new_val.get("new_code") or new_val.get("replaced_by") or ""),
                            "new_title": str(new_val.get("new_title") or new_val.get("title") or ""),
                            "reason": str(new_val.get("reason") or "已废止，须替换为现行全文强制规范"),
                        }
                    )
                else:
                    superseded.append({"old_code": str(old_c), "new_code": str(new_val), "new_title": "", "reason": "已废止旧标准"})
        elif isinstance(sup_src, list):
            for s in sup_src:
                if isinstance(s, dict):
                    old_c = s.get("old_code") or s.get("code") or s.get("superseded")
                    new_c = s.get("new_code") or s.get("superseded_by") or s.get("replacement")
                    if old_c and new_c:
                        superseded.append(
                            {
                                "old_code": str(old_c),
                                "aliases": list(s.get("aliases") or []),
                                "new_code": str(new_c),
                                "new_title": str(s.get("new_title") or s.get("title") or ""),
                                "reason": str(s.get("reason") or "旧标准已废止"),
                            }
                        )
        mc_src = mandatory_raw.get("mandatory_clauses") or mandatory_raw.get("clauses") or mandatory_raw.get("standards") or []
        if isinstance(mc_src, list):
            for mc in mc_src:
                if isinstance(mc, dict):
                    mandatory_clauses.append(mc)
    known_old = {s["old_code"].upper().replace(" ", "") for s in superseded}
    for ds in db_mod.DEFAULT_SUPERSEDED_STANDARDS:
        if ds["old_code"].upper().replace(" ", "") not in known_old:
            superseded.append(dict(ds))

    # Forbidden terms
    forbidden_terms: List[Dict[str, Any]] = []
    f_list: Any = forbidden_raw
    if isinstance(forbidden_raw, dict):
        f_list = (
            forbidden_raw.get("forbidden_terms")
            or forbidden_raw.get("terms")
            or forbidden_raw.get("items")
            or []
        )
    if isinstance(f_list, list) and f_list:
        for item in f_list:
            if isinstance(item, str):
                forbidden_terms.append({"term": item, "reason": "行业违禁串词", "replacement": "教学用房"})
            elif isinstance(item, dict) and item.get("term"):
                forbidden_terms.append(
                    {
                        "term": str(item["term"]),
                        "reason": str(item.get("reason") or item.get("category") or "行业违禁串词"),
                        "replacement": str(item.get("replacement") or item.get("suggest") or "教学用房"),
                        "allow_context": list(item.get("allow_context") or []),
                    }
                )
    if not forbidden_terms:
        fb_terms = (
            db_mod.DEFAULT_INDUSTRIAL_PARK_FORBIDDEN_TERMS
            if is_park
            else (db_mod.DEFAULT_HOSPITAL_FORBIDDEN_TERMS if is_hospital else db_mod.DEFAULT_FORBIDDEN_TERMS)
        )
        forbidden_terms = list(fb_terms)

    # Review rubrics
    rubrics: List[Dict[str, Any]] = []
    raw_rub_list: Any = rubric_raw
    if isinstance(rubric_raw, dict):
        raw_rub_list = rubric_raw.get("rubrics") or rubric_raw.get("items") or rubric_raw.get("review_rubrics") or []
    if isinstance(raw_rub_list, list) and raw_rub_list:
        for idx, r in enumerate(raw_rub_list, start=1):
            if isinstance(r, dict) and (r.get("question") or r.get("q") or r.get("title")):
                scope = r.get("scope_chapters") or r.get("chapters") or "all"
                if isinstance(scope, (list, tuple)):
                    scope = ",".join(str(x) for x in scope if str(x).strip()) or "all"
                rubrics.append(
                    {
                        "id": str(r.get("id") or f"rub_pack_{idx}"),
                        "category": str(r.get("category") or "专家审校"),
                        "question": str(r.get("question") or r.get("q") or r.get("title")),
                        "scope_chapters": str(scope),
                        "status": str(r.get("status") or "pending"),
                        "finding_detail": str(r.get("finding_detail") or r.get("finding") or ""),
                        "suggested_patch_block_id": str(r.get("suggested_patch_block_id") or ""),
                        "suggested_patch_html": str(r.get("suggested_patch_html") or ""),
                        "is_team_pinned": 1 if r.get("is_team_pinned", True) else 0,
                    }
                )
    if not rubrics:
        fb_rubs = (
            db_mod.DEFAULT_INDUSTRIAL_PARK_RUBRICS
            if is_park
            else (db_mod.DEFAULT_HOSPITAL_RUBRICS if is_hospital else db_mod.DEFAULT_REVIEW_RUBRICS)
        )
        rubrics = [dict(x) for x in fb_rubs]

    # Standards KB
    kb_items: List[Dict[str, Any]] = []
    raw_kb_list: Any = standards_raw
    if isinstance(standards_raw, dict):
        raw_kb_list = (
            standards_raw.get("standards")
            or standards_raw.get("refs")
            or standards_raw.get("items")
            or standards_raw.get("entries")
            or []
        )
    if isinstance(raw_kb_list, list) and raw_kb_list:
        for idx, it in enumerate(raw_kb_list, start=1):
            if not isinstance(it, dict):
                continue
            code = str(it.get("code") or it.get("std") or it.get("id") or f"STD-{idx}")
            rid = str(it.get("id") or re.sub(r"[^A-Za-z0-9_\-]", "_", code))
            rt = str(it.get("ref_type") or it.get("cat") or it.get("type") or "standard").lower()
            if rt not in {"standard", "policy", "local", "uploaded", "web"}:
                rt = "standard"
            clauses = it.get("clauses") or []
            if not isinstance(clauses, list):
                clauses = []
            summary = str(it.get("summary") or it.get("text") or "")
            full_text = str(it.get("full_text") or "")
            if not full_text:
                parts = [code, str(it.get("title") or ""), summary]
                for cl in clauses:
                    if isinstance(cl, dict):
                        parts.append(f"{cl.get('clause_no', '')} {cl.get('title', '')} {cl.get('text', '')} {cl.get('commentary', '')}")
                full_text = "\n".join(p for p in parts if p)
            kb_items.append(
                {
                    "id": rid,
                    "ref_type": rt,
                    "code": code,
                    "title": str(it.get("title") or code),
                    "status": str(it.get("status") or "current"),
                    "superseded_by": str(it.get("superseded_by") or ""),
                    "publisher": str(it.get("publisher") or ""),
                    "pub_date": str(it.get("pub_date") or ""),
                    "url": str(it.get("url") or ""),
                    "adopted": int(it.get("adopted", 1 if str(it.get("status") or "current") == "current" and idx <= 12 else 0)),
                    "aliases": list(it.get("aliases") or []),
                    "clauses": clauses,
                    "summary": summary,
                    "full_text": full_text,
                }
            )
    fallback_kb = (
        db_mod.DEFAULT_INDUSTRIAL_PARK_STANDARDS_KB
        if is_park
        else (db_mod.DEFAULT_HOSPITAL_STANDARDS_KB if is_hospital else db_mod.DEFAULT_STANDARDS_KB)
    )
    if pack_id == "edu-school" or not kb_items:
        existing_codes = {x["code"].upper().replace(" ", "") for x in kb_items}
        existing_ids = {x["id"] for x in kb_items}
        for ds in fallback_kb:
            norm_code = ds["code"].upper().replace(" ", "")
            if ds["id"] not in existing_ids and norm_code not in existing_codes:
                item = dict(ds)
                parts = [item["code"], item["title"], item.get("summary", "")]
                for cl in item.get("clauses", []):
                    parts.append(f"{cl.get('clause_no', '')} {cl.get('title', '')} {cl.get('text', '')} {cl.get('commentary', '')}")
                item["full_text"] = "\n".join(p for p in parts if p)
                kb_items.append(item)

    norms_registry, kb_items = _parse_norms_registry(pack_id, pack_dir, pack_raw, kb_items)
    chapter_specs = _derive_chapter_specs(chapters, pack_raw)
    chapter_slots = _derive_chapter_slots(pack_id, chapters, pack_raw, scalars)
    default_slots = [s.to_slot_dict() for s in scalars.values()]
    text_keys = set(_BASE_TEXT_SLOT_KEYS) | {k for k, s in scalars.items() if s.value_type in {"text", "enum"}}
    aliases_map = {k: list(dict.fromkeys([s.label] + list(s.aliases))) for k, s in scalars.items()}
    slot_meta_map = {k: {"label": s.label, "unit": s.unit, "group_name": s.group_name, "value_type": s.value_type, "derived": s.derived} for k, s in scalars.items()}
    gs_dir = (pack_dir / "gold_snippets") if (pack_dir / "gold_snippets").is_dir() else None
    kd_path = (pack_dir / "knowledge.md") if (pack_dir / "knowledge.md").is_file() else None

    return NormalizedPack(
        pack_id=pack_id,
        format_version="v1",
        version=version,
        display_name=display_name,
        description=str(pack_raw.get("description") or display_name),
        outline_standard=outline_standard,
        vitals_primary_slot=vitals_primary_slot,
        vitals_primary_unit=vitals_primary_unit,
        context_token_budget=int(pack_raw.get("context_token_budget") or 28000),
        pack_dir=pack_dir,
        precision=precision,
        scalars=scalars,
        formulas=formulas,
        topo_order=topo_order,
        assertions=assertions,
        tables=tables,
        chapters=chapters,
        chapter_specs=chapter_specs,
        chapter_slots=chapter_slots,
        default_slots=default_slots,
        text_slot_keys=text_keys,
        extraction_aliases=aliases_map,
        slot_meta_map=slot_meta_map,
        standards_kb=kb_items,
        norms_registry=norms_registry,
        mandatory_clauses=mandatory_clauses,
        superseded_standards=superseded,
        forbidden_terms=forbidden_terms,
        review_rubrics=rubrics,
        liangma_demo=demo_raw,
        gold_snippets_dir=gs_dir,
        knowledge_doc_path=kd_path,
        raw_pack=pack_raw,
        mtime_sig=mtime_sig,
    )


def get_pack(pack_id: str = "edu-school", config: Optional[WorkbenchConfig] = None) -> NormalizedPack:
    """Load and cache NormalizedPack by pack_id (validates DAG acyclicity via Kahn topo sort)."""
    cfg = config or load_config()
    pid = str(pack_id or "edu-school").strip() or "edu-school"
    pdir = get_pack_dir(pid, config=cfg)
    persisted_rubric = cfg.packs_dir / pid / "review_rubric.yaml"
    sig = _dir_mtime_sig(pdir, extra_files=(persisted_rubric,))
    cache_key = (str(pdir.resolve()) if pdir.exists() else str(pdir), pid)

    with _REGISTRY_LOCK:
        cached = _PACK_CACHE.get(cache_key)
        if cached is not None and cached.mtime_sig == sig:
            return cached

    plugin_meta = _read_json_safe(pdir / "plugin.json")
    pack_raw = _read_yaml_safe(pdir / "pack.yaml") or {}
    if not isinstance(pack_raw, dict):
        pack_raw = {}

    is_v23 = (
        isinstance(plugin_meta, dict)
        and (
            plugin_meta.get("architecture") == "thin-vertical-plugin"
            or "vertical_id" in plugin_meta
        )
    ) or ("scalars" in pack_raw and "default_slots" not in pack_raw)

    if is_v23:
        pack_obj = _load_v23_thin_plugin(pid, pdir, plugin_meta if isinstance(plugin_meta, dict) else {}, pack_raw, sig)
    else:
        pack_obj = _load_v1_pack(pid, pdir, pack_raw, cfg, sig)

    with _REGISTRY_LOCK:
        _PACK_CACHE[cache_key] = pack_obj
    return pack_obj


def list_packs(config: Optional[WorkbenchConfig] = None) -> List[Dict[str, Any]]:
    """List all valid discovered packs (v1 + hot-plugged v2.3 thin plugins)."""
    cfg = config or load_config()
    discovered = _discover_pack_dirs(cfg)
    pack_ids = list(discovered.keys())
    if "edu-school" not in discovered:
        pack_ids.insert(0, "edu-school")
    pack_ids.sort(key=lambda x: (_PACK_SORT_PRIORITY.get(x, 99), x))

    out: List[Dict[str, Any]] = []
    for pid in pack_ids:
        try:
            pack_obj = get_pack(pid, config=cfg)
            out.append(pack_obj.summary_dict())
        except Exception:
            continue
    return out


def reload_packs(config: Optional[WorkbenchConfig] = None) -> Dict[str, Any]:
    """Flush pack cache, hot-discover all packs on disk, validate DAG acyclicity, and return reload report."""
    cfg = config or load_config()
    with _REGISTRY_LOCK:
        _PACK_CACHE.clear()

    discovered = _discover_pack_dirs(cfg)
    pack_ids = list(discovered.keys())
    if "edu-school" not in discovered:
        pack_ids.insert(0, "edu-school")
    pack_ids.sort(key=lambda x: (_PACK_SORT_PRIORITY.get(x, 99), x))

    packs: List[Dict[str, Any]] = []
    errors: List[Dict[str, str]] = []
    for pid in pack_ids:
        try:
            pack_obj = get_pack(pid, config=cfg)
            packs.append(pack_obj.summary_dict())
        except Exception as exc:
            errors.append({"pack_id": pid, "error": str(exc)})
    return {
        "packs": packs,
        "reloaded_count": len(packs),
        "errors": errors,
    }


def get_slot_schema(pack_id: str = "edu-school", config: Optional[WorkbenchConfig] = None) -> List[Dict[str, Any]]:
    return list(get_pack(pack_id, config=config).default_slots)


def get_text_slot_keys(pack_id: Optional[str] = None, config: Optional[WorkbenchConfig] = None) -> Set[str]:
    if pack_id:
        return set(get_pack(pack_id, config=config).text_slot_keys)
    keys = set(_BASE_TEXT_SLOT_KEYS)
    cfg = config or load_config()
    for pinfo in list_packs(cfg):
        try:
            keys.update(get_pack(pinfo["pack_id"], config=cfg).text_slot_keys)
        except Exception:
            continue
    return keys


def get_chapter_slot_map(pack_id: str = "edu-school", config: Optional[WorkbenchConfig] = None) -> Dict[str, List[str]]:
    return dict(get_pack(pack_id, config=config).chapter_slots)


def get_extraction_aliases(pack_id: Optional[str] = None, config: Optional[WorkbenchConfig] = None) -> Dict[str, List[str]]:
    if pack_id:
        return dict(get_pack(pack_id, config=config).extraction_aliases)
    merged: Dict[str, List[str]] = {}
    cfg = config or load_config()
    for pinfo in list_packs(cfg):
        try:
            for k, v in get_pack(pinfo["pack_id"], config=cfg).extraction_aliases.items():
                cur = merged.setdefault(k, [])
                for alias in v:
                    if alias not in cur:
                        cur.append(alias)
        except Exception:
            continue
    return merged


def get_slot_meta_map(pack_id: Optional[str] = None, config: Optional[WorkbenchConfig] = None) -> Dict[str, Dict[str, Any]]:
    if pack_id:
        return dict(get_pack(pack_id, config=config).slot_meta_map)
    merged: Dict[str, Dict[str, Any]] = {}
    cfg = config or load_config()
    for pinfo in list_packs(cfg):
        try:
            for k, v in get_pack(pinfo["pack_id"], config=cfg).slot_meta_map.items():
                merged.setdefault(k, v)
        except Exception:
            continue
    return merged


def load_pack_legacy_dict(pack_id: str = "edu-school", config: Optional[WorkbenchConfig] = None) -> Dict[str, Any]:
    return get_pack(pack_id, config=config).to_legacy_pack_dict()

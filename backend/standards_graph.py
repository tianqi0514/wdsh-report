"""Fast (<20ms) in-memory `STANDARD_JSONL_RUNTIME_V1` Clause Graph & Precedence Engine (DERIVED_NOT_STORED).

Loads pack-scoped JSONL standard directories (`packs/<pack_id>/jsonl_standards/*/`) and
`packs/<pack_id>/standard_precedence.yaml`, builds normalized code & clause indices in memory,
and expands clause neighbors (`EXPLAINS`, `USES_TABLE`, `USES_FORMULA`, `CONDITIONAL_ON`,
`HAS_EXCEPTION`, `SUPPORTS_REPORT_SECTION`) without mutating source JSONL files.
"""
from __future__ import annotations

import io
import json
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
        self._lock = threading.RLock()

    def invalidate_cache(self, pack_id: Optional[str] = None) -> None:
        """Immediately invalidate cached pack graphs (e.g. after hot-importing a JSONL .zip pack)."""
        with self._lock:
            if pack_id is None:
                self._cache.clear()
            else:
                keys = [k for k in self._cache.keys() if k == pack_id or (isinstance(k, tuple) and k and k[0] == pack_id)]
                for k in keys:
                    self._cache.pop(k, None)

    @staticmethod
    def _normalize_extra_dirs(extra_dirs: Optional[Sequence[Any]]) -> Tuple[Path, ...]:
        if not extra_dirs:
            return ()
        out: List[Path] = []
        seen: Set[str] = set()
        for raw in extra_dirs:
            if not raw:
                continue
            p = Path(raw)
            if p.exists() and p.is_dir():
                rp = str(p.resolve())
                if rp not in seen:
                    seen.add(rp)
                    out.append(p)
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

    def _compute_mtime_sig(self, pack_dir: Path, extra_dirs: Tuple[Path, ...] = ()) -> float:
        sig = 0.0
        prec_p = pack_dir / "standard_precedence.yaml"
        if prec_p.exists():
            try:
                sig += prec_p.stat().st_mtime
            except OSError:
                pass
        sig += self._stat_jsonl_root(pack_dir / "jsonl_standards")
        for ed in extra_dirs:
            sig += self._stat_jsonl_root(ed)
        return sig

    def _load_pack_cache(self, pack_id: str, extra_dirs: Optional[Sequence[Any]] = None) -> _PackGraphCache:
        norm_extras = self._normalize_extra_dirs(extra_dirs)
        cache_key: Any = (pack_id, tuple(str(p.resolve()) for p in norm_extras)) if norm_extras else pack_id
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

    def _build_pack_cache(
        self,
        pack_id: str,
        pack_dir: Path,
        mtime_sig: float,
        extra_dirs: Tuple[Path, ...] = (),
    ) -> _PackGraphCache:
        cache = _PackGraphCache(pack_id, pack_dir, mtime_sig)
        prec_raw = _read_yaml(pack_dir / "standard_precedence.yaml")
        cache.precedence = self._normalize_precedence(pack_id, prec_raw)

        roots: List[Path] = []
        jdir = pack_dir / "jsonl_standards"
        if jdir.exists() and jdir.is_dir():
            roots.append(jdir)
        for ed in extra_dirs:
            if ed.exists() and ed.is_dir():
                roots.append(ed)

        for root in roots:
            # Support both root/<std_slug>/standard.json AND direct root/standard.json
            if (root / "standard.json").exists() or (root / "sources.jsonl").exists():
                std_meta = _read_json(root / "standard.json")
                self._ingest_standard_dir(cache, root, std_meta)
            for std_dir in sorted(root.iterdir()):
                if not std_dir.is_dir():
                    continue
                std_meta = _read_json(std_dir / "standard.json")
                if not std_meta and not (std_dir / "sources.jsonl").exists():
                    continue
                self._ingest_standard_dir(cache, std_dir, std_meta)

        return cache

    def _ingest_standard_dir(self, cache: _PackGraphCache, std_dir: Path, std_meta: Dict[str, Any]) -> None:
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

        aliases = list(meta_block.get("aliases") or std_meta.get("aliases") or [])
        aliases.extend([std_code, std_code.replace("/", "-"), std_code.replace("-", "/"), std_id, std_dir.name])
        # Also register base code without year (e.g. GB50099 for GB50099-2011) if not already claimed
        base_no_year = re.sub(r"-\d{4}$", "", std_key)
        cache.standards[std_key] = {
            "standard_key": std_key,
            "standard_id": std_id,
            "standard_code": std_code,
            "standard_title": std_title,
            "dir_name": std_dir.name,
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

        mind_map_rows = _read_jsonl(std_dir / "mind_map.jsonl")
        source_rows = _read_jsonl(std_dir / "sources.jsonl")
        rule_rows = _read_jsonl(std_dir / "rules.jsonl")
        table_rows = _read_jsonl(std_dir / "tables.jsonl")
        formula_rows = _read_jsonl(std_dir / "formulas.jsonl")
        rel_rows = _read_jsonl(std_dir / "relations.jsonl")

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
                            "formula_name": str(_pick_first(fr, "formula_name", "name", "title", default=key)),
                            "linear_expression": str(_pick_first(fr, "linear_expression", "expression", "formula")),
                            "variables": fr.get("variables") or {},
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

            card = {
                "standard_code": std_code,
                "standard_title": std_title,
                "standard_id": std_id,
                "standard_key": std_key,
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
                "explains": explains,
                "tables": tables,
                "formulas": formulas,
                "conditions": conditions,
                "exceptions": exceptions,
                "precedence_notes": prec_notes,
            }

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

    # ==================== PUBLIC QUERY API ====================

    def list_loaded_standards(self, pack_id: str, extra_dirs: Optional[Sequence[Any]] = None) -> List[Dict[str, Any]]:
        cache = self._load_pack_cache(pack_id, extra_dirs=extra_dirs)
        return [
            {
                "standard_code": s["standard_code"],
                "standard_title": s["standard_title"],
                "standard_id": s["standard_id"],
                "clauses_count": len(cache.clauses_by_std.get(k, [])),
            }
            for k, s in cache.standards.items()
        ]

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

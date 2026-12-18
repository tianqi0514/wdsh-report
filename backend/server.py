"""ThreadingHTTPServer REST API server for 1212zz-可研智写工作台."""
from __future__ import annotations

import base64
import difflib
import email.parser
import email.policy
import hashlib
import html as html_lib
import json
import math
import mimetypes
import os
import re
import signal
import sys
import tempfile
import threading
import time
import traceback
import urllib.parse
import uuid
import zipfile
from html.parser import HTMLParser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

# Support direct script invocation: python -B -u <dist/backend/server.py>
if __package__ in (None, ""):
    _parent = str(Path(__file__).resolve().parent.parent)
    if _parent not in sys.path:
        sys.path.insert(0, _parent)
    __package__ = "backend"

from . import __version__
from . import calc as calc_mod
from . import charts as charts_mod
from . import dag_engine
from . import doc_parser
from . import docx_roundtrip
from . import excel_exporter
from . import excel_ingest
from . import exporter
from . import norm_watcher
from . import pack_registry
from . import provenance as provenance_mod
from . import ref_engine
from . import schemes as schemes_mod
from . import standard_extractor
from . import verbatim_ingest
from . import verify as verify_mod
from .config import WorkbenchConfig, load_config
from .db import (
    SecurityFloorViolationError,
    VersionConflictError,
    WorkbenchDB,
    make_id,
    normalize_target_scope,
    sanitize_block_html,
    utc_now,
)
from .precedent_vault import PrecedentVault
from .standards_graph import StandardsGraphEngine

try:
    from .ai_engine import AIEngine
except Exception:  # pragma: no cover
    AIEngine = None  # type: ignore

MAX_BODY_BYTES = 64 * 1024 * 1024  # 64 MB

# Slot input validation tables (v0.8.3 Round 3 Hardening)
_TEXT_SLOT_KEYS = {
    "project_unit_name",
    "project_unit_nature",
    "project_name",
    "location",
    "site_location",
    "school_type",
    "green_star",
    "seismic_intensity",
    "seismic_category",
    "renewable_energy_type",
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

_NUMERIC_SLOT_KEYS = {
    "class_count",
    "students_per_class",
    "primary_classes",
    "middle_classes",
    "primary_per_class",
    "middle_per_class",
    "total_students",
    "staff_count",
    "bed_count",
    "outpatient_daily",
    "area_per_bed",
    "site_area",
    "site_area_mu",
    "above_ground_area",
    "underground_area",
    "total_area",
    "far",
    "building_height",
    "building_floors",
    "building_density",
    "green_ratio",
    "land_per_student",
    "area_per_student",
    "civil_defense_area",
    "air_defense_parking",
    "parking_spaces",
    "factory_area",
    "rd_office_area",
    "support_area",
    "leasable_area",
    "admin_land_ratio_pct",
    "investment_intensity",
    "eng_cost",
    "construction_cost",
    "medical_equip_cost",
    "infra_cost",
    "other_cost",
    "contingency_cost",
    "total_investment",
    "renewable_energy_cost",
    "renewable_subsidy",
    "special_bond_amount",
    "bond_interest_rate_pct",
    "bond_term_years",
    "annual_medical_revenue",
    "annual_rent_revenue",
    "annual_service_revenue",
    "annual_operating_cost",
    "annual_energy_saving",
    "occupancy_rate_pct",
    "dscr",
    "duration_months",
    "construction_period_months",
    "construction_period",
    "geotech_bearing",
}

_NUMERIC_UNITS = {
    "班",
    "人",
    "人/班",
    "m²",
    "㎡",
    "m²/人",
    "m²/床",
    "万元",
    "万元/年",
    "万元/亩",
    "亩",
    "床",
    "人次/日",
    "%",
    "年",
    "个月",
    "个",
    "层",
    "m",
    "kW",
    "kPa",
    "倍",
}


class APIError(Exception):
    def __init__(
        self,
        message: str,
        status: int = 400,
        code: str = "BAD_REQUEST",
        extra: Optional[Dict[str, Any]] = None,
    ):
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code
        self.extra: Dict[str, Any] = dict(extra) if isinstance(extra, dict) else {}


def _truncate_utf8_bytes(text: str, max_bytes: int) -> str:
    raw = text.encode("utf-8")
    if len(raw) <= max_bytes:
        return text
    return raw[:max_bytes].decode("utf-8", errors="ignore").rstrip("._-") or "file"


def _sanitize_upload_filename(filename: str) -> Tuple[str, str]:
    """Strip path traversal prefixes / '..' and bound disk filename stem to <=180 UTF-8 bytes + _<sha8> + ext."""
    raw = str(filename or "").replace("\x00", "").replace("\\", "/").strip()
    base_name = Path(raw).name if raw else ""
    while ".." in base_name:
        base_name = base_name.replace("..", "_")
    base_name = base_name.strip().lstrip(".")
    if not base_name:
        base_name = "uploaded_file.txt"

    p = Path(base_name)
    raw_stem = p.stem or "uploaded_file"
    raw_ext = p.suffix.lower()
    safe_ext = re.sub(r"[^A-Za-z0-9.]", "", raw_ext)
    if safe_ext and not safe_ext.startswith("."):
        safe_ext = f".{safe_ext}"
    if ".." in safe_ext:
        safe_ext = ""
    safe_ext = safe_ext[:16]

    clean_display_stem = re.sub(r"[\r\n\t/\\]+", "_", raw_stem).strip().strip(".") or "uploaded_file"
    clean_display = f"{clean_display_stem}{safe_ext}"

    safe_stem = re.sub(r"[^A-Za-z0-9._\-\u4e00-\u9fff]", "_", raw_stem)
    while ".." in safe_stem:
        safe_stem = safe_stem.replace("..", "_")
    safe_stem = safe_stem.strip("._") or "uploaded_file"

    name_hash = hashlib.sha256(base_name.encode("utf-8", errors="replace")).hexdigest()[:8]
    bounded_stem = _truncate_utf8_bytes(safe_stem, 180)
    safe_disk_name = f"{bounded_stem}_{name_hash}{safe_ext}"
    return clean_display, safe_disk_name


def _parse_optional_base_version(data: Dict[str, Any]) -> Optional[int]:
    if "base_version" not in data or data["base_version"] is None or data["base_version"] == "":
        return None
    val = data["base_version"]
    if isinstance(val, bool):
        raise APIError("无效的 base_version 参数", status=400, code="INVALID_BASE_VERSION")
    try:
        iv = int(val)
    except (TypeError, ValueError):
        raise APIError("无效的 base_version 参数", status=400, code="INVALID_BASE_VERSION")
    if iv < 0:
        raise APIError("base_version 不能为负数", status=400, code="INVALID_BASE_VERSION")
    return iv


def _build_html_diff_lines(server_html: str, client_html: str, max_lines: int = 200) -> List[str]:
    def _to_lines(h: str) -> List[str]:
        txt = re.sub(r"<(?:br|/p|/div|/li|/tr|/h[1-6])\b[^>]*>", "\n", h or "", flags=re.IGNORECASE)
        txt = re.sub(r"<[^>]+>", "", txt)
        txt = html_lib.unescape(txt)
        out = [ln.strip() for ln in txt.splitlines() if ln.strip()]
        return out or [""]

    s_lines = _to_lines(server_html)
    c_lines = _to_lines(client_html)
    diff = list(
        difflib.unified_diff(
            s_lines,
            c_lines,
            fromfile="同事最新版",
            tofile="我的修改",
            lineterm="",
            n=2,
        )
    )
    if not diff and (server_html or "") != (client_html or ""):
        diff = list(
            difflib.unified_diff(
                (server_html or "").splitlines(),
                (client_html or "").splitlines(),
                fromfile="同事最新版(HTML)",
                tofile="我的修改(HTML)",
                lineterm="",
                n=1,
            )
        )
    return diff[:max_lines]


def _validate_slot_input_value(sk: str, cur_slot: Optional[Dict[str, Any]], raw_val: Any) -> None:
    """Validate user-supplied slot/scheme values against NaN/Inf, unparseable text, negative numbers, and DoS ranges."""
    # Allow explicit clearing to missing
    if raw_val is None or (isinstance(raw_val, str) and raw_val.strip() == ""):
        return

    label = str((cur_slot or {}).get("label") or sk)
    if isinstance(raw_val, float) and not math.isfinite(raw_val):
        raise APIError(
            f"参数「{label}」({sk}) 数值必须为有限实数，禁止 NaN/Infinity。",
            status=400,
            code="INVALID_SLOT_VALUE",
        )

    canon = calc_mod.SLOT_ALIASES.get(sk, sk)
    unit = str((cur_slot or {}).get("unit") or "").strip()
    cur_vtype = str((cur_slot or {}).get("value_type") or (cur_slot or {}).get("type") or "").strip().lower()
    if cur_vtype in {"text", "enum", "boolean"}:
        return
    is_numeric_slot = (
        canon not in _TEXT_SLOT_KEYS
        and sk not in _TEXT_SLOT_KEYS
        and (
            cur_vtype in {"number", "int"}
            or canon in _NUMERIC_SLOT_KEYS
            or sk in _NUMERIC_SLOT_KEYS
            or unit in _NUMERIC_UNITS
        )
    )
    if not is_numeric_slot:
        return

    if isinstance(raw_val, bool):
        raise APIError(
            f"参数「{label}」({sk}) 必须为有效数值，不能为布尔值。",
            status=400,
            code="INVALID_SLOT_VALUE",
        )

    num = calc_mod.parse_numeric(raw_val)
    if num is None or not math.isfinite(num):
        raise APIError(
            f"参数「{label}」({sk}) 必须为有效有限数值，当前输入「{raw_val}」无法解析。",
            status=400,
            code="INVALID_SLOT_VALUE",
        )
    if num < 0:
        raise APIError(
            f"参数「{label}」({sk}) 工程数值不能为负数（当前输入：{raw_val}）。",
            status=400,
            code="INVALID_SLOT_VALUE",
        )
    if abs(num) > 1e12:
        raise APIError(
            f"参数「{label}」({sk}) 数值超出合理工程上限（当前输入：{raw_val}）。",
            status=400,
            code="INVALID_SLOT_VALUE",
        )
    if canon == "bond_term_years" and (num < 1 or num > 50):
        raise APIError(
            f"专项债期限 ({sk}) 须在 1–50 年合理范围内（当前输入：{raw_val}）。",
            status=400,
            code="INVALID_SLOT_VALUE",
        )
    if canon == "duration_months" and num > 600:
        raise APIError(
            f"建设工期 ({sk}) 须在 0–600 个月合理范围内（当前输入：{raw_val}）。",
            status=400,
            code="INVALID_SLOT_VALUE",
        )


def _parse_multipart_list(content_type: str, body: bytes) -> Tuple[Dict[str, str], List[Tuple[str, str, bytes]]]:
    """Parse multipart/form-data preserving ALL repeated file parts (e.g. multiple 'files' fields)."""
    fields: Dict[str, str] = {}
    file_parts: List[Tuple[str, str, bytes]] = []
    header_blob = f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("latin-1", errors="ignore")
    msg = email.parser.BytesParser(policy=email.policy.default).parsebytes(header_blob + body)
    if not msg.is_multipart():
        return fields, file_parts
    for part in msg.iter_parts():
        disp = part.get("Content-Disposition", "")
        if not disp:
            continue
        name = part.get_param("name", header="content-disposition") or ""
        filename = part.get_filename()
        # Handle raw UTF-8 filename inside Content-Disposition if needed
        if filename and "utf-8''" in disp.lower():
            m_fn = re.search(r"filename\*=UTF-8''([^;\s]+)", disp, flags=re.IGNORECASE)
            if m_fn:
                filename = urllib.parse.unquote(m_fn.group(1))
        payload = part.get_payload(decode=True)
        if payload is None:
            raw_p = part.get_payload()
            payload = raw_p.encode("utf-8") if isinstance(raw_p, str) else b""
        if filename:
            file_parts.append((name or "file", filename, payload))
        elif name:
            fields[name] = payload.decode("utf-8", errors="replace").strip()
    return fields, file_parts


def _parse_multipart(content_type: str, body: bytes) -> Tuple[Dict[str, str], Dict[str, Tuple[str, bytes]]]:
    """Parse multipart/form-data cleanly using stdlib email.parser (Python 3.8-3.13 compatible)."""
    fields, file_parts = _parse_multipart_list(content_type, body)
    files: Dict[str, Tuple[str, bytes]] = {}
    for idx, (name, filename, payload) in enumerate(file_parts):
        key = name if name not in files else f"{name}_{idx}"
        files[key] = (filename, payload)
    return fields, files


def _classify_folder_cat(filename: str) -> str:
    """Smart Chinese keyword auto-classifier for multi-file batch uploads."""
    fn = str(filename or "").strip()
    if re.search(r"(纪要|评审|变更|优化|审查意见|复核|联审|v2|V2|修改|调增|调整)", fn):
        return "专家评审纪要"
    if re.search(r"(批复|建议书|立项|规划条件|选址|用地预审|红线|发改|土地|控规)", fn):
        return "立项与规划批复"
    if re.search(r"(地勘|岩土|勘察|环评|交评|水评|能评|稳评|绿建|热响应|专项意见|防辐射|地震|评估)", fn):
        return "地勘与专项评估"
    return "方案设计提资"


def _build_content_disposition(filename: str, fallback_ascii: str) -> str:
    quoted = urllib.parse.quote(filename, safe="")
    raw_fb = str(fallback_ascii or "download").strip()
    fb_path = Path(raw_fb)
    ext = re.sub(r"[^A-Za-z0-9.]+", "", fb_path.suffix)
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", fb_path.stem).strip("._-")
    if not stem:
        stem = "download"
    safe_ascii = f"{stem}{ext}"
    return f'attachment; filename="{safe_ascii}"; filename*=UTF-8\'\'{quoted}'


# `sanitize_block_html` is implemented in `backend/db.py` (v0.9.14 [D-06] defense-in-depth)
# and re-exported here for backwards compatibility.


class _FallbackAIEngine:
    """Minimal safe stub used only if AIEngine import fails."""

    def __init__(self, db: WorkbenchDB, config: WorkbenchConfig):
        self.db = db
        self.config = config

    def is_configured(self) -> Dict[str, Any]:
        return {"configured": False, "fast_model": "deepseek-chat", "strong_model": "deepseek-reasoner", "tavily_configured": False}

    def extract_file_slots(self, project_id: str, file_rec: Dict[str, Any], parsed_pages: List[Dict[str, str]], existing_slots: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        return []

    def chat(self, project_id: str, message: str, chapter_id: Optional[str] = None, selected_block_id: Optional[str] = None) -> Dict[str, Any]:
        return {"reply": "AI 引擎未配置 DeepSeek Key，当前仅运行确定性功能。", "model": "fallback", "actions": []}

    def run_slash_command(self, project_id: str, cmd: str, arg: str = "", chapter_id: Optional[str] = None, block_id: Optional[str] = None) -> Dict[str, Any]:
        return {
            "cmd": cmd,
            "ok": False,
            "message": f"AI 引擎未配置或加载失败，无法执行命令 {cmd}。",
            "action": None,
            "actions": [],
            "data": {},
            "llm_error": "ai_engine_unavailable",
        }

    def write_chapter(self, project_id: str, chapter_id: str, mode: str = "full", verify_fn: Any = None) -> Dict[str, Any]:
        return {
            "chapter_id": chapter_id,
            "mode": mode,
            "model": "fallback",
            "ok": False,
            "llm_error": "ai_engine_unavailable",
            "heal_rounds": 0,
            "lint_summary": {"pass": False},
            "blocks": self.db.get_chapter_blocks(project_id, chapter_id),
            "suggestions_created": 0,
        }

    def start_wave_job(self, project_id: str, chapters: Optional[List[str]] = None, mode: str = "full") -> Dict[str, Any]:
        chs = [
            {
                "chapter_id": c["id"],
                "wave": c["wave"],
                "status": "error",
                "model": "fallback",
                "elapsed_s": 0.0,
                "heal_rounds": 0,
                "lint_pass": False,
                "error": "AI 引擎未配置",
            }
            for c in self.db.list_chapters(project_id)
        ]
        job = self.db.create_wave_job(project_id, chs)
        return self.db.update_wave_job(project_id, job["id"], status="error", current_wave=0, chapters=chs, finished_at=utc_now()) or job

    def run_blind_review(self, project_id: str, chapter_id: Optional[str] = None) -> Dict[str, Any]:
        return self.db.save_blind_review(project_id, {"chapter_id": chapter_id or "", "model": "fallback", "summary": "AI 引擎未配置", "items": []})

    def run_custom_rubric(self, project_id: str, rubric_item: Dict[str, Any]) -> Dict[str, Any]:
        return {"status": "warn", "finding_detail": "AI 引擎未配置，请人工核查。", "suggested_patch_block_id": "", "suggested_patch_html": ""}

    def tavily_policy_search(self, project_id: str, query: Optional[str] = None) -> List[Dict[str, Any]]:
        return []

    def stream_plate_command(self, project_id: str, payload: Dict[str, Any]) -> Any:
        yield {"type": "start", "messageId": make_id("msg")}
        yield {"type": "error", "errorText": "AI 引擎未配置 DeepSeek Key，无法执行 Plate AI 流式指令。"}
        yield {"type": "finish", "finishReason": "error"}

    def complete_plate_copilot(
        self,
        project_id: str,
        prompt: str,
        system: str = "",
        block_id: Optional[str] = None,
        chapter_id: Optional[str] = None,
    ) -> str:
        return "0"

    def stream_rewrite_block(
        self,
        project_id: str,
        block_id: str,
        action: str = "simplify",
        instruction: str = "",
        selected_text: str = "",
        apply_mode: str = "preview",
    ) -> Any:
        yield {
            "type": "error",
            "message": "AI 引擎未配置 DeepSeek Key，无法执行段落流式改写。",
            "action": action,
            "block_id": block_id,
        }


class WorkbenchApp:
    """Application container holding WorkbenchConfig, WorkbenchDB, and AIEngine."""

    def __init__(self, config: WorkbenchConfig, ai_engine: Any = None, auto_seed_demo: bool = True):
        self.config = config
        self.db = WorkbenchDB(config)
        self.standards_graph = StandardsGraphEngine(config.packs_dir)
        self.precedent_vault = PrecedentVault(
            cases_dir=self.config.data_dir / "precedent_vault" / "cases",
            packs_dir=self.config.packs_dir,
        )
        self._read_cache_lock = threading.Lock()
        self._read_cache: Dict[Tuple[str, str], Tuple[Tuple[int, int, str], bytes]] = {}
        self._read_cache_max = 256
        self._wave_locks_guard = threading.Lock()
        self._wave_project_locks: Dict[str, threading.Lock] = {}
        if ai_engine is not None:
            self.ai = ai_engine
        elif AIEngine is not None:
            self.ai = AIEngine(self.db, config)
        else:
            self.ai = _FallbackAIEngine(self.db, config)
        try:
            setattr(self.ai, "precedent_vault", self.precedent_vault)
        except Exception:
            pass

        if auto_seed_demo:
            self.db.ensure_demo_seeded()
        # Recover any zombie running wave jobs left over from a prior crash/restart ([D-08])
        try:
            self.db.mark_interrupted_wave_jobs()
        except Exception:
            pass

    def _get_wave_lock(self, project_id: str) -> threading.Lock:
        pid = str(project_id)
        with self._wave_locks_guard:
            lk = self._wave_project_locks.get(pid)
            if lk is None:
                lk = threading.Lock()
                self._wave_project_locks[pid] = lk
            return lk

    def _get_project_v110_meta(self, project_id: str) -> Dict[str, Any]:
        default_meta: Dict[str, Any] = {
            "construction_mode": "new",
            "funding_mode": "gov_direct",
            "precedent_case_ids": [],
            "precedent_auto_pair": True,
        }
        try:
            with self.db._connect(self.db.config.meta_db_path, readonly=True) as conn:
                row = conn.execute(
                    "SELECT value FROM system_settings WHERE key = ?",
                    (f"v110_project_meta:{project_id}",),
                ).fetchone()
            if row and row["value"]:
                raw = json.loads(row["value"])
                if isinstance(raw, dict):
                    cm = str(raw.get("construction_mode") or "new").strip().lower()
                    fm = str(raw.get("funding_mode") or "gov_direct").strip().lower()
                    default_meta["construction_mode"] = cm if cm in {"new", "expansion"} else "new"
                    default_meta["funding_mode"] = fm if fm in {"gov_direct", "special_bond"} else "gov_direct"
                    cids = raw.get("precedent_case_ids")
                    default_meta["precedent_case_ids"] = [str(c).strip() for c in cids if str(c).strip()] if isinstance(cids, list) else []
                    default_meta["precedent_auto_pair"] = bool(raw.get("precedent_auto_pair", True))
        except Exception:
            pass
        return default_meta

    def _set_project_v110_meta(self, project_id: str, patch: Dict[str, Any]) -> Dict[str, Any]:
        cur = self._get_project_v110_meta(project_id)
        if "construction_mode" in patch and patch["construction_mode"] is not None:
            cm = str(patch["construction_mode"]).strip().lower()
            if cm not in {"new", "expansion"}:
                raise APIError("construction_mode 仅支持 new 或 expansion", status=400, code="INVALID_CONSTRUCTION_MODE")
            cur["construction_mode"] = cm
        if "funding_mode" in patch and patch["funding_mode"] is not None:
            fm = str(patch["funding_mode"]).strip().lower()
            if fm not in {"gov_direct", "special_bond"}:
                raise APIError("funding_mode 仅支持 gov_direct 或 special_bond", status=400, code="INVALID_FUNDING_MODE")
            cur["funding_mode"] = fm
        if "precedent_case_ids" in patch and patch["precedent_case_ids"] is not None:
            raw_ids = patch["precedent_case_ids"]
            if not isinstance(raw_ids, list):
                raise APIError("precedent_case_ids 必须为数组", status=400, code="INVALID_PRECEDENT_IDS")
            cur["precedent_case_ids"] = [str(c).strip() for c in raw_ids if str(c).strip()]
        if "precedent_auto_pair" in patch and patch["precedent_auto_pair"] is not None:
            cur["precedent_auto_pair"] = bool(patch["precedent_auto_pair"])
        now = utc_now()
        with self.db._connect(self.db.config.meta_db_path) as conn:
            conn.execute(
                """
                INSERT INTO system_settings (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at
                """,
                (f"v110_project_meta:{project_id}", json.dumps(cur, ensure_ascii=False), now),
            )
        self.invalidate_project_cache(project_id)
        return cur

    def _enrich_project(self, proj: Dict[str, Any]) -> Dict[str, Any]:
        out = dict(proj)
        meta = self._get_project_v110_meta(str(out.get("id") or ""))
        out["construction_mode"] = meta["construction_mode"]
        out["funding_mode"] = meta["funding_mode"]
        out["precedent_case_ids"] = meta["precedent_case_ids"]
        out["precedent_auto_pair"] = meta["precedent_auto_pair"]
        return out

    def invalidate_project_cache(self, project_id: str) -> None:
        pid = str(project_id)
        self.db.bump_project_rev(pid)
        with self._read_cache_lock:
            stale_keys = [k for k in self._read_cache if k[0] == pid]
            for k in stale_keys:
                self._read_cache.pop(k, None)

    def _cached_json_get(
        self,
        proj: Dict[str, Any],
        cache_key: str,
        compute_fn: Any,
    ) -> Tuple[int, str, bytes, Dict[str, str]]:
        """Serve pure-computation read-only GET endpoints from (project_rev, graph_rev, updated_at)-versioned RAM cache."""
        pid = str(proj["id"])
        rev = self.db.get_project_rev(pid)
        graph_rev = self.standards_graph.get_graph_rev()
        upd_at = str(proj.get("updated_at") or "")
        version_sig = (rev, graph_rev, upd_at)
        full_key = (pid, cache_key)
        with self._read_cache_lock:
            hit = self._read_cache.get(full_key)
            if hit is not None and hit[0] == version_sig:
                return (
                    200,
                    "application/json; charset=utf-8",
                    hit[1],
                    {"Cache-Control": "no-store", "X-Read-Cache": "HIT"},
                )

        data = compute_fn()
        payload = json.dumps(data, ensure_ascii=False).encode("utf-8")
        # Double-check both project_rev & graph_rev after compute so an in-flight write can never cache stale data
        if self.db.get_project_rev(pid) == rev and self.standards_graph.get_graph_rev() == graph_rev:
            with self._read_cache_lock:
                if len(self._read_cache) >= self._read_cache_max:
                    try:
                        oldest = next(iter(self._read_cache))
                        self._read_cache.pop(oldest, None)
                    except StopIteration:
                        pass
                self._read_cache[full_key] = (version_sig, payload)
        return (
            200,
            "application/json; charset=utf-8",
            payload,
            {"Cache-Control": "no-store", "X-Read-Cache": "MISS"},
        )

    def _require_project(self, project_id: str) -> Dict[str, Any]:
        proj = self.db.get_project(project_id)
        if not proj:
            raise APIError(f"项目不存在: {project_id}", status=404, code="PROJECT_NOT_FOUND")
        return proj

    def _load_reusable_region_modules(self, region_id: str = "beijing-chaoyang") -> Dict[str, Any]:
        """Load regional reusable drafting modules and compute NormWatcher-style freshness status."""
        import datetime as _dt
        clean_rid = re.sub(r"[^a-z0-9_\-]", "", str(region_id or "beijing-chaoyang").lower()) or "beijing-chaoyang"
        candidates = []
        packs_dir = getattr(self.config, "packs_dir", None)
        if packs_dir:
            candidates.append(Path(packs_dir) / "_regions" / clean_rid / "modules.json")
        candidates.append(Path(__file__).resolve().parent.parent / "packs" / "_regions" / clean_rid / "modules.json")
        target_path = next((p for p in candidates if p.is_file()), None)
        if not target_path:
            return {
                "ok": True,
                "region_id": clean_rid,
                "region_name": clean_rid,
                "modules": [],
                "total": 0,
                "stale_count": 0,
            }
        raw = json.loads(target_path.read_text(encoding="utf-8"))
        default_stale = int(raw.get("stale_after_days") or 365)
        today = _dt.date.today()
        modules_out: List[Dict[str, Any]] = []
        stale_count = 0
        for item in raw.get("modules") or []:
            if not isinstance(item, dict) or not item.get("id"):
                continue
            eff_str = str(item.get("effective_date") or "").strip()
            stale_days = int(item.get("stale_after_days") or default_stale)
            age_days = None
            freshness = "fresh"
            if eff_str:
                try:
                    eff_dt = _dt.date.fromisoformat(eff_str[:10])
                    age_days = max(0, (today - eff_dt).days)
                    if age_days > stale_days:
                        freshness = "stale_warn"
                        stale_count += 1
                except ValueError:
                    freshness = "fresh"
            modules_out.append({
                "id": str(item["id"]),
                "title": str(item.get("title") or item["id"]),
                "chapter_id": str(item.get("chapter_id") or "ch05"),
                "category": str(item.get("category") or "通用专项"),
                "effective_date": eff_str,
                "stale_after_days": stale_days,
                "age_days": age_days,
                "freshness": freshness,
                "standards": list(item.get("standards") or []),
                "tags": list(item.get("tags") or []),
                "html_content": str(item.get("html_content") or ""),
                "source_kind": "reusable",
            })
        return {
            "ok": True,
            "region_id": str(raw.get("region_id") or clean_rid),
            "region_name": str(raw.get("region_name") or clean_rid),
            "description": str(raw.get("description") or ""),
            "version": str(raw.get("version") or "1.0.0"),
            "modules": modules_out,
            "total": len(modules_out),
            "stale_count": stale_count,
        }

    def _intake_verbatim_docx(
        self,
        project_id: str,
        filename: str,
        file_bytes: bytes,
        folder_cat: str = "方案设计提资",
        default_chapter: str = "ch05",
    ) -> Dict[str, Any]:
        """Losslessly assemble a design-institute .docx (prose + complex tables + drawings) into project blocks."""
        self._require_project(project_id)
        clean_filename, safe_name = _sanitize_upload_filename(filename)
        if Path(clean_filename).suffix.lower() != ".docx":
            raise APIError("设计院方案原文直嵌当前仅支持 .docx 文件", status=400, code="INVALID_FILE_TYPE")
        try:
            doc_parser.validate_uploaded_file(clean_filename, file_bytes)
            bundle = verbatim_ingest.extract_docx_verbatim_bundle(
                file_bytes,
                filename=clean_filename,
                default_chapter=default_chapter or "ch05",
            )
        except ValueError as exc:
            raise APIError(str(exc), status=400, code="INVALID_DOCUMENT")

        # 1. Persist original file & project_files row
        uploads_dir = self.db.project_uploads_dir(project_id)
        fid = make_id("file")
        stored_path = uploads_dir / f"{fid}_{safe_name}"
        stored_path.write_bytes(file_bytes)
        sha = doc_parser.compute_sha256(file_bytes)
        file_rec = self.db.insert_file(
            project_id,
            {
                "id": fid,
                "folder_cat": folder_cat or "方案设计提资",
                "filename": clean_filename,
                "stored_path": str(stored_path),
                "ext": ".docx",
                "size_bytes": len(file_bytes),
                "page_count": max(1, len(bundle["sections"])),
                "sha256": sha,
                "status": "parsed",
                "target_scope": {"mode": "scoped", "chapters": list(dict.fromkeys(s["chapter_id"] for s in bundle["sections"])), "subsections": []},
            },
        )

        # 2. Persist extracted embedded drawings/images into media_assets
        media_dir = self.db.project_media_dir(project_id, create=True)
        temp_to_asset: Dict[str, Dict[str, Any]] = {}
        saved_assets: List[Dict[str, Any]] = []
        existing_media_count = len(self.db.list_media_assets(project_id))
        for i_idx, im in enumerate(bundle["images"], start=1):
            rel_name = f"{im['temp_key']}{im['ext']}"
            fpath = media_dir / rel_name
            if not fpath.exists():
                fpath.write_bytes(im["bytes"])
            fig_no = str(im.get("fig_no") or f"附图-{existing_media_count + i_idx:02d}")
            saved = self.db.upsert_media_asset(
                project_id,
                {
                    "id": im["temp_key"],
                    "source_file_id": fid,
                    "asset_kind": im.get("asset_kind") or "drawing",
                    "fig_no": fig_no,
                    "caption": im.get("caption") or Path(im["orig_name"]).stem,
                    "target_chapter": im.get("target_chapter") or default_chapter,
                    "mime_type": im["mime_type"],
                    "rel_path": rel_name,
                    "width": im["width"],
                    "height": im["height"],
                    "size_bytes": im["size_bytes"],
                    "sha256": im["sha256"],
                },
            )
            temp_to_asset[im["temp_key"]] = saved
            saved_assets.append(saved)

        # 3. Light-touch slot-chip binding & atomic upsert of verbatim blocks (strictly honoring locked=1!)
        slots_map = {s["slot_key"]: s for s in self.db.list_slots(project_id)}
        api_prefix = f"/apps/1212zz-writing/api/projects/{project_id}"
        assembled_blocks: List[Dict[str, Any]] = []
        locked_suggestions: List[Dict[str, Any]] = []

        # Group sections by target chapter and replace any lone default skeleton block safely
        chapter_cache: Dict[str, List[Dict[str, Any]]] = {}
        for sec in bundle["sections"]:
            cid = str(sec["chapter_id"] or default_chapter)
            if cid not in chapter_cache:
                chapter_cache[cid] = self.db.get_chapter_blocks(project_id, cid)
            ch_blocks = chapter_cache[cid]

            raw_html = sec.get("html_content") or ""
            calibrated_html, matched_slots = verbatim_ingest.calibrate_verbatim_html_with_slots(
                raw_html,
                slots_map,
                api_base_prefix=api_prefix,
                temp_to_asset=temp_to_asset,
            )
            has_conflict = bool(sec.get("table_conflicts"))
            has_gap = bool(sec.get("missing_gaps"))
            stage_val = "pending" if (has_conflict or has_gap) else "ready"
            blank_meta: Optional[Dict[str, Any]] = None
            if has_conflict:
                c0 = sec["table_conflicts"][0]
                blank_meta = {
                    "kind": "table_conflict",
                    "prompt": f"原件存在 {c0['occurrence_count']} 版同名冲突表《{c0['caption']}》，请专业人员核实裁决后再定稿。",
                    "conflicts": sec["table_conflicts"],
                }
            elif has_gap:
                g0 = sec["missing_gaps"][0]
                blank_meta = {
                    "kind": "design_gap",
                    "prompt": g0["action_hint"],
                    "gaps": sec["missing_gaps"],
                }

            sec_title = str(sec["title"] or "设计专业说明")
            norm_title = re.sub(r"[\s·:：]+", "", sec_title).lower()
            existing_match = next(
                (b for b in ch_blocks if re.sub(r"[\s·:：]+", "", str(b.get("title") or "")).lower() == norm_title),
                None,
            )
            if existing_match and existing_match.get("locked"):
                sug_obj = {
                    "id": make_id("sug_verb"),
                    "source": "verbatim_ingest",
                    "reason": f"设计院原件《{clean_filename}》包含同名修订内容（保留锁段原文未自动覆写）",
                    "old_excerpt": re.sub(r"<[^>]+>", " ", existing_match.get("html_content") or "")[:200],
                    "new_excerpt": sec.get("plain_text", "")[:220],
                    "proposed_html": calibrated_html,
                    "changed_slots": matched_slots,
                    "verdict": "verbatim_patch",
                    "created_at": utc_now(),
                }
                self.db.set_block_suggestion(project_id, existing_match["id"], sug_obj)
                locked_suggestions.append({"block_id": existing_match["id"], "chapter_id": cid, "title": sec_title})
                continue

            # Deterministic id keyed by file + chapter + seq so re-uploading stays neat
            if existing_match:
                bid = str(existing_match["id"])
                seq_val = int(existing_match["seq"])
            else:
                bid = f"verb_{cid}_{fid[-6:]}_{int(sec['seq_hint']):02d}"
                seq_val = max((int(b.get("seq") or 0) for b in ch_blocks), default=0) + 1

            saved_blk = self.db.upsert_block(
                project_id,
                {
                    "id": bid,
                    "chapter_id": cid,
                    "seq": seq_val,
                    "title": sec_title,
                    "stage": stage_val,
                    "owner": "human",
                    "locked": False,
                    "html_content": calibrated_html,
                    "slot_keys": matched_slots,
                    "blank_meta": blank_meta,
                    "source_kind": "input",
                    "source_file_id": fid,
                },
            )
            if not existing_match:
                ch_blocks.append(saved_blk)
            else:
                chapter_cache[cid] = [saved_blk if b["id"] == bid else b for b in ch_blocks]
            assembled_blocks.append(
                {
                    "id": saved_blk["id"],
                    "chapter_id": cid,
                    "title": sec_title,
                    "stage": stage_val,
                    "chars": sec["char_count"],
                    "tables_count": sec["tables_count"],
                    "images_count": sec["images_count"],
                    "has_conflict": has_conflict,
                    "has_gap": has_gap,
                }
            )

        self.db.log_decision(
            project_id,
            "verbatim_ingest",
            "file",
            fid,
            {
                "filename": clean_filename,
                "sections_count": len(assembled_blocks),
                "total_chars": bundle["total_chars"],
                "total_tables": bundle["total_tables"],
                "total_images": len(saved_assets),
                "table_conflicts_count": len(bundle["table_conflicts"]),
                "missing_gaps_count": len(bundle["missing_gaps"]),
                "superseded_standards_count": len(bundle["superseded_standards"]),
            },
            actor="human",
        )
        return {
            "ok": True,
            "import_mode": "verbatim",
            "file": file_rec,
            "sections_assembled": len(assembled_blocks),
            "locked_suggestions": locked_suggestions,
            "blocks": assembled_blocks,
            "media_assets": saved_assets,
            "total_chars": bundle["total_chars"],
            "total_tables": bundle["total_tables"],
            "total_images": len(saved_assets),
            "table_conflicts": bundle["table_conflicts"],
            "missing_gaps": bundle["missing_gaps"],
            "superseded_standards": bundle["superseded_standards"],
            "chapters_touched": list(dict.fromkeys(b["chapter_id"] for b in assembled_blocks)),
        }

    def _intake_single_file(
        self,
        project_id: str,
        filename: str,
        file_bytes: bytes,
        folder_cat: str = "方案设计提资",
        target_scope: Any = None,
    ) -> Dict[str, Any]:
        self._require_project(project_id)
        scope = normalize_target_scope(target_scope)
        clean_filename, safe_name = _sanitize_upload_filename(filename)
        # Strict extension whitelist + magic-byte + OOXML zip-bomb/XXE guard before writing to disk (v0.9.14 [D-04])
        try:
            doc_parser.validate_uploaded_file(clean_filename, file_bytes)
        except ValueError as exc:
            msg = str(exc)
            err_code = (
                "INVALID_FILE_TYPE"
                if ("不支持的文件类型" in msg or "不匹配" in msg or "并非有效 PDF" in msg or "可执行载荷" in msg)
                else "INVALID_DOCUMENT"
            )
            raise APIError(msg, status=400, code=err_code)
        ocr_cb = getattr(self.ai, "ocr_pdf_pages", None) if self.ai is not None else None
        try:
            pages, parse_meta = doc_parser.parse_document_bytes_with_meta(clean_filename, file_bytes, ocr_callback=ocr_cb)
        except ValueError as exc:
            raise APIError(str(exc), status=400, code="INVALID_DOCUMENT")

        uploads_dir = self.db.project_uploads_dir(project_id)
        fid = make_id("file")
        stored_path = uploads_dir / f"{fid}_{safe_name}"
        stored_path.write_bytes(file_bytes)
        sha = doc_parser.compute_sha256(file_bytes)
        ext = Path(clean_filename).suffix.lower() or ".txt"

        file_rec = self.db.insert_file(
            project_id,
            {
                "id": fid,
                "folder_cat": folder_cat or "方案设计提资",
                "filename": clean_filename,
                "stored_path": str(stored_path),
                "ext": ext,
                "size_bytes": len(file_bytes),
                "page_count": len(pages),
                "sha256": sha,
                "status": "active",
                "note": f"已解析 {len(pages)} 页，抽取中...",
                "extracted_text": pages,
                "target_scope": scope,
            },
        )

        existing_slots = self.db.list_slots(project_id)
        allowed_keys = self.db.resolve_scope_slot_keys(project_id, scope) if scope["mode"] == "scoped" else None
        extraction_slots = (
            [s for s in existing_slots if s["slot_key"] in allowed_keys]
            if allowed_keys is not None
            else existing_slots
        )

        regex_cands = doc_parser.extract_slots_deterministic(pages, extraction_slots)
        ai_cands: List[Dict[str, Any]] = []
        try:
            if self.ai is not None and hasattr(self.ai, "extract_file_slots"):
                try:
                    ai_cands = (
                        self.ai.extract_file_slots(
                            project_id,
                            file_rec,
                            pages,
                            extraction_slots,
                            target_scope=scope,
                        )
                        or []
                    )
                except TypeError:
                    ai_cands = self.ai.extract_file_slots(project_id, file_rec, pages, extraction_slots) or []
        except Exception:
            ai_cands = []

        merged = doc_parser.merge_extractions(ai_cands, regex_cands)
        if allowed_keys is not None:
            merged = [
                c
                for c in merged
                if (c.get("slot_key") in allowed_keys)
                or (calc_mod.SLOT_ALIASES.get(str(c.get("slot_key") or ""), "") in allowed_keys)
            ]

        diffs = doc_parser.build_intake_diffs(file_rec, merged, existing_slots)
        saved_diffs = [self.db.insert_file_diff(project_id, d) for d in diffs]

        pending_cnt = sum(1 for d in saved_diffs if d["decision"] == "pending" and d["diff_kind"] != "UNCHANGED")
        scope_prefix = "【定向提资】" if scope["mode"] == "scoped" else ""
        if parse_meta.get("is_scanned_pdf") and parse_meta.get("ocr_status") == "needs_ocr":
            note = f"{scope_prefix}扫描件 PDF（第 {','.join(str(p) for p in parse_meta['scanned_pages'][:6])} 页无文字层，待 OCR/手工补录）"
        elif pending_cnt > 0:
            note = f"{scope_prefix}待确认差异 {pending_cnt} 项"
        else:
            note = f"{scope_prefix}已解析 {len(pages)} 页（{len(saved_diffs)} 项一致）"
        self.db.update_file_status(project_id, fid, note=note)
        file_rec = self.db.get_file(project_id, fid) or file_rec
        scoped_cnt = len(allowed_keys) if allowed_keys is not None else len(existing_slots)
        self.db.log_decision(
            project_id,
            "upload_file",
            "file",
            fid,
            {
                "filename": filename,
                "diffs": len(saved_diffs),
                "target_scope": scope,
                "scoped_slot_count": scoped_cnt,
                "is_scanned_pdf": parse_meta.get("is_scanned_pdf", False),
                "ocr_status": parse_meta.get("ocr_status", "not_needed"),
            },
            actor="human",
        )
        return {
            "file": file_rec,
            "diffs": saved_diffs,
            "pages_count": len(pages),
            "target_scope": scope,
            "scoped_slot_count": scoped_cnt,
            "is_scanned_pdf": bool(parse_meta.get("is_scanned_pdf")),
            "scanned_pages": list(parse_meta.get("scanned_pages") or []),
            "ocr_status": str(parse_meta.get("ocr_status") or "not_needed"),
            "extracted_chars": int(parse_meta.get("extracted_chars") or 0),
            "ocr_warning": str(parse_meta.get("warning") or ""),
        }

    def _apply_file_diffs(self, project_id: str, file_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        self._require_project(project_id)
        file_rec = self.db.get_file(project_id, file_id)
        if not file_rec:
            raise APIError(f"文件不存在: {file_id}", status=404, code="FILE_NOT_FOUND")

        diffs = self.db.list_file_diffs(project_id, file_id)
        raw_dec = payload.get("decisions")
        dec_map: Dict[str, str] = {}
        if isinstance(raw_dec, list):
            for item in raw_dec:
                if isinstance(item, dict) and item.get("diff_id"):
                    dec_map[str(item["diff_id"])] = str(item.get("decision") or "adopt")
        elif isinstance(raw_dec, dict):
            for k, v in raw_dec.items():
                dec_map[str(k)] = str(v)

        # Auto-save pre-apply safety snapshot whenever any diff will be adopted
        will_adopt = any(
            d["diff_kind"] != "UNCHANGED"
            and (
                dec_map.get(d["id"]) == "adopt"
                or (dec_map.get(d["id"]) is None and raw_dec is None and d["decision"] == "pending")
            )
            for d in diffs
        )
        if will_adopt:
            try:
                self.db.create_snapshot(
                    project_id,
                    label=f"提资差异采纳前自动备份（{file_rec['filename']}）",
                    trigger_type="auto_diff",
                    vitals=calc_mod.compute_vitals(self.db, project_id),
                )
            except Exception:
                pass

        all_files = self.db.list_files(project_id)
        applied_count = 0
        ask_client_count = 0
        skipped_locked_slots: List[str] = []
        explicit_changed: Dict[str, Tuple[Any, Any]] = {}
        superseded_names = set()

        for d in diffs:
            if d["diff_kind"] == "UNCHANGED":
                continue
            dec = dec_map.get(d["id"])
            if dec is None:
                # Default pending diffs to 'adopt' only when caller passed no explicit decisions list
                if raw_dec is None and d["decision"] == "pending":
                    dec = "adopt"
                else:
                    continue
            if dec not in {"adopt", "keep", "ask_client"}:
                dec = "keep"

            if dec == "adopt":
                cur_slot = self.db.get_slot(project_id, d["slot_key"])
                if cur_slot and cur_slot.get("locked"):
                    # Enforce slot freeze lock: never overwrite a frozen parameter silently
                    self.db.update_file_diff_decision(project_id, d["id"], "keep")
                    skipped_locked_slots.append(d["slot_key"])
                    continue
                self.db.update_file_diff_decision(project_id, d["id"], "adopt")
                old_val = cur_slot["value"] if cur_slot else d.get("old_val")
                old_src = (cur_slot or {}).get("source_file", "")
                if old_src and old_src != file_rec["filename"]:
                    superseded_names.add(old_src)
                self.db.upsert_slot(
                    project_id,
                    d["slot_key"],
                    label=d.get("slot_label") or (cur_slot["label"] if cur_slot else d["slot_key"]),
                    value=d["new_val"],
                    unit=d.get("unit") or (cur_slot["unit"] if cur_slot else ""),
                    status="confirmed",
                    owner="human",
                    source_file=file_rec["filename"],
                    source_page=d.get("page") or "",
                    source_quote=d.get("quote") or "",
                )
                explicit_changed[d["slot_key"]] = (old_val, d["new_val"])
                applied_count += 1
            elif dec == "ask_client":
                self.db.update_file_diff_decision(project_id, d["id"], "ask_client")
                ask_client_count += 1
            else:
                self.db.update_file_diff_decision(project_id, d["id"], "keep")

        # Mark superseded older files that were replaced by this newer document
        for fl in all_files:
            if fl["id"] != file_id and fl["status"] == "active" and fl["filename"] in superseded_names:
                self.db.update_file_status(project_id, fl["id"], status="superseded", note=f"已被《{file_rec['filename']}》更新替代")

        note_parts = [f"已确认应用 {applied_count} 项"]
        if skipped_locked_slots:
            note_parts.append(f"跳过已锁定参数 {len(skipped_locked_slots)} 项")
        self.db.update_file_status(project_id, file_id, status="active", note="，".join(note_parts))
        recalc = calc_mod.recalc_project(self.db, project_id, explicit_changed=explicit_changed, create_suggestions_for_locked=True)
        self.db.log_decision(
            project_id,
            "apply_file_diffs",
            "file",
            file_id,
            {
                "applied_count": applied_count,
                "ask_client_count": ask_client_count,
                "skipped_locked_slots": skipped_locked_slots,
                "changed_keys": list(explicit_changed.keys()),
            },
            actor="human",
        )
        return {
            "applied_count": applied_count,
            "ask_client_count": ask_client_count,
            "skipped_locked_slots": skipped_locked_slots,
            "recalc": recalc,
            "slots": recalc["slots"],
            "vitals": recalc["vitals"],
            "sensitivity": recalc["sensitivity"],
        }

    def _match_comment_to_block(
        self,
        comment: Dict[str, Any],
        blocks: List[Dict[str, Any]],
        chapters: List[Dict[str, Any]],
    ) -> Tuple[str, str, str]:
        """Deterministically map an extracted Word comment to the best (chapter_id, block_id, block_title)."""
        cn_num_map = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
        hint_chapter_id = ""
        hint_sources = [
            comment.get("chapter_hint") or "",
            comment.get("section_hint") or "",
            comment.get("anchor_text") or "",
            comment.get("comment_text") or "",
        ]
        for hs in hint_sources:
            m_ch = re.search(r"第\s*([0-9]{1,2}|[一二三四五六七八九十])\s*章", hs)
            if m_ch:
                raw_n = m_ch.group(1)
                n = cn_num_map.get(raw_n) if raw_n in cn_num_map else int(raw_n)
                if 1 <= n <= 10:
                    hint_chapter_id = f"ch{n:02d}"
                    break
            m_sec = re.search(r"\b(10|[1-9])\.\d+", hs)
            if m_sec:
                n = int(m_sec.group(1))
                if 1 <= n <= 10:
                    hint_chapter_id = f"ch{n:02d}"
                    break

        if not blocks:
            ch_id = hint_chapter_id or (chapters[0]["id"] if chapters else "ch01")
            return ch_id, "", ""

        def _bigrams(s: str) -> set:
            clean = re.sub(r"<[^>]+>", " ", s or "")
            runs = re.findall(r"[\u4e00-\u9fff]{2,}|[a-zA-Z0-9]{2,}", clean.lower())
            out = set()
            for r in runs:
                if re.match(r"^[a-z0-9]+$", r):
                    out.add(r)
                else:
                    for i in range(len(r) - 1):
                        out.add(r[i : i + 2])
            return out

        sec_hint = (comment.get("section_hint") or "").strip()
        anchor_text = (comment.get("anchor_text") or "").strip()
        comment_text = (comment.get("comment_text") or "").strip()
        anchor_bg = _bigrams(anchor_text)
        comment_bg = _bigrams(comment_text)

        best_blk = blocks[0]
        best_score = -1.0
        for blk in blocks:
            score = 0.0
            b_title = blk.get("title") or ""
            b_plain = re.sub(r"<[^>]+>", " ", blk.get("html_content") or "")
            if hint_chapter_id and blk["chapter_id"] == hint_chapter_id:
                score += 40.0
            if sec_hint:
                sec_clean = re.sub(r"\[人工定稿锁定\]", "", sec_hint).strip()
                if sec_clean and (sec_clean in b_title or b_title in sec_clean):
                    score += 65.0
                else:
                    m_bsec = re.match(r"^(\d+\.\d+(?:\.\d+)?)", b_title.strip())
                    m_ssec = re.match(r"^(\d+\.\d+(?:\.\d+)?)", sec_clean)
                    if m_bsec and m_ssec and m_bsec.group(1) == m_ssec.group(1):
                        score += 60.0
            if anchor_text:
                a_short = re.sub(r"\s+", "", anchor_text)[:24]
                if len(a_short) >= 6 and a_short in re.sub(r"\s+", "", b_plain):
                    score += 55.0
                b_bg = _bigrams(b_title + " " + b_plain)
                if anchor_bg and b_bg:
                    score += min(35.0, 35.0 * len(anchor_bg & b_bg) / max(1, len(anchor_bg)))
            if comment_bg:
                b_bg = _bigrams(b_title + " " + b_plain)
                if b_bg:
                    score += min(20.0, 20.0 * len(comment_bg & b_bg) / max(1, len(comment_bg)))
            if score > best_score:
                best_score = score
                best_blk = blk

        return best_blk["chapter_id"], best_blk["id"], best_blk["title"]

    def _import_docx_comments(
        self,
        project_id: str,
        filename: str,
        file_bytes: bytes,
        generate_patches: bool = True,
    ) -> Dict[str, Any]:
        self._require_project(project_id)
        try:
            raw_comments = doc_parser.extract_docx_comments(file_bytes)
        except ValueError as exc:
            raise APIError(str(exc), status=400, code="INVALID_DOCUMENT")
        blocks = self.db.get_all_blocks(project_id)
        chapters = self.db.list_chapters(project_id)

        matched: List[Dict[str, Any]] = []
        for c in raw_comments:
            ch_id, blk_id, blk_title = self._match_comment_to_block(c, blocks, chapters)
            matched.append(
                {
                    "comment_id": c["comment_id"],
                    "author": c["author"],
                    "date": c["date"],
                    "comment_text": c["comment_text"],
                    "anchor_text": c["anchor_text"],
                    "chapter_hint": c.get("chapter_hint", ""),
                    "section_hint": c.get("section_hint", ""),
                    "chapter_id": ch_id,
                    "block_id": blk_id,
                    "block_title": blk_title,
                }
            )

        self.db.log_decision(
            project_id,
            "import_docx_comments",
            "comments",
            project_id,
            {"filename": filename, "count": len(matched), "generate_patches": generate_patches},
            actor="human",
        )

        ai_suggestions_by_cid: Dict[str, Dict[str, Any]] = {}
        ai_global_err = ""
        if generate_patches and matched:
            if self.ai is not None and hasattr(self.ai, "process_docx_comments"):
                try:
                    ai_out = self.ai.process_docx_comments(project_id, matched) or []
                    if isinstance(ai_out, list):
                        for item in ai_out:
                            if isinstance(item, dict) and item.get("comment_id"):
                                ai_suggestions_by_cid[str(item["comment_id"])] = item
                except Exception as exc:
                    ai_suggestions_by_cid = {}
                    ai_global_err = f"AI 批注处理异常: {type(exc).__name__}: {exc}"
            else:
                ai_global_err = "当前 AI 引擎未启用 process_docx_comments"

        # Group comments by block_id so multiple comments targeting the SAME block merge cleanly instead of overwriting!
        groups_by_bid: Dict[str, List[Dict[str, Any]]] = {}
        for item in matched:
            groups_by_bid.setdefault(item["block_id"] or "", []).append(item)

        sug_by_bid: Dict[str, Tuple[Optional[Dict[str, Any]], bool, str]] = {}
        if generate_patches:
            for bid, grp in groups_by_bid.items():
                if not bid:
                    continue
                cur_blk = self.db.get_block(project_id, bid)
                if not cur_blk:
                    continue
                orig_html = cur_blk.get("html_content") or ""
                plain_old = re.sub(r"<[^>]+>", " ", orig_html).strip()

                if len(grp) == 1:
                    item0 = grp[0]
                    cid0 = item0["comment_id"]
                    ai_item = ai_suggestions_by_cid.get(cid0) or {}
                    fb_reason = str(ai_item.get("ai_fallback_reason") or ai_item.get("llm_error") or "")
                    if isinstance(ai_item.get("suggestion"), dict):
                        s_obj = dict(ai_item["suggestion"])
                        s_obj["source"] = "docx_comment"
                        s_obj.setdefault("comment_id", cid0)
                        s_obj.setdefault("comment_ids", [cid0])
                        if fb_reason and not s_obj.get("ai_fallback_reason"):
                            s_obj["ai_fallback_reason"] = fb_reason
                        self.db.set_block_suggestion(project_id, bid, s_obj)
                        sug_by_bid[bid] = (s_obj, True, fb_reason)
                    elif cur_blk.get("suggestion") and ai_item.get("suggestion_created"):
                        s_obj = dict(cur_blk["suggestion"])
                        s_obj["source"] = "docx_comment"
                        s_obj.setdefault("comment_id", cid0)
                        s_obj.setdefault("comment_ids", [cid0])
                        self.db.set_block_suggestion(project_id, bid, s_obj)
                        sug_by_bid[bid] = (s_obj, True, fb_reason)
                    else:
                        reason_txt = fb_reason or ai_global_err or "AI 批注改写暂不可用，已整理为人工复核清单建议卡"
                        safe_author0 = html_lib.escape(str(item0.get("author") or "评审专家"))
                        safe_cmt0 = html_lib.escape(str(item0.get("comment_text") or ""))
                        note_html = (
                            f"{orig_html}"
                            f"<p><strong>【待人工核定 · Word 批注（{safe_author0}）】</strong>"
                            f"批注意见：{safe_cmt0}（注：AI 自动改写未就绪，请人工补充具体技术修订后采纳）</p>"
                        )
                        s_obj = {
                            "id": make_id("sug_cmt"),
                            "source": "docx_comment",
                            "reason": f"离线 Word 批注待复核（{item0['author']}：{item0['comment_text'][:80]}）",
                            "comment_id": cid0,
                            "comment_ids": [cid0],
                            "author": item0["author"],
                            "old_excerpt": plain_old[:220],
                            "new_excerpt": f"待按 {item0['author']} 批注核定：{item0['comment_text'][:180]}",
                            "proposed_html": note_html,
                            "ai_fallback_reason": reason_txt,
                            "changed_slots": [],
                            "verdict": "待人工确认",
                            "created_at": utc_now(),
                        }
                        self.db.set_block_suggestion(project_id, bid, s_obj)
                        sug_by_bid[bid] = (s_obj, True, reason_txt)
                else:
                    # Merge all comments for this block cleanly into ONE combined PatchSuggestion!
                    appended_fragments: List[str] = []
                    reasons_list: List[str] = []
                    authors_list: List[str] = []
                    cids_list: List[str] = []
                    fb_reasons: List[str] = []
                    for it in grp:
                        cid_i = it["comment_id"]
                        cids_list.append(cid_i)
                        if it["author"] not in authors_list:
                            authors_list.append(it["author"])
                        ai_it = ai_suggestions_by_cid.get(cid_i) or {}
                        ai_sug = ai_it.get("suggestion") if isinstance(ai_it.get("suggestion"), dict) else None
                        fb_i = str(ai_it.get("ai_fallback_reason") or ai_it.get("llm_error") or "")
                        if ai_sug and ai_sug.get("proposed_html"):
                            p_html = str(ai_sug["proposed_html"])
                            # Extract only the newly appended suffix if AI prefixed orig_html
                            if orig_html and p_html.startswith(orig_html):
                                delta_frag = p_html[len(orig_html) :].strip()
                            else:
                                delta_frag = p_html.strip()
                            if delta_frag:
                                appended_fragments.append(delta_frag)
                            reasons_list.append(f"{it['author']}：{it['comment_text'][:60]}")
                            if fb_i:
                                fb_reasons.append(fb_i)
                        else:
                            r_fb = fb_i or ai_global_err or "AI 批注改写暂不可用，已整理为人工复核清单"
                            fb_reasons.append(r_fb)
                            safe_author_i = html_lib.escape(str(it.get("author") or "评审专家"))
                            safe_cmt_i = html_lib.escape(str(it.get("comment_text") or ""))
                            appended_fragments.append(
                                f"<p><strong>【待人工核定 · Word 批注（{safe_author_i}）】</strong>"
                                f"批注意见：{safe_cmt_i}</p>"
                            )
                            reasons_list.append(f"{it['author']}：{it['comment_text'][:60]}")
                    merged_html = orig_html + ("\n" if orig_html and appended_fragments else "") + "\n".join(appended_fragments)
                    merged_fb = "；".join(dict.fromkeys(fb_reasons))
                    s_obj = {
                        "id": make_id("sug_cmt"),
                        "source": "docx_comment",
                        "reason": f"合并 {len(grp)} 条离线 Word 批注修订建议（{'；'.join(reasons_list)[:140]}）",
                        "comment_id": cids_list[0],
                        "comment_ids": cids_list,
                        "author": " / ".join(authors_list),
                        "old_excerpt": plain_old[:220],
                        "new_excerpt": f"合并 {len(grp)} 条批注修订：{'；'.join(reasons_list)[:200]}",
                        "proposed_html": merged_html,
                        "ai_fallback_reason": merged_fb,
                        "changed_slots": [],
                        "verdict": "待人工确认",
                        "created_at": utc_now(),
                    }
                    self.db.set_block_suggestion(project_id, bid, s_obj)
                    sug_by_bid[bid] = (s_obj, True, merged_fb)

        # Preload existing Plate inline discussions for idempotent, non-destructive bidirectional sync
        existing_discussions = self.db.list_discussions(project_id)
        existing_by_id: Dict[str, Dict[str, Any]] = {
            str(d.get("id") or ""): d for d in existing_discussions if d.get("id")
        }
        existing_texts_by_block: Dict[str, Dict[str, str]] = {}
        for d in existing_discussions:
            d_bid = str(d.get("block_id") or "").strip()
            d_id = str(d.get("id") or "").strip()
            if not d_id:
                continue
            bmap = existing_texts_by_block.setdefault(d_bid, {})
            all_lines: List[str] = []
            for cm in d.get("comments") or []:
                if isinstance(cm, dict):
                    t_norm = re.sub(r"\s+", " ", str(cm.get("text") or cm.get("content") or "")).strip()
                    if t_norm:
                        bmap.setdefault(t_norm, d_id)
                        all_lines.append(t_norm)
            if all_lines:
                bmap.setdefault(" ".join(all_lines), d_id)

        results: List[Dict[str, Any]] = []
        synced_discussions_count = 0
        synced_discussion_ids: List[str] = []
        for item in matched:
            bid = item["block_id"]
            suggestion_obj, suggestion_created, fb_reason = sug_by_bid.get(bid, (None, False, ""))
            persisted = self.db.insert_imported_comment(
                project_id,
                {
                    "id": make_id("imp_cmt"),
                    "filename": filename,
                    "author": item["author"],
                    "chapter_id": item["chapter_id"],
                    "block_id": bid,
                    "block_title": item["block_title"],
                    "target_excerpt": item["anchor_text"],
                    "comment_text": item["comment_text"],
                    "status": "pending",
                    "suggestion_id": str((suggestion_obj or {}).get("id") or ""),
                    "ai_fallback_reason": fb_reason,
                },
            )

            # Sync imported Word comment idempotently into block_discussions (never clobber existing Plate discussions)
            raw_cmt_text = str(item.get("comment_text") or "").strip()
            is_resolved = raw_cmt_text.startswith("[已解决]")
            clean_cmt_text = re.sub(r"^\[已解决\]\s*", "", raw_cmt_text).strip() or raw_cmt_text
            raw_lines = [ln.strip() for ln in clean_cmt_text.splitlines() if ln.strip()]
            primary_text = raw_lines[0] if raw_lines else clean_cmt_text
            norm_primary = re.sub(r"\s+", " ", primary_text).strip()
            norm_full = re.sub(r"\s+", " ", clean_cmt_text).strip()

            sig = "|".join(
                [
                    str(item.get("chapter_id") or "").strip(),
                    str(bid or "").strip(),
                    str(item.get("author") or "").strip(),
                    norm_primary,
                ]
            )
            stable_disc_id = "disc_docx_" + hashlib.sha256(sig.encode("utf-8")).hexdigest()[:12]

            blk_existing_map = existing_texts_by_block.get(str(bid or "").strip(), {})
            discussion_id = ""
            discussion_created = False
            if stable_disc_id in existing_by_id:
                discussion_id = stable_disc_id
            elif norm_primary and norm_primary in blk_existing_map:
                discussion_id = blk_existing_map[norm_primary]
            elif norm_full and norm_full in blk_existing_map:
                discussion_id = blk_existing_map[norm_full]
            elif norm_primary:
                cmt_entries: List[Dict[str, Any]] = [
                    {
                        "id": f"cmt_{stable_disc_id}_0",
                        "author": str(item.get("author") or "审校专家").strip() or "审校专家",
                        "text": primary_text,
                        "created_at": str(item.get("date") or utc_now()),
                        "source": "docx_import",
                        "filename": filename,
                    }
                ]
                for r_idx, extra_ln in enumerate(raw_lines[1:], start=1):
                    m_rep = re.match(r"^↳\s*([^：:]+)[：:]\s*(.+)$", extra_ln)
                    if m_rep:
                        r_auth, r_body = m_rep.group(1).strip(), m_rep.group(2).strip()
                    else:
                        r_auth, r_body = str(item.get("author") or "审校专家").strip() or "审校专家", extra_ln
                    if r_body:
                        cmt_entries.append(
                            {
                                "id": f"cmt_{stable_disc_id}_{r_idx}",
                                "author": r_auth,
                                "text": r_body,
                                "created_at": str(item.get("date") or utc_now()),
                                "source": "docx_import",
                                "filename": filename,
                            }
                        )
                created_disc = self.db.create_discussion(
                    project_id,
                    {
                        "id": stable_disc_id,
                        "chapter_id": item["chapter_id"],
                        "block_id": bid,
                        "anchor_text": str(item.get("anchor_text") or "")[:600],
                        "resolved": is_resolved,
                        "comments": cmt_entries,
                    },
                )
                discussion_id = str(created_disc.get("id") or stable_disc_id)
                discussion_created = True
                synced_discussions_count += 1
                synced_discussion_ids.append(discussion_id)
                existing_by_id[discussion_id] = created_disc
                bmap = existing_texts_by_block.setdefault(str(bid or "").strip(), {})
                bmap[norm_primary] = discussion_id
                if norm_full:
                    bmap[norm_full] = discussion_id

            results.append(
                {
                    **item,
                    "id": persisted["id"],
                    "status": persisted.get("status", "pending"),
                    "suggestion_id": persisted.get("suggestion_id", ""),
                    "discussion_id": discussion_id,
                    "discussion_created": discussion_created,
                    "ai_fallback_reason": fb_reason,
                    "suggestion_created": suggestion_created,
                    "suggestion": suggestion_obj,
                }
            )

        return {
            "imported_count": len(results),
            "synced_discussions_count": synced_discussions_count,
            "synced_discussion_ids": synced_discussion_ids,
            "filename": filename,
            "comments": results,
        }

    # ==================== ROUTE DISPATCHER ====================

    def handle_api(
        self,
        method: str,
        raw_path: str,
        query: Dict[str, List[str]],
        headers: Dict[str, str],
        body: bytes,
    ) -> Tuple[int, str, bytes, Dict[str, str]]:
        """Dispatch REST API request; returns (status_code, content_type, body_bytes, extra_headers)."""
        try:
            return self._handle_api_inner(method, raw_path, query, headers, body)
        finally:
            if method in {"POST", "PUT", "PATCH", "DELETE"}:
                p_clean = raw_path
                if p_clean.startswith("/apps/1212zz-writing/"):
                    p_clean = p_clean[len("/apps/1212zz-writing") :]
                m_mut = re.match(r"^/api/projects/([^/]+)", p_clean)
                if m_mut:
                    self.invalidate_project_cache(urllib.parse.unquote(m_mut.group(1)))

    def _handle_api_inner(
        self,
        method: str,
        raw_path: str,
        query: Dict[str, List[str]],
        headers: Dict[str, str],
        body: bytes,
    ) -> Tuple[int, str, bytes, Dict[str, str]]:
        # Strip optional plugin mount prefix so both /api/* and /apps/1212zz-writing/api/* work
        path = raw_path
        if path.startswith("/apps/1212zz-writing/"):
            path = path[len("/apps/1212zz-writing") :]
        path = path.rstrip("/") or "/"

        def _json_body() -> Dict[str, Any]:
            if not body:
                return {}
            try:
                parsed = json.loads(body.decode("utf-8"))
            except Exception as exc:
                raise APIError(f"无效的 JSON 请求体: {exc}", status=400, code="INVALID_JSON")
            if not isinstance(parsed, dict):
                raise APIError("JSON 请求体必须是对象", status=400, code="INVALID_JSON")
            return parsed

        def _ok(data: Any, status: int = 200) -> Tuple[int, str, bytes, Dict[str, str]]:
            return (
                status,
                "application/json; charset=utf-8",
                json.dumps(data, ensure_ascii=False).encode("utf-8"),
                {},
            )

        # ---- SYSTEM & PROJECTS ----
        if path == "/api/health" and method == "GET":
            ai_info = self.ai.is_configured() if hasattr(self.ai, "is_configured") else {}
            return _ok(
                {
                    "ok": True,
                    "service": "1212zz-writing",
                    "version": __version__,
                    "security_mode": self.db.get_system_security_mode(),
                    "ai": ai_info,
                    "projects_count": len(self.db.list_projects()),
                }
            )

        if path == "/api/system/security-mode" and method == "GET":
            try:
                limit = max(1, min(int((query.get("limit", ["50"])[0] or "50")), 200))
            except ValueError:
                limit = 50
            floor = self.db.get_system_security_mode()
            return _ok(
                {
                    "security_mode": floor,
                    "system_floor": floor,
                    "audit_logs_count": self.db.count_outbound_audits(),
                    "recent_audits": self.db.list_outbound_audits(limit=limit),
                }
            )

        if path == "/api/system/security-mode" and method in {"PATCH", "PUT"}:
            data = _json_body()
            raw_mode = data.get("security_mode")
            if raw_mode is None:
                raise APIError("缺少 security_mode 参数", status=400, code="INVALID_SECURITY_MODE")
            try:
                updated_floor = self.db.set_system_security_mode(str(raw_mode))
            except ValueError as exc:
                raise APIError(str(exc), status=400, code="INVALID_SECURITY_MODE")
            return _ok(
                {
                    "security_mode": updated_floor,
                    "system_floor": updated_floor,
                    "audit_logs_count": self.db.count_outbound_audits(),
                    "recent_audits": self.db.list_outbound_audits(limit=50),
                }
            )

        if path == "/api/packs" and method == "GET":
            return _ok({"packs": self.db.list_packs()})

        if path == "/api/packs/reload" and method == "POST":
            res = pack_registry.reload_packs(self.config)
            return _ok(res)

        if path == "/api/norms/watch" and method == "GET":
            pack_q = (query.get("pack_id", [""])[0] or "").strip() or None
            proj_q = (query.get("project_id", [""])[0] or "").strip() or None
            return _ok(norm_watcher.list_norm_watch(self.db, pack_id=pack_q, project_id=proj_q))

        if path == "/api/norms/watch" and method == "POST":
            data = _json_body()
            pack_q = str(data.get("pack_id") or "").strip() or None
            proj_q = str(data.get("project_id") or "").strip() or None
            norm_ids = data.get("norm_ids") if isinstance(data.get("norm_ids"), list) else None
            return _ok(
                norm_watcher.run_norm_watch(
                    self.db,
                    pack_id=pack_q,
                    norm_ids=norm_ids,
                    project_id=proj_q,
                    ai_engine=self.ai,
                )
            )

        # ---- REUSABLE REGIONAL MODULES (v1.3.0) ----
        if path == "/api/reusable-modules" and method == "GET":
            region_q = (query.get("region", ["beijing-chaoyang"])[0] or "beijing-chaoyang").strip()
            return _ok(self._load_reusable_region_modules(region_q))

        # ---- PRECEDENT VAULT ROUTES (v1.1.0 PageIndex) ----
        if path == "/api/precedents" and method == "GET":
            bn_q = (query.get("build_nature", [""])[0] or "").strip() or None
            en_q = (query.get("enabled_only", [""])[0] or "").strip().lower() in {"1", "true", "yes"}
            cases = self.precedent_vault.list_cases(build_nature=bn_q, enabled_only=en_q)
            return _ok({"cases": cases, "total": len(cases)})

        if path == "/api/precedents/import-docx" and method == "POST":
            ctype = headers.get("Content-Type", headers.get("content-type", ""))
            filename = ""
            fbytes = b""
            meta_fields: Dict[str, Any] = {}
            if "multipart/form-data" in ctype.lower():
                fields, files_dict = _parse_multipart(ctype, body)
                meta_fields = dict(fields)
                if "file" in files_dict:
                    filename, fbytes = files_dict["file"]
                elif files_dict:
                    filename, fbytes = next(iter(files_dict.values()))
                else:
                    raise APIError("未检测到上传的 .docx 文件（multipart file）", status=400, code="NO_FILE")
            else:
                data = _json_body()
                meta_fields = dict(data)
                filename = str(data.get("filename") or "precedent.docx").strip()
                b64 = data.get("content_base64")
                if not b64:
                    raise APIError("缺少 multipart file 或 content_base64", status=400, code="MISSING_CONTENT")
                try:
                    fbytes = base64.b64decode(b64)
                except Exception:
                    raise APIError("content_base64 解码失败", status=400, code="INVALID_BASE64")
            if not fbytes:
                raise APIError("上传文件内容为空", status=400, code="EMPTY_FILE")
            if len(fbytes) > 50 * 1024 * 1024:
                raise APIError("判例 .docx 文件大小超出 50MB 限制", status=413, code="FILE_TOO_LARGE")
            if not filename.lower().endswith(".docx"):
                raise APIError("仅支持 .docx 格式的历史过会终稿", status=400, code="INVALID_FILE_TYPE")
            try:
                doc_parser._validate_office_zip_safe(fbytes, label="判例 DOCX")
            except Exception as exc:
                raise APIError(f"非法的 .docx 文件：{exc}", status=400, code="INVALID_DOCX")
            try:
                with tempfile.NamedTemporaryFile(suffix=".docx", delete=False) as tf:
                    tf.write(fbytes)
                    tmp_docx = Path(tf.name)
                try:
                    with zipfile.ZipFile(tmp_docx, "r") as zf:
                        if "word/document.xml" not in zf.namelist():
                            raise APIError("上传文件缺少 word/document.xml，非标准 .docx", status=400, code="INVALID_DOCX")
                    raw_case_id = str(meta_fields.get("case_id") or "").strip()
                    safe_case_id = re.sub(r"[^A-Za-z0-9_\-]", "", raw_case_id)
                    if not safe_case_id:
                        slug = hashlib.md5(f"{filename}:{len(fbytes)}:{time.time()}".encode("utf-8")).hexdigest()[:8]
                        safe_case_id = f"case-{time.strftime('%Y%m')}-{slug}"
                    title = str(meta_fields.get("title") or Path(filename).stem).strip()
                    report_date = str(meta_fields.get("report_date") or "").strip()
                    build_nature = str(meta_fields.get("build_nature") or "新建").strip() or "新建"
                    sector_path = str(meta_fields.get("sector_path") or "").strip()
                    region_scope = str(meta_fields.get("region_scope") or "").strip()
                    manifest = self.precedent_vault.build_case_from_docx(
                        docx_path=tmp_docx,
                        case_id=safe_case_id,
                        title=title,
                        report_date=report_date,
                        build_nature=build_nature,
                        sector_path=sector_path,
                        region_scope=region_scope,
                    )
                finally:
                    try:
                        tmp_docx.unlink()
                    except OSError:
                        pass
            except APIError:
                raise
            except Exception as exc:
                raise APIError(f"判例建库失败：{exc}", status=400, code="PRECEDENT_BUILD_ERROR")
            return _ok({"case": manifest}, status=201)

        m_prec = re.match(r"^/api/precedents/([^/]+)$", path)
        if m_prec and method == "PATCH":
            case_id = urllib.parse.unquote(m_prec.group(1))
            data = _json_body()
            if "enabled_for_agent" in data:
                enabled_val = bool(data["enabled_for_agent"])
            elif "enabled" in data:
                enabled_val = bool(data["enabled"])
            else:
                raise APIError("缺少 enabled_for_agent 参数", status=400, code="MISSING_ENABLED")
            updated = self.precedent_vault.set_case_enabled(case_id, enabled_val)
            if updated is None:
                raise APIError(f"判例不存在: {case_id}", status=404, code="PRECEDENT_NOT_FOUND")
            return _ok({"case": updated})

        if path == "/api/projects" and method == "GET":
            projects = [self._enrich_project(p) for p in self.db.list_projects()]
            return _ok({"projects": projects})

        if path == "/api/projects" and method == "POST":
            data = _json_body()
            name = str(data.get("name") or "").strip()
            if not name:
                raise APIError("项目名称不能为空", status=400, code="MISSING_NAME")
            pack_id = str(data.get("pack_id") or "edu-school").strip()
            location = str(data.get("location") or "").strip()
            if data.get("copy_demo"):
                proj = self.db.seed_demo_project(project_id=make_id("proj"), name=name, is_demo=False)
            else:
                proj = self.db.create_project(name=name, pack_id=pack_id, location=location)
            mode_patch: Dict[str, Any] = {}
            if data.get("construction_mode") is not None:
                mode_patch["construction_mode"] = data.get("construction_mode")
            if data.get("funding_mode") is not None:
                mode_patch["funding_mode"] = data.get("funding_mode")
            if data.get("precedent_case_ids") is not None:
                mode_patch["precedent_case_ids"] = data.get("precedent_case_ids")
            if data.get("precedent_auto_pair") is not None:
                mode_patch["precedent_auto_pair"] = data.get("precedent_auto_pair")
            if mode_patch:
                self._set_project_v110_meta(proj["id"], mode_patch)
            return _ok({"project": self._enrich_project(proj)}, status=201)

        # ---- PROJECT-SCOPED ROUTES: /api/projects/:pid/... ----
        m_proj = re.match(r"^/api/projects/([^/]+)(/.*)?$", path)
        if not m_proj:
            raise APIError(f"未找到接口: {method} {path}", status=404, code="NOT_FOUND")

        pid = urllib.parse.unquote(m_proj.group(1))
        sub = (m_proj.group(2) or "").rstrip("/")

        if sub == "" and method == "GET":
            proj = self._require_project(pid)
            return _ok({"project": self._enrich_project(proj), "vitals": calc_mod.compute_vitals(self.db, pid)})

        if sub == "" and method in {"PATCH", "PUT"}:
            proj = self._require_project(pid)
            data = _json_body()
            patch: Dict[str, Any] = {}
            for k in ("construction_mode", "funding_mode", "precedent_case_ids", "precedent_auto_pair"):
                if k in data and data[k] is not None:
                    patch[k] = data[k]
            if patch:
                self._set_project_v110_meta(pid, patch)
            if "name" in data or "location" in data:
                new_name = str(data.get("name") or proj.get("name") or "").strip()
                new_loc = str(data.get("location") if data.get("location") is not None else proj.get("location") or "").strip()
                with self.db._connect(self.db.config.meta_db_path) as conn:
                    conn.execute(
                        "UPDATE projects SET name = ?, location = ?, updated_at = ? WHERE id = ?",
                        (new_name, new_loc, utc_now(), pid),
                    )
                proj = self._require_project(pid)
            return _ok({"project": self._enrich_project(proj)})

        if sub == "/precedent-binding" and method == "GET":
            proj = self._require_project(pid)
            meta = self._get_project_v110_meta(pid)
            bn = "改扩建" if meta["construction_mode"] == "expansion" else "新建"
            auto_ids = self.precedent_vault.auto_select_case_ids(
                str(proj.get("pack_id") or "edu-school"), build_nature=bn
            )
            return _ok(
                {
                    "project_id": pid,
                    "precedent_case_ids": meta["precedent_case_ids"],
                    "precedent_auto_pair": meta["precedent_auto_pair"],
                    "auto_selected_case_ids": auto_ids,
                    "effective_case_ids": auto_ids if meta["precedent_auto_pair"] and not meta["precedent_case_ids"] else meta["precedent_case_ids"],
                }
            )

        if sub == "/precedent-binding" and method in {"PUT", "PATCH"}:
            proj = self._require_project(pid)
            data = _json_body()
            patch = {}
            if "precedent_case_ids" in data:
                patch["precedent_case_ids"] = data.get("precedent_case_ids") or []
            if "precedent_auto_pair" in data:
                patch["precedent_auto_pair"] = bool(data.get("precedent_auto_pair"))
            meta = self._set_project_v110_meta(pid, patch)
            bn = "改扩建" if meta["construction_mode"] == "expansion" else "新建"
            auto_ids = self.precedent_vault.auto_select_case_ids(
                str(proj.get("pack_id") or "edu-school"), build_nature=bn
            )
            return _ok(
                {
                    "project_id": pid,
                    "precedent_case_ids": meta["precedent_case_ids"],
                    "precedent_auto_pair": meta["precedent_auto_pair"],
                    "auto_selected_case_ids": auto_ids,
                    "effective_case_ids": auto_ids if meta["precedent_auto_pair"] and not meta["precedent_case_ids"] else meta["precedent_case_ids"],
                }
            )

        if sub == "/norm-tables" and method == "GET":
            self._require_project(pid)
            meta = self._get_project_v110_meta(pid)
            cm = (query.get("construction_mode", [""])[0] or meta["construction_mode"]).strip().lower()
            fm = (query.get("funding_mode", [""])[0] or meta["funding_mode"]).strip().lower()
            slots_list = self.db.list_slots(pid)
            slots_map = {s["slot_key"]: s for s in slots_list if s.get("slot_key")}
            tables = calc_mod.build_school_norm_tables(
                slots_map,
                construction_mode=cm,
                funding_mode=fm,
            )
            return _ok(
                {
                    "project_id": pid,
                    "construction_mode": cm,
                    "funding_mode": fm,
                    "tables": tables,
                }
            )

        if sub == "" and method == "DELETE":
            deleted = self.db.delete_project(pid)
            if not deleted:
                raise APIError(f"项目不存在: {pid}", status=404, code="PROJECT_NOT_FOUND")
            return _ok({"ok": True, "deleted": pid})

        if sub == "/security-mode" and method == "GET":
            self._require_project(pid)
            try:
                limit = max(1, min(int((query.get("limit", ["50"])[0] or "50")), 200))
            except ValueError:
                limit = 50
            info = self.db.get_project_security_info(pid)
            return _ok(
                {
                    "security_mode": info["security_mode"],
                    "project_mode": info["project_mode"],
                    "system_floor": info["system_floor"],
                    "audit_logs_count": self.db.count_outbound_audits(pid),
                    "recent_audits": self.db.list_outbound_audits(pid, limit=limit),
                }
            )

        if sub == "/security-mode" and method in {"PATCH", "PUT"}:
            self._require_project(pid)
            data = _json_body()
            raw_mode = data.get("security_mode")
            if raw_mode is None:
                raise APIError("缺少 security_mode 参数", status=400, code="INVALID_SECURITY_MODE")
            try:
                self.db.set_project_security_mode(pid, str(raw_mode))
            except SecurityFloorViolationError as exc:
                raise APIError(
                    str(exc),
                    status=400,
                    code="SECURITY_FLOOR_VIOLATION",
                    extra={
                        "system_floor": exc.system_floor,
                        "requested_mode": exc.requested_mode,
                    },
                )
            except ValueError as exc:
                raise APIError(str(exc), status=400, code="INVALID_SECURITY_MODE")
            except KeyError:
                raise APIError(f"项目不存在: {pid}", status=404, code="PROJECT_NOT_FOUND")
            info = self.db.get_project_security_info(pid)
            self.db.log_decision(
                pid,
                "update_security_mode",
                "project",
                pid,
                {"security_mode": info["security_mode"], "system_floor": info["system_floor"]},
                actor="human",
            )
            return _ok(
                {
                    "security_mode": info["security_mode"],
                    "project_mode": info["project_mode"],
                    "system_floor": info["system_floor"],
                    "audit_logs_count": self.db.count_outbound_audits(pid),
                    "recent_audits": self.db.list_outbound_audits(pid, limit=50),
                }
            )

        if sub == "/clone-demo" and method == "POST":
            data = _json_body()
            if pid == "liangma-demo" and bool(data.get("reset_in_place")):
                proj = self.db.seed_demo_project(project_id="liangma-demo", is_demo=True)
            else:
                clone_name = str(
                    data.get("name") or f"朝阳区将台乡亮马J新建学校（副本 {time.strftime('%m%d-%H%M')}）"
                ).strip()
                proj = self.db.seed_demo_project(project_id=make_id("proj"), name=clone_name, is_demo=False)
            return _ok({"project": proj}, status=201)

        if sub == "/import-mock-materials" and method == "POST":
            proj = self._require_project(pid)
            pack_id = str(proj.get("pack_id") or "edu-school").strip()
            if pack_id != "edu-school":
                raise APIError(
                    f"当前业务包（{pack_id}）暂无预置样板提资包，请上传您自己的真实 PDF/DOCX/XLSX 提资文件。",
                    status=400,
                    code="NO_PACK_SAMPLE",
                )
            data = _json_body()
            requested = set(data.get("files") or [])
            candidate_dirs = [
                self.config.mock_dir,
                Path(__file__).resolve().parent.parent / "mock-intake-kit" / "丰台丽泽九年一贯制学校-全套模拟提资包",
            ]
            sample_dir: Optional[Path] = None
            for d in candidate_dirs:
                if d and d.exists() and d.is_dir():
                    sample_dir = d
                    break
            imported: List[Dict[str, Any]] = []
            if sample_dir is not None:
                for fp in sorted(sample_dir.rglob("*")):
                    if not fp.is_file():
                        continue
                    if fp.suffix.lower() not in {".pdf", ".docx", ".xlsx", ".md", ".txt"}:
                        continue
                    if requested and fp.name not in requested:
                        continue
                    imported.append(
                        self._intake_single_file(
                            pid,
                            fp.name,
                            fp.read_bytes(),
                            folder_cat=_classify_folder_cat(fp.name),
                        )
                    )
                    if len(imported) >= 8:
                        break
            if not imported:
                raise APIError(
                    "未找到教育学校预置模拟提资包目录（请直接上传您的 PDF/DOCX/XLSX 提资文件或检查 W1212_MOCK_DIR）。",
                    status=400,
                    code="NO_PACK_SAMPLE",
                )
            return _ok({"imported": imported, "count": len(imported)})

        # ---- v0.7.0 PROVENANCE & SCOPED UPLOAD OPTIONS ----
        if sub == "/provenance" and method == "GET":
            proj = self._require_project(pid)
            category = (query.get("category", ["all"])[0] or "all").strip()
            slot_key = (query.get("slot_key", [""])[0] or "").strip() or None
            code = (query.get("code", [""])[0] or "").strip() or None
            clause = (query.get("clause", [""])[0] or "").strip() or None
            block_id = (query.get("block_id", [""])[0] or "").strip() or None
            cache_k = f"provenance|{category}|{slot_key or ''}|{code or ''}|{clause or ''}|{block_id or ''}"
            return self._cached_json_get(
                proj,
                cache_k,
                lambda: provenance_mod.build_project_provenance(
                    self.db,
                    pid,
                    category=category,
                    slot_key=slot_key,
                    code=code,
                    clause=clause,
                    block_id=block_id,
                    standards_graph=self.standards_graph,
                ),
            )

        if sub == "/scope-options" and method == "GET":
            proj = self._require_project(pid)
            return self._cached_json_get(proj, "scope-options", lambda: self.db.get_scope_options(pid))

        # ---- v0.8.0 WHAT-IF MULTI-SCHEME COMPARATOR ----
        if sub == "/schemes" and method == "GET":
            proj = self._require_project(pid)
            return self._cached_json_get(proj, "schemes", lambda: schemes_mod.evaluate_schemes(self.db, pid))

        if sub == "/schemes" and method == "POST":
            self._require_project(pid)
            data = _json_body()
            name = str(data.get("name") or "").strip()
            if not name:
                raise APIError("比选方案名称不能为空", status=400, code="MISSING_SCHEME_NAME")
            desc = str(data.get("description") or "").strip()
            overrides = data.get("overrides") if isinstance(data.get("overrides"), dict) else {}
            smap_cur = {s["slot_key"]: s for s in self.db.list_slots(pid)}
            for ov_k, ov_v in overrides.items():
                sk_clean = str(ov_k).strip()
                _validate_slot_input_value(sk_clean, smap_cur.get(sk_clean), ov_v)
            is_rec = bool(data.get("is_recommended", False))
            created = self.db.create_scheme(pid, name=name, description=desc, overrides=overrides, is_recommended=is_rec)
            ev = schemes_mod.evaluate_schemes(self.db, pid)
            eval_created = next((sc for sc in ev["schemes"] if sc["id"] == created["id"]), created)
            return _ok(
                {
                    "scheme": eval_created,
                    "baseline": ev["baseline"],
                    "schemes": ev["schemes"],
                    "comparison_table": ev["comparison_table"],
                    "editable_fields": ev["editable_fields"],
                },
                status=201,
            )

        if sub == "/schemes/insert-to-chapter" and method == "POST":
            self._require_project(pid)
            data = _json_body()
            chapter_id = str(data.get("chapter_id") or "ch05").strip() or "ch05"
            scheme_ids = data.get("scheme_ids") if isinstance(data.get("scheme_ids"), list) else None
            res = schemes_mod.insert_scheme_comparison_to_chapter(
                self.db, pid, chapter_id=chapter_id, scheme_ids=scheme_ids
            )
            return _ok({**res, "vitals": calc_mod.compute_vitals(self.db, pid)})

        m_scheme = re.match(r"^/schemes/([^/]+)$", sub)
        if m_scheme and method in {"PATCH", "PUT"}:
            self._require_project(pid)
            sid = urllib.parse.unquote(m_scheme.group(1))
            data = _json_body()
            if isinstance(data.get("overrides"), dict):
                smap_cur = {s["slot_key"]: s for s in self.db.list_slots(pid)}
                for ov_k, ov_v in data["overrides"].items():
                    sk_clean = str(ov_k).strip()
                    _validate_slot_input_value(sk_clean, smap_cur.get(sk_clean), ov_v)
            upd = self.db.update_scheme(pid, sid, **data)
            if not upd:
                raise APIError(f"比选方案不存在: {sid}", status=404, code="SCHEME_NOT_FOUND")
            ev = schemes_mod.evaluate_schemes(self.db, pid)
            eval_upd = next((sc for sc in ev["schemes"] if sc["id"] == sid), upd)
            return _ok(
                {
                    "scheme": eval_upd,
                    "baseline": ev["baseline"],
                    "schemes": ev["schemes"],
                    "comparison_table": ev["comparison_table"],
                }
            )

        if m_scheme and method == "DELETE":
            self._require_project(pid)
            sid = urllib.parse.unquote(m_scheme.group(1))
            deleted = self.db.delete_scheme(pid, sid)
            if not deleted:
                raise APIError(f"比选方案不存在: {sid}", status=404, code="SCHEME_NOT_FOUND")
            ev = schemes_mod.evaluate_schemes(self.db, pid)
            return _ok(
                {
                    "ok": True,
                    "deleted": sid,
                    "baseline": ev["baseline"],
                    "schemes": ev["schemes"],
                    "comparison_table": ev["comparison_table"],
                }
            )

        # ---- FILES & DIFFS ----
        if sub == "/files" and method == "GET":
            self._require_project(pid)
            files = self.db.list_files(pid)
            groups_map: Dict[str, List[Dict[str, Any]]] = {}
            for fl in files:
                groups_map.setdefault(fl["folder_cat"], []).append(fl)
            groups = [{"folder": k, "files": v} for k, v in groups_map.items()]
            return _ok({"files": files, "groups": groups})

        if sub == "/files/upload-batch" and method == "POST":
            self._require_project(pid)
            ctype = headers.get("content-type", "")
            raw_items: List[Tuple[str, bytes, str, Dict[str, Any]]] = []
            default_folder = "auto"
            batch_scope = normalize_target_scope(None)

            if "multipart/form-data" in ctype.lower():
                fields, file_parts = _parse_multipart_list(ctype, body)
                if not file_parts:
                    raise APIError("未检测到上传文件（multipart files）", status=400, code="NO_FILE")
                default_folder = (fields.get("folder_cat") or "auto").strip()
                batch_scope = normalize_target_scope(fields.get("target_scope"))
                for _field_name, fname, fbytes in file_parts:
                    cat = _classify_folder_cat(fname) if default_folder.lower() in {"", "auto"} else default_folder
                    raw_items.append((fname, fbytes, cat, batch_scope))
            else:
                data = _json_body()
                default_folder = str(data.get("folder_cat") or "auto").strip()
                batch_scope = normalize_target_scope(data.get("target_scope"))
                items_in = data.get("files") or []
                if not isinstance(items_in, list) or not items_in:
                    raise APIError("缺少 files 列表", status=400, code="NO_FILE")
                for it in items_in:
                    if not isinstance(it, dict):
                        continue
                    fname = str(it.get("filename") or "").strip()
                    if not fname:
                        continue
                    if it.get("content_base64"):
                        try:
                            fbytes = base64.b64decode(it["content_base64"])
                        except Exception as exc:
                            raise APIError(f"无效的 base64 文件内容 ({fname}): {exc}", status=400, code="INVALID_BASE64")
                    elif "text_content" in it:
                        fbytes = str(it["text_content"]).encode("utf-8")
                    else:
                        continue
                    it_cat = str(it.get("folder_cat") or default_folder).strip()
                    cat = _classify_folder_cat(fname) if it_cat.lower() in {"", "auto"} else it_cat
                    it_scope = normalize_target_scope(it["target_scope"]) if "target_scope" in it else batch_scope
                    raw_items.append((fname, fbytes, cat, it_scope))
                if not raw_items:
                    raise APIError("未解析到有效文件内容", status=400, code="NO_FILE")

            uploaded_files: List[Dict[str, Any]] = []
            combined_diffs: List[Dict[str, Any]] = []
            errors: List[Dict[str, str]] = []
            scoped_slot_count = (
                len(self.db.resolve_scope_slot_keys(pid, batch_scope))
                if batch_scope["mode"] == "scoped"
                else len(self.db.list_slots(pid))
            )

            for fname, fbytes, cat, it_scope in raw_items:
                try:
                    res_one = self._intake_single_file(pid, fname, fbytes, folder_cat=cat, target_scope=it_scope)
                    frec = res_one["file"]
                    diffs_one = res_one["diffs"]
                    uploaded_files.append(
                        {
                            "file": frec,
                            "folder_cat": cat,
                            "pages_count": res_one["pages_count"],
                            "diffs_count": len(diffs_one),
                            "diffs": diffs_one,
                            "target_scope": res_one["target_scope"],
                            "scoped_slot_count": res_one["scoped_slot_count"],
                            "is_scanned_pdf": res_one.get("is_scanned_pdf", False),
                            "scanned_pages": res_one.get("scanned_pages") or [],
                            "ocr_status": res_one.get("ocr_status", "not_needed"),
                            "ocr_warning": res_one.get("ocr_warning", ""),
                        }
                    )
                    for d in diffs_one:
                        d_enriched = dict(d)
                        d_enriched["filename"] = frec["filename"]
                        d_enriched["folder_cat"] = frec["folder_cat"]
                        combined_diffs.append(d_enriched)
                except APIError as exc:
                    errors.append({"filename": fname, "error": exc.message, "code": exc.code})
                except Exception as exc:
                    errors.append({"filename": fname, "error": f"{type(exc).__name__}: {exc}", "code": "INVALID_DOCUMENT"})

            if not uploaded_files and errors:
                raise APIError(errors[0]["error"], status=400, code=errors[0].get("code") or "INVALID_DOCUMENT")

            conflict_cnt = sum(1 for d in combined_diffs if d.get("diff_kind") == "CONFLICT")
            fill_cnt = sum(1 for d in combined_diffs if d.get("diff_kind") == "FILL_BLANK")
            return _ok(
                {
                    "uploaded_count": len(uploaded_files),
                    "files": uploaded_files,
                    "errors": errors,
                    "total_diffs": len(combined_diffs),
                    "conflict_count": conflict_cnt,
                    "fill_count": fill_cnt,
                    "combined_diffs": combined_diffs,
                    "target_scope": batch_scope,
                    "scoped_slot_count": scoped_slot_count,
                    "is_scanned_pdf": any(x.get("is_scanned_pdf") for x in uploaded_files),
                    "scanned_files": [x["file"]["filename"] for x in uploaded_files if x.get("is_scanned_pdf")],
                },
                status=201,
            )

        if sub == "/files/upload-verbatim" and method == "POST":
            self._require_project(pid)
            ctype = headers.get("content-type", "")
            folder_cat = "方案设计提资"
            default_ch = "ch05"
            fname = "design_spec.docx"
            fbytes = b""
            if "multipart/form-data" in ctype.lower():
                fields, files_dict = _parse_multipart(ctype, body)
                if not files_dict:
                    raise APIError("未检测到上传的 .docx 设计方案文件", status=400, code="NO_FILE")
                _fk, (fname, fbytes) = next(iter(files_dict.items()))
                folder_cat = str(fields.get("folder_cat") or "方案设计提资").strip()
                default_ch = str(fields.get("default_chapter") or "ch05").strip()
            else:
                data = _json_body()
                fname = str(data.get("filename") or "design_spec.docx").strip()
                folder_cat = str(data.get("folder_cat") or "方案设计提资").strip()
                default_ch = str(data.get("default_chapter") or "ch05").strip()
                if data.get("content_base64"):
                    try:
                        fbytes = base64.b64decode(data["content_base64"])
                    except Exception as exc:
                        raise APIError(f"无效的 base64 文件内容: {exc}", status=400, code="INVALID_BASE64")
                else:
                    raise APIError("请上传 multipart .docx 文件或提供 content_base64", status=400, code="MISSING_CONTENT")
            return _ok(self._intake_verbatim_docx(pid, fname, fbytes, folder_cat=folder_cat, default_chapter=default_ch), status=201)

        if sub == "/files/upload" and method == "POST":
            self._require_project(pid)
            ctype = headers.get("content-type", "")
            if "multipart/form-data" in ctype.lower():
                fields, files_dict = _parse_multipart(ctype, body)
                if not files_dict:
                    raise APIError("未检测到上传文件字段", status=400, code="NO_FILE")
                folder_cat = fields.get("folder_cat") or "方案设计提资"
                import_mode = str(fields.get("import_mode") or "extract").strip().lower()
                if import_mode == "verbatim":
                    _fk, (fname, fbytes) = next(iter(files_dict.items()))
                    return _ok(self._intake_verbatim_docx(pid, fname, fbytes, folder_cat=folder_cat), status=201)
                scope = normalize_target_scope(fields.get("target_scope"))
                results = []
                for _field_name, (fname, fbytes) in files_dict.items():
                    results.append(self._intake_single_file(pid, fname, fbytes, folder_cat=folder_cat, target_scope=scope))
                if len(results) == 1:
                    return _ok(results[0], status=201)
                return _ok(
                    {
                        "file": results[0]["file"],
                        "diffs": results[0]["diffs"],
                        "pages_count": results[0]["pages_count"],
                        "target_scope": results[0]["target_scope"],
                        "scoped_slot_count": results[0]["scoped_slot_count"],
                        "uploaded": results,
                    },
                    status=201,
                )
            else:
                data = _json_body()
                fname = str(data.get("filename") or "").strip()
                if not fname:
                    raise APIError("缺少 filename 字段", status=400, code="MISSING_FILENAME")
                folder_cat = str(data.get("folder_cat") or "方案设计提资")
                scope = normalize_target_scope(data.get("target_scope"))
                if data.get("content_base64"):
                    try:
                        fbytes = base64.b64decode(data["content_base64"])
                    except Exception as exc:
                        raise APIError(f"无效的 base64 文件内容: {exc}", status=400, code="INVALID_BASE64")
                elif "text_content" in data:
                    fbytes = str(data["text_content"]).encode("utf-8")
                else:
                    raise APIError("缺少文件内容（multipart file 或 text_content/content_base64）", status=400, code="MISSING_CONTENT")
                res = self._intake_single_file(pid, fname, fbytes, folder_cat=folder_cat, target_scope=scope)
                return _ok(res, status=201)

        m_fdiff = re.match(r"^/files/([^/]+)/diffs$", sub)
        if m_fdiff and method == "GET":
            self._require_project(pid)
            fid = urllib.parse.unquote(m_fdiff.group(1))
            fl = self.db.get_file(pid, fid)
            if not fl:
                raise APIError(f"文件不存在: {fid}", status=404, code="FILE_NOT_FOUND")
            return _ok({"file": fl, "diffs": self.db.list_file_diffs(pid, fid)})

        m_fapply = re.match(r"^/files/([^/]+)/apply-diffs$", sub)
        if m_fapply and method == "POST":
            fid = urllib.parse.unquote(m_fapply.group(1))
            return _ok(self._apply_file_diffs(pid, fid, _json_body()))

        m_fdel = re.match(r"^/files/([^/]+)$", sub)
        if m_fdel and method == "DELETE":
            self._require_project(pid)
            fid = urllib.parse.unquote(m_fdel.group(1))
            removed = self.db.delete_file(pid, fid)
            if not removed:
                raise APIError(f"文件不存在: {fid}", status=404, code="FILE_NOT_FOUND")
            self.db.log_decision(pid, "delete_file", "file", fid, {"filename": removed.get("filename", "")}, actor="human")
            return _ok({"ok": True, "deleted": fid, "file": removed, "files": self.db.list_files(pid)})

        # ---- SLOTS & RECALC ----
        if sub == "/slots" and method == "GET":
            proj = self._require_project(pid)
            slots = self.db.list_slots(pid)
            smap = {s["slot_key"]: s for s in slots}
            return _ok(
                {
                    "slots": slots,
                    "vitals": calc_mod.compute_vitals(self.db, pid),
                    "sensitivity": calc_mod.compute_sensitivity(smap, pack_id=proj.get("pack_id") or "edu-school"),
                }
            )

        if sub == "/slots/freeze-all" and method == "POST":
            proj = self._require_project(pid)
            cnt = self.db.freeze_all_slots(pid)
            self.db.log_decision(pid, "freeze_all_slots", "slots", pid, {"frozen_count": cnt}, actor="human")
            slots = self.db.list_slots(pid)
            smap = {s["slot_key"]: s for s in slots}
            return _ok(
                {
                    "frozen_count": cnt,
                    "slots": slots,
                    "vitals": calc_mod.compute_vitals(self.db, pid),
                    "sensitivity": calc_mod.compute_sensitivity(smap, pack_id=proj.get("pack_id") or "edu-school"),
                }
            )

        if sub == "/slots/unfreeze-all" and method == "POST":
            proj = self._require_project(pid)
            cnt = self.db.unfreeze_all_slots(pid)
            self.db.log_decision(pid, "unfreeze_all_slots", "slots", pid, {"unfrozen_count": cnt}, actor="human")
            slots = self.db.list_slots(pid)
            smap = {s["slot_key"]: s for s in slots}
            return _ok(
                {
                    "unfrozen_count": cnt,
                    "slots": slots,
                    "vitals": calc_mod.compute_vitals(self.db, pid),
                    "sensitivity": calc_mod.compute_sensitivity(smap, pack_id=proj.get("pack_id") or "edu-school"),
                }
            )

        m_slot = re.match(r"^/slots/([^/]+)$", sub)
        if m_slot and method in {"PATCH", "PUT"}:
            self._require_project(pid)
            sk = urllib.parse.unquote(m_slot.group(1))
            data = _json_body()
            cur = self.db.get_slot(pid, sk)
            old_val = cur["value"] if cur else None
            old_status = cur["status"] if cur else "missing"

            raw_status = str(data.get("status") or "").strip().lower()
            if (data.get("waived") is True) or (raw_status == "waived"):
                raise APIError(
                    "当前工作台不允许通过「暂留白」绕过写前待处理项，请补充提资文件或填入真实参数后再开始写作。",
                    status=400,
                    code="WAIVE_NOT_ALLOWED",
                )
            is_unwaiving = (data.get("waived") is False) and (
                "value" not in data or data.get("value") is None or str(data.get("value")).strip() == ""
            )

            # Enforce locked parameter freeze guard
            if cur and cur.get("locked") and data.get("locked") is not False:
                if is_unwaiving:
                    raise APIError(
                        f"参数「{cur.get('label') or sk}」已冻结锁定，请先解锁后再变更状态。",
                        status=409,
                        code="SLOT_LOCKED",
                    )
                if "value" in data:
                    new_cmp = "" if data.get("value") is None else str(data.get("value")).strip()
                    old_cmp = "" if old_val is None else str(old_val).strip()
                    if new_cmp != old_cmp:
                        raise APIError(
                            f"参数「{cur.get('label') or sk}」已冻结锁定，请先解锁后再修改数值。",
                            status=409,
                            code="SLOT_LOCKED",
                        )

            base_version = _parse_optional_base_version(data)
            update_fields: Dict[str, Any] = {}
            if base_version is not None:
                update_fields["base_version"] = base_version
            for k in ("label", "unit", "group_name", "locked", "source_file", "source_page", "source_quote", "status"):
                if k in data:
                    update_fields[k] = data[k]
            explicit_changed: Dict[str, Tuple[Any, Any]] = {}

            if is_unwaiving:
                update_fields["value"] = None
                update_fields["status"] = "missing"
                update_fields["owner"] = "human"
                if "source_file" not in update_fields and (cur and cur.get("source_file") == "人工确认暂留白"):
                    update_fields["source_file"] = ""
            elif "value" in data:
                new_val = data["value"]
                _validate_slot_input_value(sk, cur, new_val)
                is_empty_val = new_val is None or str(new_val).strip() == ""
                clean_val = None if is_empty_val else (new_val.strip() if isinstance(new_val, str) else new_val)
                update_fields["value"] = clean_val
                update_fields["owner"] = "human"
                if "status" not in update_fields or raw_status == "":
                    update_fields["status"] = "missing" if is_empty_val else "confirmed"
                if "source_file" not in update_fields:
                    update_fields["source_file"] = "人工就地调整"
                explicit_changed[sk] = (old_val, clean_val)

            try:
                slot = self.db.upsert_slot(pid, sk, **update_fields)
            except VersionConflictError as exc:
                srv_val = exc.server_record.get("value")
                cli_val = update_fields.get("value", data.get("value"))
                raise APIError(
                    f"参数「{exc.server_record.get('label') or sk}」已被其他成员更新（当前版本 v{exc.current_version}，提交基线 v{exc.base_version}）。",
                    status=409,
                    code="VERSION_CONFLICT",
                    extra={
                        "current_version": exc.current_version,
                        "base_version": exc.base_version,
                        "server_slot": exc.server_record,
                        "diff_lines": [
                            f"- 服务端当前值 (v{exc.current_version}): {srv_val}",
                            f"+ 我的修改值 (基于 v{exc.base_version}): {cli_val}",
                        ],
                    },
                )
            # Keep 9-year school class_count <-> primary_classes + middle_classes synced cleanly
            if not is_unwaiving and sk == "class_count" and "value" in data:
                new_cc = calc_mod.parse_numeric(data["value"])
                p_cur = self.db.get_slot(pid, "primary_classes")
                m_cur = self.db.get_slot(pid, "middle_classes")
                p_val = calc_mod.parse_numeric(p_cur["value"]) if p_cur else None
                m_val = calc_mod.parse_numeric(m_cur["value"]) if m_cur else None
                if new_cc is not None and (p_val is not None or m_val is not None):
                    pm_sum = (p_val or 0.0) + (m_val or 0.0)
                    if pm_sum > 0 and abs(new_cc - pm_sum) > 1e-6:
                        scale = new_cc / pm_sum
                        new_p = int(round((p_val or 0.0) * scale)) if p_val is not None else 0
                        new_m = max(0, int(round(new_cc)) - new_p) if m_val is not None else 0
                        if p_cur is not None and not p_cur.get("locked"):
                            self.db.upsert_slot(pid, "primary_classes", value=str(new_p), status="confirmed", owner="human", source_file=update_fields.get("source_file", "人工就地调整"))
                            explicit_changed["primary_classes"] = (p_cur["value"], str(new_p))
                        if m_cur is not None and not m_cur.get("locked"):
                            self.db.upsert_slot(pid, "middle_classes", value=str(new_m), status="confirmed", owner="human", source_file=update_fields.get("source_file", "人工就地调整"))
                            explicit_changed["middle_classes"] = (m_cur["value"], str(new_m))
            elif not is_unwaiving and sk in {"primary_classes", "middle_classes"} and "value" in data:
                p_cur = self.db.get_slot(pid, "primary_classes")
                m_cur = self.db.get_slot(pid, "middle_classes")
                p_val = calc_mod.parse_numeric(p_cur["value"]) if p_cur else 0.0
                m_val = calc_mod.parse_numeric(m_cur["value"]) if m_cur else 0.0
                if p_val is not None or m_val is not None:
                    new_total_cc = int(round((p_val or 0.0) + (m_val or 0.0)))
                    cc_cur = self.db.get_slot(pid, "class_count")
                    if cc_cur is None or not cc_cur.get("locked"):
                        self.db.upsert_slot(pid, "class_count", value=str(new_total_cc), unit="班", status="confirmed", owner="human", source_file=update_fields.get("source_file", "人工就地调整"))
                        explicit_changed["class_count"] = (cc_cur["value"] if cc_cur else None, str(new_total_cc))
            # Keep duration_months synced when caller updates construction_period_months / construction_period
            if not is_unwaiving and sk in {"construction_period_months", "construction_period"} and "value" in data:
                dur_cur = self.db.get_slot(pid, "duration_months")
                dur_old = dur_cur["value"] if dur_cur else None
                self.db.upsert_slot(
                    pid,
                    "duration_months",
                    value=data["value"],
                    unit="个月",
                    status=update_fields.get("status", "confirmed"),
                    owner="human",
                    source_file=update_fields.get("source_file", "人工就地调整"),
                )
                explicit_changed["duration_months"] = (dur_old, data["value"])
            recalc = calc_mod.recalc_project(self.db, pid, explicit_changed=explicit_changed, create_suggestions_for_locked=bool(explicit_changed))
            self.db.log_decision(
                pid,
                "unwaive_slot" if is_unwaiving else "update_slot",
                "slot",
                sk,
                {
                    "old_val": old_val,
                    "new_val": slot["value"],
                    "old_status": old_status,
                    "new_status": slot.get("status", ""),
                    "locked": slot["locked"],
                },
                actor="human",
            )
            return _ok(
                {
                    "slot": self.db.get_slot(pid, sk) or slot,
                    "recalc": recalc,
                    "vitals": recalc["vitals"],
                    "slots": recalc["slots"],
                    "sensitivity": recalc["sensitivity"],
                    "impacted_blocks": recalc["impacted_blocks"],
                    "triggered_interfaces": recalc["triggered_interfaces"],
                }
            )

        if sub == "/recalc" and method == "POST":
            self._require_project(pid)
            res = calc_mod.recalc_project(self.db, pid, create_suggestions_for_locked=True)
            return _ok(res)

        if sub == "/dag/simulate" and method == "POST":
            self._require_project(pid)
            data = _json_body()
            patch = data.get("patch") if isinstance(data.get("patch"), dict) else data
            scenario_id = str(data.get("scenario_id") or "").strip() or None
            try:
                res = dag_engine.simulate_change(self.db, pid, patch, scenario_id=scenario_id)
            except (dag_engine.CyclicFormulaError, dag_engine.UnsafeExpressionError, ValueError) as exc:
                raise APIError(str(exc), status=400, code="DAG_EVAL_ERROR")
            return _ok(res)

        if sub == "/dag/commit" and method == "POST":
            self._require_project(pid)
            data = _json_body()
            patch = data.get("patch") if isinstance(data.get("patch"), dict) else {}
            base_versions = data.get("base_versions") if isinstance(data.get("base_versions"), dict) else None
            actor = str(data.get("actor") or "human").strip() or "human"
            reason = str(data.get("reason") or "").strip()
            try:
                res = dag_engine.commit_change(
                    self.db,
                    pid,
                    patch,
                    base_versions=base_versions,
                    actor=actor,
                    reason=reason,
                )
            except VersionConflictError as exc:
                raise APIError(
                    f"参数「{exc.server_record.get('label') or exc.entity_id}」已被其他成员更新（当前版本 v{exc.current_version}，提交基线 v{exc.base_version}）。",
                    status=409,
                    code="VERSION_CONFLICT",
                    extra={
                        "current_version": exc.current_version,
                        "base_version": exc.base_version,
                        "server_slot": exc.server_record,
                        "diff_lines": [
                            f"- 服务端当前值 (v{exc.current_version}): {exc.server_record.get('value')}",
                            f"+ 提交基线版本: v{exc.base_version}",
                        ],
                    },
                )
            except (dag_engine.CyclicFormulaError, dag_engine.UnsafeExpressionError, ValueError) as exc:
                raise APIError(str(exc), status=400, code="DAG_COMMIT_ERROR")
            return _ok(res)

        if sub == "/tables" and method == "GET":
            proj = self._require_project(pid)

            def _compute_tables() -> Dict[str, Any]:
                slots = self.db.list_slots(pid)
                vitals = calc_mod.compute_vitals(self.db, pid)
                refs = self.db.list_refs(pid)
                tables = calc_mod.build_standard_tables(
                    slots,
                    vitals=vitals,
                    refs=refs,
                    pack_id=proj.get("pack_id") or "edu-school",
                    config=self.config,
                )
                return {"tables": tables, "vitals": vitals}

            return self._cached_json_get(proj, "tables", _compute_tables)

        # ---- DETERMINISTIC CHARTS (SVG + HIGH-DPI PNG) ----
        if sub == "/charts" and method == "GET":
            proj = self._require_project(pid)
            return self._cached_json_get(
                proj,
                "charts",
                lambda: charts_mod.build_project_charts(self.db, pid, include_png_bytes=False),
            )

        m_chart_png = re.match(r"^/charts/([A-Za-z0-9_\-]+?)(?:\.png)?$", sub, flags=re.IGNORECASE)
        if m_chart_png and method == "GET":
            self._require_project(pid)
            cid = m_chart_png.group(1)
            rendered = charts_mod.render_chart_png(self.db, pid, cid)
            if not rendered:
                raise APIError(f"图表不存在: {cid}", status=404, code="CHART_NOT_FOUND")
            meta, png_bytes = rendered
            return (
                200,
                "image/png",
                png_bytes,
                {
                    "Cache-Control": "no-store",
                    "Content-Disposition": _build_content_disposition(f"{meta['id']}_{meta['title']}.png", f"{meta['id']}.png").replace("attachment;", "inline;"),
                },
            )

        # ---- PROJECT MEDIA ASSET LIBRARY (v1.2.0 工程图件资产库) ----
        if sub == "/media" and method == "GET":
            self._require_project(pid)
            ch_filter = (query.get("chapter_id", [""])[0] or "").strip() or None
            assets = self.db.list_media_assets(pid, chapter_id=ch_filter)
            for a in assets:
                a["url"] = f"/apps/1212zz-writing/api/projects/{pid}/media/{a['id']}/raw"
            return _ok({"assets": assets, "count": len(assets)})

        if sub == "/media/upload" and method == "POST":
            self._require_project(pid)
            ctype = headers.get("content-type", "")
            caption_in = ""
            fig_no_in = ""
            target_ch = "ch05"
            asset_kind = "drawing"
            fname = "drawing.png"
            fbytes = b""
            if "multipart/form-data" in ctype.lower():
                fields, files_dict = _parse_multipart(ctype, body)
                if not files_dict:
                    raise APIError("未检测到上传图片文件", status=400, code="NO_FILE")
                _fk, (fname, fbytes) = next(iter(files_dict.items()))
                caption_in = str(fields.get("caption") or "").strip()
                fig_no_in = str(fields.get("fig_no") or "").strip()
                target_ch = str(fields.get("target_chapter") or "ch05").strip()
                asset_kind = str(fields.get("asset_kind") or "drawing").strip()
            else:
                data = _json_body()
                fname = str(data.get("filename") or "drawing.png").strip()
                caption_in = str(data.get("caption") or "").strip()
                fig_no_in = str(data.get("fig_no") or "").strip()
                target_ch = str(data.get("target_chapter") or "ch05").strip()
                asset_kind = str(data.get("asset_kind") or "drawing").strip()
                if data.get("content_base64"):
                    try:
                        fbytes = base64.b64decode(data["content_base64"])
                    except Exception as exc:
                        raise APIError(f"无效的 base64 图片数据: {exc}", status=400, code="INVALID_BASE64")
                else:
                    raise APIError("缺少图片内容", status=400, code="MISSING_CONTENT")

            ext = Path(fname).suffix.lower()
            mime_map = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".gif": "image/gif"}
            if ext not in mime_map:
                raise APIError("仅支持 PNG / JPG / WEBP / GIF 图件文件", status=400, code="INVALID_IMAGE_TYPE")
            if len(fbytes) > 15 * 1024 * 1024:
                raise APIError("单张图件不能超过 15 MB", status=400, code="FILE_TOO_LARGE")
            sha = doc_parser.compute_sha256(fbytes)
            media_dir = self.db.project_media_dir(pid, create=True)
            rel_name = f"img_{sha[:10]}{ext}"
            fpath = media_dir / rel_name
            if not fpath.exists():
                fpath.write_bytes(fbytes)
            w, h = verbatim_ingest._guess_image_size(fbytes)
            existing_cnt = len(self.db.list_media_assets(pid))
            saved = self.db.upsert_media_asset(
                pid,
                {
                    "id": f"img_{sha[:10]}",
                    "asset_kind": asset_kind if asset_kind in {"drawing", "diagram", "photo", "schematic"} else "drawing",
                    "fig_no": fig_no_in or f"附图-{existing_cnt + 1:02d}",
                    "caption": caption_in or Path(fname).stem,
                    "target_chapter": target_ch or "ch05",
                    "mime_type": mime_map[ext],
                    "rel_path": rel_name,
                    "width": w,
                    "height": h,
                    "size_bytes": len(fbytes),
                    "sha256": sha,
                },
            )
            saved["url"] = f"/apps/1212zz-writing/api/projects/{pid}/media/{saved['id']}/raw"
            return _ok({"asset": saved}, status=201)

        m_media_raw = re.match(r"^/media/([A-Za-z0-9_\-]+)/raw$", sub)
        if m_media_raw and method == "GET":
            self._require_project(pid)
            aid = m_media_raw.group(1)
            asset = self.db.get_media_asset(pid, aid)
            if not asset:
                raise APIError(f"图件不存在: {aid}", status=404, code="MEDIA_NOT_FOUND")
            base_dir = self.db.project_media_dir(pid, create=False).resolve()
            fpath = (base_dir / str(asset.get("rel_path") or "")).resolve()
            if not str(fpath).startswith(str(base_dir)) or not fpath.is_file():
                raise APIError("图件文件丢失", status=404, code="MEDIA_FILE_MISSING")
            return (
                200,
                str(asset.get("mime_type") or "image/png"),
                fpath.read_bytes(),
                {"Cache-Control": "private, max-age=3600"},
            )

        m_media_ins = re.match(r"^/media/([A-Za-z0-9_\-]+)/insert$", sub)
        if m_media_ins and method == "POST":
            self._require_project(pid)
            aid = m_media_ins.group(1)
            asset = self.db.get_media_asset(pid, aid)
            if not asset:
                raise APIError(f"图件不存在: {aid}", status=404, code="MEDIA_NOT_FOUND")
            data = _json_body()
            cid = str(data.get("chapter_id") or asset.get("target_chapter") or "ch05")
            bid = str(data.get("block_id") or "").strip()
            cap = str(data.get("caption") or asset.get("caption") or "工程附图").strip()
            fig_no = str(data.get("fig_no") or asset.get("fig_no") or "").strip()
            label = f"{fig_no} {cap}".strip() if (fig_no and fig_no not in cap) else cap
            fig_html = (
                f'<figure class="report-figure" data-asset-id="{html_lib.escape(aid)}" data-fig-no="{html_lib.escape(fig_no)}">'
                f'<img src="/apps/1212zz-writing/api/projects/{pid}/media/{aid}/raw" alt="{html_lib.escape(label)}" />'
                f"<figcaption>{html_lib.escape(label)}</figcaption>"
                f"</figure>"
            )
            ch_blocks = self.db.get_chapter_blocks(pid, cid)
            target_blk = next((b for b in ch_blocks if b["id"] == bid), None) if bid else (ch_blocks[-1] if ch_blocks else None)
            if not target_blk:
                new_blk = self.db.upsert_block(
                    pid,
                    {
                        "id": make_id(f"fig_{cid}"),
                        "chapter_id": cid,
                        "seq": 1,
                        "title": label,
                        "stage": "ready",
                        "owner": "human",
                        "html_content": fig_html,
                        "source_kind": "input",
                    },
                )
                return _ok({"ok": True, "locked_protected": False, "block": new_blk, "chapter_id": cid, "block_id": new_blk["id"]})
            new_html = f"{target_blk.get('html_content') or ''}\n{fig_html}"
            if target_blk.get("locked"):
                sug_obj = {
                    "id": make_id("sug_fig"),
                    "source": "media_insert",
                    "reason": f"插入工程附图「{label}」（目标段落已锁定，已生成建议卡）",
                    "old_excerpt": re.sub(r"<[^>]+>", " ", target_blk.get("html_content") or "")[:160],
                    "new_excerpt": f"拟插入附图：{label}",
                    "proposed_html": new_html,
                    "changed_slots": [],
                    "verdict": "media_patch",
                    "created_at": utc_now(),
                }
                self.db.set_block_suggestion(pid, target_blk["id"], sug_obj)
                return _ok({"ok": True, "locked_protected": True, "suggestion": sug_obj, "chapter_id": cid, "block_id": target_blk["id"]})
            updated = self.db.upsert_block(
                pid,
                {
                    "id": target_blk["id"],
                    "chapter_id": cid,
                    "html_content": new_html,
                    "owner": "human",
                },
            )
            return _ok({"ok": True, "locked_protected": False, "block": updated, "chapter_id": cid, "block_id": updated["id"]})

        # ---- REUSABLE REGIONAL MODULES (v1.3.0) ----
        if sub == "/reusable-modules" and method == "GET":
            self._require_project(pid)
            region_q = (query.get("region", ["beijing-chaoyang"])[0] or "beijing-chaoyang").strip()
            bundle = self._load_reusable_region_modules(region_q)
            inserted_ids = set()
            for ch_row in self.db.list_chapters(pid):
                for blk in self.db.get_chapter_blocks(pid, ch_row["id"]):
                    if str(blk.get("source_kind") or "") == "reusable" and blk.get("source_file_id"):
                        inserted_ids.add(str(blk["source_file_id"]))
            for mod in bundle.get("modules", []):
                mod["already_inserted"] = mod["id"] in inserted_ids
            return _ok(bundle)

        m_reuse_ins = re.match(r"^/reusable-modules/([A-Za-z0-9_\-]+)/insert$", sub)
        if m_reuse_ins and method == "POST":
            self._require_project(pid)
            mid = m_reuse_ins.group(1)
            data = _json_body()
            region_q = str(data.get("region_id") or "beijing-chaoyang").strip()
            bundle = self._load_reusable_region_modules(region_q)
            mod = next((m for m in bundle.get("modules", []) if m["id"] == mid), None)
            if not mod:
                raise APIError(f"区域底稿模块不存在: {mid}", status=404, code="MODULE_NOT_FOUND")
            cid = str(data.get("chapter_id") or mod.get("chapter_id") or "ch05").strip()
            ch_blocks = self.db.get_chapter_blocks(pid, cid)
            norm_title = re.sub(r"[\s·:：]+", "", str(mod["title"])).lower()
            existing = next(
                (
                    b for b in ch_blocks
                    if str(b.get("source_file_id") or "") == mid
                    or re.sub(r"[\s·:：]+", "", str(b.get("title") or "")).lower() == norm_title
                ),
                None,
            )
            mod_html = str(mod.get("html_content") or "")
            if mod.get("freshness") == "stale_warn":
                age_d = mod.get("age_days")
                mod_html = (
                    f'<div class="verbatim-gap-note"><strong>时效复核提醒：</strong>'
                    f'本区域复用底稿基准日期为 {html_lib.escape(str(mod.get("effective_date") or ""))}（距今约 {age_d} 天），请结合最新年度规划与统计公报复核后报批。</div>\n'
                    + mod_html
                )
            if existing and existing.get("locked"):
                sug_obj = {
                    "id": make_id("sug_reuse"),
                    "source": "reusable_insert",
                    "reason": f"插入区域复用底稿「{mod['title']}」（目标段落已锁定，已生成建议卡）",
                    "old_excerpt": re.sub(r"<[^>]+>", " ", existing.get("html_content") or "")[:180],
                    "new_excerpt": re.sub(r"<[^>]+>", " ", mod_html)[:220],
                    "proposed_html": mod_html,
                    "changed_slots": [],
                    "verdict": "reusable_patch",
                    "created_at": utc_now(),
                }
                self.db.set_block_suggestion(pid, existing["id"], sug_obj)
                return _ok({"ok": True, "locked_protected": True, "suggestion": sug_obj, "chapter_id": cid, "block_id": existing["id"]})

            bid = str(existing["id"]) if existing else f"reuse_{cid}_{mid[-10:]}"
            seq_val = int(existing["seq"]) if existing else (max((int(b.get("seq") or 0) for b in ch_blocks), default=0) + 1)
            saved_blk = self.db.upsert_block(
                pid,
                {
                    "id": bid,
                    "chapter_id": cid,
                    "seq": seq_val,
                    "title": mod["title"],
                    "stage": "pending" if mod.get("freshness") == "stale_warn" else "ready",
                    "owner": "human",
                    "locked": False,
                    "html_content": mod_html,
                    "source_kind": "reusable",
                    "source_file_id": mid,
                },
            )
            self.db.log_decision(
                pid,
                "insert_reusable_module",
                "reusable_module",
                mid,
                {"chapter_id": cid, "title": mod["title"], "freshness": mod.get("freshness")},
                actor="human",
            )
            return _ok({"ok": True, "locked_protected": False, "block": saved_blk, "chapter_id": cid, "block_id": saved_blk["id"]})

        m_media_item = re.match(r"^/media/([A-Za-z0-9_\-]+)$", sub)
        if m_media_item and method == "PATCH":
            self._require_project(pid)
            aid = m_media_item.group(1)
            updated = self.db.update_media_asset(pid, aid, _json_body())
            if not updated:
                raise APIError(f"图件不存在: {aid}", status=404, code="MEDIA_NOT_FOUND")
            updated["url"] = f"/apps/1212zz-writing/api/projects/{pid}/media/{aid}/raw"
            return _ok({"asset": updated})

        if m_media_item and method == "DELETE":
            self._require_project(pid)
            aid = m_media_item.group(1)
            removed = self.db.delete_media_asset(pid, aid)
            if not removed:
                raise APIError(f"图件不存在: {aid}", status=404, code="MEDIA_NOT_FOUND")
            return _ok({"ok": True, "deleted": aid})

        # ---- VERSION SNAPSHOTS, DIFF & ONE-CLICK ROLLBACK ----
        if sub == "/snapshots" and method == "GET":
            self._require_project(pid)
            return _ok({"snapshots": self.db.list_snapshots(pid)})

        if sub == "/snapshots" and method == "POST":
            self._require_project(pid)
            data = _json_body()
            label = str(data.get("label") or "").strip()
            trigger_type = str(data.get("trigger_type") or "manual").strip()
            snap = self.db.create_snapshot(
                pid,
                label=label,
                trigger_type=trigger_type,
                vitals=calc_mod.compute_vitals(self.db, pid),
            )
            self.db.log_decision(pid, "create_snapshot", "snapshot", snap["id"], {"label": snap["label"], "trigger_type": snap["trigger_type"]}, actor="human")
            return _ok({"snapshot": snap}, status=201)

        m_snap_diff = re.match(r"^/snapshots/([^/]+)/diff$", sub)
        if m_snap_diff and method == "GET":
            self._require_project(pid)
            sid = urllib.parse.unquote(m_snap_diff.group(1))
            try:
                diff_res = self.db.diff_snapshot(pid, sid)
            except KeyError:
                raise APIError(f"版本快照不存在: {sid}", status=404, code="SNAPSHOT_NOT_FOUND")
            return _ok(diff_res)

        m_snap_restore = re.match(r"^/snapshots/([^/]+)/restore$", sub)
        if m_snap_restore and method == "POST":
            self._require_project(pid)
            sid = urllib.parse.unquote(m_snap_restore.group(1))
            try:
                res = self.db.restore_snapshot(
                    pid,
                    sid,
                    current_vitals=calc_mod.compute_vitals(self.db, pid),
                )
            except KeyError:
                raise APIError(f"版本快照不存在: {sid}", status=404, code="SNAPSHOT_NOT_FOUND")
            recalc = calc_mod.recalc_project(self.db, pid, create_suggestions_for_locked=False)
            return _ok(
                {
                    "restored_snapshot_id": res["restored_snapshot_id"],
                    "safety_snapshot_id": res["safety_snapshot_id"],
                    "snapshot": res["snapshot"],
                    "safety_snapshot": res["safety_snapshot"],
                    "vitals": recalc["vitals"],
                    "slots": recalc["slots"],
                }
            )

        if sub == "/import-docx-comments" and method == "GET":
            proj = self._require_project(pid)
            return self._cached_json_get(
                proj,
                "import-docx-comments",
                lambda: {"comments": self.db.list_imported_comments(pid)},
            )

        if sub == "/import-docx-comments" and method == "POST":
            self._require_project(pid)
            ctype = headers.get("content-type", "")
            if "multipart/form-data" in ctype.lower():
                fields, files_dict = _parse_multipart(ctype, body)
                if not files_dict:
                    raise APIError("未检测到上传的 .docx 批注文件", status=400, code="NO_FILE")
                _fk, (fname, fbytes) = next(iter(files_dict.items()))
                gen_raw = str(fields.get("generate_patches", "true")).strip().lower()
                generate_patches = gen_raw not in {"0", "false", "no"}
                return _ok(self._import_docx_comments(pid, fname, fbytes, generate_patches=generate_patches))
            else:
                data = _json_body()
                fname = str(data.get("filename") or "reviewed_report.docx").strip()
                if not data.get("content_base64"):
                    raise APIError("缺少 content_base64 或 multipart file", status=400, code="MISSING_CONTENT")
                try:
                    fbytes = base64.b64decode(data["content_base64"])
                except Exception as exc:
                    raise APIError(f"无效的 base64 文件内容: {exc}", status=400, code="INVALID_BASE64")
                generate_patches = bool(data.get("generate_patches", True))
                return _ok(self._import_docx_comments(pid, fname, fbytes, generate_patches=generate_patches))

        # ---- EXTERNAL WORD FULL ROUNDTRIP (M4: ANTI-WPS 3-TRACK DIFF & APPLY) ----
        if sub == "/docx/roundtrip-diff" and method == "POST":
            self._require_project(pid)
            ctype = headers.get("content-type", "")
            export_id_arg: Optional[str] = None
            if "multipart/form-data" in ctype.lower():
                fields, files_dict = _parse_multipart(ctype, body)
                if not files_dict:
                    raise APIError("未检测到上传的修订版 .docx 文件", status=400, code="NO_FILE")
                _fk, (fname, fbytes) = next(iter(files_dict.items()))
                export_id_arg = str(fields.get("export_id") or "").strip() or None
            else:
                data = _json_body()
                fname = str(data.get("filename") or "revised_report.docx").strip()
                export_id_arg = str(data.get("export_id") or "").strip() or None
                if not data.get("content_base64"):
                    raise APIError("缺少 content_base64 或 multipart file", status=400, code="MISSING_CONTENT")
                try:
                    fbytes = base64.b64decode(data["content_base64"])
                except Exception as exc:
                    raise APIError(f"无效的 base64 文件内容: {exc}", status=400, code="INVALID_BASE64")
            try:
                res = docx_roundtrip.compute_roundtrip_diff(
                    self.db,
                    pid,
                    fbytes,
                    filename=fname,
                    export_id=export_id_arg,
                )
            except ValueError as exc:
                raise APIError(str(exc), status=400, code="INVALID_DOCX")
            return _ok(res)

        if sub == "/docx/roundtrip-apply" and method == "POST":
            self._require_project(pid)
            data = _json_body()
            try:
                res = docx_roundtrip.apply_roundtrip(self.db, pid, data)
            except VersionConflictError as exc:
                is_block = exc.entity_type == "block"
                extra_payload: Dict[str, Any] = {
                    "entity_type": exc.entity_type,
                    "entity_id": exc.entity_id,
                    "current_version": exc.current_version,
                    "base_version": exc.base_version,
                    "conflicts": [
                        {
                            "entity_type": exc.entity_type,
                            "slot_key": exc.entity_id if not is_block else "",
                            "block_id": exc.entity_id if is_block else "",
                            "current_version": exc.current_version,
                            "base_version": exc.base_version,
                            "server_record": exc.server_record,
                        }
                    ],
                }
                if is_block:
                    extra_payload["server_block"] = exc.server_record
                else:
                    extra_payload["server_slot"] = exc.server_record
                raise APIError(
                    f"外部 Word 回流冲突：{exc.entity_id} 已被其他成员更新至 v{exc.current_version}（提交基线 v{exc.base_version}）。",
                    status=409,
                    code="VERSION_CONFLICT",
                    extra=extra_payload,
                )
            except ValueError as exc:
                raise APIError(str(exc), status=400, code="ROUNDTRIP_APPLY_ERROR")
            return _ok(res)

        # ---- UNIVERSAL CUSTOMER EXCEL SEMANTIC INGEST (M4) ----
        if sub == "/excel/preview-diff" and method == "POST":
            self._require_project(pid)
            ctype = headers.get("content-type", "")
            target_scope_arg: Optional[Dict[str, Any]] = None
            header_overrides_arg: Optional[Dict[str, str]] = None
            table_name_arg: Optional[str] = None
            sheet_name_arg: Optional[str] = None
            if "multipart/form-data" in ctype.lower():
                fields, files_dict = _parse_multipart(ctype, body)
                if not files_dict:
                    raise APIError("未检测到上传的 Excel (.xlsx) 文件", status=400, code="NO_FILE")
                _fk, (fname, fbytes) = next(iter(files_dict.items()))
                table_name_arg = str(fields.get("table_name") or "").strip() or None
                sheet_name_arg = str(fields.get("sheet_name") or "").strip() or None
                if fields.get("target_scope"):
                    try:
                        ts_val = json.loads(fields["target_scope"])
                        if isinstance(ts_val, dict):
                            target_scope_arg = ts_val
                    except Exception:
                        pass
                if fields.get("header_overrides"):
                    try:
                        ho_val = json.loads(fields["header_overrides"])
                        if isinstance(ho_val, dict):
                            header_overrides_arg = ho_val
                    except Exception:
                        pass
            else:
                data = _json_body()
                fname = str(data.get("filename") or "customer.xlsx").strip()
                table_name_arg = str(data.get("table_name") or "").strip() or None
                sheet_name_arg = str(data.get("sheet_name") or "").strip() or None
                if isinstance(data.get("target_scope"), dict):
                    target_scope_arg = data["target_scope"]
                if isinstance(data.get("header_overrides"), dict):
                    header_overrides_arg = data["header_overrides"]
                if not data.get("content_base64"):
                    raise APIError("缺少 content_base64 或 multipart file", status=400, code="MISSING_CONTENT")
                try:
                    fbytes = base64.b64decode(data["content_base64"])
                except Exception as exc:
                    raise APIError(f"无效的 base64 文件内容: {exc}", status=400, code="INVALID_BASE64")
            try:
                res = excel_ingest.preview_excel_diff(
                    self.db,
                    pid,
                    fbytes,
                    filename=fname,
                    target_scope=target_scope_arg,
                    header_overrides=header_overrides_arg,
                    table_name=table_name_arg,
                    sheet_name=sheet_name_arg,
                    ai_engine=self.ai,
                )
            except ValueError as exc:
                raise APIError(str(exc), status=400, code="INVALID_XLSX")
            return _ok(res)

        if sub == "/excel/commit-diff" and method == "POST":
            self._require_project(pid)
            data = _json_body()
            try:
                res = excel_ingest.commit_excel_diff(self.db, pid, data)
            except VersionConflictError as exc:
                raise APIError(
                    f"Excel 提交冲突：参数「{exc.server_record.get('label') or exc.entity_id}」已被更新至 v{exc.current_version}（提交基线 v{exc.base_version}）。",
                    status=409,
                    code="VERSION_CONFLICT",
                    extra={
                        "entity_type": exc.entity_type,
                        "entity_id": exc.entity_id,
                        "current_version": exc.current_version,
                        "base_version": exc.base_version,
                        "server_slot": exc.server_record,
                        "conflicts": [
                            {
                                "slot_key": exc.entity_id,
                                "current_version": exc.current_version,
                                "base_version": exc.base_version,
                                "server_slot": exc.server_record,
                            }
                        ],
                    },
                )
            except ValueError as exc:
                raise APIError(str(exc), status=400, code="EXCEL_COMMIT_ERROR")
            return _ok(res)

        # ---- PRE-WRITE ARGUMENT SPINE (M3) ----
        if sub == "/argument-spine" and method == "GET":
            self._require_project(pid)
            rec = self.db.get_argument_spine(pid)
            return _ok(
                {
                    "argument_spine": rec,
                    "spine": rec["spine"] if rec else None,
                    "takeaways": rec["takeaways"] if rec else {},
                }
            )

        if sub == "/argument-spine" and method == "POST":
            proj = self._require_project(pid)
            data = _json_body() if body else {}
            force = bool(data.get("force", False))
            preserved_human = False
            if self.ai is not None and hasattr(self.ai, "generate_argument_spine"):
                gen_res = self.ai.generate_argument_spine(pid, force=force)
                preserved_human = bool((gen_res or {}).get("preserved_human_edit"))
                rec = self.db.get_argument_spine(pid) or gen_res
            else:
                # Deterministic fallback when AIEngine mock or minimal engine has no generate_argument_spine
                existing = self.db.get_argument_spine(pid)
                if existing and existing.get("edited_by") == "human" and not force:
                    rec = existing
                    preserved_human = True
                else:
                    pack_id = str(proj.get("pack_id") or "edu-school")
                    pack_data = self.db.load_pack(pack_id)
                    chapters_plan: Dict[str, Any] = {}
                    for ch in (pack_data.get("chapters") or []):
                        cid_k = str(ch.get("id") or "")
                        if cid_k:
                            chapters_plan[cid_k] = {
                                "must_elaborate": [f"结合核定口径深化《{ch.get('title') or cid_k}》量化论证与强条闭环"],
                                "forbid_repeat": ["禁止重复抄写第1章项目概况与常规背景"],
                            }
                    fallback_spine = {
                        "core_theses": [
                            {"id": "T1", "thesis": f"{proj['name']}符合区域规划与公共服务/产业补短板需求，建设必要且规模合理。"},
                            {"id": "T2", "thesis": "工程技术方案严格落实全文强制规范及绿建节能指标，参数口径全篇一致。"},
                            {"id": "T3", "thesis": "投资估算与资金筹措闭环可行，关键风险与留白项均有明确前置管控措施。"},
                        ],
                        "chapters": chapters_plan,
                        "terminology_locks": {"project_name": proj["name"], "pack_id": pack_id},
                    }
                    rec = self.db.upsert_argument_spine(
                        pid,
                        {
                            "pack_id": pack_id,
                            "model": "deterministic",
                            "spine": fallback_spine,
                            "edited_by": "ai",
                            "status": "draft",
                        },
                        force=force,
                    )
            return _ok(
                {
                    "argument_spine": rec,
                    "spine": (rec or {}).get("spine") if isinstance(rec, dict) else None,
                    "takeaways": (rec or {}).get("takeaways") if isinstance(rec, dict) else {},
                    "preserved_human_edit": preserved_human,
                }
            )

        if sub == "/argument-spine" and method == "PATCH":
            self._require_project(pid)
            data = _json_body()
            patch_data = dict(data)
            patch_data["edited_by"] = "human"
            patch_data.setdefault("status", "confirmed")
            rec = self.db.upsert_argument_spine(pid, patch_data, force=True)
            self.db.log_decision(
                pid,
                action="update_argument_spine",
                entity_type="argument_spine",
                entity_id=str(rec.get("id") or pid),
                detail={"edited_by": "human", "version": rec.get("version")},
                actor="human",
            )
            return _ok(
                {
                    "argument_spine": rec,
                    "spine": rec.get("spine"),
                    "takeaways": rec.get("takeaways") or {},
                }
            )

        # ---- QUALITATIVE REQUIREMENTS LEDGER (M4) ----
        if sub == "/requirements" and method == "GET":
            self._require_project(pid)
            status_f = str(query.get("status", [""])[0] or "").strip() or None
            chapter_f = str(query.get("chapter_id", [""])[0] or "").strip() or None
            priority_f = str(query.get("priority", [""])[0] or "").strip() or None
            source_f = str(query.get("source_type", [""])[0] or "").strip() or None
            reqs = self.db.list_requirements(
                pid,
                status=status_f,
                chapter_id=chapter_f,
                priority=priority_f,
                source_type=source_f,
            )
            return _ok({"requirements": reqs})

        if sub == "/requirements" and method == "POST":
            self._require_project(pid)
            data = _json_body()
            try:
                rec = self.db.create_requirement(pid, data)
            except ValueError as exc:
                raise APIError(str(exc), status=400, code="INVALID_REQUIREMENT")
            return _ok({"requirement": rec})

        m_req = re.match(r"^/requirements/([^/]+)$", sub)
        if m_req and method == "PATCH":
            self._require_project(pid)
            rid = urllib.parse.unquote(m_req.group(1))
            data = _json_body()
            try:
                updated = self.db.update_requirement(pid, rid, data)
            except VersionConflictError as exc:
                raise APIError(
                    f"定性意见已更新至 v{exc.current_version}（提交基线 v{exc.base_version}），请刷新后重试。",
                    status=409,
                    code="VERSION_CONFLICT",
                    extra={
                        "entity_type": "requirement",
                        "entity_id": rid,
                        "current_version": exc.current_version,
                        "base_version": exc.base_version,
                        "server_requirement": exc.server_record,
                    },
                )
            if not updated:
                raise APIError(f"定性意见不存在: {rid}", status=404, code="REQUIREMENT_NOT_FOUND")
            return _ok({"requirement": updated})

        if m_req and method == "DELETE":
            self._require_project(pid)
            rid = urllib.parse.unquote(m_req.group(1))
            if not self.db.delete_requirement(pid, rid):
                raise APIError(f"定性意见不存在: {rid}", status=404, code="REQUIREMENT_NOT_FOUND")
            return _ok({"deleted": True, "id": rid})

        # ---- CONTROLLED UNMAPPED NOTES / OVERFLOW FACTS (M4) ----
        if sub == "/unmapped-notes" and method == "GET":
            self._require_project(pid)
            status_f = str(query.get("status", [""])[0] or "").strip() or None
            chapter_f = str(query.get("chapter_id", [""])[0] or "").strip() or None
            notes = self.db.list_unmapped_notes(pid, status=status_f, chapter_id=chapter_f)
            return _ok({"notes": notes, "unmapped_notes": notes})

        if sub == "/unmapped-notes" and method == "POST":
            self._require_project(pid)
            data = _json_body()
            try:
                rec = self.db.create_unmapped_note(pid, data)
            except ValueError as exc:
                raise APIError(str(exc), status=400, code="INVALID_UNMAPPED_NOTE")
            return _ok({"note": rec})

        m_note = re.match(r"^/unmapped-notes/([^/]+)$", sub)
        if m_note and method == "PATCH":
            self._require_project(pid)
            nid = urllib.parse.unquote(m_note.group(1))
            data = _json_body()
            updated = self.db.update_unmapped_note(pid, nid, data)
            if not updated:
                raise APIError(f"补充事实备忘不存在: {nid}", status=404, code="UNMAPPED_NOTE_NOT_FOUND")
            return _ok({"note": updated})

        if m_note and method == "DELETE":
            self._require_project(pid)
            nid = urllib.parse.unquote(m_note.group(1))
            if not self.db.delete_unmapped_note(pid, nid):
                raise APIError(f"补充事实备忘不存在: {nid}", status=404, code="UNMAPPED_NOTE_NOT_FOUND")
            return _ok({"deleted": True, "id": nid})

        # ---- CHAPTERS & BLOCKS ----
        if sub == "/chapters" and method == "GET":
            self._require_project(pid)
            return _ok({"chapters": self.db.list_chapters(pid)})

        m_ch = re.match(r"^/chapters/([^/]+)$", sub)
        if m_ch and method == "GET":
            self._require_project(pid)
            cid = urllib.parse.unquote(m_ch.group(1))
            chapters = self.db.list_chapters(pid)
            ch = next((c for c in chapters if c["id"] == cid), None)
            if not ch:
                raise APIError(f"章节不存在: {cid}", status=404, code="CHAPTER_NOT_FOUND")
            blocks = self.db.get_chapter_blocks(pid, cid)
            bindings_map: Dict[str, Dict[str, Any]] = {}
            for cb in self.db.list_claim_bindings(pid):
                if cb.get("chapter_id") == cid or cb.get("block_id") in {b["id"] for b in blocks}:
                    bindings_map[str(cb["block_id"])] = cb
            for b in blocks:
                if b["id"] in bindings_map:
                    b["claim_binding"] = bindings_map[b["id"]]
            interfaces = [i for i in self.db.list_interfaces(pid) if i["from_chapter"] == cid or i["to_chapter"] == cid]
            return _ok(
                {
                    "chapter": ch,
                    "blocks": blocks,
                    "interfaces": interfaces,
                    "active_locks": self.db.list_active_soft_locks(pid, chapter_id=cid),
                    "vitals": calc_mod.compute_vitals(self.db, pid),
                }
            )

        m_ch_blk = re.match(r"^/chapters/([^/]+)/blocks$", sub)
        if m_ch_blk and method == "POST":
            self._require_project(pid)
            cid = urllib.parse.unquote(m_ch_blk.group(1))
            data = _json_body()
            blk = self.db.upsert_block(
                pid,
                {
                    "id": data.get("id") or make_id(f"blk_{cid}"),
                    "chapter_id": cid,
                    "seq": data.get("seq"),
                    "title": data.get("title") or "新增正文段",
                    "stage": data.get("stage") or "ready",
                    "owner": data.get("owner") or "human",
                    "locked": data.get("locked", False),
                    "html_content": sanitize_block_html(data.get("html_content") or ""),
                    "raw_summary_html": sanitize_block_html(data.get("raw_summary_html") or ""),
                    "slot_keys": data.get("slot_keys") or [],
                    "ref_ids": data.get("ref_ids") or [],
                    "blank_meta": data.get("blank_meta"),
                },
            )
            return _ok({"block": blk, "vitals": calc_mod.compute_vitals(self.db, pid)}, status=201)

        if sub == "/blocks" and method == "POST":
            self._require_project(pid)
            data = _json_body()
            cid = str(data.get("chapter_id") or "ch01").strip() or "ch01"
            blk = self.db.upsert_block(
                pid,
                {
                    "id": data.get("id") or make_id(f"blk_{cid}"),
                    "chapter_id": cid,
                    "seq": data.get("seq"),
                    "title": data.get("title") or "新增正文段",
                    "stage": data.get("stage") or "ready",
                    "owner": data.get("owner") or "human",
                    "locked": data.get("locked", False),
                    "html_content": sanitize_block_html(data.get("html_content") or ""),
                    "raw_summary_html": sanitize_block_html(data.get("raw_summary_html") or ""),
                    "slot_keys": data.get("slot_keys") or [],
                    "ref_ids": data.get("ref_ids") or [],
                    "blank_meta": data.get("blank_meta"),
                },
            )
            return _ok({"block": blk, "vitals": calc_mod.compute_vitals(self.db, pid)}, status=201)

        m_ch_lock = re.match(r"^/chapters/([^/]+)/lock-batch$", sub)
        if m_ch_lock and method == "POST":
            self._require_project(pid)
            cid = urllib.parse.unquote(m_ch_lock.group(1))
            chapters = self.db.list_chapters(pid)
            if not any(c["id"] == cid for c in chapters):
                raise APIError(f"章节不存在: {cid}", status=404, code="CHAPTER_NOT_FOUND")
            data = _json_body()
            action = str(data.get("action") or "lock_ready").strip().lower()
            reason = str(data.get("reason") or "").strip()
            actor = str(data.get("actor") or "human").strip() or "human"
            try:
                res = self.db.batch_lock_chapter(pid, cid, action=action, reason=reason, actor=actor)
            except ValueError as exc:
                raise APIError(str(exc), status=400, code="INVALID_LOCK_ACTION")
            return _ok({**res, "vitals": calc_mod.compute_vitals(self.db, pid)})

        m_blk = re.match(r"^/blocks/([^/]+)$", sub)
        if m_blk and method in {"PATCH", "PUT"}:
            self._require_project(pid)
            bid = urllib.parse.unquote(m_blk.group(1))
            existing = self.db.get_block(pid, bid)
            if not existing:
                raise APIError(f"正文块不存在: {bid}", status=404, code="BLOCK_NOT_FOUND")
            data = _json_body()
            base_version = _parse_optional_base_version(data)

            # Support setting/clearing suggestion cleanly without overwriting html_content or altering lock!
            if "suggestion" in data and len(data) == 1:
                blk = self.db.set_block_suggestion(pid, bid, data["suggestion"])
                return _ok({"block": blk, "vitals": calc_mod.compute_vitals(self.db, pid)})

            upd: Dict[str, Any] = {"id": bid}
            if base_version is not None:
                upd["base_version"] = base_version
            for k in (
                "title",
                "stage",
                "owner",
                "locked",
                "lock_reason",
                "html_content",
                "raw_summary_html",
                "is_collapsed",
                "slot_keys",
                "ref_ids",
                "blank_meta",
                "verdict",
                "suggestion",
                "claim_status",
            ):
                if k in data:
                    if k in {"html_content", "raw_summary_html"}:
                        upd[k] = sanitize_block_html(data[k])
                    else:
                        upd[k] = data[k]
            # Per design spec: human editing html_content auto-sets owner='human' & locked=1 unless explicitly specified
            if "html_content" in data:
                if "owner" not in data or not data.get("owner"):
                    upd["owner"] = "human"
                if "locked" not in data:
                    upd["locked"] = True
            # Auto-clear stale blank_meta when a block transitions to ready
            if data.get("stage") == "ready" and "blank_meta" not in data:
                upd["blank_meta"] = None
            prev_locked = bool(existing.get("locked"))
            target_locked = bool(upd["locked"]) if "locked" in upd else prev_locked
            try:
                if target_locked != prev_locked:
                    actor = str(data.get("actor") or "human").strip() or "human"
                    now_ts = utc_now()
                    eff_reason = str(data.get("lock_reason") or data.get("reason") or "").strip() or (
                        "人工编辑定稿自动锁定" if ("html_content" in data and target_locked) else ("人工锁定" if target_locked else "人工解锁")
                    )
                    upd["locked_at"] = now_ts if target_locked else ""
                    upd["locked_by"] = actor if target_locked else ""
                    upd["lock_reason"] = eff_reason if target_locked else ""
                    blk = self.db.upsert_block(pid, upd)
                    self.db.log_block_lock(
                        pid,
                        bid,
                        existing["chapter_id"],
                        blk.get("title") or bid,
                        "lock" if target_locked else "unlock",
                        actor=actor,
                        reason=eff_reason,
                    )
                else:
                    blk = self.db.upsert_block(pid, upd)
            except VersionConflictError as exc:
                diff_lines = (
                    _build_html_diff_lines(
                        str(exc.server_record.get("html_content") or ""),
                        str(upd.get("html_content") or data.get("html_content") or ""),
                    )
                    if "html_content" in data
                    else [
                        f"- 服务端版本: v{exc.current_version}",
                        f"+ 提交基线版本: v{exc.base_version}",
                    ]
                )
                raise APIError(
                    f"段落「{exc.server_record.get('title') or bid}」已被其他成员更新（服务端版本 v{exc.current_version}，您的基线版本 v{exc.base_version}），请先合并后再保存。",
                    status=409,
                    code="VERSION_CONFLICT",
                    extra={
                        "current_version": exc.current_version,
                        "base_version": exc.base_version,
                        "server_block": exc.server_record,
                        "diff_lines": diff_lines,
                    },
                )
            self.db.log_decision(pid, "edit_block", "block", bid, {"keys": list(data.keys())}, actor="human")
            if data.get("claim_status") == "clean":
                for cb in self.db.list_claim_bindings(pid, block_id=bid):
                    if cb.get("status") != "clean":
                        self.db.upsert_claim_binding(pid, {**cb, "status": "clean"})
            return _ok({"block": blk, "vitals": calc_mod.compute_vitals(self.db, pid)})

        if m_blk and method == "DELETE":
            self._require_project(pid)
            bid = urllib.parse.unquote(m_blk.group(1))
            existing = self.db.get_block(pid, bid)
            if not existing:
                raise APIError(f"正文块不存在: {bid}", status=404, code="BLOCK_NOT_FOUND")
            force_raw = (query.get("force", [""])[0] or "").strip().lower()
            force = force_raw in {"1", "true", "yes"}
            if existing.get("locked") and not force:
                raise APIError(
                    f"段落「{existing.get('title') or bid}」已人工定稿锁定，请先解锁后再删除。",
                    status=409,
                    code="BLOCK_LOCKED",
                )
            self.db.delete_block(pid, bid)
            self.db.log_decision(
                pid,
                "delete_block",
                "block",
                bid,
                {"chapter_id": existing["chapter_id"], "title": existing.get("title", ""), "force": force},
                actor="human",
            )
            return _ok(
                {
                    "ok": True,
                    "deleted": bid,
                    "chapter_id": existing["chapter_id"],
                    "vitals": calc_mod.compute_vitals(self.db, pid),
                }
            )

        m_blk_pres = re.match(r"^/blocks/([^/]+)/presence$", sub)
        if m_blk_pres and method == "GET":
            self._require_project(pid)
            bid = urllib.parse.unquote(m_blk_pres.group(1))
            active = self.db.list_active_soft_locks(pid)
            cur_lock = next((x for x in active if x.get("block_id") == bid), None)
            return _ok({"lock": cur_lock, "active_locks": active})

        if m_blk_pres and method == "POST":
            self._require_project(pid)
            bid = urllib.parse.unquote(m_blk_pres.group(1))
            existing = self.db.get_block(pid, bid)
            if not existing:
                raise APIError(f"正文块不存在: {bid}", status=404, code="BLOCK_NOT_FOUND")
            data = _json_body()
            holder_id = str(data.get("holder_id") or "").strip()
            # Support navigator.sendBeacon() POST release payload
            if str(data.get("action") or "").strip().lower() == "release" or data.get("release") is True:
                res = self.db.release_soft_lock(pid, bid, holder_id=holder_id or None)
                return _ok(res)
            if not holder_id:
                raise APIError("缺少 holder_id 参数", status=400, code="MISSING_HOLDER_ID")
            holder_name = str(data.get("holder_name") or "").strip()
            try:
                ttl_seconds = int(data.get("ttl_seconds") or 300)
            except (TypeError, ValueError):
                ttl_seconds = 300
            res = self.db.acquire_soft_lock(
                pid,
                bid,
                holder_id=holder_id,
                holder_name=holder_name,
                chapter_id=str(existing.get("chapter_id") or ""),
                ttl_seconds=ttl_seconds,
            )
            return _ok(res)

        if m_blk_pres and method == "DELETE":
            self._require_project(pid)
            bid = urllib.parse.unquote(m_blk_pres.group(1))
            holder_id = (query.get("holder_id", [""])[0] or "").strip()
            if not holder_id and body:
                try:
                    jdata = _json_body()
                    holder_id = str(jdata.get("holder_id") or "").strip()
                except APIError:
                    holder_id = ""
            res = self.db.release_soft_lock(pid, bid, holder_id=holder_id or None)
            return _ok(res)

        m_blk_rev = re.match(r"^/blocks/([^/]+)/reverify$", sub)
        if m_blk_rev and method == "POST":
            self._require_project(pid)
            bid = urllib.parse.unquote(m_blk_rev.group(1))
            existing = self.db.get_block(pid, bid)
            if not existing:
                raise APIError(f"正文块不存在: {bid}", status=404, code="BLOCK_NOT_FOUND")
            data = _json_body()
            act = str(data.get("action") or "").strip().lower()
            if act in {"mark_verified", "clear"}:
                blk = self.db.set_block_claim_status(pid, bid, "clean") or existing
                for cb in self.db.list_claim_bindings(pid, block_id=bid):
                    self.db.upsert_claim_binding(pid, {**cb, "status": "clean"})
                self.db.log_decision(pid, "reverify_block_manual", "block", bid, {"action": act}, actor="human")
                return _ok({"ok": True, "mode": "manual_clear", "block": blk, "vitals": calc_mod.compute_vitals(self.db, pid)})

            auto_apply = bool(data.get("auto_apply_unlocked", True))
            extra_inst = str(data.get("instruction") or data.get("extra_instruction") or "").strip() or None
            if self.ai is not None and hasattr(self.ai, "reverify_invalidated_block"):
                try:
                    res = self.ai.reverify_invalidated_block(
                        pid,
                        bid,
                        auto_apply_unlocked=auto_apply,
                        extra_instruction=extra_inst,
                    )
                except TypeError:
                    res = self.ai.reverify_invalidated_block(pid, bid)
                refreshed = self.db.get_block(pid, bid) or existing
                return _ok(
                    {
                        **(res if isinstance(res, dict) else {}),
                        "ok": True,
                        "block": (res.get("block") if isinstance(res, dict) else None) or refreshed,
                        "vitals": calc_mod.compute_vitals(self.db, pid),
                    }
                )
            # Deterministic offline fallback when AI engine does not expose reverify_invalidated_block
            smap = {s["slot_key"]: s for s in self.db.list_slots(pid)}
            new_html, _ = calc_mod.render_slot_chips_in_html(existing.get("html_content") or "", smap)
            if existing.get("locked") or not auto_apply:
                sug = {
                    "id": make_id("sug"),
                    "reason": "按最新核定参数与断言口径生成的重审建议（锁段零覆盖保护）",
                    "old_excerpt": re.sub(r"<[^>]+>", "", existing.get("html_content") or "")[:200],
                    "new_excerpt": re.sub(r"<[^>]+>", "", new_html)[:200],
                    "proposed_html": new_html,
                    "verdict": "claim_reverify",
                    "created_at": utc_now(),
                }
                self.db.set_block_suggestion(pid, bid, sug)
                blk = self.db.set_block_claim_status(pid, bid, "pending_suggestion") or existing
                return _ok({"ok": True, "mode": "suggestion", "block": blk, "suggestion": sug, "vitals": calc_mod.compute_vitals(self.db, pid)})
            blk = self.db.upsert_block(
                pid,
                {"id": bid, "html_content": new_html, "claim_status": "clean", "stage": "ready"},
            )
            for cb in self.db.list_claim_bindings(pid, block_id=bid):
                self.db.upsert_claim_binding(pid, {**cb, "status": "clean"})
            return _ok({"ok": True, "mode": "in_place", "block": blk, "vitals": calc_mod.compute_vitals(self.db, pid)})

        m_blk_rw = re.match(r"^/blocks/([^/]+)/rewrite$", sub)
        if m_blk_rw and method == "POST":
            self._require_project(pid)
            bid = urllib.parse.unquote(m_blk_rw.group(1))
            existing = self.db.get_block(pid, bid)
            if not existing:
                raise APIError(f"正文块不存在: {bid}", status=404, code="BLOCK_NOT_FOUND")
            data = _json_body()
            action = str(data.get("action") or "simplify").strip().lower()
            valid_actions = {
                "simplify",
                "expand",
                "fill_blank",
                "custom",
                "continue",
                "polish",
                "compliance_rewrite",
                "strengthen_clause",
            }
            if action not in valid_actions:
                action = "custom"
            instruction = str(data.get("instruction") or "").strip()
            selected_text = str(data.get("selected_text") or "").strip()
            apply_mode = str(data.get("apply_mode") or "commit").strip().lower()
            if apply_mode not in {"preview", "commit"}:
                apply_mode = "commit"
            if not hasattr(self.ai, "rewrite_block"):
                raise APIError("当前 AI 引擎尚未启用段落改写能力。", status=501, code="REWRITE_UNAVAILABLE")
            try:
                res = (
                    self.ai.rewrite_block(
                        pid,
                        bid,
                        action=action,
                        instruction=instruction,
                        selected_text=selected_text,
                        apply_mode=apply_mode,
                    )
                    or {}
                )
            except TypeError:
                res = self.ai.rewrite_block(pid, bid, action=action, instruction=instruction) or {}
            refreshed = self.db.get_block(pid, bid) or existing
            self.db.log_decision(
                pid,
                "rewrite_block",
                "block",
                bid,
                {
                    "action": action,
                    "apply_mode": apply_mode,
                    "locked": bool(existing.get("locked")),
                    "instruction": instruction[:120],
                },
                actor="human",
            )
            return _ok(
                {
                    **res,
                    "ok": bool(res.get("ok", True)),
                    "action": action,
                    "apply_mode": apply_mode,
                    "block": res.get("block") or refreshed,
                    "suggestion": res.get("suggestion") or refreshed.get("suggestion"),
                    "vitals": calc_mod.compute_vitals(self.db, pid),
                }
            )

        m_blk_lock = re.match(r"^/blocks/([^/]+)/lock$", sub)
        if m_blk_lock and method == "POST":
            self._require_project(pid)
            bid = urllib.parse.unquote(m_blk_lock.group(1))
            existing = self.db.get_block(pid, bid)
            if not existing:
                raise APIError(f"正文块不存在: {bid}", status=404, code="BLOCK_NOT_FOUND")
            data = _json_body()
            new_locked = bool(data["locked"]) if "locked" in data else (not existing["locked"])
            actor = str(data.get("actor") or "human").strip() or "human"
            raw_reason = str(data.get("reason") or data.get("lock_reason") or "").strip()
            eff_reason = raw_reason or ("人工定稿锁定防改写" if new_locked else "人工解锁允许AI协作")
            now_ts = utc_now()
            blk = self.db.upsert_block(
                pid,
                {
                    "id": bid,
                    "locked": new_locked,
                    "owner": "human" if new_locked else existing["owner"],
                    "locked_at": now_ts if new_locked else "",
                    "locked_by": actor if new_locked else "",
                    "lock_reason": eff_reason if new_locked else "",
                },
            )
            audit_entry = self.db.log_block_lock(
                pid,
                bid,
                existing["chapter_id"],
                blk.get("title") or bid,
                "lock" if new_locked else "unlock",
                actor=actor,
                reason=eff_reason,
            )
            self.db.log_decision(
                pid,
                "toggle_block_lock",
                "block",
                bid,
                {"locked": new_locked, "reason": eff_reason, "actor": actor},
                actor=actor,
            )
            return _ok({"block": blk, "audit_entry": audit_entry})

        m_blk_cite = re.match(r"^/blocks/([^/]+)/suggest-citation$", sub)
        if m_blk_cite and method == "POST":
            self._require_project(pid)
            bid = urllib.parse.unquote(m_blk_cite.group(1))
            existing = self.db.get_block(pid, bid)
            if not existing:
                raise APIError(f"正文块不存在: {bid}", status=404, code="BLOCK_NOT_FOUND")
            data = _json_body()
            ref_id = str(data.get("ref_id") or "").strip()
            label = str(data.get("label") or "").strip()
            clause_id = str(data.get("clause_id") or "").strip()
            raw_cite_html = str(data.get("citation_html") or "").strip()

            if raw_cite_html:
                pill_html = sanitize_block_html(raw_cite_html).strip()
            elif ref_id or label:
                disp = label or ref_id
                if clause_id and clause_id not in disp:
                    disp = f"{disp} §{clause_id}"
                pill_html = (
                    f'<span class="cite-pill" data-ref-id="{html_lib.escape(ref_id or disp)}">'
                    f"{html_lib.escape(disp)}</span>"
                )
            else:
                raise APIError("缺少 ref_id、label 或 citation_html 参数", status=400, code="MISSING_CITATION")

            orig_html = str(existing.get("html_content") or "")
            # Cleanly insert citation pill before closing </p> (or wrap in <p> if block has no trailing </p>)
            if re.search(r"</p>\s*$", orig_html, flags=re.IGNORECASE):
                proposed_html = re.sub(r"</p>\s*$", f" {pill_html}</p>", orig_html, count=1, flags=re.IGNORECASE)
            elif orig_html.strip():
                proposed_html = f"{orig_html}\n<p>补充依据：{pill_html}</p>"
            else:
                proposed_html = f"<p>依据：{pill_html}</p>"

            orig_plain = re.sub(r"<[^>]+>", "", orig_html).strip()
            prop_plain = re.sub(r"<[^>]+>", "", proposed_html).strip()
            is_locked = bool(existing.get("locked"))
            cite_lbl = label or ref_id or re.sub(r"<[^>]+>", "", pill_html).strip()
            sug_obj = {
                "id": make_id("sug_cite"),
                "source": "citation_insert",
                "verdict": "citation_patch",
                "title": f"插入规范引文建议：{cite_lbl[:40]}",
                "reason": (
                    f"本段已人工定稿锁定（🔒 V7 保护），引文「{cite_lbl}」已转为段顶红绿建议卡，未直接改写原文。"
                    if is_locked
                    else f"建议在段落中补充规范引文「{cite_lbl}」，请审阅后点击接受写入正文。"
                ),
                "old_excerpt": orig_plain[:200],
                "new_excerpt": prop_plain[:240],
                "proposed_html": proposed_html,
                "changed_slots": list(existing.get("slot_keys") or []),
                "created_at": utc_now(),
            }
            self.db.set_block_suggestion(pid, bid, sug_obj)
            self.db.log_decision(
                pid,
                "suggest_citation",
                "block",
                bid,
                {"ref_id": ref_id, "label": cite_lbl, "clause_id": clause_id, "locked_protected": is_locked},
                actor="human",
            )
            return _ok(
                {
                    "ok": True,
                    "locked_protected": is_locked,
                    "suggestion": sug_obj,
                    "block_id": bid,
                    "chapter_id": existing["chapter_id"],
                }
            )

        m_blk_sug = re.match(r"^/blocks/([^/]+)/suggestion/(accept|dismiss)$", sub)
        if m_blk_sug and method == "POST":
            self._require_project(pid)
            bid = urllib.parse.unquote(m_blk_sug.group(1))
            action = m_blk_sug.group(2)
            if not self.db.get_block(pid, bid):
                raise APIError(f"正文块不存在: {bid}", status=404, code="BLOCK_NOT_FOUND")
            if action == "accept":
                blk = self.db.accept_block_suggestion(pid, bid)
                if blk and blk.get("claim_status") in {"claim_invalidated", "pending_suggestion"}:
                    blk = self.db.set_block_claim_status(pid, bid, "clean") or blk
                    for cb in self.db.list_claim_bindings(pid, block_id=bid):
                        self.db.upsert_claim_binding(pid, {**cb, "status": "clean"})
            else:
                blk = self.db.dismiss_block_suggestion(pid, bid)
            return _ok({"block": blk, "vitals": calc_mod.compute_vitals(self.db, pid)})

        # ---- v0.9.0 PLATE INLINE DISCUSSIONS (COMMENTS PERSISTENCE) ----
        if sub == "/discussions" and method == "GET":
            self._require_project(pid)
            cid_filter = (query.get("chapter_id", [""])[0] or "").strip() or None
            return _ok({"discussions": self.db.list_discussions(pid, chapter_id=cid_filter)})

        if sub == "/discussions" and method == "POST":
            self._require_project(pid)
            data = _json_body()
            disc = self.db.create_discussion(pid, data)
            return _ok({"discussion": disc}, status=201)

        m_disc = re.match(r"^/discussions/([^/]+)$", sub)
        if m_disc and method in {"PATCH", "PUT"}:
            self._require_project(pid)
            did = urllib.parse.unquote(m_disc.group(1))
            data = _json_body()
            upd_disc = self.db.update_discussion(pid, did, data)
            if not upd_disc:
                raise APIError(f"批注讨论线程不存在: {did}", status=404, code="DISCUSSION_NOT_FOUND")
            return _ok({"discussion": upd_disc})

        if m_disc and method == "DELETE":
            self._require_project(pid)
            did = urllib.parse.unquote(m_disc.group(1))
            ok_del = self.db.delete_discussion(pid, did)
            if not ok_del:
                raise APIError(f"批注讨论线程不存在: {did}", status=404, code="DISCUSSION_NOT_FOUND")
            return _ok({"deleted": True, "id": did})

        # ---- THREE-SOURCE REFERENCES & CLAUSE GRAPH ----
        def _register_jsonl_ref_source(
            *,
            proj_id: str,
            pack_id_val: str,
            slug_val: str,
            std_code_val: str,
            title_val: str,
            scope_val: str,
            fname_val: str,
            clauses_cnt: int,
            tables_cnt: int,
            formulas_cnt: int,
            extra_dirs_val: List[Any],
        ) -> None:
            try:
                g_preview = self.standards_graph.get_clause_graph(pack_id_val, std_code_val, extra_dirs=extra_dirs_val)
                ref_clauses = [
                    {
                        "clause_no": c.get("clause_no") or "",
                        "title": c.get("title") or c.get("business_path") or "",
                        "text": c.get("text") or "",
                        "pdf_pages": ",".join(str(p) for p in (c.get("pdf_pages") or [])),
                        "modality": str(c.get("modality") or "REQUIRED").lower(),
                    }
                    for c in (g_preview.get("clauses") or [])[:20]
                ]
                pub_label = "全局共享 JSONL 标准图谱包" if scope_val == "global" else "热导入 JSONL 标准图谱包"
                self.db.upsert_ref(
                    proj_id,
                    {
                        "id": f"jsonl_{slug_val}",
                        "ref_type": "standard",
                        "code": std_code_val,
                        "title": title_val,
                        "status": "current",
                        "publisher": pub_label,
                        "adopted": 1,
                        "summary": f"已通过 {fname_val} 载入 {clauses_cnt} 条条款、{tables_cnt} 张附表、{formulas_cnt} 个公式。",
                        "clauses": ref_clauses,
                    },
                )
            except Exception:
                pass

        if sub == "/refs/import-jsonl-pack" and method == "POST":
            proj = self._require_project(pid)
            pack_id = proj.get("pack_id") or "edu-school"
            ctype = headers.get("content-type", "")
            zip_bytes = b""
            fname = "standard_pack.zip"
            scope_raw = (query.get("scope", [""])[0] or "").strip().lower()
            if "multipart/form-data" in ctype.lower():
                fields, files_dict = _parse_multipart(ctype, body)
                if not files_dict:
                    raise APIError("未检测到上传的 JSONL 标准图谱包 (.zip)", status=400, code="NO_FILE")
                _fk, (fname, zip_bytes) = next(iter(files_dict.items()))
                if fields.get("scope"):
                    scope_raw = str(fields.get("scope") or "").strip().lower()
            else:
                data = _json_body()
                fname = str(data.get("filename") or "standard_pack.zip").strip()
                if data.get("scope"):
                    scope_raw = str(data.get("scope") or "").strip().lower()
                if data.get("content_base64"):
                    try:
                        zip_bytes = base64.b64decode(data["content_base64"])
                    except Exception as exc:
                        raise APIError(f"无效的 base64 压缩包内容: {exc}", status=400, code="INVALID_BASE64")
                else:
                    raise APIError("请上传 multipart .zip 文件或提供 content_base64", status=400, code="MISSING_CONTENT")

            scope = "global" if scope_raw == "global" else "project"
            target_dir = (
                self.db.shared_jsonl_dir(pack_id, create=True)
                if scope == "global"
                else self.db.project_jsonl_dir(pid, create=True)
            )
            try:
                imp = self.standards_graph.import_jsonl_zip(zip_bytes, target_dir)
            except ValueError as exc:
                raise APIError(str(exc), status=400, code="INVALID_JSONL_PACK")

            extra_dirs = self.db.get_project_scoped_jsonl_dirs(pid, pack_id=pack_id)
            _register_jsonl_ref_source(
                proj_id=pid,
                pack_id_val=pack_id,
                slug_val=imp["slug"],
                std_code_val=imp["standard_code"],
                title_val=imp["title"],
                scope_val=scope,
                fname_val=fname,
                clauses_cnt=imp["clauses_count"],
                tables_cnt=imp["tables_count"],
                formulas_cnt=imp["formulas_count"],
                extra_dirs_val=extra_dirs,
            )

            self.db.log_decision(
                pid,
                "import_jsonl_pack",
                "standard_graph",
                imp["standard_code"],
                {"filename": fname, "scope": scope, "clauses_count": imp["clauses_count"], "formulas_count": imp["formulas_count"]},
                actor="human",
            )
            return _ok(
                {
                    **imp,
                    "scope": scope,
                    "filename": fname,
                    "loaded_standards": self.standards_graph.list_loaded_standards(pack_id, extra_dirs=extra_dirs),
                    "loaded_packs": self.standards_graph.list_loaded_packs(pack_id, extra_dirs=extra_dirs),
                },
                status=201,
            )

        if sub == "/refs/build-graph" and method == "POST":
            proj = self._require_project(pid)
            pack_id = proj.get("pack_id") or "edu-school"
            ctype = headers.get("content-type", "")
            fbytes = b""
            fname = "standard.pdf"
            scope_raw = (query.get("scope", [""])[0] or "").strip().lower()
            std_code_in = ""
            title_in = ""
            region_in = ""
            if "multipart/form-data" in ctype.lower():
                fields, files_dict = _parse_multipart(ctype, body)
                if not files_dict:
                    raise APIError("未检测到上传的规范 PDF/DOCX/TXT 文件", status=400, code="NO_FILE")
                _fk, (fname, fbytes) = next(iter(files_dict.items()))
                if fields.get("scope"):
                    scope_raw = str(fields.get("scope") or "").strip().lower()
                std_code_in = str(fields.get("standard_code") or "").strip()
                title_in = str(fields.get("title") or "").strip()
                region_in = str(fields.get("region") or "").strip()
            else:
                data = _json_body()
                fname = str(data.get("filename") or "standard.pdf").strip()
                if data.get("scope"):
                    scope_raw = str(data.get("scope") or "").strip().lower()
                std_code_in = str(data.get("standard_code") or "").strip()
                title_in = str(data.get("title") or "").strip()
                region_in = str(data.get("region") or "").strip()
                if data.get("content_base64"):
                    try:
                        fbytes = base64.b64decode(data["content_base64"])
                    except Exception as exc:
                        raise APIError(f"无效的 base64 文件内容: {exc}", status=400, code="INVALID_BASE64")
                elif data.get("content_text"):
                    fbytes = str(data["content_text"]).encode("utf-8")
                else:
                    raise APIError("请上传 multipart 规范文件或提供 content_base64", status=400, code="MISSING_CONTENT")

            scope = "global" if scope_raw == "global" else "project"
            target_dir = (
                self.db.shared_jsonl_dir(pack_id, create=True)
                if scope == "global"
                else self.db.project_jsonl_dir(pid, create=True)
            )
            try:
                from . import standard_extractor as std_ext_mod
            except Exception as exc:
                raise APIError(f"标准图谱在线抽取模块不可用: {exc}", status=500, code="EXTRACTOR_UNAVAILABLE")

            slot_keys = [s["slot_key"] for s in self.db.list_slots(pid)]
            try:
                ext = std_ext_mod.build_standard_graph_from_document(
                    self.ai,
                    fname,
                    fbytes,
                    target_dir,
                    pack_id=pack_id,
                    standard_code=std_code_in,
                    title=title_in,
                    region=region_in,
                    slot_keys=slot_keys,
                )
            except ValueError as exc:
                raise APIError(str(exc), status=400, code="INVALID_DOCUMENT")

            self.standards_graph.invalidate_cache()
            extra_dirs = self.db.get_project_scoped_jsonl_dirs(pid, pack_id=pack_id)
            _register_jsonl_ref_source(
                proj_id=pid,
                pack_id_val=pack_id,
                slug_val=ext["slug"],
                std_code_val=ext["standard_code"],
                title_val=ext["title"],
                scope_val=scope,
                fname_val=fname,
                clauses_cnt=int(ext.get("clauses_count") or 0),
                tables_cnt=int(ext.get("tables_count") or 0),
                formulas_cnt=int(ext.get("formulas_count") or 0),
                extra_dirs_val=extra_dirs,
            )

            self.db.log_decision(
                pid,
                "build_standard_graph",
                "standard_graph",
                ext["standard_code"],
                {
                    "filename": fname,
                    "scope": scope,
                    "clauses_count": ext.get("clauses_count", 0),
                    "formulas_count": ext.get("formulas_count", 0),
                    "pages_count": ext.get("pages_count", 0),
                },
                actor="human",
            )
            return _ok(
                {
                    "standard_code": ext["standard_code"],
                    "slug": ext["slug"],
                    "title": ext["title"],
                    "scope": scope,
                    "clauses_count": int(ext.get("clauses_count") or 0),
                    "rules_count": int(ext.get("rules_count") or 0),
                    "mandatory_count": int(ext.get("mandatory_count") or 0),
                    "formulas_count": int(ext.get("formulas_count") or 0),
                    "tables_count": int(ext.get("tables_count") or 0),
                    "relations_count": int(ext.get("relations_count") or 0),
                    "pages_count": int(ext.get("pages_count") or 0),
                    "source_origin": ext.get("source_origin") or "pdf_extract",
                    "filename": fname,
                    "loaded_standards": self.standards_graph.list_loaded_standards(pack_id, extra_dirs=extra_dirs),
                    "loaded_packs": self.standards_graph.list_loaded_packs(pack_id, extra_dirs=extra_dirs),
                },
                status=201,
            )

        m_pack_export = re.match(r"^/refs/jsonl-packs/([^/]+)/export-zip$", sub)
        if m_pack_export and method == "GET":
            proj = self._require_project(pid)
            pack_id = proj.get("pack_id") or "edu-school"
            slug = urllib.parse.unquote(m_pack_export.group(1))
            req_scope = (query.get("scope", [""])[0] or "").strip().lower() or None
            extra_dirs = self.db.get_project_scoped_jsonl_dirs(pid, pack_id=pack_id)
            try:
                zip_name, zip_bytes = self.standards_graph.export_jsonl_pack_zip(
                    pack_id, slug, extra_dirs=extra_dirs, scope=req_scope
                )
            except KeyError as exc:
                raise APIError(str(exc), status=404, code="PACK_NOT_FOUND")
            except ValueError as exc:
                raise APIError(str(exc), status=400, code="INVALID_SLUG")
            return (
                200,
                "application/zip",
                zip_bytes,
                {
                    "Cache-Control": "no-store",
                    "Content-Disposition": _build_content_disposition(zip_name, f"{slug}.zip"),
                },
            )

        m_pack_del = re.match(r"^/refs/jsonl-packs/([^/]+)$", sub)
        if m_pack_del and method == "DELETE":
            proj = self._require_project(pid)
            pack_id = proj.get("pack_id") or "edu-school"
            slug = urllib.parse.unquote(m_pack_del.group(1))
            req_scope = (query.get("scope", [""])[0] or "").strip().lower() or None
            try:
                res = self.standards_graph.delete_jsonl_pack(
                    pack_id,
                    slug,
                    project_jsonl_dir=self.db.project_jsonl_dir(pid, create=False),
                    shared_jsonl_dir=self.db.shared_jsonl_dir(pack_id, create=False),
                    scope=req_scope,
                )
            except PermissionError as exc:
                raise APIError(str(exc), status=400, code="BUILTIN_PROTECTED")
            except KeyError as exc:
                raise APIError(str(exc), status=404, code="PACK_NOT_FOUND")
            except ValueError as exc:
                raise APIError(str(exc), status=400, code="INVALID_SLUG")

            self.db.delete_ref(pid, f"jsonl_{res['slug']}")
            self.db.log_decision(
                pid,
                "delete_jsonl_pack",
                "standard_graph",
                res["standard_code"],
                {"slug": res["slug"], "scope": res["scope"]},
                actor="human",
            )
            extra_dirs = self.db.get_project_scoped_jsonl_dirs(pid, pack_id=pack_id)
            return _ok(
                {
                    **res,
                    "loaded_standards": self.standards_graph.list_loaded_standards(pack_id, extra_dirs=extra_dirs),
                    "loaded_packs": self.standards_graph.list_loaded_packs(pack_id, extra_dirs=extra_dirs),
                }
            )

        if sub == "/refs/graph" and method == "GET":
            proj = self._require_project(pid)
            pack_id = proj.get("pack_id") or "edu-school"
            code = (query.get("code", [""])[0] or "").strip() or None
            clause = (query.get("clause", [""])[0] or "").strip() or None
            q = (query.get("q", [""])[0] or "").strip()
            chapter_id = (query.get("chapter_id", [""])[0] or "").strip() or None
            modality = (query.get("modality", [""])[0] or "").strip() or None
            try:
                limit = int(query.get("limit", ["12"])[0] or 12)
            except ValueError:
                limit = 12
            cache_k = f"refs_graph|{code or ''}|{clause or ''}|{q}|{chapter_id or ''}|{modality or ''}|{limit}"

            def _compute_refs_graph() -> Dict[str, Any]:
                extra_dirs = self.db.get_project_scoped_jsonl_dirs(pid, pack_id=pack_id)
                slots_map = {s["slot_key"]: s for s in self.db.list_slots(pid)}
                vitals = calc_mod.compute_vitals(self.db, pid)
                chapters = self.db.list_chapters(pid)
                loaded_packs = self.standards_graph.list_loaded_packs(pack_id, extra_dirs=extra_dirs)
                atlas = self.standards_graph.build_atlas(
                    pack_id,
                    project_meta=proj,
                    vitals=vitals,
                    slots_map=slots_map,
                    chapters=chapters,
                    extra_dirs=extra_dirs,
                )
                if code and not q and not chapter_id and not modality:
                    g_res = self.standards_graph.get_clause_graph(pack_id, code, clause_no=clause, extra_dirs=extra_dirs)
                    g_res["clauses"] = self.standards_graph.enrich_clauses_with_eval_hints(g_res.get("clauses") or [], slots_map)
                    g_res["pruned_standards"] = []
                    g_res["loaded_standards"] = self.standards_graph.list_loaded_standards(pack_id, extra_dirs=extra_dirs)
                    g_res["loaded_packs"] = loaded_packs
                    g_res["atlas"] = atlas
                    return g_res
                res = self.standards_graph.search_clauses(
                    pack_id,
                    query=q,
                    standard_code=code,
                    clause_no=clause,
                    chapter_id=chapter_id,
                    modality=modality,
                    limit=limit,
                    extra_dirs=extra_dirs,
                )
                res["clauses"] = self.standards_graph.enrich_clauses_with_eval_hints(res.get("clauses") or [], slots_map)
                res["loaded_packs"] = loaded_packs
                res["atlas"] = atlas
                return res

            return self._cached_json_get(proj, cache_k, _compute_refs_graph)

        if sub == "/refs/precedence" and method == "GET":
            proj = self._require_project(pid)
            pack_id = proj.get("pack_id") or "edu-school"
            extra_dirs = self.db.get_project_scoped_jsonl_dirs(pid, pack_id=pack_id)
            prec = self.standards_graph.get_precedence(pack_id, extra_dirs=extra_dirs)
            chapter_id = (query.get("chapter_id", [""])[0] or "").strip()
            if chapter_id:
                prec["chapter_pruned"] = self.standards_graph.prune_standards_for_chapter(
                    pack_id, chapter_id, extra_dirs=extra_dirs
                )
            return _ok(prec)

        if sub == "/refs" and method == "GET":
            self._require_project(pid)
            t0 = time.perf_counter()
            q = (query.get("q", [""])[0] or "").strip()
            ref_type = (query.get("ref_type", [""])[0] or "").strip() or None
            adopted_q = (query.get("adopted", [""])[0] or "").strip().lower()
            adopted_only = adopted_q in {"1", "true", "yes"}
            limit = int(query.get("limit", ["50"])[0] or 50)
            refs = ref_engine.search_refs(self.db, pid, query=q, ref_type=ref_type, adopted_only=adopted_only, limit=limit)
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            return _ok({"refs": refs, "elapsed_ms": elapsed_ms, "total": len(refs)})

        if sub == "/refs/upload" and method == "POST":
            self._require_project(pid)
            ctype = headers.get("content-type", "")
            if "multipart/form-data" in ctype.lower():
                fields, files_dict = _parse_multipart(ctype, body)
                if not files_dict:
                    raise APIError("未检测到上传的政策文件", status=400, code="NO_FILE")
                _fk, (fname, fbytes) = next(iter(files_dict.items()))
                try:
                    doc_parser.validate_uploaded_file(fname, fbytes)
                    ref = ref_engine.upload_policy_file(
                        self.db,
                        pid,
                        fname,
                        fbytes,
                        code=fields.get("code", ""),
                        title=fields.get("title", ""),
                        publisher=fields.get("publisher", "用户上传红头文件"),
                    )
                except ValueError as exc:
                    raise APIError(str(exc), status=400, code="INVALID_DOCUMENT")
                return _ok(
                    {
                        "ref": ref,
                        "is_scanned_pdf": bool(ref.get("is_scanned_pdf")),
                        "scanned_pages": list(ref.get("scanned_pages") or []),
                        "ocr_status": str(ref.get("ocr_status") or "not_needed"),
                        "ocr_warning": str(ref.get("ocr_warning") or ""),
                    },
                    status=201,
                )
            else:
                data = _json_body()
                fname = str(data.get("filename") or "用户上传政策.txt").strip()
                if data.get("content_base64"):
                    try:
                        fbytes = base64.b64decode(data["content_base64"])
                    except Exception as exc:
                        raise APIError(f"无效的 base64 政策文件内容: {exc}", status=400, code="INVALID_BASE64")
                elif "text_content" in data:
                    fbytes = str(data["text_content"]).encode("utf-8")
                else:
                    raise APIError("缺少上传政策文件内容", status=400, code="MISSING_CONTENT")
                try:
                    doc_parser.validate_uploaded_file(fname, fbytes)
                    ref = ref_engine.upload_policy_file(
                        self.db,
                        pid,
                        fname,
                        fbytes,
                        code=str(data.get("code") or ""),
                        title=str(data.get("title") or ""),
                        publisher=str(data.get("publisher") or "用户上传红头文件"),
                    )
                except ValueError as exc:
                    raise APIError(str(exc), status=400, code="INVALID_DOCUMENT")
                return _ok(
                    {
                        "ref": ref,
                        "is_scanned_pdf": bool(ref.get("is_scanned_pdf")),
                        "scanned_pages": list(ref.get("scanned_pages") or []),
                        "ocr_status": str(ref.get("ocr_status") or "not_needed"),
                        "ocr_warning": str(ref.get("ocr_warning") or ""),
                    },
                    status=201,
                )

        if sub == "/refs/web-search" and method == "POST":
            self._require_project(pid)
            data = _json_body()
            res = ref_engine.run_web_policy_search(self.db, self.ai, pid, query=data.get("query"))
            return _ok(res)

        m_ref_adopt = re.match(r"^/refs/([^/]+)/adopt$", sub)
        if m_ref_adopt and method == "POST":
            self._require_project(pid)
            rid = urllib.parse.unquote(m_ref_adopt.group(1))
            data = _json_body()
            adopted = bool(data.get("adopted", True))
            try:
                res = ref_engine.adopt_ref(self.db, pid, rid, adopted=adopted)
            except KeyError:
                raise APIError(f"依据不存在: {rid}", status=404, code="REF_NOT_FOUND")
            return _ok(res)

        # ---- AUDIT: LINT V1-V10, RUBRICS, BLIND REVIEW, INTERFACES ----
        if sub == "/audit/lint" and method == "GET":
            self._require_project(pid)
            findings = self.db.list_lint_findings(pid)
            return _ok({"findings": findings, "summary": verify_mod._summarize_findings(findings), "elapsed_ms": 0.0})

        if sub == "/audit/lint" and method == "POST":
            self._require_project(pid)
            return _ok(verify_mod.run_lint(self.db, pid, persist=True))

        if sub == "/audit/lint/fix-all" and method == "POST":
            self._require_project(pid)
            return _ok(verify_mod.fix_lint_issues(self.db, pid, respect_lock=True))

        if sub == "/audit/rubrics" and method == "GET":
            self._require_project(pid)
            return _ok({"rubrics": self.db.list_rubrics(pid)})

        if sub == "/audit/rubrics" and method == "POST":
            self._require_project(pid)
            data = _json_body()
            question = str(data.get("question") or "").strip()
            if not question:
                raise APIError("审校问题不能为空", status=400, code="MISSING_QUESTION")
            raw_scope = data.get("scope_chapters")
            if isinstance(raw_scope, (list, tuple)):
                scope_chapters = ",".join(str(x).strip() for x in raw_scope if str(x).strip()) or "all"
            else:
                scope_chapters = str(raw_scope or "all").strip() or "all"
            rubric = self.db.upsert_rubric(
                pid,
                {
                    "id": make_id("rub"),
                    "category": str(data.get("category") or "专家审校"),
                    "question": question,
                    "scope_chapters": scope_chapters,
                    "status": "pending",
                    "is_team_pinned": bool(data.get("is_team_pinned", False)),
                },
            )
            if data.get("run_ai", True) and hasattr(self.ai, "run_custom_rubric"):
                try:
                    ai_res = self.ai.run_custom_rubric(pid, rubric) or {}
                    rubric = self.db.update_rubric(
                        pid,
                        rubric["id"],
                        status=str(ai_res.get("status") or "warn"),
                        finding_detail=str(ai_res.get("finding_detail") or ""),
                        suggested_patch_block_id=str(ai_res.get("suggested_patch_block_id") or ""),
                        suggested_patch_html=str(ai_res.get("suggested_patch_html") or ""),
                    ) or rubric
                except Exception as exc:
                    rubric = self.db.update_rubric(pid, rubric["id"], status="warn", finding_detail=f"AI 审校暂不可用: {exc}") or rubric
            if rubric.get("is_team_pinned"):
                self.db.sync_rubric_to_pack_yaml(pid, rubric, True)
            return _ok({"rubric": rubric}, status=201)

        m_rub_pin = re.match(r"^/audit/rubrics/([^/]+)/pin$", sub)
        if m_rub_pin and method == "POST":
            self._require_project(pid)
            rid = urllib.parse.unquote(m_rub_pin.group(1))
            existing = self.db.get_rubric(pid, rid)
            if not existing:
                raise APIError(f"审校条目不存在: {rid}", status=404, code="RUBRIC_NOT_FOUND")
            data = _json_body()
            new_pinned = bool(data["pinned"]) if "pinned" in data else (not existing["is_team_pinned"])
            rubric = self.db.update_rubric(pid, rid, is_team_pinned=new_pinned) or existing
            synced = self.db.sync_rubric_to_pack_yaml(pid, rubric, new_pinned)
            self.db.log_decision(pid, "pin_rubric", "rubric", rid, {"pinned": new_pinned, "yaml_synced": synced}, actor="human")
            return _ok({"rubric": rubric, "yaml_synced": synced})

        m_rub_del = re.match(r"^/audit/rubrics/([^/]+)$", sub)
        if m_rub_del and method == "DELETE":
            self._require_project(pid)
            rid = urllib.parse.unquote(m_rub_del.group(1))
            deleted = self.db.delete_rubric(pid, rid)
            if not deleted:
                raise APIError(f"审校条目不存在: {rid}", status=404, code="RUBRIC_NOT_FOUND")
            self.db.log_decision(pid, "delete_rubric", "rubric", rid, {}, actor="human")
            return _ok({"ok": True, "deleted": rid, "rubrics": self.db.list_rubrics(pid)})

        m_rub_run = re.match(r"^/audit/rubrics/([^/]+)/run$", sub)
        if m_rub_run and method == "POST":
            self._require_project(pid)
            rid = urllib.parse.unquote(m_rub_run.group(1))
            rubric = self.db.get_rubric(pid, rid)
            if not rubric:
                raise APIError(f"审校条目不存在: {rid}", status=404, code="RUBRIC_NOT_FOUND")
            if hasattr(self.ai, "run_custom_rubric"):
                try:
                    try:
                        ai_res = self.ai.run_custom_rubric(pid, rubric, existing_rubric_id=rid) or {}
                    except TypeError:
                        ai_res = self.ai.run_custom_rubric(pid, rubric) or {}
                    rubric = self.db.update_rubric(
                        pid,
                        rid,
                        status=str(ai_res.get("status") or "warn"),
                        finding_detail=str(ai_res.get("finding_detail") or ""),
                        suggested_patch_block_id=str(ai_res.get("suggested_patch_block_id") or ""),
                        suggested_patch_html=str(ai_res.get("suggested_patch_html") or ""),
                    ) or rubric
                except Exception as exc:
                    rubric = self.db.update_rubric(
                        pid,
                        rid,
                        status="warn",
                        finding_detail=f"AI 审校执行失败: {exc}",
                    ) or rubric
            self.db.log_decision(pid, "run_rubric", "rubric", rid, {"status": rubric.get("status")}, actor="human")
            return _ok({"rubric": rubric})

        m_rub_patch = re.match(r"^/audit/rubrics/([^/]+)/apply-patch$", sub)
        if m_rub_patch and method == "POST":
            self._require_project(pid)
            rid = urllib.parse.unquote(m_rub_patch.group(1))
            rubric = self.db.get_rubric(pid, rid)
            if not rubric:
                raise APIError(f"审校条目不存在: {rid}", status=404, code="RUBRIC_NOT_FOUND")
            patch_html = (rubric.get("suggested_patch_html") or "").strip()
            if not patch_html:
                raise APIError("该审校条目暂无可挂载的补强段落", status=400, code="NO_PATCH")

            # Resolve target block deterministically (explicit block_id -> best block in scope_chapters -> first project block)
            target_bid = str(rubric.get("suggested_patch_block_id") or "").strip()
            target_blk = self.db.get_block(pid, target_bid) if target_bid else None
            scope_list = [c.strip() for c in str(rubric.get("scope_chapters") or "ch05").split(",") if re.match(r"^ch\d{2}$", c.strip())]
            if target_blk is None:
                cand_blocks: List[Dict[str, Any]] = []
                for sc_ch in (scope_list or ["ch05"]):
                    cand_blocks.extend(self.db.get_chapter_blocks(pid, sc_ch))
                if not cand_blocks:
                    cand_blocks = self.db.get_all_blocks(pid)
                if cand_blocks:
                    hay_q = f"{rubric.get('category', '')} {rubric.get('question', '')} {rubric.get('finding_detail', '')}"
                    q_toks = set(re.findall(r"[\u4e00-\u9fff]{2}|[A-Za-z0-9]{2,}", hay_q.lower()))
                    best_b = cand_blocks[0]
                    best_sc = -1
                    for b in cand_blocks:
                        b_plain = re.sub(r"<[^>]+>", " ", f"{b.get('title', '')} {b.get('html_content', '')}").lower()
                        b_toks = set(re.findall(r"[\u4e00-\u9fff]{2}|[A-Za-z0-9]{2,}", b_plain))
                        sc = len(q_toks & b_toks) + (2 if (b.get("html_content") or "").strip() else 0)
                        if sc > best_sc:
                            best_sc = sc
                            best_b = b
                    target_blk = best_b
            if target_blk is None:
                target_ch = scope_list[0] if scope_list else "ch05"
                target_blk = self.db.upsert_block(
                    pid,
                    {
                        "id": make_id(f"blk_{target_ch}_rub"),
                        "chapter_id": target_ch,
                        "title": f"专家审校补强：{rubric['category']}",
                        "stage": "ready",
                        "owner": "ai",
                        "locked": False,
                        "html_content": "",
                        "raw_summary_html": f"<p><strong>专家审校补强：{rubric['category']}</strong></p>",
                    },
                )

            # STRICT V7 PROTECTION: attach non-destructive red/green PatchSuggestion, NEVER overwrite html_content directly!
            old_html = target_blk.get("html_content") or ""
            plain_old = re.sub(r"<[^>]+>", " ", old_html).strip()
            plain_patch = re.sub(r"<[^>]+>", " ", patch_html).strip()
            proposed_html = (old_html + "\n" + patch_html) if old_html.strip() else patch_html
            suggestion_obj = {
                "id": make_id("sug_rub"),
                "title": f"专家审校补强：{rubric.get('category') or '专项审校'}",
                "reason": f"专家审校补强建议（{rubric.get('category') or '专项审校'}）：{str(rubric.get('question') or '')[:80]}",
                "diff_summary": f"针对审校条款「{rubric.get('category') or '专项审校'}」建议在段落末尾补充合规补强论述，请核对红绿对照后采纳。",
                "old_excerpt": plain_old[:220],
                "new_excerpt": f"补充补强：{plain_patch[:200]}",
                "proposed_html": proposed_html,
                "source": "rubric",
                "rubric_id": rid,
                "changed_slots": [],
                "verdict": "待人工确认",
                "created_at": utc_now(),
            }
            self.db.set_block_suggestion(pid, target_blk["id"], suggestion_obj)
            refreshed = self.db.get_block(pid, target_blk["id"]) or target_blk
            note_tag = f"【已挂载修订建议卡至 {refreshed['chapter_id']} · {refreshed['title']}（待正文采纳后自动标绿）】"
            cur_detail = str(rubric.get("finding_detail") or "")
            new_detail = cur_detail if note_tag in cur_detail else f"{cur_detail} {note_tag}".strip()
            rubric = self.db.update_rubric(pid, rid, status="patch_ready", finding_detail=new_detail) or rubric
            self.db.log_decision(
                pid,
                "rubric_apply_patch",
                "block",
                refreshed["id"],
                {"rubric_id": rid, "chapter_id": refreshed["chapter_id"], "locked": bool(refreshed["locked"])},
                actor="human",
            )
            return _ok(
                {
                    "rubric": rubric,
                    "block": refreshed,
                    "block_id": refreshed["id"],
                    "chapter_id": refreshed["chapter_id"],
                    "block_title": refreshed["title"],
                    "locked": bool(refreshed["locked"]),
                    "suggestion": refreshed.get("suggestion") or suggestion_obj,
                }
            )

        if sub == "/audit/blind-review" and method == "GET":
            self._require_project(pid)
            return _ok({"review": self.db.get_latest_blind_review(pid)})

        if sub == "/audit/blind-review" and method == "POST":
            self._require_project(pid)
            data = _json_body()
            chapter_id = data.get("chapter_id") or None
            res = self.ai.run_blind_review(pid, chapter_id=chapter_id)
            if isinstance(res, dict) and "review" in res and isinstance(res["review"], dict):
                review_obj = res["review"]
            else:
                review_obj = res if isinstance(res, dict) else {}
            latest = self.db.get_latest_blind_review(pid)
            if latest and review_obj.get("id") and latest.get("id") == review_obj.get("id"):
                saved = latest
            else:
                saved = self.db.save_blind_review(pid, review_obj)
            return _ok({"review": saved})

        if sub == "/audit/blind-review/apply-patch" and method == "POST":
            proj = self._require_project(pid)
            pack_id = proj.get("pack_id") or "edu-school"
            data = _json_body()
            chapter_id = str(data.get("chapter_id") or "ch10").strip() or "ch10"
            req_bid = str(data.get("block_id") or "").strip() or None
            finding_title = str(data.get("finding_title") or data.get("title") or "双核盲审修订建议").strip()
            finding_detail = str(data.get("finding_detail") or data.get("detail") or "").strip()
            suggested_fix = str(data.get("suggested_fix") or "").strip()
            std_code = str(data.get("standard_code") or "").strip()
            clause_no = str(data.get("clause_no") or "").strip()

            finding_obj = {
                "finding_title": finding_title,
                "finding_detail": finding_detail,
                "suggested_fix": suggested_fix,
                "standard_code": std_code,
                "clause_no": clause_no,
                "title": finding_title,
                "detail": finding_detail,
            }

            # Resolve target block deterministically (fallback if AI doesn't specify one)
            target_blk = self.db.get_block(pid, req_bid) if req_bid else None
            ch_blocks = self.db.get_chapter_blocks(pid, chapter_id)
            if target_blk is None and ch_blocks:
                # Try matching title/content bigrams against finding_title + finding_detail
                hay_q = f"{finding_title} {finding_detail} {std_code} {clause_no}"
                q_toks = set(re.findall(r"[\u4e00-\u9fff]{2}|[A-Za-z0-9]{2,}", hay_q.lower()))
                best_b = None
                best_sc = -1
                for b in ch_blocks:
                    b_plain = re.sub(r"<[^>]+>", " ", f"{b.get('title', '')} {b.get('html_content', '')}").lower()
                    b_toks = set(re.findall(r"[\u4e00-\u9fff]{2}|[A-Za-z0-9]{2,}", b_plain))
                    sc = len(q_toks & b_toks) + (2 if (b.get("html_content") or "").strip() else 0)
                    if sc > best_sc:
                        best_sc = sc
                        best_b = b
                target_blk = best_b or ch_blocks[0]
            if target_blk is None:
                all_b = self.db.get_all_blocks(pid)
                if not all_b:
                    raise APIError("当前项目尚无可挂载建议卡的正文块", status=404, code="BLOCK_NOT_FOUND")
                target_blk = all_b[0]

            suggestion_obj: Optional[Dict[str, Any]] = None
            if self.ai is not None and hasattr(self.ai, "generate_blind_review_patch"):
                try:
                    ai_out = self.ai.generate_blind_review_patch(pid, chapter_id, finding_obj, block_id=req_bid or target_blk["id"])
                    if isinstance(ai_out, dict):
                        if ai_out.get("block_id"):
                            cand_b = self.db.get_block(pid, str(ai_out["block_id"]))
                            if cand_b:
                                target_blk = cand_b
                        if isinstance(ai_out.get("suggestion"), dict):
                            suggestion_obj = dict(ai_out["suggestion"])
                        elif ai_out.get("proposed_html"):
                            suggestion_obj = dict(ai_out)
                except Exception:
                    suggestion_obj = None

            if not suggestion_obj:
                # Ground deterministic non-destructive PatchSuggestion in StandardsGraphEngine
                graph_clause_note = ""
                std_ref_label = f"{std_code} §{clause_no}".strip() if std_code else ""
                if std_code:
                    g_res = self.standards_graph.get_clause_graph(
                        pack_id, std_code, clause_no=clause_no or None, extra_dirs=self.db.get_project_jsonl_dirs(pid)
                    )
                    if g_res.get("clauses"):
                        cl0 = g_res["clauses"][0]
                        std_ref_label = f"{cl0['standard_code']} §{cl0['clause_no']}"
                        graph_clause_note = f"（依据 {std_ref_label} 原文：{cl0['text'][:140]}）"
                old_html = target_blk.get("html_content") or ""
                plain_old = re.sub(r"<[^>]+>", " ", old_html).strip()
                fix_body = suggested_fix or finding_detail or finding_title
                cite_tag = f' <span class="cite-pill">{std_ref_label}</span>' if std_ref_label else ""
                patch_para = f"<p><strong>【双核盲审修订补强 · {finding_title}】</strong>{fix_body}{graph_clause_note}{cite_tag}</p>"
                suggestion_obj = {
                    "id": make_id("sug_br"),
                    "title": finding_title,
                    "reason": f"双核盲审修订建议：{finding_title}" + (f"（{std_ref_label}）" if std_ref_label else ""),
                    "diff_summary": f"针对盲审意见「{finding_title}」在段落末尾补充权威条文核查与合规论证。",
                    "old_excerpt": plain_old[:220],
                    "new_excerpt": f"补充修订：{fix_body[:180]}",
                    "proposed_html": old_html + patch_para,
                    "source": "blind_review",
                    "standard_ref": std_ref_label,
                    "changed_slots": [],
                    "verdict": "待人工确认",
                    "created_at": utc_now(),
                }

            # STRICT V7 PROTECTION: write ONLY suggestion_json, NEVER overwrite html_content directly!
            self.db.set_block_suggestion(pid, target_blk["id"], suggestion_obj)
            refreshed = self.db.get_block(pid, target_blk["id"]) or target_blk
            self.db.log_decision(
                pid,
                "blind_review_apply_patch",
                "block",
                refreshed["id"],
                {"chapter_id": refreshed["chapter_id"], "finding_title": finding_title, "locked": bool(refreshed["locked"])},
                actor="human",
            )
            return _ok(
                {
                    "block_id": refreshed["id"],
                    "chapter_id": refreshed["chapter_id"],
                    "block_title": refreshed["title"],
                    "locked": bool(refreshed["locked"]),
                    "suggestion": refreshed.get("suggestion") or suggestion_obj,
                }
            )

        # ---- EXPORT COVER & TYPOGRAPHY SETTINGS ----
        if sub == "/settings/export" and method == "GET":
            self._require_project(pid)
            es = self.db.get_export_settings(pid)
            return _ok({**es, "settings": es})

        if sub == "/settings/export" and method in {"PATCH", "PUT"}:
            self._require_project(pid)
            data = _json_body()
            es = self.db.update_export_settings(pid, data)
            return _ok({**es, "settings": es})

        if sub == "/audit/metamorphic" and method == "POST":
            self._require_project(pid)
            return _ok(verify_mod.run_metamorphic_tests(self.db, pid))

        if sub == "/metrics/quality" and method == "GET":
            self._require_project(pid)
            return _ok(verify_mod.compute_quality_metrics(self.db, pid))

        if sub == "/interfaces" and method == "GET":
            self._require_project(pid)
            return _ok({"interfaces": self.db.list_interfaces(pid)})

        if sub == "/interfaces" and method == "POST":
            self._require_project(pid)
            data = _json_body()
            impact_note = str(
                data.get("impact_note")
                or data.get("payload_text")
                or data.get("content")
                or data.get("description")
                or ""
            ).strip()
            param_key = str(data.get("param_key") or "").strip()
            old_val = str(data.get("old_val") if data.get("old_val") is not None else "").strip()
            new_val = str(data.get("new_val") if data.get("new_val") is not None else "").strip()
            if not impact_note:
                raise APIError("跨专业提资影响说明不能为空", status=400, code="MISSING_PAYLOAD")
            from_disc = str(data.get("from_discipline") or data.get("from_role") or "建筑").strip() or "建筑"
            to_disc = str(data.get("to_discipline") or data.get("to_role") or "投资造价").strip() or "投资造价"
            from_ch = str(data.get("from_chapter") or "ch05").strip() or "ch05"
            to_ch = str(data.get("to_chapter") or "ch07").strip() or "ch07"
            status = str(data.get("status") or "pending").strip() or "pending"
            if status not in {"pending", "warn", "signed"}:
                status = "pending"
            created = self.db.upsert_interface(
                pid,
                {
                    "id": str(data.get("id") or make_id("ifc")),
                    "from_discipline": from_disc,
                    "to_discipline": to_disc,
                    "from_chapter": from_ch,
                    "to_chapter": to_ch,
                    "param_key": param_key or "专业接口条件",
                    "old_val": old_val,
                    "new_val": new_val,
                    "impact_note": impact_note,
                    "status": status,
                    "signed_by": str(data.get("signed_by") or ""),
                    "signed_at": str(data.get("signed_at") or ""),
                },
            )
            self.db.log_decision(
                pid,
                "create_interface",
                "interface",
                created["id"],
                {"from": from_disc, "to": to_disc, "from_chapter": from_ch, "to_chapter": to_ch, "param_key": created.get("param_key", "")},
                actor="human",
            )
            return _ok({"interface": created, "interfaces": self.db.list_interfaces(pid)}, status=201)

        m_ifc_sign = re.match(r"^/interfaces/([^/]+)/sign$", sub)
        if m_ifc_sign and method == "POST":
            self._require_project(pid)
            iid = urllib.parse.unquote(m_ifc_sign.group(1))
            data = _json_body()
            signed = self.db.sign_interface(pid, iid, signed_by=str(data.get("signed_by") or "专业负责人"), note=str(data.get("note") or ""))
            if not signed:
                raise APIError(f"跨专业接口单不存在: {iid}", status=404, code="INTERFACE_NOT_FOUND")
            return _ok({"interface": signed})

        # ---- AI COPILOT, PLATE AI, SLASH COMMANDS, CHAPTER WRITING, WAVES ----
        if sub == "/ai/plate-copilot" and method == "POST":
            self._require_project(pid)
            data = _json_body()
            prompt = str(data.get("prompt") or "").strip()
            system = str(data.get("system") or "").strip()
            ctx = data.get("ctx") if isinstance(data.get("ctx"), dict) else {}
            block_id = data.get("block_id") or data.get("blockId") or ctx.get("blockId") or ctx.get("block_id") or None
            chapter_id = data.get("chapter_id") or data.get("chapterId") or ctx.get("chapterId") or ctx.get("chapter_id") or None
            completion = "0"
            if self.ai is not None and hasattr(self.ai, "complete_plate_copilot"):
                try:
                    raw_out = self.ai.complete_plate_copilot(
                        pid,
                        prompt,
                        system=system,
                        block_id=block_id,
                        chapter_id=chapter_id,
                    )
                    if isinstance(raw_out, dict):
                        completion = str(raw_out.get("text") if raw_out.get("text") is not None else "0")
                    elif raw_out is not None:
                        completion = str(raw_out)
                except Exception:
                    completion = "0"
            fmt_req = str(data.get("format") or "").strip().lower()
            if fmt_req == "text":
                return (
                    200,
                    "text/plain; charset=utf-8",
                    completion.encode("utf-8"),
                    {"X-Accel-Buffering": "no"},
                )
            return _ok({"text": completion})

        if sub == "/ai/chat" and method == "GET":
            self._require_project(pid)
            return _ok({"messages": self.db.list_chat_messages(pid)})

        if sub == "/ai/chat" and method == "POST":
            self._require_project(pid)
            data = _json_body()
            message = str(data.get("message") or "").strip()
            if not message:
                raise APIError("对话内容不能为空", status=400, code="EMPTY_MESSAGE")
            chapter_id = data.get("chapter_id") or None
            block_id = data.get("selected_block_id") or data.get("block_id") or None
            self.db.append_chat_message(pid, "user", message, chapter_id=chapter_id or "", block_id=block_id or "")
            res = self.ai.chat(pid, message, chapter_id=chapter_id, selected_block_id=block_id) or {}
            reply = str(res.get("reply") or res.get("message") or "")
            self.db.append_chat_message(
                pid,
                "assistant",
                reply,
                chapter_id=chapter_id or "",
                block_id=block_id or "",
                meta={"model": res.get("model", ""), "actions": res.get("actions") or []},
            )
            return _ok(
                {
                    "reply": reply,
                    "model": res.get("model") or (self.ai.is_configured().get("fast_model", "") if hasattr(self.ai, "is_configured") else ""),
                    "actions": res.get("actions") or [],
                    "slash_result": res.get("slash_result"),
                    "messages": self.db.list_chat_messages(pid),
                }
            )

        if sub == "/ai/chat/apply-suggestion" and method == "POST":
            self._require_project(pid)
            data = _json_body()
            bid = str(data.get("block_id") or data.get("selected_block_id") or "").strip() or None
            cid = str(data.get("chapter_id") or "").strip() or None
            msg_id = data.get("message_id")
            draft_text = str(data.get("draft_text") or "").strip()
            if self.ai is not None and hasattr(self.ai, "apply_copilot_suggestion"):
                res = self.ai.apply_copilot_suggestion(
                    pid,
                    block_id=bid,
                    chapter_id=cid,
                    message_id=msg_id,
                    draft_text=draft_text,
                )
            else:
                # Deterministic fallback for minimal mock/fallback AI engines
                target_blk = self.db.get_block(pid, bid) if bid else None
                if not target_blk and cid:
                    cblks = self.db.get_chapter_blocks(pid, cid)
                    target_blk = cblks[0] if cblks else None
                if not target_blk:
                    raise APIError("未找到目标正文段落", status=404, code="BLOCK_NOT_FOUND")
                eff_draft = draft_text
                if not eff_draft and msg_id is not None:
                    for m in reversed(self.db.list_chat_messages(pid)):
                        if str(m.get("id")) == str(msg_id):
                            eff_draft = str(m.get("content") or "").strip()
                            break
                if not eff_draft:
                    raise APIError("缺少 draft_text 或有效 message_id", status=400, code="MISSING_DRAFT")
                orig_h = str(target_blk.get("html_content") or "")
                prop_h = sanitize_block_html(f"<p>{html_lib.escape(eff_draft)}</p>")
                sug_obj = {
                    "id": make_id("sug_cop"),
                    "source": "copilot_chat",
                    "verdict": "copilot_patch",
                    "title": "AI 副驾修订建议卡",
                    "reason": "来自 AI 副驾修订方案（审阅后一键采纳）",
                    "old_excerpt": re.sub(r"<[^>]+>", "", orig_h)[:180],
                    "new_excerpt": eff_draft[:220],
                    "proposed_html": prop_h,
                    "changed_slots": list(target_blk.get("slot_keys") or []),
                    "created_at": utc_now(),
                }
                self.db.set_block_suggestion(pid, target_blk["id"], sug_obj)
                res = {
                    "ok": True,
                    "block_id": target_blk["id"],
                    "chapter_id": target_blk["chapter_id"],
                    "locked_protected": bool(target_blk.get("locked")),
                    "suggestion": sug_obj,
                    "message": f"✓ 已为「{target_blk.get('title') or target_blk['id']}」生成段顶修订建议卡。",
                }
            if not res.get("ok"):
                raise APIError(str(res.get("message") or "生成副驾修订建议卡失败"), status=400, code="APPLY_SUGGESTION_FAILED")
            return _ok(res)

        if sub == "/ai/slash" and method == "POST":
            self._require_project(pid)
            data = _json_body()
            raw_cmd = str(data.get("cmd") or "").strip()
            if not raw_cmd:
                raise APIError("缺少 cmd 字段", status=400, code="MISSING_CMD")
            arg = str(data.get("arg") or "").strip()
            # Split embedded args cleanly (e.g. cmd="/查依据 容积率", arg="" -> cmd="/查依据", arg="容积率")
            m_sp = re.match(r"^(/\S+)(?:\s+(.*))?$", raw_cmd)
            if m_sp:
                cmd = m_sp.group(1)
                if not arg and m_sp.group(2):
                    arg = m_sp.group(2).strip()
            else:
                cmd = raw_cmd
            chapter_id = data.get("chapter_id") or None
            block_id = data.get("block_id") or None
            user_cmd_text = f"{cmd} {arg}".strip()
            self.db.append_chat_message(pid, "user", user_cmd_text, chapter_id=chapter_id or "", block_id=block_id or "")

            # Handle fast deterministic commands cleanly or delegate to ai_engine.run_slash_command
            if cmd == "/重算":
                recalc = calc_mod.recalc_project(self.db, pid, create_suggestions_for_locked=True)
                msg = f"参数确定性重算完成（{recalc['elapsed_ms']}ms）：总投资 {recalc['vitals'].get('total_investment')} 万元"
                act_obj = {"type": "refresh_all", "label": "刷新指标与附表", "cmd": "/重算"}
                self.db.append_chat_message(
                    pid,
                    "assistant",
                    msg,
                    chapter_id=chapter_id or "",
                    block_id=block_id or "",
                    meta={"cmd": cmd, "action": act_obj, "actions": [act_obj]},
                )
                return _ok(
                    {
                        "cmd": cmd,
                        "ok": True,
                        "message": msg,
                        "action": act_obj,
                        "actions": [act_obj],
                        "slots": recalc["slots"],
                        "vitals": recalc["vitals"],
                        "sensitivity": recalc["sensitivity"],
                        "data": recalc,
                    }
                )
            if cmd == "/审校":
                target_ch = arg.lower() if re.match(r"^ch\d{2}$", arg.lower()) else None
                if target_ch:
                    lint_res = verify_mod.run_lint_for_chapter(self.db, pid, target_ch)
                    open_cnt = lint_res["summary"]["open"]
                    msg = f"{target_ch.upper()} 章节 V1–V10 机检完成：发现 {open_cnt} 项待处理"
                else:
                    lint_res = verify_mod.run_lint(self.db, pid, persist=True)
                    open_cnt = lint_res["summary"]["open"]
                    msg = f"全文 V1–V10 机检完成：发现 {open_cnt} 项待处理"
                act_obj = {"type": "open_audit", "label": "打开统一审校台", "cmd": user_cmd_text}
                self.db.append_chat_message(
                    pid,
                    "assistant",
                    msg,
                    chapter_id=target_ch or (chapter_id or ""),
                    block_id=block_id or "",
                    meta={"cmd": cmd, "action": act_obj, "actions": [act_obj]},
                )
                return _ok(
                    {
                        "cmd": cmd,
                        "ok": True,
                        "message": msg,
                        "action": act_obj,
                        "actions": [act_obj],
                        "data": lint_res,
                    }
                )
            res = self.ai.run_slash_command(pid, cmd, arg=arg, chapter_id=chapter_id, block_id=block_id) or {}
            # Normalize plural actions[] from singular action dict so reload preserves clickable action chips
            actions_list: List[Any] = []
            if isinstance(res.get("actions"), list) and res["actions"]:
                actions_list = list(res["actions"])
            elif isinstance(res.get("action"), dict):
                actions_list = [res["action"]]
            if actions_list and not res.get("actions"):
                res = {**res, "actions": actions_list}
            reply_msg = str(res.get("message") or res.get("reply") or "")
            if reply_msg:
                self.db.append_chat_message(
                    pid,
                    "assistant",
                    reply_msg,
                    chapter_id=chapter_id or "",
                    block_id=block_id or "",
                    meta={"cmd": cmd, "action": res.get("action") or "", "actions": actions_list},
                )
            return _ok(res)

        if sub == "/ai/write-chapter" and method == "POST":
            self._require_project(pid)
            data = _json_body()
            chapter_id = str(data.get("chapter_id") or "").strip()
            if not chapter_id:
                raise APIError("缺少 chapter_id", status=400, code="MISSING_CHAPTER")
            mode = str(data.get("mode") or "full").strip()
            res = self.ai.write_chapter(
                pid,
                chapter_id,
                mode=mode,
                verify_fn=lambda _pid, _cid: verify_mod.run_lint_for_chapter(self.db, _pid, _cid),
            )
            return _ok(res)

        if sub == "/ai/waves/start" and method == "POST":
            self._require_project(pid)
            data = _json_body()
            chapters = data.get("chapters")
            mode = str(data.get("mode") or "full").strip().lower()
            if mode not in {"full", "detailed"}:
                mode = "full"
            with self._get_wave_lock(pid):
                running_job = self.db.has_running_wave_job(pid)
                if running_job is not None:
                    raise APIError(
                        "该项目已有波次生成任务正在运行中，请先查看实时进度或等待当前任务结束。",
                        status=409,
                        code="JOB_ALREADY_RUNNING",
                        extra={"job": running_job},
                    )
                try:
                    job = self.ai.start_wave_job(pid, chapters=chapters, mode=mode)
                except TypeError:
                    job = self.ai.start_wave_job(pid, chapters=chapters)
            return _ok({"job": job}, status=202)

        if sub == "/ai/waves/status" and method == "GET":
            self._require_project(pid)
            job = self.db.get_latest_wave_job(pid)
            if not job:
                chs = self.db.list_chapters(pid)
                ai_cfg = self.ai.is_configured() if hasattr(self.ai, "is_configured") else {}
                live_model = str(ai_cfg.get("fast_model") or "")
                job = {
                    "id": "",
                    "status": "idle",
                    "current_wave": 0,
                    "chapters": [
                        {
                            "chapter_id": c["id"],
                            "wave": c["wave"],
                            "status": "done" if c["status"] == "ready" else "pending",
                            "model": live_model,
                            "elapsed_s": 0,
                            "heal_rounds": 0,
                            "lint_pass": True,
                            "error": "",
                        }
                        for c in chs
                    ],
                    "logs": [],
                }
            return _ok({"job": job})

        # ---- EXPORTS ----
        if sub == "/export-readiness" and method == "GET":
            self._require_project(pid)
            chapters = self.db.list_chapters(pid)
            all_blocks = self.db.get_all_blocks(pid)
            blks_by_ch: Dict[str, List[Dict[str, Any]]] = {}
            for b in all_blocks:
                blks_by_ch.setdefault(str(b.get("chapter_id") or ""), []).append(b)
            _skeleton_markers = ("尚未导入项目基础提资文件", "点击「AI 写本章」启动生成", "（骨架留白）")
            undrafted_chapters: List[Dict[str, str]] = []
            for ch in chapters:
                cid = str(ch.get("id") or "")
                ch_blks = blks_by_ch.get(cid) or []
                has_real_draft = False
                for b in ch_blks:
                    if b.get("stage") == "ready":
                        b_html = str(b.get("html_content") or "")
                        if not any(mk in b_html for mk in _skeleton_markers):
                            has_real_draft = True
                            break
                if not has_real_draft:
                    undrafted_chapters.append(
                        {
                            "chapter_id": cid,
                            "title": f"第{ch.get('num', '')}章 {ch.get('title', cid)}".strip(),
                        }
                    )
            lint_res = verify_mod.run_lint(self.db, pid)
            open_lint_errors = int((lint_res.get("summary") or {}).get("errors") or 0)
            pending_interfaces = sum(1 for c in self.db.list_interfaces(pid) if c.get("status") == "pending")
            pending_diffs = sum(1 for d in self.db.list_file_diffs(pid) if d.get("decision") == "pending")
            missing_slots = sum(
                1
                for s in self.db.list_slots(pid)
                if not str(s.get("formula") or "").strip()
                and (s.get("status") in {"missing", "waived"} or s.get("value") is None)
            )
            bindings_by_bid = {str(cb["block_id"]): cb for cb in self.db.list_claim_bindings(pid)}
            invalidated_claims: List[Dict[str, Any]] = []
            for b in all_blocks:
                if b.get("claim_status") == "claim_invalidated":
                    cb = bindings_by_bid.get(b["id"]) or {}
                    last_ev = cb.get("last_eval") if isinstance(cb.get("last_eval"), dict) else {}
                    invalidated_claims.append(
                        {
                            "block_id": b["id"],
                            "chapter_id": b["chapter_id"],
                            "title": b["title"],
                            "reason": str(last_ev.get("reason") or "上游指标或强条翻红导致论断失效"),
                            "assertions": list(last_ev.get("assertions") or []),
                        }
                    )
            open_blocker_requirements = sum(
                1
                for req in self.db.list_requirements(pid, status="open")
                if str(req.get("priority") or "").lower() == "blocker"
            )
            blocker_count = (
                len(invalidated_claims)
                + open_blocker_requirements
                + len(undrafted_chapters)
                + open_lint_errors
                + pending_interfaces
                + pending_diffs
                + missing_slots
            )
            return _ok(
                {
                    "ready": blocker_count == 0,
                    "invalidated_claims": invalidated_claims,
                    "open_blocker_requirements": open_blocker_requirements,
                    "undrafted_chapters": undrafted_chapters,
                    "open_lint_errors": open_lint_errors,
                    "pending_interfaces": pending_interfaces,
                    "pending_diffs": pending_diffs,
                    "missing_slots": missing_slots,
                    "blocker_count": blocker_count,
                }
            )

        if sub == "/export/docx" and method == "GET":
            self._require_project(pid)
            req_mode = (query.get("mode", [""])[0] or "").strip().lower() or None
            fname, docx_bytes = exporter.build_report_docx(self.db, pid, export_mode=req_mode)
            return (
                200,
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                docx_bytes,
                {"Content-Disposition": _build_content_disposition(fname, "feasibility_report.docx")},
            )

        if sub == "/export/xlsx" and method == "GET":
            self._require_project(pid)
            fname, xlsx_bytes = excel_exporter.build_financial_xlsx(self.db, pid)
            return (
                200,
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                xlsx_bytes,
                {"Content-Disposition": _build_content_disposition(fname, "financial_model.xlsx")},
            )

        if sub == "/export/archive-zip" and method == "GET":
            self._require_project(pid)
            req_mode = (query.get("mode", [""])[0] or "").strip().lower() or None
            fname, zip_bytes = exporter.build_archive_zip(self.db, pid, export_mode=req_mode)
            return (
                200,
                "application/zip",
                zip_bytes,
                {"Content-Disposition": _build_content_disposition(fname, "delivery_archive.zip")},
            )

        if sub == "/export/data-request" and method == "GET":
            self._require_project(pid)
            fmt = (query.get("format", ["docx"])[0] or "docx").lower()
            dr = exporter.build_data_request(self.db, pid)
            if fmt == "json":
                return _ok({"items": dr["items"], "markdown": dr["markdown"]})
            if fmt == "md":
                return (
                    200,
                    "text/markdown; charset=utf-8",
                    dr["markdown"].encode("utf-8"),
                    {"Content-Disposition": _build_content_disposition(dr["filename_md"], "data_request.md")},
                )
            return (
                200,
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                dr["docx_bytes"],
                {"Content-Disposition": _build_content_disposition(dr["filename_docx"], "data_request.docx")},
            )

        if sub == "/export/review-brief" and method == "GET":
            self._require_project(pid)
            fmt = (query.get("format", ["md"])[0] or "md").lower()
            rb = exporter.build_review_brief(self.db, pid)
            if fmt == "json":
                return _ok({"sections": rb["sections"], "markdown": rb["markdown"]})
            return (
                200,
                "text/markdown; charset=utf-8",
                rb["markdown"].encode("utf-8"),
                {"Content-Disposition": _build_content_disposition(rb["filename_md"], "review_brief.md")},
            )

        raise APIError(f"未找到接口: {method} {path}", status=404, code="NOT_FOUND")


class WorkbenchHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, server_address: Tuple[str, int], app: WorkbenchApp):
        self.app = app
        super().__init__(server_address, WorkbenchRequestHandler)


class WorkbenchRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:
        # Quiet, safe access logs (never logs request bodies or headers/secrets)
        if os.environ.get("W1212_VERBOSE_LOG", "") == "1":
            sys.stderr.write(f"[1212zz] {self.address_string()} - {format % args}\n")

    def _read_body(self) -> bytes:
        raw_len = self.headers.get("Content-Length")
        if not raw_len:
            return b""
        try:
            length = int(raw_len)
        except ValueError:
            raise APIError("无效的 Content-Length", status=400, code="BAD_LENGTH")
        if length < 0 or length > MAX_BODY_BYTES:
            raise APIError("请求体超过 64MB 上限", status=413, code="PAYLOAD_TOO_LARGE")
        return self.rfile.read(length) if length > 0 else b""

    def _send_response(
        self,
        status: int,
        content_type: str,
        body: bytes,
        extra_headers: Optional[Dict[str, str]] = None,
        head_only: bool = False,
    ) -> None:
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.end_headers()
            if not head_only and body:
                self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return

    def _serve_static(self, raw_path: str, head_only: bool = False) -> bool:
        app: WorkbenchApp = self.server.app  # type: ignore
        static_dir = app.config.static_dir
        if not static_dir.exists():
            return False
        sub = raw_path
        if sub.startswith("/apps/1212zz-writing/"):
            sub = sub[len("/apps/1212zz-writing/") :]
        sub = sub.lstrip("/") or "index.html"
        target = (static_dir / urllib.parse.unquote(sub)).resolve()
        try:
            target.relative_to(static_dir.resolve())
        except ValueError:
            return False
        if not target.is_file():
            return False
        ctype, _ = mimetypes.guess_type(str(target))
        if not ctype:
            ctype = "application/octet-stream"
        elif ctype.startswith("text/") or ctype in {"application/javascript", "application/json"}:
            ctype = f"{ctype}; charset=utf-8"
        self._send_response(200, ctype, target.read_bytes(), head_only=head_only)
        return True

    def _handle_chat_stream(self, pid: str) -> None:
        """Stream real Server-Sent Events (SSE) incrementally from ai_engine.stream_copilot_chat."""
        app: WorkbenchApp = self.server.app  # type: ignore
        app._require_project(pid)
        raw_body = self._read_body()
        try:
            data = json.loads(raw_body.decode("utf-8")) if raw_body else {}
        except Exception as exc:
            raise APIError(f"无效的 JSON 请求体: {exc}", status=400, code="INVALID_JSON")
        if not isinstance(data, dict):
            raise APIError("JSON 请求体必须是对象", status=400, code="INVALID_JSON")

        message = str(data.get("message") or "").strip()
        if not message:
            raise APIError("对话内容不能为空", status=400, code="EMPTY_MESSAGE")
        chapter_id = data.get("chapter_id") or None
        block_id = data.get("block_id") or data.get("selected_block_id") or None

        app.db.append_chat_message(pid, "user", message, chapter_id=chapter_id or "", block_id=block_id or "")

        # Send HTTP/1.1 chunked SSE headers immediately so proxies & browsers stream zero-buffered
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache, no-transform")
        self.send_header("Connection", "keep-alive")
        self.send_header("X-Accel-Buffering", "no")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()

        def _write_sse(evt: Dict[str, Any]) -> None:
            payload = f"data: {json.dumps(evt, ensure_ascii=False)}\n\n".encode("utf-8")
            frame = f"{len(payload):x}\r\n".encode("ascii") + payload + b"\r\n"
            self.wfile.write(frame)
            self.wfile.flush()

        collected_chunks: List[str] = []
        done_payload: Optional[Dict[str, Any]] = None
        client_disconnected = False

        try:
            if app.ai is not None and hasattr(app.ai, "stream_copilot_chat"):
                stream_iter = app.ai.stream_copilot_chat(
                    pid,
                    message,
                    chapter_id=chapter_id,
                    block_id=block_id,
                )
            else:
                def _fallback_gen():
                    yield {"type": "meta", "model": "fallback", "chapter_id": chapter_id, "block_id": block_id}
                    t0 = time.perf_counter()
                    res = app.ai.chat(pid, message, chapter_id=chapter_id, selected_block_id=block_id) if app.ai else {}
                    reply_txt = str((res or {}).get("reply") or (res or {}).get("message") or "")
                    if reply_txt:
                        yield {"type": "delta", "text": reply_txt}
                    yield {
                        "type": "done",
                        "reply": reply_txt,
                        "model": str((res or {}).get("model") or "fallback"),
                        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                        "citations": list((res or {}).get("citations") or []),
                        "actions": list((res or {}).get("actions") or []),
                    }
                stream_iter = _fallback_gen()

            for evt in stream_iter:
                if not isinstance(evt, dict):
                    continue
                etype = evt.get("type")
                if etype == "delta" and evt.get("text"):
                    collected_chunks.append(str(evt["text"]))
                elif etype == "done":
                    done_payload = evt
                _write_sse(evt)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            client_disconnected = True
        except Exception as exc:
            try:
                _write_sse({"type": "error", "message": f"流式生成异常: {type(exc).__name__}: {exc}"})
            except Exception:
                client_disconnected = True
        finally:
            if not client_disconnected:
                try:
                    self.wfile.write(b"0\r\n\r\n")
                    self.wfile.flush()
                except Exception:
                    pass
            self.close_connection = True

        # Persist completed assistant reply cleanly to chat history
        final_reply = ""
        final_meta: Dict[str, Any] = {}
        if done_payload is not None:
            final_reply = str(done_payload.get("reply") or "".join(collected_chunks))
            final_meta = {
                "model": done_payload.get("model") or "",
                "citations": done_payload.get("citations") or [],
                "actions": done_payload.get("actions") or [],
                "elapsed_ms": done_payload.get("elapsed_ms"),
            }
        elif collected_chunks:
            final_reply = "".join(collected_chunks)
        if final_reply:
            try:
                app.db.append_chat_message(
                    pid,
                    "assistant",
                    final_reply,
                    chapter_id=chapter_id or "",
                    block_id=block_id or "",
                    meta=final_meta,
                )
            except Exception:
                pass

    def _handle_plate_command_stream(self, pid: str) -> None:
        """Stream AI SDK UI Message Stream v1 SSE events from ai_engine.stream_plate_command."""
        app: WorkbenchApp = self.server.app  # type: ignore
        app._require_project(pid)
        raw_body = self._read_body()
        try:
            data = json.loads(raw_body.decode("utf-8")) if raw_body else {}
        except Exception as exc:
            raise APIError(f"无效的 JSON 请求体: {exc}", status=400, code="INVALID_JSON")
        if not isinstance(data, dict):
            raise APIError("JSON 请求体必须是对象", status=400, code="INVALID_JSON")

        # Validate non-empty prompt/messages BEFORE opening SSE stream
        prompt_text = str(data.get("prompt") or "").strip()
        if not prompt_text and isinstance(data.get("messages"), list):
            for msg in reversed(data["messages"]):
                if not isinstance(msg, dict):
                    continue
                if isinstance(msg.get("parts"), list):
                    p_txt = "".join(
                        str(pt.get("text") or "")
                        for pt in msg["parts"]
                        if isinstance(pt, dict) and pt.get("type") == "text"
                    ).strip()
                    if p_txt:
                        prompt_text = p_txt
                        break
                c_txt = str(msg.get("content") or "").strip()
                if c_txt:
                    prompt_text = c_txt
                    break
        if not prompt_text:
            raise APIError("Plate AI 指令内容不能为空", status=400, code="EMPTY_PROMPT")

        # Validate blockId exists in project when provided
        ctx_in = data.get("ctx") if isinstance(data.get("ctx"), dict) else {}
        req_bid = str(ctx_in.get("blockId") or ctx_in.get("block_id") or data.get("blockId") or data.get("block_id") or "").strip()
        if req_bid and not app.db.get_block(pid, req_bid):
            raise APIError(f"正文块不存在: {req_bid}", status=404, code="BLOCK_NOT_FOUND")

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("x-vercel-ai-ui-message-stream", "v1")
        self.send_header("Cache-Control", "no-cache, no-transform")
        self.send_header("Connection", "keep-alive")
        self.send_header("X-Accel-Buffering", "no")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()

        def _write_chunk(raw_sse: str) -> None:
            payload = raw_sse.encode("utf-8")
            frame = f"{len(payload):x}\r\n".encode("ascii") + payload + b"\r\n"
            self.wfile.write(frame)
            self.wfile.flush()

        def _write_evt(evt: Any) -> None:
            if isinstance(evt, dict):
                _write_chunk(f"data: {json.dumps(evt, ensure_ascii=False)}\n\n")
            elif isinstance(evt, str):
                s = evt if evt.startswith("data:") else f"data: {evt}"
                if not s.endswith("\n\n"):
                    s = s.rstrip("\n") + "\n\n"
                _write_chunk(s)

        client_disconnected = False
        sent_done = False
        try:
            if app.ai is not None and hasattr(app.ai, "stream_plate_command"):
                stream_iter = app.ai.stream_plate_command(pid, data)
            else:
                def _unavail_gen():
                    yield {"type": "start", "messageId": make_id("msg")}
                    yield {"type": "error", "errorText": "当前 AI 引擎尚未启用 stream_plate_command。"}
                    yield {"type": "finish", "finishReason": "error"}
                stream_iter = _unavail_gen()

            for evt in stream_iter:
                if evt == "[DONE]" or evt == "data: [DONE]":
                    _write_chunk("data: [DONE]\n\n")
                    sent_done = True
                    continue
                _write_evt(evt)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            client_disconnected = True
        except Exception as exc:
            try:
                _write_evt({"type": "error", "errorText": f"Plate AI 流式指令异常: {type(exc).__name__}: {exc}"})
            except Exception:
                client_disconnected = True
        finally:
            if not client_disconnected:
                try:
                    if not sent_done:
                        _write_chunk("data: [DONE]\n\n")
                    self.wfile.write(b"0\r\n\r\n")
                    self.wfile.flush()
                except Exception:
                    pass
            self.close_connection = True

        try:
            ctx = data.get("ctx") if isinstance(data.get("ctx"), dict) else {}
            app.db.log_decision(
                pid,
                "plate_command",
                "block",
                str(ctx.get("blockId") or ctx.get("block_id") or data.get("block_id") or pid),
                {"toolName": str(ctx.get("toolName") or data.get("toolName") or "auto")},
                actor="human",
            )
        except Exception:
            pass

    def _handle_block_rewrite_stream(self, pid: str, bid: str) -> None:
        """Stream block rewrite SSE incrementally from ai_engine.stream_rewrite_block (respecting V7 lock)."""
        app: WorkbenchApp = self.server.app  # type: ignore
        app._require_project(pid)
        existing = app.db.get_block(pid, bid)
        if not existing:
            raise APIError(f"正文块不存在: {bid}", status=404, code="BLOCK_NOT_FOUND")
        raw_body = self._read_body()
        try:
            data = json.loads(raw_body.decode("utf-8")) if raw_body else {}
        except Exception as exc:
            raise APIError(f"无效的 JSON 请求体: {exc}", status=400, code="INVALID_JSON")
        if not isinstance(data, dict):
            raise APIError("JSON 请求体必须是对象", status=400, code="INVALID_JSON")

        action = str(data.get("action") or "polish").strip().lower()
        valid_actions = {
            "simplify",
            "expand",
            "fill_blank",
            "custom",
            "continue",
            "polish",
            "compliance_rewrite",
            "strengthen_clause",
        }
        if action not in valid_actions:
            action = "custom"
        instruction = str(data.get("instruction") or "").strip()
        selected_text = str(data.get("selected_text") or "").strip()
        apply_mode = str(data.get("apply_mode") or "preview").strip().lower()
        if apply_mode not in {"preview", "commit"}:
            apply_mode = "preview"

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache, no-transform")
        self.send_header("Connection", "keep-alive")
        self.send_header("X-Accel-Buffering", "no")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()

        def _write_sse(evt: Dict[str, Any]) -> None:
            payload = f"data: {json.dumps(evt, ensure_ascii=False)}\n\n".encode("utf-8")
            frame = f"{len(payload):x}\r\n".encode("ascii") + payload + b"\r\n"
            self.wfile.write(frame)
            self.wfile.flush()

        client_disconnected = False
        try:
            if app.ai is not None and hasattr(app.ai, "stream_rewrite_block"):
                stream_iter = app.ai.stream_rewrite_block(
                    pid,
                    bid,
                    action=action,
                    instruction=instruction,
                    selected_text=selected_text,
                    apply_mode=apply_mode,
                )
            else:
                def _fb_rw_gen():
                    yield {"type": "meta", "action": action, "block_id": bid, "locked": bool(existing.get("locked"))}
                    if app.ai is not None and hasattr(app.ai, "rewrite_block"):
                        try:
                            res = app.ai.rewrite_block(
                                pid,
                                bid,
                                action=action,
                                instruction=instruction,
                                selected_text=selected_text,
                                apply_mode=apply_mode,
                            ) or {}
                        except TypeError:
                            res = app.ai.rewrite_block(pid, bid, action=action, instruction=instruction) or {}
                        refreshed = app.db.get_block(pid, bid) or existing
                        proposed = ""
                        if isinstance(res.get("suggestion"), dict) and res["suggestion"].get("proposed_html"):
                            proposed = str(res["suggestion"]["proposed_html"])
                        elif isinstance(res.get("block"), dict) and res["block"].get("html_content"):
                            proposed = str(res["block"]["html_content"])
                        elif res.get("proposed_html"):
                            proposed = str(res["proposed_html"])
                        if proposed:
                            yield {"type": "delta", "text": proposed}
                        yield {
                            "type": "done",
                            "ok": bool(res.get("ok", True)),
                            "action": action,
                            "apply_mode": apply_mode,
                            "proposed_html": proposed,
                            "block": res.get("block") or refreshed,
                            "suggestion": res.get("suggestion") or refreshed.get("suggestion"),
                        }
                    else:
                        yield {"type": "error", "message": "当前 AI 引擎尚未启用段落改写能力。"}
                stream_iter = _fb_rw_gen()

            for evt in stream_iter:
                if isinstance(evt, dict):
                    _write_sse(evt)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            client_disconnected = True
        except Exception as exc:
            try:
                _write_sse({"type": "error", "message": f"段落流式改写异常: {type(exc).__name__}: {exc}"})
            except Exception:
                client_disconnected = True
        finally:
            if not client_disconnected:
                try:
                    self.wfile.write(b"0\r\n\r\n")
                    self.wfile.flush()
                except Exception:
                    pass
            self.close_connection = True

        try:
            app.db.log_decision(
                pid,
                "rewrite_block_stream",
                "block",
                bid,
                {"action": action, "apply_mode": apply_mode, "locked": bool(existing.get("locked"))},
                actor="human",
            )
        except Exception:
            pass

    def _dispatch(self, method: str) -> None:
        parsed = urllib.parse.urlsplit(self.path)
        raw_path = parsed.path
        query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)

        # Serve static frontend locally when requested outside /api/*
        is_api = raw_path.startswith("/api/") or raw_path == "/api" or raw_path.startswith("/apps/1212zz-writing/api/")
        if not is_api and method in {"GET", "HEAD"}:
            if self._serve_static(raw_path, head_only=(method == "HEAD")):
                return

        try:
            # Intercept SSE streaming routes before buffered handle_api
            if method == "POST":
                m_sse = re.match(r"^(?:/apps/1212zz-writing)?/api/projects/([^/]+)/ai/chat/stream/?$", raw_path)
                if m_sse:
                    pid = urllib.parse.unquote(m_sse.group(1))
                    self._handle_chat_stream(pid)
                    return
                m_plate = re.match(r"^(?:/apps/1212zz-writing)?/api/projects/([^/]+)/ai/plate-command/?$", raw_path)
                if m_plate:
                    pid = urllib.parse.unquote(m_plate.group(1))
                    self._handle_plate_command_stream(pid)
                    return
                m_rw_sse = re.match(r"^(?:/apps/1212zz-writing)?/api/projects/([^/]+)/blocks/([^/]+)/rewrite/stream/?$", raw_path)
                if m_rw_sse:
                    pid = urllib.parse.unquote(m_rw_sse.group(1))
                    bid = urllib.parse.unquote(m_rw_sse.group(2))
                    self._handle_block_rewrite_stream(pid, bid)
                    return

            body = self._read_body() if method in {"POST", "PUT", "PATCH", "DELETE"} else b""
            headers_lower = {k.lower(): v for k, v in self.headers.items()}
            app: WorkbenchApp = self.server.app  # type: ignore
            status, ctype, out_bytes, extra = app.handle_api(method, raw_path, query, headers_lower, body)
            self._send_response(status, ctype, out_bytes, extra_headers=extra, head_only=(method == "HEAD"))
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return
        except APIError as err:
            err_body: Dict[str, Any] = {"error": err.message, "code": err.code, "message": err.message}
            if err.extra:
                err_body.update(err.extra)
            payload = json.dumps(err_body, ensure_ascii=False).encode("utf-8")
            self._send_response(err.status, "application/json; charset=utf-8", payload)
        except Exception:
            request_id = f"req_{uuid.uuid4().hex[:12]}"
            sys.stderr.write(f"[1212zz] [{request_id}] Unhandled error on {method} {raw_path}:\n")
            traceback.print_exc(file=sys.stderr)
            payload = json.dumps(
                {
                    "code": "INTERNAL_ERROR",
                    "error": "服务器内部处理异常，请稍后重试",
                    "message": "服务器内部处理异常，请稍后重试",
                    "request_id": request_id,
                },
                ensure_ascii=False,
            ).encode("utf-8")
            self._send_response(HTTPStatus.INTERNAL_SERVER_ERROR, "application/json; charset=utf-8", payload)

    def do_GET(self) -> None:
        self._dispatch("GET")

    def do_HEAD(self) -> None:
        self._dispatch("HEAD")

    def do_POST(self) -> None:
        self._dispatch("POST")

    def do_PATCH(self) -> None:
        self._dispatch("PATCH")

    def do_PUT(self) -> None:
        self._dispatch("PUT")

    def do_DELETE(self) -> None:
        self._dispatch("DELETE")

    def do_OPTIONS(self) -> None:
        self._send_response(
            204,
            "text/plain; charset=utf-8",
            b"",
            extra_headers={
                "Access-Control-Allow-Methods": "GET, POST, PATCH, PUT, DELETE, OPTIONS",
                "Access-Control-Allow-Headers": "Content-Type, Authorization",
            },
        )


def create_server(
    config: Optional[WorkbenchConfig] = None,
    ai_engine: Any = None,
    auto_seed_demo: bool = True,
) -> WorkbenchHTTPServer:
    cfg = config or load_config()
    app = WorkbenchApp(cfg, ai_engine=ai_engine, auto_seed_demo=auto_seed_demo)
    return WorkbenchHTTPServer((cfg.host, cfg.port), app)


def main() -> None:
    cfg = load_config()
    server = create_server(cfg)
    shutting_down = threading.Event()

    def _shutdown(signum: int, _frame: Any) -> None:
        if shutting_down.is_set():
            return
        shutting_down.set()
        threading.Thread(target=server.shutdown, daemon=True, name="workbench-shutdown").start()

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)
    try:
        server.serve_forever(poll_interval=0.5)
    finally:
        server.server_close()


if __name__ == "__main__":
    main()

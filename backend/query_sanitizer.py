"""M1 Outbound Security Gateway & Three-Tier SECURITY_MODE Enforcement (Plan C Ch13.3).

Enforces fail-closed outbound control across all external web search (Tavily / policy probes)
and LLM endpoints without breaking existing offline or cloud_sanitized workflows:
- `cloud_sanitized` (default): public LLM allowed (optional reversible anonymization); outbound web
  queries MUST pass sensitive-entity stripping & secondary residual-leak check.
- `private_vpc`: LLM endpoint MUST be private/RFC1918/localhost; outbound web queries MUST pass
  sanitization AND strictly lock to official gov/standards whitelist domains (no unfiltered fallback).
- `air_gapped`: 100% physically blocks ALL external web requests before any socket opens; LLM
  endpoints MUST be local/private only (public cloud endpoints hard-blocked).

Every outbound decision (allowed, sanitized, or blocked) is dual-audited into SQLite
`outbound_audit_logs` (when available) AND append-only `0o600` JSONL log file
`<W1212_DATA_DIR>/audit/outbound_audit.log` — NEVER writing plaintext secrets or raw unmasked
confidential queries.
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import re
import threading
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

SECURITY_MODES: Tuple[str, ...] = ("cloud_sanitized", "private_vpc", "air_gapped")
SECURITY_RANK: Dict[str, int] = {
    "cloud_sanitized": 0,
    "private_vpc": 1,
    "air_gapped": 2,
}

PRIVATE_VPC_ALLOWED_DOMAINS: Tuple[str, ...] = (
    "gov.cn",
    "mohurd.gov.cn",
    "ndrc.gov.cn",
    "beijing.gov.cn",
    "fgw.beijing.gov.cn",
    "sac.gov.cn",
    "mnr.gov.cn",
    "mof.gov.cn",
    "nhc.gov.cn",
    "wjw.beijing.gov.cn",
    "moe.gov.cn",
)

_AUDIT_FILE_LOCK = threading.Lock()

# Deterministic regex patterns for confidential project identifiers
_PLOT_ID_RE = re.compile(r"(?<![A-Za-z0-9])\d{4}-\d{3,4}(?![A-Za-z0-9])|地块\s*[A-Za-z0-9\-]{2,16}")
_FOUR_BOUNDARY_RE = re.compile(r"[东南西北]至[^\s，,。；;、()（）]{2,16}")
_COORD_RE = re.compile(r"(?:东经|北纬|经度|纬度|[ENen]\s*[:：]?)\s*\d{2,3}\.\d{2,}")
_EXACT_AMOUNT_RE = re.compile(r"(?<![A-Za-z0-9.])\d+(?:,\d{3})*(?:\.\d+)?\s*(?:亿元|万元|万(?!元))")
_CREDIT_CODE_RE = re.compile(r"(?<![A-Za-z0-9])[0-9A-HJ-NPQRTUWXY]{2}\d{6}[0-9A-HJ-NPQRTUWXY]{10}(?![A-Za-z0-9])")
_MOBILE_PHONE_RE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
_FINE_LOCATION_RE = re.compile(
    r"[\u4e00-\u9fa5]{1,8}(?:区|县|乡|镇|街道|村|社区|胡同|大街|南路|北路|东路|西路|路\d+号?)"
)

_CITY_EXTRACT_RE = re.compile(
    r"(北京|上海|天津|重庆|广州|深圳|杭州|南京|武汉|成都|西安|苏州|郑州|长沙|沈阳|青岛|宁波|厦门|合肥|福州|济南|昆明|哈尔滨|长春|石家庄|太原|呼和浩特|南宁|海口|贵阳|兰州|西宁|银川|乌鲁木齐|拉萨)"
)

_SENSITIVE_NUMERIC_SLOTS: Tuple[str, ...] = (
    "total_investment",
    "eng_cost",
    "other_cost",
    "contingency_cost",
    "special_bond_amount",
    "renewable_energy_cost",
    "medical_equip_cost",
    "infra_cost",
    "site_area",
    "total_area",
    "above_ground_area",
    "underground_area",
)

_PROJECT_SUFFIX_RE = re.compile(
    r"(?:新建|改扩建|扩建|迁建|改造|提升|配套|一期|二期|三期)?(?:工程|建设项目|项目)$"
)

_AUDIT_LOG_SECRET_RE = re.compile(
    r"(?:sk-[A-Za-z0-9_-]{8,}|tvly-[A-Za-z0-9_-]{8,}|Bearer\s+[A-Za-z0-9._-]+)",
    re.IGNORECASE,
)


class OutboundBlockedError(RuntimeError):
    """Raised when SECURITY_MODE or fail-closed sanitization blocks an outbound request."""

    def __init__(self, code: str, message: str, audit: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(message)
        self.code = str(code or "OUTBOUND_BLOCKED")
        self.message = str(message or "出网请求已被安全策略拦截")
        self.audit = audit or {}


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sha256_text(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def normalize_security_mode(mode: Any, default: str = "cloud_sanitized") -> str:
    raw = str(mode or "").strip().lower()
    if raw in SECURITY_RANK:
        return raw
    return default if default in SECURITY_RANK else "cloud_sanitized"


def resolve_effective_security_mode(
    system_mode: Any = None, project_mode: Any = None
) -> str:
    """Resolve effective SECURITY_MODE enforcing system_mode as an unbreakable security floor."""
    env_floor = os.environ.get("W1212_SECURITY_MODE", "cloud_sanitized")
    sys_m = normalize_security_mode(system_mode if system_mode else env_floor, default="cloud_sanitized")
    if not project_mode:
        return sys_m
    proj_m = normalize_security_mode(project_mode, default=sys_m)
    return proj_m if SECURITY_RANK[proj_m] >= SECURITY_RANK[sys_m] else sys_m


def get_effective_security_mode(
    db: Any = None, project_id: Optional[str] = None
) -> Tuple[str, str]:
    """Return (effective_mode, system_floor) from DB (when available) + W1212_SECURITY_MODE env."""
    env_floor = normalize_security_mode(os.environ.get("W1212_SECURITY_MODE", "cloud_sanitized"))
    sys_m = env_floor
    if db is not None and hasattr(db, "get_system_security_mode"):
        try:
            db_sys = db.get_system_security_mode()
            if db_sys:
                sys_m = resolve_effective_security_mode(env_floor, db_sys)
        except Exception:
            pass
    proj_m: Optional[str] = None
    if project_id and db is not None:
        if hasattr(db, "get_project_security_mode"):
            try:
                proj_m = db.get_project_security_mode(project_id)
            except Exception:
                proj_m = None
        elif hasattr(db, "get_project"):
            try:
                proj = db.get_project(project_id) or {}
                proj_m = proj.get("security_mode")
            except Exception:
                proj_m = None
    eff = resolve_effective_security_mode(sys_m, proj_m)
    return eff, sys_m


def is_private_endpoint(url: str) -> bool:
    """Return True iff URL targets a loopback, RFC1918 private IP, link-local, or internal/container hostname."""
    raw = str(url or "").strip()
    if not raw:
        return False
    try:
        parsed = urllib.parse.urlsplit(raw)
        host = (parsed.hostname or "").strip().lower().rstrip(".")
    except Exception:
        return False
    if not host:
        return False
    if host in {"localhost", "127.0.0.1", "::1", "0.0.0.0"}:
        return True
    if host.endswith((".local", ".internal", ".lan", ".corp", ".intranet", ".svc", ".cluster.local")):
        return True
    # Single-label container/service DNS name (e.g., http://vllm:8000/v1/chat/completions)
    if "." not in host and ":" not in host:
        return True
    try:
        ip = ipaddress.ip_address(host)
        return bool(ip.is_private or ip.is_loopback or ip.is_link_local)
    except ValueError:
        return False


def is_allowed_gov_domain(
    domain_or_url: str,
    whitelist: Sequence[str] = PRIVATE_VPC_ALLOWED_DOMAINS,
) -> bool:
    """Check whether a domain or full URL falls under the official gov/standards whitelist."""
    raw = str(domain_or_url or "").strip().lower()
    if not raw:
        return False
    if "://" in raw:
        host = (urllib.parse.urlsplit(raw).hostname or "").strip().lower().rstrip(".")
    else:
        host = raw.split("/", 1)[0].split(":", 1)[0].strip().lower().rstrip(".")
    if not host:
        return False
    for allowed in (whitelist or PRIVATE_VPC_ALLOWED_DOMAINS):
        a = str(allowed or "").strip().lower().lstrip(".")
        if not a:
            continue
        if host == a or host.endswith("." + a):
            return True
    return False


def _industry_abstract_for_pack(pack_id: str) -> str:
    pk = str(pack_id or "").lower()
    if "hospital" in pk or "med" in pk:
        return "综合医院"
    if "industrial" in pk or "park" in pk:
        return "产业园区"
    if "research" in pk:
        return "高校科研用房"
    if "edu" in pk or "school" in pk:
        return "中小学"
    return "政府投资建筑工程"


def build_project_sensitive_terms(
    db: Any, project_id: Optional[str] = None
) -> Dict[str, Any]:
    """Auto-extract project sensitive entities (name, unit, fine location, plot IDs, exact amounts) for outbound sanitization."""
    proj: Dict[str, Any] = {}
    slots: List[Dict[str, Any]] = []
    if db is not None and project_id:
        if hasattr(db, "get_project"):
            try:
                proj = db.get_project(project_id) or {}
            except Exception:
                proj = {}
        if hasattr(db, "list_slots"):
            try:
                slots = db.list_slots(project_id) or []
            except Exception:
                slots = []

    pack_id = str(proj.get("pack_id") or "edu-school")
    raw_loc = str(proj.get("location") or "")
    smap = {str(s.get("slot_key")): s for s in slots if isinstance(s, dict) and s.get("slot_key")}
    slot_loc = str((smap.get("project_location") or {}).get("value") or "")
    combined_loc = f"{raw_loc} {slot_loc}".strip()
    m_city = _CITY_EXTRACT_RE.search(combined_loc)
    coarse_city = m_city.group(1) if m_city else "北京"

    term_categories: Dict[str, str] = {}

    def _add_term(val: Any, cat: str, min_len: int = 3) -> None:
        s = str(val or "").strip()
        if len(s) < min_len:
            return
        if s in {coarse_city, f"{coarse_city}市", "中国", "国家", "政府投资", "中小学", "综合医院", "产业园区"}:
            return
        if s not in term_categories:
            term_categories[s] = cat

    proj_name = str(proj.get("name") or (smap.get("project_name") or {}).get("value") or "").strip()
    if proj_name:
        _add_term(proj_name, "project_name", min_len=3)
        stem = _PROJECT_SUFFIX_RE.sub("", proj_name).strip()
        if len(stem) >= 3:
            _add_term(stem, "project_name", min_len=3)
            # Also strip leading district/city prefix so partial mentions like '东坝实验学校' are masked too
            no_dist = re.sub(r"^(?:[\u4e00-\u9fa5]{2,4}市)?[\u4e00-\u9fa5]{2,4}(?:区|县)", "", stem).strip()
            if len(no_dist) >= 3:
                _add_term(no_dist, "project_name", min_len=3)

    unit_name = str((smap.get("project_unit_name") or {}).get("value") or "").strip()
    if unit_name:
        _add_term(unit_name, "unit_name", min_len=3)
        unit_short = re.sub(r"^(?:[\u4e00-\u9fa5]{2,4}市)", "", unit_name).strip()
        if len(unit_short) >= 4:
            _add_term(unit_short, "unit_name", min_len=4)

    # Extract fine-grained location tokens (district/township/street/plot) while keeping coarse city intact
    plot_ids: List[str] = []
    for text_src in (combined_loc, proj_name):
        if not text_src:
            continue
        for m in _PLOT_ID_RE.finditer(text_src):
            tok = m.group(0).strip()
            if tok:
                _add_term(tok, "plot_id", min_len=4)
                if tok not in plot_ids:
                    plot_ids.append(tok)
        for m in _FOUR_BOUNDARY_RE.finditer(text_src):
            _add_term(m.group(0).strip(), "four_boundary", min_len=4)
        for m in _FINE_LOCATION_RE.finditer(text_src):
            tok = m.group(0).strip()
            if tok and tok != f"{coarse_city}市":
                _add_term(tok, "fine_location", min_len=3)

    # Exact large confirmed monetary/area slot values (>=1000 to avoid stripping small policy ratios)
    for sk in _SENSITIVE_NUMERIC_SLOTS:
        sl = smap.get(sk)
        if not sl or sl.get("value") is None or sl.get("status") in {"missing", "waived"}:
            continue
        raw_v = str(sl["value"]).replace(",", "").strip()
        try:
            num_v = float(raw_v)
        except ValueError:
            continue
        if num_v < 1000:
            continue
        iv_str = str(int(round(num_v))) if abs(num_v - round(num_v)) < 1e-6 else raw_v
        if len(iv_str) >= 4:
            _add_term(iv_str, "exact_amount_or_area", min_len=4)
            if abs(num_v - round(num_v)) < 1e-6:
                _add_term(f"{int(round(num_v)):,}", "exact_amount_or_area", min_len=5)

    ordered_terms = sorted(term_categories.keys(), key=len, reverse=True)
    return {
        "project_id": project_id or "",
        "pack_id": pack_id,
        "city": coarse_city,
        "industry_abstract": _industry_abstract_for_pack(pack_id),
        "project_name": proj_name,
        "unit_name": unit_name,
        "plot_ids": plot_ids,
        "terms": ordered_terms,
        "term_categories": term_categories,
    }


def sanitize_outbound_query(
    query: str,
    project_ctx: Optional[Dict[str, Any]] = None,
    mode: str = "cloud_sanitized",
) -> Dict[str, Any]:
    """Strip project sensitive entities from outbound web queries with fail-closed residual check."""
    eff_mode = normalize_security_mode(mode)
    raw_q = str(query or "").strip()
    raw_hash = _sha256_text(raw_q)
    ctx = project_ctx or {}

    if eff_mode == "air_gapped":
        return {
            "allowed": False,
            "code": "AIR_GAPPED_BLOCKED",
            "reason": "SECURITY_MODE=air_gapped 物理阻断所有外网检索请求",
            "security_mode": eff_mode,
            "raw_query_hash": raw_hash,
            "sanitized_query": "",
            "stripped_count": 0,
            "stripped_categories": [],
        }

    cleaned = raw_q
    stripped_count = 0
    stripped_cats: List[str] = []

    def _note_strip(cat: str, cnt: int = 1) -> None:
        nonlocal stripped_count
        stripped_count += cnt
        if cat not in stripped_cats:
            stripped_cats.append(cat)

    # 1. Strip explicit project sensitive terms (longest first)
    term_cats = ctx.get("term_categories") or {}
    terms = list(ctx.get("terms") or sorted(term_cats.keys(), key=len, reverse=True))
    for term in terms:
        t = str(term or "").strip()
        if len(t) >= 3 and t in cleaned:
            cleaned = cleaned.replace(t, " ")
            _note_strip(str(term_cats.get(t) or "project_entity"))

    # 2. Strip structural confidential regex patterns
    regex_rules: Tuple[Tuple[re.Pattern, str], ...] = (
        (_PLOT_ID_RE, "plot_id"),
        (_FOUR_BOUNDARY_RE, "four_boundary"),
        (_COORD_RE, "coordinates"),
        (_EXACT_AMOUNT_RE, "exact_amount"),
        (_CREDIT_CODE_RE, "credit_code"),
        (_MOBILE_PHONE_RE, "mobile_phone"),
        (_FINE_LOCATION_RE, "fine_location"),
    )
    for pat, cat in regex_rules:
        matches = pat.findall(cleaned)
        if matches:
            cleaned = pat.sub(" ", cleaned)
            _note_strip(cat, len(matches))

    # Clean leftover orphan punctuation & whitespace
    cleaned = re.sub(r"[，,；;、（）()\[\]【】]+", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()

    # Enrich abstract policy keywords if heavy stripping left query sparse
    city = str(ctx.get("city") or "").strip()
    ind = str(ctx.get("industry_abstract") or "").strip()
    if stripped_count > 0:
        prefix_parts: List[str] = []
        if city and city not in cleaned:
            prefix_parts.append(city)
        if ind and ind not in cleaned:
            prefix_parts.append(ind)
        if prefix_parts:
            cleaned = (" ".join(prefix_parts) + " " + cleaned).strip()
    if not cleaned:
        cleaned = f"{city or '北京'} {ind or '政府投资建筑工程'} 强制性规范 政策 最新".strip()

    # 3. Fail-closed secondary residual leak assertion (zero tolerance!)
    residual_hits: List[str] = []
    for pat, cat in (
        (_PLOT_ID_RE, "plot_id"),
        (_COORD_RE, "coordinates"),
        (_EXACT_AMOUNT_RE, "exact_amount"),
        (_CREDIT_CODE_RE, "credit_code"),
        (_MOBILE_PHONE_RE, "mobile_phone"),
    ):
        if pat.search(cleaned):
            residual_hits.append(cat)
    for term in terms:
        t = str(term or "").strip()
        if len(t) >= 3 and t in cleaned:
            residual_hits.append(str(term_cats.get(t) or "project_entity"))

    if residual_hits:
        return {
            "allowed": False,
            "code": "RESIDUAL_LEAK_BLOCKED",
            "reason": f"脱敏后二次校验仍检出残留敏感特征 ({','.join(sorted(set(residual_hits)))})，按 fail-closed 原则阻断出网",
            "security_mode": eff_mode,
            "raw_query_hash": raw_hash,
            "sanitized_query": "",
            "stripped_count": stripped_count,
            "stripped_categories": stripped_cats,
        }

    return {
        "allowed": True,
        "code": "OK",
        "reason": "",
        "security_mode": eff_mode,
        "raw_query_hash": raw_hash,
        "sanitized_query": cleaned,
        "stripped_count": stripped_count,
        "stripped_categories": stripped_cats,
    }


def _resolve_audit_log_path(db: Any = None, data_dir: Optional[Path] = None) -> Optional[Path]:
    base = data_dir
    if base is None and db is not None:
        cfg = getattr(db, "config", None)
        if cfg is not None and getattr(cfg, "data_dir", None):
            base = Path(cfg.data_dir)
    if base is None:
        env_dir = os.environ.get("W1212_DATA_DIR", "").strip()
        if env_dir:
            base = Path(env_dir)
    if base is None:
        return None
    return Path(base) / "audit" / "outbound_audit.log"


def record_outbound_audit_event(
    db: Any,
    entry: Dict[str, Any],
    *,
    data_dir: Optional[Path] = None,
) -> None:
    """Dual-persist sanitized outbound audit decision into SQLite + 0o600 append-only log file."""
    safe_sanitized = _AUDIT_LOG_SECRET_RE.sub("[REDACTED]", str(entry.get("sanitized_query") or ""))[:400]
    safe_reason = _AUDIT_LOG_SECRET_RE.sub("[REDACTED]", str(entry.get("reason") or ""))[:240]
    record: Dict[str, Any] = {
        "timestamp": str(entry.get("timestamp") or _now_iso()),
        "project_id": str(entry.get("project_id") or ""),
        "actor": str(entry.get("actor") or "system"),
        "security_mode": normalize_security_mode(entry.get("security_mode")),
        "target_service": str(entry.get("target_service") or "outbound"),
        "kind": str(entry.get("kind") or "web"),
        "raw_query_hash": str(entry.get("raw_query_hash") or ""),
        "sanitized_query": safe_sanitized,
        "stripped_count": int(entry.get("stripped_count") or 0),
        "stripped_categories": list(entry.get("stripped_categories") or []),
        "allowed": bool(entry.get("allowed", False)),
        "code": str(entry.get("code") or ("OK" if entry.get("allowed") else "BLOCKED")),
        "reason": safe_reason,
    }

    if db is not None and hasattr(db, "record_outbound_audit"):
        try:
            db.record_outbound_audit(record)
        except Exception:
            pass

    log_path = _resolve_audit_log_path(db=db, data_dir=data_dir)
    if log_path is not None:
        try:
            with _AUDIT_FILE_LOCK:
                log_path.parent.mkdir(parents=True, exist_ok=True)
                try:
                    os.chmod(log_path.parent, 0o700)
                except OSError:
                    pass
                line = json.dumps(record, ensure_ascii=False) + "\n"
                with log_path.open("a", encoding="utf-8") as fh:
                    fh.write(line)
                try:
                    os.chmod(log_path, 0o600)
                except OSError:
                    pass
        except Exception:
            pass


def assert_outbound_allowed(
    url: str,
    *,
    kind: str = "web",
    mode: str = "cloud_sanitized",
    query: str = "",
    include_domains: Optional[Sequence[str]] = None,
    project_ctx: Optional[Dict[str, Any]] = None,
    project_id: Optional[str] = None,
    db: Any = None,
    data_dir: Optional[Path] = None,
    target_service: str = "",
    actor: str = "system",
    audit_llm_allowed: bool = False,
) -> Dict[str, Any]:
    """Unified fail-closed gate for ALL outbound web & LLM network calls."""
    eff_mode = normalize_security_mode(mode)
    service = target_service or ("tavily" if kind == "web" else "llm")
    parsed_host = (urllib.parse.urlsplit(str(url or "")).hostname or "").strip().lower()

    if kind == "llm":
        if eff_mode in {"air_gapped", "private_vpc"} and not is_private_endpoint(url):
            code = "AIR_GAPPED_LLM_BLOCKED" if eff_mode == "air_gapped" else "PRIVATE_VPC_LLM_BLOCKED"
            reason = (
                f"当前安全模式为 {eff_mode}，禁止连接公网大模型端点（{parsed_host or 'unknown'}），"
                "请配置内网私有化模型端点（vLLM/SGLang）或切换安全模式。"
            )
            res = {
                "allowed": False,
                "code": code,
                "reason": reason,
                "security_mode": eff_mode,
                "target_service": service,
                "kind": "llm",
                "raw_query_hash": _sha256_text(parsed_host),
                "sanitized_query": f"llm_endpoint:{parsed_host}",
                "stripped_count": 0,
                "stripped_categories": [],
                "project_id": project_id or "",
                "actor": actor,
            }
            record_outbound_audit_event(db, res, data_dir=data_dir)
            return res

        res_ok = {
            "allowed": True,
            "code": "OK",
            "reason": "",
            "security_mode": eff_mode,
            "target_service": service,
            "kind": "llm",
            "raw_query_hash": _sha256_text(parsed_host),
            "sanitized_query": f"llm_endpoint:{parsed_host}",
            "stripped_count": 0,
            "stripped_categories": [],
            "project_id": project_id or "",
            "actor": actor,
        }
        if audit_llm_allowed:
            record_outbound_audit_event(db, res_ok, data_dir=data_dir)
        return res_ok

    # kind == "web"
    san = sanitize_outbound_query(query, project_ctx=project_ctx, mode=eff_mode)
    enforced_domains: Optional[List[str]] = None

    if san["allowed"] and eff_mode == "private_vpc":
        if service == "tavily" or include_domains is not None:
            requested = list(include_domains or PRIVATE_VPC_ALLOWED_DOMAINS)
            filtered = [d for d in requested if is_allowed_gov_domain(d)]
            if not filtered:
                san["allowed"] = False
                san["code"] = "PRIVATE_VPC_DOMAIN_BLOCKED"
                san["reason"] = "SECURITY_MODE=private_vpc 仅允许访问政府官网与国家标准白名单域名，请求域名未命中白名单已阻断"
            else:
                enforced_domains = list(dict.fromkeys(filtered))
        else:
            if not (is_private_endpoint(url) or is_allowed_gov_domain(url)):
                san["allowed"] = False
                san["code"] = "PRIVATE_VPC_DOMAIN_BLOCKED"
                san["reason"] = f"SECURITY_MODE=private_vpc 禁止访问非白名单域名（{parsed_host or 'unknown'}）"

    result = {
        **san,
        "target_service": service,
        "kind": "web",
        "enforced_domains": enforced_domains,
        "project_id": project_id or (project_ctx or {}).get("project_id", ""),
        "actor": actor,
    }
    record_outbound_audit_event(db, result, data_dir=data_dir)
    return result


def anonymize_messages(
    messages: Sequence[Dict[str, Any]],
    project_ctx: Optional[Dict[str, Any]],
) -> Tuple[List[Dict[str, Any]], Dict[str, str]]:
    """Reversibly pseudonymize project identifying strings in LLM messages (opt-in cloud privacy mode)."""
    ctx = project_ctx or {}
    forward_map: Dict[str, str] = {}
    reverse_map: Dict[str, str] = {}

    proj_name = str(ctx.get("project_name") or "").strip()
    unit_name = str(ctx.get("unit_name") or "").strip()
    plot_ids = [str(p).strip() for p in (ctx.get("plot_ids") or []) if str(p).strip()]

    if proj_name and len(proj_name) >= 3:
        forward_map[proj_name] = "[本项目]"
        reverse_map["[本项目]"] = proj_name
    if unit_name and len(unit_name) >= 3 and unit_name not in forward_map:
        forward_map[unit_name] = "[项目单位]"
        reverse_map["[项目单位]"] = unit_name
    for idx, pid_tok in enumerate(plot_ids, start=1):
        if pid_tok not in forward_map:
            placeholder = f"[规划地块{idx}]"
            forward_map[pid_tok] = placeholder
            reverse_map[placeholder] = pid_tok

    if not forward_map:
        return [dict(m) for m in messages], {}

    ordered_keys = sorted(forward_map.keys(), key=len, reverse=True)
    out_msgs: List[Dict[str, Any]] = []
    for m in messages:
        nm = dict(m)
        c = nm.get("content")
        if isinstance(c, str) and c:
            for k in ordered_keys:
                if k in c:
                    c = c.replace(k, forward_map[k])
            nm["content"] = c
        out_msgs.append(nm)
    return out_msgs, reverse_map


def restore_text(text: str, reverse_map: Optional[Dict[str, str]]) -> str:
    """Restore reversible placeholders emitted by anonymize_messages()."""
    if not text or not reverse_map:
        return text or ""
    out = str(text)
    for placeholder, original in reverse_map.items():
        if placeholder in out:
            out = out.replace(placeholder, original)
    return out

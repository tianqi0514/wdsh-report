#!/usr/bin/env python3
"""Safe packaging, backup, upload, registration, restart & healthcheck script
for deploying `workdsh-plugin-1212zz-writing` (`1212zz-可研智写工作台`) to a WorkDSH host (:8888).

Safety guarantees:
- Pre-flight validates JS syntax (`node --check`), Python syntax (`py_compile`), and manifest.
- Backs up `profiles/preview/package.json` and runs `snapshot.py` before cutover into
  `/data/kenlin/operations/1212zz-workbench-deploy/<timestamp>/`.
- Checks active DSH sessions == 0 before restarting `kenlin-dsh`.
- Idempotently registers `workdsh-plugin-1212zz-writing` in `dsh.profile.bundles` and
  `dependencies` (`.workdsh-workbench-archives/<sha256>.tgz`); NEVER alters other bundles
  or `.credentials.yaml`.
- Waits for `healthy` container + `login-url.txt`, verifies authenticated HTTP 200 on
  `/apps/1212zz-writing/` and `/apps/1212zz-writing/api/health`, and asserts ZERO regression
  across all pre-existing plugins, `.credentials.yaml`, and MCP connectors.
- NEVER prints login tokens, SSH passwords, or API keys.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


PLUGIN_NAME = "workdsh-plugin-1212zz-writing"
DEFAULT_HOST = os.environ.get("W1212_SSH_HOST", "").strip()
DEFAULT_USER = os.environ.get("W1212_SSH_USER", "root").strip() or "root"
DEFAULT_PASS = os.environ.get("W1212_SSH_PASS", "")
DEFAULT_AUTH_USER = (os.environ.get("W1212_AUTH_USER") or os.environ.get("AUTH_BOOTSTRAP_USER") or "").strip()
DEFAULT_AUTH_PASS = os.environ.get("W1212_AUTH_PASS") or os.environ.get("AUTH_BOOTSTRAP_PASSWORD") or ""

REMOTE_STAGE_ROOT = "/srv/1212zz-writing"
REMOTE_DSH_HOME = "/srv/kenlin-dsh-docker/data/dsh"
REMOTE_PROFILE_DIR = f"{REMOTE_DSH_HOME}/profiles/preview"
REMOTE_OPS_BASE = "/data/kenlin/operations/1212zz-workbench-deploy"
REMOTE_SNAPSHOT_PY = "/data/kenlin/operations/8888-expert-update-20261207/snapshot.py"
REMOTE_PLATFORM_API_DIR = "/srv/kenlin-dsh-docker/releases/20261110-bemodel-integration"


def repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def copy_clean_tree(src: Path, dst: Path, ignore_names: Tuple[str, ...] = ()) -> None:
    skip = {"__pycache__", ".DS_Store", ".pytest_cache", "runtime_data", "tests"} | set(ignore_names)
    dst.mkdir(parents=True, exist_ok=True)
    for item in sorted(src.iterdir()):
        if item.name in skip or item.name.endswith((".pyc", ".pyo", ".map")):
            continue
        target = dst / item.name
        if item.is_dir():
            copy_clean_tree(item, target, ignore_names=ignore_names)
        elif item.is_file():
            shutil.copy2(item, target)


def build_plugin_bundle(out_dir: Path, version_override: Optional[str] = None) -> Dict[str, Any]:
    """Assemble complete self-contained plugin directory + npm-style .tgz + raw deploy .tar.gz."""
    root = repo_root()
    plugin_src = root / "plugin"
    backend_src = root / "backend"
    frontend_src = root / "frontend"
    packs_src = root / "packs"

    for req_dir, label in (
        (plugin_src, "plugin/"),
        (backend_src, "backend/"),
        (frontend_src, "frontend/"),
    ):
        if not req_dir.is_dir():
            raise RuntimeError(f"Missing required source directory: {label} ({req_dir})")

    # Validate manifest
    manifest_path = plugin_src / "package.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("name") != PLUGIN_NAME:
        raise RuntimeError(f"Unexpected plugin name in package.json: {manifest.get('name')}")
    if version_override:
        manifest["version"] = version_override
    workbench_id = manifest.get("workdsh", {}).get("workbench", {}).get("id", "workdsh.1212zz-writing")

    pkg_dir = out_dir / PLUGIN_NAME
    if pkg_dir.exists():
        shutil.rmtree(pkg_dir)
    pkg_dir.mkdir(parents=True)

    # 1. Plugin shell
    (pkg_dir / "package.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    shutil.copy2(plugin_src / "cordis.patch.yml", pkg_dir / "cordis.patch.yml")
    copy_clean_tree(plugin_src / "dist", pkg_dir / "dist")

    # 2. Backend Python modules -> dist/backend/
    copy_clean_tree(backend_src, pkg_dir / "dist" / "backend", ignore_names=("tests", "runtime_data"))

    # 3. Frontend static assets -> dist/site/ (exclude Plate Vite source & node_modules; ship compiled assets/* only!)
    copy_clean_tree(
        frontend_src,
        pkg_dir / "dist" / "site",
        ignore_names=("editor-plate", "node_modules", ".vite", ".turbo", "src", "dist"),
    )

    # 4. Industry packs -> dist/packs/ (fallback bundled copy inside plugin)
    if packs_src.is_dir():
        copy_clean_tree(packs_src, pkg_dir / "dist" / "packs")

    # 5. School mock intake sample kit -> dist/mock-intake-kit/ (edu-school only; replaces legacy zhongzi-1208 dir)
    school_sample_src = root / "mock-intake-kit" / "丰台丽泽九年一贯制学校-全套模拟提资包"
    if school_sample_src.is_dir():
        copy_clean_tree(
            school_sample_src,
            pkg_dir / "dist" / "mock-intake-kit" / "丰台丽泽九年一贯制学校-全套模拟提资包",
        )

    # Pre-flight validation on staged bundle
    for req_rel in (
        "dist/index.js",
        "dist/client.browser.js",
        "dist/backend/server.py",
        "dist/backend/ai_engine.py",
        "dist/backend/db.py",
        "dist/site/index.html",
        "dist/site/assets/app.js",
        "dist/site/assets/app.css",
    ):
        if not (pkg_dir / req_rel).is_file():
            raise RuntimeError(f"Staged bundle missing required file: {req_rel}")

    # Syntax check JS files with node --check (plugin shell + all frontend assets/*.js including atlas & Plate bundle)
    js_check_files = [
        pkg_dir / "dist" / "index.js",
        pkg_dir / "dist" / "client.browser.js",
    ]
    for asset_js in sorted((pkg_dir / "dist" / "site" / "assets").glob("*.js")):
        if asset_js.is_file():
            js_check_files.append(asset_js)
    for js_file in js_check_files:
        res = subprocess.run(["node", "--check", str(js_file)], capture_output=True, text=True)
        if res.returncode != 0:
            raise RuntimeError(f"node --check failed for {js_file.name}: {res.stderr.strip()}")

    # Offline bundle security gates:
    # (a) ZERO node_modules or raw editor-plate source staged in plugin bundle
    leaked_nm = [
        p.relative_to(pkg_dir).as_posix()
        for p in pkg_dir.rglob("*")
        if "node_modules" in p.parts or "editor-plate" in p.parts
    ]
    if leaked_nm:
        raise RuntimeError(f"Offline bundle gate failed: leaked node_modules/editor-plate paths ({leaked_nm[:5]})")

    # (b) ZERO external CDN URLs in staged frontend assets (air-gapped LAN compliance)
    cdn_re = re.compile(
        r"https?://(?:cdn\.jsdelivr\.net|unpkg\.com|cdnjs\.cloudflare\.com|fonts\.googleapis\.com|fonts\.gstatic\.com|esm\.sh)\b",
        re.IGNORECASE,
    )
    for staged_asset in sorted((pkg_dir / "dist" / "site" / "assets").glob("*")):
        if not staged_asset.is_file() or staged_asset.suffix.lower() not in {".js", ".mjs", ".css"}:
            continue
        asset_text = staged_asset.read_text(encoding="utf-8", errors="ignore")
        cdn_hits = sorted(set(cdn_re.findall(asset_text)))
        if cdn_hits:
            raise RuntimeError(f"Offline bundle gate failed: external CDN URLs in {staged_asset.name}: {cdn_hits[:5]}")

    # Syntax check all staged Python files (without leaving __pycache__ in pkg_dir)
    py_files = sorted((pkg_dir / "dist" / "backend").rglob("*.py"))
    res_py = subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            "import pathlib, sys\nfor p in sys.argv[1:]:\n compile(pathlib.Path(p).read_text(encoding='utf-8'), p, 'exec')\n",
            *[str(p) for p in py_files],
        ],
        capture_output=True,
        text=True,
    )
    if res_py.returncode != 0:
        raise RuntimeError(f"Python syntax check failed: {res_py.stderr.strip()}")

    # Create pure USTAR npm-style tarball (`package/...`) for WorkDSH strict tar validator
    def _clean_tarinfo(ti: tarfile.TarInfo) -> tarfile.TarInfo:
        ti.uid = 0
        ti.gid = 0
        ti.uname = ""
        ti.gname = ""
        ti.mode = 0o644 if ti.isfile() else 0o755
        return ti

    npm_tgz = out_dir / f"{PLUGIN_NAME}-npm.tgz"
    with npm_tgz.open("wb") as raw_out:
        with gzip.GzipFile(filename="", mode="wb", fileobj=raw_out, mtime=0) as gz_out:
            with tarfile.open(fileobj=gz_out, mode="w", format=tarfile.USTAR_FORMAT) as tf:
                for p in sorted(pkg_dir.rglob("*")):
                    if not p.is_file():
                        continue
                    if "__pycache__" in p.parts or p.name.endswith((".pyc", ".pyo")) or p.name.startswith("._"):
                        continue
                    rel = p.relative_to(pkg_dir)
                    tf.add(p, arcname=f"package/{rel.as_posix()}", filter=_clean_tarinfo)

    tgz_size_bytes = npm_tgz.stat().st_size
    max_tgz_bytes = 20 * 1024 * 1024  # 20 MB ceiling for WorkDSH offline workbench archive
    if tgz_size_bytes >= max_tgz_bytes:
        raise RuntimeError(
            f"Offline bundle gate failed: tarball size {tgz_size_bytes / (1024 * 1024):.2f} MB exceeds 20 MB ceiling"
        )
    tgz_sha256 = sha256_file(npm_tgz)
    return {
        "pkg_dir": pkg_dir,
        "npm_tgz": npm_tgz,
        "tgz_sha256": tgz_sha256,
        "tgz_size_bytes": tgz_size_bytes,
        "version": manifest.get("version", "0.1.0"),
        "workbench_id": workbench_id,
        "file_count": sum(1 for p in pkg_dir.rglob("*") if p.is_file()),
    }


class SSHClient:
    def __init__(self, host: str, user: str, password: str) -> None:
        self.host = host
        self.user = user
        self.password = password
        self.target = f"{user}@{host}"
        self._base_opts = [
            "-o", "StrictHostKeyChecking=no",
            "-o", "UserKnownHostsFile=/dev/null",
            "-o", "LogLevel=ERROR",
            "-o", "ConnectTimeout=15",
        ]

    def _wrap(self, cmd: List[str]) -> Tuple[List[str], Dict[str, str]]:
        env = dict(os.environ)
        if self.password:
            env["SSHPASS"] = self.password
            return ["sshpass", "-e", *cmd], env
        return cmd, env

    def run(self, remote_cmd: str, stdin_text: Optional[str] = None, timeout: int = 300) -> str:
        cmd, env = self._wrap(["ssh", *self._base_opts, self.target, remote_cmd])
        proc = subprocess.run(
            cmd,
            input=stdin_text,
            capture_output=True,
            text=True,
            env=env,
            timeout=timeout,
        )
        if proc.returncode != 0:
            err_msg = (proc.stderr or proc.stdout or "").strip()
            raise RuntimeError(f"SSH command failed (rc={proc.returncode}): {err_msg[:1800]}")
        return proc.stdout

    def upload(self, local_path: Path, remote_path: str, timeout: int = 180) -> None:
        cmd, env = self._wrap(["scp", *self._base_opts, str(local_path), f"{self.target}:{remote_path}"])
        proc = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=timeout)
        if proc.returncode != 0:
            err_msg = (proc.stderr or proc.stdout or "").strip()
            raise RuntimeError(f"SCP upload failed (rc={proc.returncode}): {err_msg[:400]}")


REMOTE_DEPLOY_HELPER = r'''
import hashlib
import http.cookiejar
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

ARGS = json.loads(sys.argv[1])
AUTH_USER = globals().get("_INJECTED_AUTH_USER", "")
AUTH_PASS = globals().get("_INJECTED_AUTH_PASS", "")
MODE = str(ARGS.get("mode") or "deploy")
PLUGIN_NAME = ARGS["plugin_name"]
TGZ_PATH = Path(ARGS["remote_tgz"]) if ARGS.get("remote_tgz") else Path("/nonexistent")
TGZ_SHA256 = str(ARGS.get("tgz_sha256") or "")
OPS_DIR = Path(ARGS["ops_dir"])
OPS_BASE = Path(ARGS.get("ops_base") or "/data/kenlin/operations/1212zz-workbench-deploy")
STAGE_ROOT = Path(ARGS["stage_root"])
KEEP_RELEASES = int(ARGS.get("keep_releases", 5))
ROLLBACK_TARGET = str(ARGS.get("rollback_target") or "").strip()
DRY_RUN = bool(ARGS.get("dry_run"))
SKIP_RESTART = bool(ARGS.get("skip_restart"))
FORCE_RESTART = bool(ARGS.get("force_restart"))

DSH_HOME = Path("/srv/kenlin-dsh-docker/data/dsh")
PROFILE_DIR = DSH_HOME / "profiles" / "preview"
PKG_JSON = PROFILE_DIR / "package.json"
NODE_MODULES = PROFILE_DIR / "node_modules"
ARCHIVES_DIR = PROFILE_DIR / ".workdsh-workbench-archives"
CRED_FILE = DSH_HOME / ".credentials.yaml"
SNAPSHOT_PY = Path("/data/kenlin/operations/8888-expert-update-20261207/snapshot.py")
PLATFORM_API_DIR = "/srv/kenlin-dsh-docker/releases/20261110-bemodel-integration"

sys.path.insert(0, PLATFORM_API_DIR)
from platform_api import Platform


def sha_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def safe_extract_tgz(tgz_path: Path, dest_dir: Path) -> Path:
    """Safely extract npm-style tarball verifying zero path traversal or escaping symlinks."""
    dest_root = dest_dir.resolve()
    with tarfile.open(tgz_path, "r:gz") as tf:
        members = tf.getmembers()
        for m in members:
            m_name = m.name.lstrip("./")
            if m.name.startswith("/") or ".." in Path(m.name).parts:
                raise RuntimeError(f"Unsafe tar path detected: {m.name}")
            if m.issym() or m.islnk():
                raise RuntimeError(f"Unexpected symlink/hardlink in plugin tarball: {m.name}")
            target = (dest_root / m_name).resolve()
            if target != dest_root and dest_root not in target.parents:
                raise RuntimeError(f"Tar entry escapes staging directory: {m.name}")
        tf.extractall(dest_root)
    pkg_dir = dest_root / "package"
    if not (pkg_dir / "package.json").is_file():
        raise RuntimeError(f"Extracted tarball missing package/package.json: {tgz_path}")
    return pkg_dir


def prune_old_releases(keep_count: int, current_ops_dir: Path) -> dict:
    """Keep the newest `keep_count` staged tarballs and timestamped ops dirs (never pruning current_ops_dir)."""
    result = {"keep": keep_count, "removed_stage_tgz": [], "removed_ops_dirs": []}
    if keep_count <= 0:
        return result

    ts_re = re.compile(r"^\d{8}T\d{6}Z$")

    if STAGE_ROOT.is_dir():
        prefix = f"{PLUGIN_NAME}-"
        tgz_files = sorted(
            [
                p for p in STAGE_ROOT.iterdir()
                if p.is_file() and p.name.startswith(prefix) and p.name.endswith(".tgz")
            ],
            key=lambda p: (p.name, p.stat().st_mtime),
            reverse=True,
        )
        for old_tgz in tgz_files[keep_count:]:
            if old_tgz.resolve() == TGZ_PATH.resolve():
                continue
            try:
                old_tgz.unlink()
                result["removed_stage_tgz"].append(old_tgz.name)
            except Exception:
                pass

    if OPS_BASE.is_dir():
        cur_resolved = current_ops_dir.resolve()
        ops_dirs = sorted(
            [p for p in OPS_BASE.iterdir() if p.is_dir() and ts_re.match(p.name)],
            key=lambda p: p.name,
            reverse=True,
        )
        kept = 0
        for d in ops_dirs:
            if d.resolve() == cur_resolved:
                kept += 1
                continue
            if kept < keep_count:
                kept += 1
                continue
            try:
                shutil.rmtree(d)
                result["removed_ops_dirs"].append(d.name)
            except Exception:
                pass

    return result


def resolve_rollback_ops_dir(target: str) -> Path:
    """Resolve --rollback target ('latest', bare timestamp, or full path under OPS_BASE)."""
    ts_re = re.compile(r"^\d{8}T\d{6}Z$")
    if not target:
        raise RuntimeError("Missing rollback target ops_dir")
    if target == "latest":
        if not OPS_BASE.is_dir():
            raise RuntimeError(f"Ops base directory does not exist: {OPS_BASE}")
        cands = sorted(
            [
                p for p in OPS_BASE.iterdir()
                if p.is_dir() and ts_re.match(p.name) and (p / "package.json.bak").is_file()
            ],
            key=lambda p: p.name,
            reverse=True,
        )
        if not cands:
            raise RuntimeError(f"No ops directory with package.json.bak found under {OPS_BASE}")
        return cands[0].resolve()
    p = Path(target)
    if not p.is_absolute():
        p = OPS_BASE / target
    p = p.resolve()
    if not p.is_dir():
        raise RuntimeError(f"Rollback ops_dir not found: {p}")
    return p


def parse_plugin_archive_from_pkg(pkg_data: dict) -> tuple:
    """Return (archive_path_on_host, expected_sha256) referenced by dependencies[PLUGIN_NAME]."""
    dep = str((pkg_data.get("dependencies") or {}).get(PLUGIN_NAME) or "").strip()
    if not dep:
        raise RuntimeError(f"Backup package.json does not contain dependencies['{PLUGIN_NAME}']; refusing blind rollback.")
    m = re.search(r"\.workdsh-workbench-archives/([0-9a-fA-F]{64})\.tgz$", dep)
    if not m:
        raise RuntimeError(f"Unsupported dependency archive path in backup package.json: {dep}")
    sha = m.group(1).lower()
    host_archive = ARCHIVES_DIR / f"{sha}.tgz"
    if not host_archive.is_file():
        raise RuntimeError(f"Previous archive missing in .workdsh-workbench-archives: {host_archive}")
    actual_sha = sha_file(host_archive)
    if actual_sha != sha:
        raise RuntimeError(f"Archive SHA-256 mismatch for {host_archive}: expected {sha}, got {actual_sha}")
    return host_archive, sha


def active_sessions() -> list:
    api = Platform()
    resp = api.request(
        "/api/session/list",
        {
            "type": "client-request",
            "rpcId": str(uuid.uuid4()),
            "method": "session/list",
            "payload": {"args": {"_request": {}}},
        },
        timeout=20,
    )
    v = resp.get("result") or {}
    if not (v.get("ok") and all(isinstance(r.get("running"), bool) for r in v["value"]["items"])):
        raise RuntimeError("Cannot determine DSH active session state")
    return [str(i.get("id")) for i in v["value"]["items"] if i["running"]]


def run_snapshot(out_file: Path) -> dict:
    raw = subprocess.check_output([sys.executable, str(SNAPSHOT_PY)], text=True, timeout=60)
    data = json.loads(raw)
    out_file.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return data


def wait_container_healthy(timeout_s: int = 210) -> str:
    deadline = time.time() + timeout_s
    last_status = "unknown"
    while time.time() < deadline:
        try:
            st = subprocess.check_output(
                ["docker", "inspect", "--format", "{{.State.Health.Status}}", "kenlin-dsh"],
                text=True,
                timeout=10,
            ).strip()
            last_status = st
            login_file = DSH_HOME / "login-url.txt"
            if st == "healthy" and login_file.is_file() and login_file.stat().st_size > 10:
                return st
        except Exception:
            pass
        time.sleep(3)
    raise RuntimeError(f"kenlin-dsh did not become healthy within {timeout_s}s (last={last_status})")


def probe_internal_engine_health(timeout_s: int = 45) -> dict:
    """Directly verify the 1212zz internal Python backend inside kenlin-dsh on 127.0.0.1:18912."""
    deadline = time.time() + timeout_s
    last_err = None
    probe_py = (
        "import json, urllib.request; "
        "r = urllib.request.urlopen('http://127.0.0.1:18912/api/health', timeout=8); "
        "print(r.read().decode('utf-8'))"
    )
    while time.time() < deadline:
        try:
            raw = subprocess.check_output(
                [
                    "docker", "exec", "kenlin-dsh",
                    "/app/knowledge/knowledge-processing-expert/.venv/bin/python", "-B", "-c", probe_py,
                ],
                text=True,
                stderr=subprocess.DEVNULL,
                timeout=12,
            ).strip()
            data = json.loads(raw)
            if isinstance(data, dict) and data.get("ok") is True:
                return data
            last_err = f"unexpected internal health: {raw[:200]}"
        except Exception as exc:
            last_err = str(exc)
        time.sleep(2.0)
    raise RuntimeError(f"Internal 1212zz engine health probe failed (127.0.0.1:18912): {last_err}")


def probe_auth_gateway(timeout_s: int = 45) -> dict:
    """Verify kenlin-auth-gateway health, post-restart token auto-heal, 302 login gate, and optional login flow."""
    try:
        raw_info = subprocess.check_output(["docker", "inspect", "kenlin-auth-gateway"], text=True, timeout=10)
        info = json.loads(raw_info)[0]
    except Exception:
        return {"present": False}

    nets = (info.get("NetworkSettings") or {}).get("Networks") or {}
    gw_ip = next((n.get("IPAddress") for n in nets.values() if isinstance(n, dict) and n.get("IPAddress")), "")
    if not gw_ip:
        raise RuntimeError("kenlin-auth-gateway container has no reachable bridge IP")

    gw_base = f"http://{gw_ip}:8888"
    no_proxy = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    # 1. Wait for gateway container health + /auth/health reporting upstream_ready & token_loaded
    deadline = time.time() + timeout_s
    gw_health = None
    last_err = None
    while time.time() < deadline:
        try:
            with no_proxy.open(gw_base + "/auth/health", timeout=8) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            if data.get("ok") is True and data.get("upstream_ready") is True and data.get("token_loaded") is True:
                gw_health = data
                break
            last_err = f"gateway not ready yet: {data}"
        except Exception as exc:
            last_err = str(exc)
        time.sleep(2.0)
    if gw_health is None:
        raise RuntimeError(f"kenlin-auth-gateway failed readiness check: {last_err}")

    # 2. Verify unauthenticated request to workbench is cleanly gated by 302 -> /login
    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None

    no_redir = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    unauth_status = None
    unauth_location = ""
    try:
        with no_redir.open(gw_base + "/apps/1212zz-writing/", timeout=10) as resp:
            unauth_status = resp.status
    except urllib.error.HTTPError as e:
        unauth_status = e.code
        unauth_location = str(e.headers.get("Location") or "")

    out = {
        "present": True,
        "container_health": ((info.get("State") or {}).get("Health") or {}).get("Status", "unknown"),
        "health": gw_health,
        "unauth_gate_status": unauth_status,
        "unauth_gate_login_redirect": "/login" in unauth_location,
        "authenticated_probe": None,
    }

    # 3. Optional end-to-end authenticated probe through kenlin-auth-gateway when credentials are provided via env
    if AUTH_USER and AUTH_PASS:
        cj = http.cookiejar.CookieJar()
        auth_opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            urllib.request.HTTPCookieProcessor(cj),
        )
        login_req = urllib.request.Request(
            gw_base + "/auth/login",
            data=json.dumps({"username": AUTH_USER, "password": AUTH_PASS}).encode("utf-8"),
            headers={"Content-Type": "application/json", "Accept": "application/json"},
            method="POST",
        )
        with auth_opener.open(login_req, timeout=15) as lresp:
            if lresp.status != 200:
                raise RuntimeError(f"Gateway /auth/login returned HTTP {lresp.status}")
        with auth_opener.open(gw_base + "/apps/1212zz-writing/", timeout=15) as presp:
            p_status = presp.status
            p_etag = presp.headers.get("ETag") or presp.headers.get("etag") or ""
            presp.read(2048)
        etag_304 = False
        if p_etag:
            r304 = urllib.request.Request(
                gw_base + "/apps/1212zz-writing/",
                headers={"If-None-Match": p_etag},
            )
            try:
                with auth_opener.open(r304, timeout=10) as r2:
                    etag_304 = r2.status == 304
            except urllib.error.HTTPError as e:
                etag_304 = e.code == 304
        with auth_opener.open(gw_base + "/apps/1212zz-writing/api/health", timeout=15) as hresp:
            h_data = json.loads(hresp.read().decode("utf-8"))
        if p_status != 200 or not h_data.get("ok"):
            raise RuntimeError(f"Gateway authenticated workbench check failed: page={p_status}, health={h_data}")
        out["authenticated_probe"] = {
            "page_status": p_status,
            "etag_present": bool(p_etag),
            "etag_304_verified": etag_304,
            "health_ok": bool(h_data.get("ok")),
            "health_version": h_data.get("version"),
        }
    return out


def verify_workbench_http(timeout_s: int = 75) -> dict:
    """Verify internal 1212zz engine, WorkDSH internal plugin route (incl. ETag/304), and kenlin-auth-gateway."""
    internal_health = probe_internal_engine_health(timeout_s=min(45, timeout_s))

    deadline = time.time() + timeout_s
    last_err = None
    page_status = None
    health_res = None
    etag_val = ""
    etag_304_ok = False
    while time.time() < deadline:
        try:
            api = Platform()
            origin_host = urllib.parse.urlsplit(api.origin).netloc
            r_page = urllib.request.Request(
                api.access + "/apps/1212zz-writing/",
                headers={"Host": origin_host, "Origin": api.origin},
            )
            with api.opener.open(r_page, timeout=15) as resp:
                page_status = resp.status
                etag_val = resp.headers.get("ETag") or resp.headers.get("etag") or ""
                resp.read(2048)
            if etag_val:
                r_304 = urllib.request.Request(
                    api.access + "/apps/1212zz-writing/",
                    headers={"Host": origin_host, "Origin": api.origin, "If-None-Match": etag_val},
                )
                try:
                    with api.opener.open(r_304, timeout=10) as r2:
                        etag_304_ok = r2.status == 304
                except urllib.error.HTTPError as e:
                    etag_304_ok = e.code == 304
            health_res = api.request("/apps/1212zz-writing/api/health", timeout=15)
            if page_status == 200 and isinstance(health_res, dict) and health_res.get("ok") is True:
                break
            last_err = f"unexpected response: page={page_status}, health={health_res}"
        except Exception as exc:
            last_err = str(exc)
        time.sleep(2.5)

    if not (page_status == 200 and isinstance(health_res, dict) and health_res.get("ok") is True):
        raise RuntimeError(f"Workbench HTTP verification failed: {last_err}")

    gw_info = probe_auth_gateway(timeout_s=45)
    return {
        "page_status": page_status,
        "etag_present": bool(etag_val),
        "etag_304_verified": etag_304_ok,
        "internal_engine_ok": bool(internal_health.get("ok")),
        "health": health_res,
        "auth_gateway": gw_info,
    }


def run_rollback() -> None:
    target_ops = resolve_rollback_ops_dir(ROLLBACK_TARGET)
    backup_pkg = target_ops / "package.json.bak"
    if not backup_pkg.is_file():
        raise RuntimeError(f"Rollback backup file missing: {backup_pkg}")

    backup_pkg_data = json.loads(backup_pkg.read_text(encoding="utf-8"))
    target_archive, target_sha = parse_plugin_archive_from_pkg(backup_pkg_data)

    # Peek restored plugin version inside the target archive
    restored_version = "unknown"
    with tarfile.open(target_archive, "r:gz") as tf:
        try:
            mf = tf.extractfile("package/package.json")
            if mf is not None:
                restored_version = str((json.loads(mf.read().decode("utf-8")) or {}).get("version") or "unknown")
        except Exception:
            pass

    cred_before = sha_file(CRED_FILE)
    pkg_before = sha_file(PKG_JSON)

    rb_audit_dir = target_ops / f"rollback-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}"
    rb_audit_dir.mkdir(parents=True, exist_ok=True)
    pre_pkg_bak = rb_audit_dir / "pre_rollback_package.json.bak"
    shutil.copy2(PKG_JSON, pre_pkg_bak)
    os.chmod(pre_pkg_bak, 0o600)

    pre_snap = run_snapshot(rb_audit_dir / "pre_rollback_snapshot.json")
    running_sessions = active_sessions()
    if running_sessions and not FORCE_RESTART:
        raise RuntimeError(f"Active DSH sessions running ({len(running_sessions)}); aborting safe rollback.")

    if DRY_RUN:
        print(json.dumps({
            "mode": "rollback",
            "dry_run": True,
            "rollback_ops_dir": str(target_ops),
            "target_archive": str(target_archive),
            "target_sha256": target_sha,
            "target_version": restored_version,
            "current_pkg_sha256": pkg_before,
            "cred_sha256": cred_before,
            "active_sessions": len(running_sessions),
            "pre_apps_count": len(pre_snap.get("apps", {})),
            "pre_connectors_count": len(pre_snap.get("connectors", {})),
        }, ensure_ascii=False, indent=2))
        return

    # 1. Stage-extract previous plugin archive cleanly before stopping container
    stage_tmp = NODE_MODULES / f".{PLUGIN_NAME}.rb-stage.{os.getpid()}"
    prev_live_bak = NODE_MODULES / f".{PLUGIN_NAME}.rb-prev.{os.getpid()}"
    live_mod_dir = NODE_MODULES / PLUGIN_NAME
    if stage_tmp.exists():
        shutil.rmtree(stage_tmp)
    if prev_live_bak.exists():
        shutil.rmtree(prev_live_bak)
    stage_tmp.mkdir(parents=True, mode=0o700)
    extracted_pkg = safe_extract_tgz(target_archive, stage_tmp)
    os.chmod(extracted_pkg, 0o700)

    # 2. Stop container cleanly -> atomically swap node_modules & package.json -> start container
    subprocess.run(["docker", "stop", "-t", "35", "kenlin-dsh"], check=True, stdout=subprocess.DEVNULL, timeout=120)
    swapped_dir = False
    swapped_pkg = False
    try:
        if live_mod_dir.exists():
            live_mod_dir.rename(prev_live_bak)
        extracted_pkg.rename(live_mod_dir)
        swapped_dir = True

        tmp_pkg = PROFILE_DIR / f".package.json.rb.{os.getpid()}"
        shutil.copy2(backup_pkg, tmp_pkg)
        os.chmod(tmp_pkg, 0o600)
        tmp_pkg.replace(PKG_JSON)
        swapped_pkg = True

        subprocess.run(["docker", "start", "kenlin-dsh"], check=True, stdout=subprocess.DEVNULL, timeout=120)
        health_state = wait_container_healthy(timeout_s=210)
    except BaseException:
        # Emergency revert to pre-rollback state if swap/start failed
        subprocess.run(["docker", "stop", "-t", "35", "kenlin-dsh"], check=False, stdout=subprocess.DEVNULL)
        if swapped_dir and prev_live_bak.exists():
            if live_mod_dir.exists():
                shutil.rmtree(live_mod_dir, ignore_errors=True)
            prev_live_bak.rename(live_mod_dir)
        if swapped_pkg and pre_pkg_bak.is_file():
            tmp_rev = PROFILE_DIR / f".package.json.rev.{os.getpid()}"
            shutil.copy2(pre_pkg_bak, tmp_rev)
            os.chmod(tmp_rev, 0o600)
            tmp_rev.replace(PKG_JSON)
        shutil.rmtree(stage_tmp, ignore_errors=True)
        subprocess.run(["docker", "start", "kenlin-dsh"], check=False, stdout=subprocess.DEVNULL)
        raise
    finally:
        shutil.rmtree(stage_tmp, ignore_errors=True)
        shutil.rmtree(prev_live_bak, ignore_errors=True)

    # 3. Verify HTTP health (/api/health + auth-gateway) and zero regression across all apps & connectors
    http_check = verify_workbench_http(timeout_s=75)
    post_snap = run_snapshot(rb_audit_dir / "post_rollback_snapshot.json")
    cred_after = sha_file(CRED_FILE)
    if cred_after != cred_before:
        raise RuntimeError("SECURITY REGRESSION: .credentials.yaml digest changed during rollback!")

    pre_apps = pre_snap.get("apps", {})
    post_apps = post_snap.get("apps", {})
    app_regressions = []
    for app_name, prev_val in pre_apps.items():
        if app_name == PLUGIN_NAME:
            continue
        if post_apps.get(app_name) != prev_val:
            app_regressions.append({"app": app_name, "before": prev_val, "after": post_apps.get(app_name)})

    pre_conn = pre_snap.get("connectors", {})
    post_conn = post_snap.get("connectors", {})
    conn_regressions = []
    for cid, prev_val in pre_conn.items():
        if post_conn.get(cid) != prev_val:
            conn_regressions.append({"connector": cid, "before": prev_val, "after": post_conn.get(cid)})

    post_plugin_entry = post_apps.get(PLUGIN_NAME)
    version_restored = (
        isinstance(post_plugin_entry, list)
        and len(post_plugin_entry) >= 2
        and str(post_plugin_entry[0]) == restored_version
        and str(post_plugin_entry[1]).lower() == target_sha
    )

    receipt = {
        "mode": "rollback",
        "ok": (
            not app_regressions
            and not conn_regressions
            and PLUGIN_NAME in post_apps
            and version_restored
            and cred_after == cred_before
        ),
        "plugin": PLUGIN_NAME,
        "rollback_ops_dir": str(target_ops),
        "rollback_audit_dir": str(rb_audit_dir),
        "restored_version": restored_version,
        "restored_archive_sha256": target_sha,
        "version_restored_verified": version_restored,
        "container_health": health_state,
        "credentials_unchanged": cred_after == cred_before,
        "credentials_digest": cred_after,
        "pre_apps_count": len(pre_apps),
        "post_apps_count": len(post_apps),
        "plugin_snapshot_entry": post_plugin_entry,
        "app_regressions": app_regressions,
        "connectors_count": len(post_conn),
        "connector_regressions": conn_regressions,
        "http_verification": http_check,
    }
    (rb_audit_dir / "rollback_receipt.json").write_text(
        json.dumps(receipt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(receipt, ensure_ascii=False, indent=2))
    if not receipt["ok"]:
        sys.exit(2)


def main() -> None:
    if MODE == "rollback":
        run_rollback()
        return

    OPS_DIR.mkdir(parents=True, exist_ok=True)
    cred_before = sha_file(CRED_FILE)
    pkg_before = sha_file(PKG_JSON)

    # 1. Backup package.json (preserving 0600)
    backup_pkg = OPS_DIR / "package.json.bak"
    shutil.copy2(PKG_JSON, backup_pkg)
    os.chmod(backup_pkg, 0o600)

    # 2. Pre-cutover snapshot
    pre_snap = run_snapshot(OPS_DIR / "pre_snapshot.json")

    # 3. Check active sessions
    running_sessions = active_sessions()
    if running_sessions and not FORCE_RESTART:
        raise RuntimeError(f"Active DSH sessions running ({len(running_sessions)}); aborting safe restart.")

    if DRY_RUN:
        print(json.dumps({
            "dry_run": True,
            "cred_sha256": cred_before,
            "pkg_sha256": pkg_before,
            "active_sessions": len(running_sessions),
            "pre_apps_count": len(pre_snap.get("apps", {})),
            "pre_connectors_count": len(pre_snap.get("connectors", {})),
        }, ensure_ascii=False, indent=2))
        return

    # 4. Ensure isolated 1212zz data directories exist
    for d in (
        DSH_HOME / "1212zz" / "workbench",
        DSH_HOME / "1212zz" / "可研项目",
        DSH_HOME / "1212zz" / "packs" / "edu-school",
    ):
        d.mkdir(parents=True, exist_ok=True)

    # 5. Extract staged archive into /srv/1212zz-writing/workdsh-plugin/
    STAGE_ROOT.mkdir(parents=True, exist_ok=True)
    stage_plugin_dir = STAGE_ROOT / "workdsh-plugin"
    stage_tmp = STAGE_ROOT / f"workdsh-plugin.tmp.{os.getpid()}"
    if stage_tmp.exists():
        shutil.rmtree(stage_tmp)
    stage_tmp.mkdir(parents=True)
    with tarfile.open(TGZ_PATH, "r:gz") as tf:
        tf.extractall(stage_tmp)
    extracted_pkg = stage_tmp / "package"
    if not (extracted_pkg / "package.json").is_file():
        raise RuntimeError("Extracted tarball missing package/package.json")

    if stage_plugin_dir.exists():
        shutil.rmtree(stage_plugin_dir)
    extracted_pkg.rename(stage_plugin_dir)
    shutil.rmtree(stage_tmp, ignore_errors=True)

    # Sync ALL industry packs under dist/packs/* RECURSIVELY (incl. jsonl_standards/*/*.jsonl, standard.json, standard_precedence.yaml)
    # while preserving any existing pinned review_rubric.yaml
    bundled_packs_root = stage_plugin_dir / "dist" / "packs"
    live_packs_root = DSH_HOME / "1212zz" / "packs"
    synced_packs = []
    jsonl_standard_packs = []
    if bundled_packs_root.is_dir():
        for pack_src_dir in sorted(bundled_packs_root.iterdir()):
            if not pack_src_dir.is_dir() or pack_src_dir.name.startswith("."):
                continue
            live_pack = live_packs_root / pack_src_dir.name
            live_pack.mkdir(parents=True, exist_ok=True)
            synced_packs.append(pack_src_dir.name)
            for src_file in sorted(pack_src_dir.rglob("*")):
                if not src_file.is_file():
                    continue
                if src_file.name.startswith(".") or "__pycache__" in src_file.parts:
                    continue
                rel = src_file.relative_to(pack_src_dir)
                dst_file = live_pack / rel
                if rel.as_posix() == "review_rubric.yaml" and dst_file.is_file():
                    continue
                dst_file.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_file, dst_file)
                if src_file.name == "standard.json" and "jsonl_standards" in rel.parts:
                    jsonl_standard_packs.append(f"{pack_src_dir.name}/{rel.parent.name}")

    # Clean up stale package.json.lock left by prior interrupted reloads
    # (safe: removes if PID is dead OR if lock is >5 min old with zero active pnpm processes inside kenlin-dsh)
    lock_file = PROFILE_DIR / "package.json.lock"
    if lock_file.is_file():
        try:
            lock_txt = lock_file.read_text(encoding="utf-8", errors="ignore").strip()
            lock_pid = None
            if lock_txt.isdigit():
                lock_pid = int(lock_txt)
            else:
                try:
                    lock_pid = int((json.loads(lock_txt) or {}).get("pid") or 0) or None
                except Exception:
                    lock_pid = None
            is_alive = False
            if lock_pid:
                chk = subprocess.run(
                    ["docker", "exec", "kenlin-dsh", "sh", "-lc", f"kill -0 {lock_pid} 2>/dev/null"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=10,
                )
                is_alive = chk.returncode == 0
            lock_age_s = max(0.0, time.time() - lock_file.stat().st_mtime)
            pnpm_active = False
            if is_alive and lock_age_s > 300:
                pchk = subprocess.run(
                    ["docker", "exec", "kenlin-dsh", "sh", "-lc", "ps aux | grep -E 'pnpm|npm install' | grep -v grep"],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    text=True,
                    timeout=10,
                )
                pnpm_active = bool((pchk.stdout or "").strip())
            if (not is_alive) or (lock_age_s > 300 and not pnpm_active):
                lock_file.unlink(missing_ok=True)
        except Exception:
            pass

    # 6. Install via official WorkDSH Workbench Offline Import & Activation APIs
    api = Platform()
    tgz_bytes = TGZ_PATH.read_bytes()
    preview_resp = api.request(
        "/api/workdsh-workbench-package-preview",
        tgz_bytes,
        binary=True,
        timeout=120,
    )
    if not preview_resp.get("ok"):
        raise RuntimeError(f"package-preview failed: {preview_resp}")
    pkg_meta = preview_resp["value"]["package"]
    desc_meta = preview_resp["value"]["descriptor"]
    workbench_id = pkg_meta.get("workbenchId") or desc_meta["id"]
    if not preview_resp["value"].get("compatible"):
        raise RuntimeError(f"Workbench package reported incompatible: {preview_resp}")

    archive_file = ARCHIVES_DIR / f"{pkg_meta['sha256']}.tgz"
    prep_resp = api.request(
        "/api/workdsh-workbench-offline-prepare",
        {
            "packageName": pkg_meta["packageName"],
            "version": pkg_meta["version"],
            "workbenchId": workbench_id,
            "sha256": pkg_meta["sha256"],
        },
        timeout=60,
    )
    if not prep_resp.get("ok"):
        raise RuntimeError(f"offline-prepare failed: {prep_resp}")
    prep_val = prep_resp["value"]

    import_payload = {
        "developmentId": prep_val["importId"],
        "operationId": f"op-{uuid.uuid4().hex[:12]}",
        "iterationId": "iter-1",
        "packageName": pkg_meta["packageName"],
        "version": pkg_meta["version"],
        "workbenchId": workbench_id,
        "sha256": pkg_meta["sha256"],
        "kind": prep_val["kind"],
        "recover": False,
    }
    if prep_val["kind"] == "update" and prep_val.get("expectedInstalledHash"):
        import_payload["expectedInstalledHash"] = prep_val["expectedInstalledHash"]

    import_resp = None
    try:
        import_resp = api.request(
            "/api/workdsh-workbench-import",
            import_payload,
            timeout=360,
        )
    except (TimeoutError, OSError, urllib.error.URLError):
        # WorkDSH pnpm import may finish right around socket timeout; reconcile via official recover=True!
        import_resp = {"ok": True, "value": {"state": "unknown"}}

    if not import_resp.get("ok"):
        raise RuntimeError(f"workbench-import failed: {import_resp}")

    # If pnpm idle timeout or async completion returned state='unknown', poll WorkDSH's official
    # recover=True reconciliation until WorkDSH commits the retained archive entry into its store!
    imp_val = import_resp.get("value") or {}
    if imp_val.get("state") == "unknown":
        rec_payload = dict(import_payload)
        rec_payload["recover"] = True
        rec_resp = None
        for _attempt in range(10):
            time.sleep(5)
            rec_resp = api.request("/api/workdsh-workbench-import", rec_payload, timeout=180)
            rec_state = (rec_resp.get("value") or {}).get("state") if isinstance(rec_resp, dict) else None
            if rec_resp.get("ok") and rec_state == "succeeded":
                break
            if not rec_resp.get("ok") or rec_state not in ("unknown", "running", "pending"):
                raise RuntimeError(f"workbench-import recover failed: {rec_resp}")
        else:
            raise RuntimeError(f"workbench-import recover still pending after retries: {rec_resp}")

    # Never overwrite package.json dependency to an archive that does not exist in .workdsh-workbench-archives!
    if not archive_file.is_file():
        raise RuntimeError(f"Expected WorkDSH retained archive missing: {archive_file}")

    # Ensure profiles/preview/package.json dependencies & bundles reflect the installed archive (preserve 0600)
    pkg_data = json.loads(PKG_JSON.read_text(encoding="utf-8"))
    pkg_data.setdefault("dependencies", {})[pkg_meta["packageName"]] = (
        f"file:/data/dsh/profiles/preview/.workdsh-workbench-archives/{pkg_meta['sha256']}.tgz"
    )
    tmp_pkg = PROFILE_DIR / f".package.json.tmp.{os.getpid()}"
    tmp_pkg.write_text(json.dumps(pkg_data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.chmod(tmp_pkg, 0o600)
    tmp_pkg.replace(PKG_JSON)

    act_val = {}
    if prep_val.get("importId"):
        try:
            act_resp = api.request(
                "/api/workdsh-workbench-activation",
                {
                    "developmentId": prep_val["importId"],
                    "packageName": pkg_meta["packageName"],
                    "version": pkg_meta["version"],
                    "workbenchId": workbench_id,
                    "sha256": pkg_meta["sha256"],
                    "enabled": True,
                },
                timeout=120,
            )
            act_val = act_resp.get("value") or {}
        except Exception:
            # Activation may trigger an immediate DSH reload/restart before sending the response body
            pass

    # Ensure bundle is idempotently registered in dsh.profile.bundles before restart
    pkg_data = json.loads(PKG_JSON.read_text(encoding="utf-8"))
    bundles = pkg_data.setdefault("dsh", {}).setdefault("profile", {}).setdefault("bundles", [])
    if pkg_meta["packageName"] not in bundles:
        bundles.append(pkg_meta["packageName"])
        tmp_pkg.write_text(json.dumps(pkg_data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.chmod(tmp_pkg, 0o600)
        tmp_pkg.replace(PKG_JSON)

    # 7. Restart kenlin-dsh cleanly if needed (or requested) & wait for healthy
    need_restart = (not SKIP_RESTART) and (act_val.get("pendingRestart") or not act_val.get("confirmed") or True)
    if need_restart:
        try:
            running_before_restart = active_sessions()
        except Exception:
            # Activation may have already triggered an immediate DSH reload/restart
            running_before_restart = []
        if running_before_restart and not FORCE_RESTART:
            raise RuntimeError(f"Active sessions appeared before restart: {len(running_before_restart)}")
        subprocess.run(["docker", "restart", "kenlin-dsh"], check=True, stdout=subprocess.DEVNULL, timeout=120)
        health_state = wait_container_healthy(timeout_s=210)
    else:
        health_state = subprocess.check_output(
            ["docker", "inspect", "--format", "{{.State.Health.Status}}", "kenlin-dsh"],
            text=True,
            timeout=10,
        ).strip()

    # 10. Authenticated HTTP verification of /apps/1212zz-writing/ and /api/health
    http_check = verify_workbench_http(timeout_s=75)

    # 11. Post-cutover snapshot & strict zero-regression diff
    post_snap = run_snapshot(OPS_DIR / "post_snapshot.json")
    cred_after = sha_file(CRED_FILE)
    if cred_after != cred_before:
        raise RuntimeError("SECURITY REGRESSION: .credentials.yaml digest changed!")

    pre_apps = pre_snap.get("apps", {})
    post_apps = post_snap.get("apps", {})
    app_regressions = []
    for app_name, prev_val in pre_apps.items():
        if app_name == PLUGIN_NAME:
            continue
        if post_apps.get(app_name) != prev_val:
            app_regressions.append({"app": app_name, "before": prev_val, "after": post_apps.get(app_name)})

    pre_conn = pre_snap.get("connectors", {})
    post_conn = post_snap.get("connectors", {})
    conn_regressions = []
    for cid, prev_val in pre_conn.items():
        if post_conn.get(cid) != prev_val:
            conn_regressions.append({"connector": cid, "before": prev_val, "after": post_conn.get(cid)})

    # Probe kp_venv charting/DOCX libraries inside kenlin-dsh
    chart_libs = {}
    try:
        raw_libs = subprocess.check_output(
            [
                "docker", "exec", "kenlin-dsh",
                "/app/knowledge/knowledge-processing-expert/.venv/bin/python", "-c",
                "import importlib.util as u, json; print(json.dumps({m: bool(u.find_spec(m)) for m in ('PIL', 'fitz', 'docx', 'openpyxl', 'httpx')}))",
            ],
            text=True,
            timeout=15,
        ).strip()
        chart_libs = json.loads(raw_libs)
    except Exception:
        chart_libs = {}

    receipt = {
        "ok": (
            not app_regressions
            and not conn_regressions
            and PLUGIN_NAME in post_apps
            and cred_after == cred_before
        ),
        "plugin": PLUGIN_NAME,
        "archive_sha256": TGZ_SHA256,
        "ops_dir": str(OPS_DIR),
        "container_health": health_state,
        "synced_packs": synced_packs,
        "jsonl_standard_packs": jsonl_standard_packs,
        "kp_venv_chart_libs": chart_libs,
        "credentials_unchanged": cred_after == cred_before,
        "credentials_digest": cred_after,
        "pre_existing_apps_count": len([k for k in pre_apps if k != PLUGIN_NAME]),
        "post_apps_count": len(post_apps),
        "plugin_registered_in_snapshot": PLUGIN_NAME in post_apps,
        "plugin_snapshot_entry": post_apps.get(PLUGIN_NAME),
        "app_regressions": app_regressions,
        "connectors_count": len(post_conn),
        "connector_regressions": conn_regressions,
        "http_verification": http_check,
    }
    if receipt["ok"]:
        receipt["cleanup"] = prune_old_releases(KEEP_RELEASES, OPS_DIR)
    (OPS_DIR / "deploy_receipt.json").write_text(
        json.dumps(receipt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(receipt, ensure_ascii=False, indent=2))
    if not receipt["ok"]:
        sys.exit(2)


if __name__ == "__main__":
    main()
'''


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Package, deploy, and safely roll back workdsh-plugin-1212zz-writing on a WorkDSH host (:8888)"
    )
    parser.add_argument("--host", default=DEFAULT_HOST, help="Target WorkDSH host IP/hostname (or set W1212_SSH_HOST env)")
    parser.add_argument("--user", default=DEFAULT_USER, help="SSH username (or set W1212_SSH_USER env, default: root)")
    parser.add_argument("--password", default=DEFAULT_PASS, help="Optional SSH password (or set W1212_SSH_PASS env; omit to use SSH keys)")
    parser.add_argument("--auth-user", default=DEFAULT_AUTH_USER, help="Optional kenlin-auth-gateway username for E2E login probe (or W1212_AUTH_USER / AUTH_BOOTSTRAP_USER)")
    parser.add_argument("--auth-password", default=DEFAULT_AUTH_PASS, help="Optional kenlin-auth-gateway password for E2E login probe (or W1212_AUTH_PASS / AUTH_BOOTSTRAP_PASSWORD)")
    parser.add_argument("--version", default=None, help="Override plugin package version for updates (e.g. 0.6.1)")
    parser.add_argument("--package-only", action="store_true", help="Only build & validate local bundle")
    parser.add_argument(
        "--rollback",
        metavar="OPS_DIR",
        default=None,
        help="Roll back to the pre-cutover plugin archived in OPS_DIR (full path, YYYYMMDDTHHMMSSZ timestamp, or 'latest')",
    )
    parser.add_argument(
        "--keep-releases",
        type=int,
        default=5,
        help="After a successful deploy, retain only the newest N staged tarballs and ops dirs (default: 5; 0 disables pruning)",
    )
    parser.add_argument("--dry-run", action="store_true", help="Run remote backup/snapshot/session check without mutating")
    parser.add_argument("--skip-restart", action="store_true", help="Install files without restarting container")
    parser.add_argument("--force-restart", action="store_true", help="Restart even if active sessions exist")
    args = parser.parse_args()

    if args.rollback and args.package_only:
        print("[ERROR] --rollback and --package-only cannot be used together.", file=sys.stderr)
        return 2

    if not args.package_only and not str(args.host or "").strip():
        print(
            "[ERROR] Missing target WorkDSH host. Pass --host <HOST> or set W1212_SSH_HOST=<HOST> "
            "(optional: W1212_SSH_PASS=<PASSWORD> or SSH key auth), or use --package-only to build locally.",
            file=sys.stderr,
        )
        return 2

    if args.rollback:
        ssh = SSHClient(args.host, args.user, args.password)
        print(f"[1/2] Executing remote rollback on {args.host} from ops_dir={args.rollback}...")
        payload = json.dumps(
            {
                "mode": "rollback",
                "plugin_name": PLUGIN_NAME,
                "ops_dir": REMOTE_OPS_BASE,
                "ops_base": REMOTE_OPS_BASE,
                "stage_root": REMOTE_STAGE_ROOT,
                "rollback_target": args.rollback,
                "dry_run": args.dry_run,
                "force_restart": args.force_restart,
            },
            ensure_ascii=False,
        )
        remote_cmd = f"python3 - {shlex.quote(payload)}"
        stdin_preamble = (
            f"_INJECTED_AUTH_USER = {json.dumps(args.auth_user or '')}\n"
            f"_INJECTED_AUTH_PASS = {json.dumps(args.auth_password or '')}\n"
        )
        output = ssh.run(remote_cmd, stdin_text=stdin_preamble + REMOTE_DEPLOY_HELPER, timeout=420)
        print("[2/2] Remote rollback receipt:")
        print(output.strip())

        raw_json = output.strip()
        start_brace = raw_json.find("{")
        if start_brace > 0:
            raw_json = raw_json[start_brace:]
        receipt = json.loads(raw_json)
        if not args.dry_run and not receipt.get("ok"):
            print("[ERROR] Rollback verification reported regressions!", file=sys.stderr)
            return 2

        print("[DONE] 1212zz-可研智写工作台 rollback & zero-regression check PASSED.")
        return 0

    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    with tempfile.TemporaryDirectory(prefix="w1212-deploy-") as tmp:
        tmp_dir = Path(tmp)
        print(f"[1/4] Packaging & validating {PLUGIN_NAME} locally...")
        bundle = build_plugin_bundle(tmp_dir, version_override=args.version)
        print(
            f"      Staged {bundle['file_count']} files (v{bundle['version']}), "
            f"archive sha256={bundle['tgz_sha256'][:16]}..."
        )

        if args.package_only:
            print("[DONE] --package-only succeeded cleanly.")
            return 0

        ssh = SSHClient(args.host, args.user, args.password)
        ops_dir = f"{REMOTE_OPS_BASE}/{ts}"
        remote_tgz = f"{REMOTE_STAGE_ROOT}/{PLUGIN_NAME}-{ts}.tgz"

        print(f"[2/4] Uploading archive to {args.host}:{remote_tgz}...")
        ssh.run(f"mkdir -p {REMOTE_STAGE_ROOT} {ops_dir}")
        ssh.upload(bundle["npm_tgz"], remote_tgz)

        print(f"[3/4] Running remote backup, snapshot, install & verification ({ops_dir})...")
        payload = json.dumps(
            {
                "mode": "deploy",
                "plugin_name": PLUGIN_NAME,
                "remote_tgz": remote_tgz,
                "tgz_sha256": bundle["tgz_sha256"],
                "ops_dir": ops_dir,
                "ops_base": REMOTE_OPS_BASE,
                "stage_root": REMOTE_STAGE_ROOT,
                "keep_releases": max(0, int(args.keep_releases)),
                "dry_run": args.dry_run,
                "skip_restart": args.skip_restart,
                "force_restart": args.force_restart,
            },
            ensure_ascii=False,
        )
        remote_cmd = f"python3 - {shlex.quote(payload)}"
        # Pass optional gateway probe credentials strictly via stdin preamble (never argv/ps/logs)
        stdin_preamble = (
            f"_INJECTED_AUTH_USER = {json.dumps(args.auth_user or '')}\n"
            f"_INJECTED_AUTH_PASS = {json.dumps(args.auth_password or '')}\n"
        )
        output = ssh.run(remote_cmd, stdin_text=stdin_preamble + REMOTE_DEPLOY_HELPER, timeout=540)
        print("[4/4] Remote deployment receipt:")
        print(output.strip())

        raw_json = output.strip()
        start_brace = raw_json.find("{")
        if start_brace > 0:
            raw_json = raw_json[start_brace:]
        receipt = json.loads(raw_json)
        if not args.dry_run and not receipt.get("ok"):
            print("[ERROR] Deployment verification reported regressions!", file=sys.stderr)
            return 2

        print("[DONE] 1212zz-可研智写工作台 deployment & zero-regression check PASSED.")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Atomic hot-plug publisher for thin vertical plugins produced by the Plan C v2.3 pack factory.

Workflow:
1. Validate vertical_id (`^[a-z0-9][a-z0-9-]{1,48}$`) and zero duplicated engine `.py` files.
2. Run `eval_plugin_e2e.py` (mandatory 10/10 score == 100 gate).
3. Stage cleanly into same-filesystem hidden temp dir `<dest_root>/.tmp-<vid>-<ts>-<pid>/`,
   write `.pack_manifest.json` (SHA-256 + E2E receipt), and fsync files.
4. Archive any existing `<dest_root>/<vid>` into `<dest_root>/.archive/<vid>-<old_ver>-<ts>/`,
   then atomically swap staging dir into `<dest_root>/<vid>` via `os.replace()`.
5. Optionally invoke `POST /api/packs/reload` (e.g., `http://127.0.0.1:18912/api/packs/reload`)
   for zero-restart hot discovery in 1212zz-可研智写工作台.

Zero hardcoded secrets, IPs, or user-specific paths.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


VERTICAL_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,48}$")
DEFAULT_DEST_ROOT = os.environ.get("W1212_PACKS_DIR", "/data/dsh/1212zz/packs")
DEFAULT_FACTORY_ROOT = os.environ.get("W1212_PACK_FACTORY_DIR", "/data/dsh/1212zz/pack-factory")


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def utc_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def compute_dir_manifest_sha(root: Path) -> Tuple[int, str]:
    """Deterministic SHA-256 over relative POSIX paths and file SHA-256s (excluding dot-manifests)."""
    entries: List[str] = []
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(root).as_posix()
        if p.name.startswith(".") or "__pycache__" in p.parts:
            continue
        entries.append(f"{rel}:{sha256_file(p)}")
    digest = hashlib.sha256("\n".join(entries).encode("utf-8")).hexdigest()
    return len(entries), digest


def validate_vertical_plugin(src_dir: Path) -> Dict[str, Any]:
    if not src_dir.is_dir():
        raise RuntimeError(f"Source plugin directory not found: {src_dir}")

    pj = src_dir / "plugin.json"
    pack_yaml = src_dir / "pack.yaml"
    if not pj.is_file() and not pack_yaml.is_file():
        raise RuntimeError(f"Source plugin missing both plugin.json and pack.yaml: {src_dir}")

    pmeta: Dict[str, Any] = {}
    if pj.is_file():
        pmeta = json.loads(pj.read_text(encoding="utf-8"))
        if not isinstance(pmeta, dict):
            raise RuntimeError(f"Invalid JSON object in {pj}")

    vid = str(pmeta.get("vertical_id") or src_dir.name).strip()
    if not VERTICAL_ID_RE.fullmatch(vid):
        raise RuntimeError(
            f"Invalid vertical_id '{vid}': must match {VERTICAL_ID_RE.pattern}"
        )
    if pmeta.get("vertical_id") and src_dir.name != vid:
        raise RuntimeError(
            f"Directory name '{src_dir.name}' does not match plugin.json vertical_id '{vid}'"
        )

    # P2 invariant: zero duplicated engine .py files; optional custom_funcs.py must stay < 50 lines
    bad_py: List[str] = []
    for pyf in sorted(src_dir.rglob("*.py")):
        if pyf.name == "custom_funcs.py" and pyf.parent == src_dir:
            line_count = len(pyf.read_text(encoding="utf-8").splitlines())
            if line_count >= 50:
                bad_py.append(f"custom_funcs.py({line_count} lines >= 50)")
        else:
            bad_py.append(pyf.relative_to(src_dir).as_posix())
    if bad_py:
        raise RuntimeError(f"Thin-plugin invariant violated (engine code duplication): {bad_py}")

    return {
        "vertical_id": vid,
        "version": str(pmeta.get("version") or "1.0.0"),
        "name": str(pmeta.get("name") or vid),
    }


def _find_factory_root(src_dir: Path, explicit_factory: Optional[str]) -> Optional[Path]:
    candidates: List[Path] = []
    if explicit_factory:
        candidates.append(Path(explicit_factory))
    # Auto-detect if src_dir sits inside <factory>/staging/<vid> or <factory>/plugins/<vid>
    if src_dir.parent.name in {"staging", "plugins"}:
        candidates.append(src_dir.parent.parent)
    candidates.append(Path(DEFAULT_FACTORY_ROOT))
    for cand in candidates:
        if (cand / "core" / "scripts" / "eval_plugin_e2e.py").is_file():
            return cand.resolve()
    return None


def run_e2e_gate(src_dir: Path, vid: str, factory_root: Path, python_bin: str) -> Dict[str, Any]:
    eval_script = factory_root / "core" / "scripts" / "eval_plugin_e2e.py"
    if not eval_script.is_file():
        raise RuntimeError(f"eval_plugin_e2e.py not found under factory_root: {factory_root}")

    # eval_plugin_e2e.py expects `<root>/plugins/<vid>`, `<root>/core`, and `<root>/skills`.
    # Build an ephemeral view directory so we never mutate factory_root/plugins/ when evaluating staging/.
    with tempfile.TemporaryDirectory(prefix=f"e2e-gate-{vid}-") as tmp:
        view_root = Path(tmp) / "root"
        view_root.mkdir()
        os.symlink(factory_root / "core", view_root / "core")
        if (factory_root / "skills").is_dir():
            os.symlink(factory_root / "skills", view_root / "skills")
        else:
            # Synthesize slim SKILL.md check fallback only if factory lacks skills/ mirror
            skills_mirror = view_root / "skills"
            skills_mirror.mkdir()
        plugins_view = view_root / "plugins"
        plugins_view.mkdir()
        # Copy plugin cleanly into ephemeral view so shape_to_pack.py inside eval_plugin_e2e writes to tmp only
        shutil.copytree(src_dir, plugins_view / vid)

        proc = subprocess.run(
            [python_bin, str(eval_script), "--root", str(view_root), "--plugin", vid],
            capture_output=True,
            text=True,
            timeout=120,
        )
        raw_out = (proc.stdout or "").strip()
        try:
            report = json.loads(raw_out)
        except Exception as exc:
            raise RuntimeError(
                f"eval_plugin_e2e.py returned non-JSON output (rc={proc.returncode}): "
                f"stdout={raw_out[:400]!r} stderr={(proc.stderr or '')[:400]!r}"
            ) from exc

        score = int(report.get("score") or 0)
        passed = int(report.get("passed") or 0)
        total = int(report.get("total") or 0)
        if proc.returncode != 0 or score != 100 or passed != total or total < 10:
            failed_ids = [c.get("id") for c in (report.get("checks") or []) if not c.get("pass")]
            raise RuntimeError(
                f"E2E gate FAILED for {vid}: score={score} ({passed}/{total}), failed={failed_ids}"
            )
        return report


def copy_clean_and_fsync(src: Path, dst: Path) -> None:
    skip_names = {"__pycache__", ".DS_Store", ".pytest_cache"}
    dst.mkdir(parents=True, exist_ok=True)
    for item in sorted(src.iterdir()):
        if item.name in skip_names or item.name.endswith((".pyc", ".pyo")) or item.name.startswith("._"):
            continue
        target = dst / item.name
        if item.is_dir():
            copy_clean_and_fsync(item, target)
        elif item.is_file():
            shutil.copy2(item, target)
            with target.open("rb") as fh:
                os.fsync(fh.fileno())


def fsync_dir(path: Path) -> None:
    try:
        fd = os.open(str(path), os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        pass


def trigger_reload(reload_url: str, timeout_s: int = 15) -> Dict[str, Any]:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(
        reload_url,
        data=b"{}",
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    try:
        with opener.open(req, timeout=timeout_s) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            try:
                parsed = json.loads(body)
            except Exception:
                parsed = {"raw": body[:300]}
            return {"ok": 200 <= resp.status < 300, "status": resp.status, "response": parsed}
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        return {"ok": False, "status": exc.code, "error": body[:300]}
    except Exception as exc:
        return {"ok": False, "status": 0, "error": str(exc)}


def publish_pack(
    src_dir: Path,
    dest_root: Path,
    factory_root: Optional[Path],
    python_bin: str = sys.executable,
    skip_e2e: bool = False,
    reload_url: Optional[str] = None,
    dry_run: bool = False,
    source_expert: str = "1212zz-knowledge-processing",
) -> Dict[str, Any]:
    src_resolved = src_dir.resolve()
    meta = validate_vertical_plugin(src_resolved)
    vid = meta["vertical_id"]
    ver = meta["version"]

    e2e_report: Optional[Dict[str, Any]] = None
    if not skip_e2e:
        if factory_root is None:
            raise RuntimeError(
                "Cannot locate pack-factory root for eval_plugin_e2e.py; pass --factory-root or set W1212_PACK_FACTORY_DIR"
            )
        e2e_report = run_e2e_gate(src_resolved, vid, factory_root, python_bin)

    file_count, manifest_sha = compute_dir_manifest_sha(src_resolved)
    dest_root_resolved = dest_root.resolve()
    final_dir = dest_root_resolved / vid

    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "vertical_id": vid,
            "version": ver,
            "dest_dir": str(final_dir),
            "file_count": file_count,
            "manifest_sha256": manifest_sha,
            "e2e_score": e2e_report.get("score") if e2e_report else None,
            "e2e_passed": f"{e2e_report['passed']}/{e2e_report['total']}" if e2e_report else "skipped",
        }

    dest_root_resolved.mkdir(parents=True, exist_ok=True)
    ts = utc_stamp()
    tmp_stage = dest_root_resolved / f".tmp-{vid}-{ts}-{os.getpid()}"
    if tmp_stage.exists():
        shutil.rmtree(tmp_stage)

    archived_prev: Optional[str] = None
    try:
        copy_clean_and_fsync(src_resolved, tmp_stage)
        manifest = {
            "vertical_id": vid,
            "name": meta["name"],
            "version": ver,
            "published_at_utc": utc_now(),
            "source_expert": source_expert,
            "file_count": file_count,
            "manifest_sha256": manifest_sha,
            "e2e_score": e2e_report.get("score") if e2e_report else None,
            "e2e_passed": e2e_report.get("passed") if e2e_report else None,
            "e2e_total": e2e_report.get("total") if e2e_report else None,
        }
        manifest_path = tmp_stage / ".pack_manifest.json"
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        with manifest_path.open("rb") as fh:
            os.fsync(fh.fileno())
        fsync_dir(tmp_stage)

        # Preserve any existing destination directory inside `.archive/` before atomic swap
        if final_dir.exists():
            old_ver = "prev"
            old_pj = final_dir / "plugin.json"
            if old_pj.is_file():
                try:
                    old_ver = str((json.loads(old_pj.read_text(encoding="utf-8")) or {}).get("version") or "prev")
                except Exception:
                    old_ver = "prev"
            old_ver_safe = re.sub(r"[^A-Za-z0-9._-]+", "_", old_ver)
            archive_root = dest_root_resolved / ".archive"
            archive_root.mkdir(parents=True, exist_ok=True)
            archive_dir = archive_root / f"{vid}-{old_ver_safe}-{ts}"
            os.replace(final_dir, archive_dir)
            archived_prev = str(archive_dir)

        try:
            os.replace(tmp_stage, final_dir)
        except BaseException:
            # Restore archived previous directory if atomic promotion fails
            if archived_prev and Path(archived_prev).exists() and not final_dir.exists():
                os.replace(archived_prev, final_dir)
            raise
        fsync_dir(dest_root_resolved)
    finally:
        if tmp_stage.exists():
            shutil.rmtree(tmp_stage, ignore_errors=True)

    reload_res = trigger_reload(reload_url) if reload_url else None
    return {
        "ok": True if reload_res is None else bool(reload_res.get("ok")),
        "vertical_id": vid,
        "version": ver,
        "dest_dir": str(final_dir),
        "archived_previous": archived_prev,
        "file_count": file_count,
        "manifest_sha256": manifest_sha,
        "e2e_score": e2e_report.get("score") if e2e_report else None,
        "e2e_passed": f"{e2e_report['passed']}/{e2e_report['total']}" if e2e_report else "skipped",
        "reload": reload_res,
    }


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Atomically validate and publish a Plan C thin vertical plugin into W1212_PACKS_DIR"
    )
    ap.add_argument("--src", required=True, help="Source thin vertical plugin directory (e.g. staging/feasibility-edu-research)")
    ap.add_argument("--dest-root", default=DEFAULT_DEST_ROOT, help="Destination packs root (default: W1212_PACKS_DIR or /data/dsh/1212zz/packs)")
    ap.add_argument("--factory-root", default=None, help="Pack factory root containing core/scripts/eval_plugin_e2e.py")
    ap.add_argument("--python-bin", default=sys.executable, help="Python executable for eval_plugin_e2e.py")
    ap.add_argument("--skip-e2e", action="store_true", help="Skip eval_plugin_e2e.py (only for non-Plan-C legacy packs)")
    ap.add_argument("--reload-url", default=None, help="Optional POST /api/packs/reload endpoint (e.g. http://127.0.0.1:18912/api/packs/reload)")
    ap.add_argument("--dry-run", action="store_true", help="Validate & run E2E gate without mutating dest-root")
    args = ap.parse_args()

    src_dir = Path(args.src)
    factory_root = _find_factory_root(src_dir.resolve(), args.factory_root) if src_dir.exists() else None
    receipt = publish_pack(
        src_dir=src_dir,
        dest_root=Path(args.dest_root),
        factory_root=factory_root,
        python_bin=args.python_bin,
        skip_e2e=args.skip_e2e,
        reload_url=args.reload_url,
        dry_run=args.dry_run,
    )
    print(json.dumps(receipt, ensure_ascii=False, indent=2))
    return 0 if receipt.get("ok") else 2


if __name__ == "__main__":
    raise SystemExit(main())

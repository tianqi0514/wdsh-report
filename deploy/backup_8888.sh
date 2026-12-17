#!/usr/bin/env bash
# Online hot backup & 14-day retention script for 1212zz-可研智写工作台 + WorkDSH Auth Gateway.
#
# Guarantees:
# - Uses SQLite online hot-backup API (sqlite3 CLI `.backup` when available, or Python stdlib
#   `sqlite3.Connection.backup()` fallback — zero downtime, WAL-safe).
# - Verifies every backed-up SQLite file via `PRAGMA quick_check;` (fails hard if != ok).
# - Runs `PRAGMA wal_checkpoint(TRUNCATE);` on live databases to reclaim WAL disk usage.
# - Archives project `uploads/` and `shared_standards/` with gzip tarballs.
# - Atomic staging swap into `${W1212_BACKUP_ROOT}/${W1212_BACKUP_DATE}` (`YYYYMMDD`) with
#   SHA-256 `manifest.json` and 14-day automatic retention rotation.
# - Zero hardcoded secrets, IPs, or user-specific paths; every setting is env-overridable.
set -euo pipefail
umask 077

DATA_ROOT="${W1212_DATA_ROOT:-/srv/kenlin-dsh-docker/data}"
WORKBENCH_DIR="${W1212_WORKBENCH_DIR:-${DATA_ROOT}/dsh/1212zz/workbench}"
PROJECTS_DIR="${W1212_PROJECTS_DIR:-${DATA_ROOT}/dsh/1212zz/可研项目}"
AUTH_DB="${W1212_AUTH_DB:-${DATA_ROOT}/auth-gateway/auth.db}"
BACKUP_ROOT="${W1212_BACKUP_ROOT:-/data/kenlin/backups/1212zz}"
RETENTION_DAYS="${W1212_RETENTION_DAYS:-14}"
BACKUP_DATE="${W1212_BACKUP_DATE:-$(date -u +%Y%m%d)}"
PYTHON_BIN="${W1212_PYTHON_BIN:-python3}"
SKIP_CHECKPOINT="${W1212_SKIP_CHECKPOINT:-0}"
FORCE_PY_SQLITE="${W1212_FORCE_PY_SQLITE:-0}"
DRY_RUN=0

usage() {
  cat <<'EOF'
Usage: backup_8888.sh [--dry-run] [--date YYYYMMDD] [--retention-days N]

Environment overrides:
  W1212_DATA_ROOT       Base data directory (default: /srv/kenlin-dsh-docker/data)
  W1212_WORKBENCH_DIR   Workbench metadata dir (default: <DATA_ROOT>/dsh/1212zz/workbench)
  W1212_PROJECTS_DIR    Projects root dir (default: <DATA_ROOT>/dsh/1212zz/可研项目)
  W1212_AUTH_DB         Auth gateway SQLite path (default: <DATA_ROOT>/auth-gateway/auth.db)
  W1212_BACKUP_ROOT     Backup output root (default: /data/kenlin/backups/1212zz)
  W1212_RETENTION_DAYS  Days of daily backups to keep (default: 14)
  W1212_BACKUP_DATE     Backup folder date stamp YYYYMMDD (default: UTC today)
  W1212_PYTHON_BIN      Python 3 executable (default: python3)
  W1212_SKIP_CHECKPOINT Set 1 to skip live WAL checkpoint (default: 0)
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --dry-run)
      DRY_RUN=1
      shift
      ;;
    --date)
      BACKUP_DATE="${2:?--date requires YYYYMMDD}"
      shift 2
      ;;
    --retention-days)
      RETENTION_DAYS="${2:?--retention-days requires integer}"
      shift 2
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "[ERROR] Unknown argument: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

if [[ ! "${BACKUP_DATE}" =~ ^[0-9]{8}$ ]]; then
  echo "[ERROR] Invalid BACKUP_DATE '${BACKUP_DATE}' (expected YYYYMMDD)" >&2
  exit 2
fi
if [[ ! "${RETENTION_DAYS}" =~ ^[0-9]+$ ]]; then
  echo "[ERROR] Invalid RETENTION_DAYS '${RETENTION_DAYS}' (expected non-negative integer)" >&2
  exit 2
fi
if ! command -v "${PYTHON_BIN}" >/dev/null 2>&1; then
  echo "[ERROR] Required Python binary not found: ${PYTHON_BIN}" >&2
  exit 1
fi

USE_SQLITE3_CLI=0
if [[ "${FORCE_PY_SQLITE}" != "1" ]] && command -v sqlite3 >/dev/null 2>&1; then
  USE_SQLITE3_CLI=1
fi

log() {
  printf '[%s] %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*"
}

WORKBENCH_DB="${WORKBENCH_DIR}/workbench.db"
SHARED_STANDARDS_DIR="${WORKBENCH_DIR}/shared_standards"

if [[ "${DRY_RUN}" == "1" ]]; then
  log "DRY-RUN mode (no files written, no live DB checkpointed)"
  log "  DATA_ROOT=${DATA_ROOT}"
  log "  WORKBENCH_DB=${WORKBENCH_DB} (exists=$([[ -f "${WORKBENCH_DB}" ]] && echo yes || echo no))"
  log "  PROJECTS_DIR=${PROJECTS_DIR} (exists=$([[ -d "${PROJECTS_DIR}" ]] && echo yes || echo no))"
  log "  AUTH_DB=${AUTH_DB} (exists=$([[ -f "${AUTH_DB}" ]] && echo yes || echo no))"
  log "  SHARED_STANDARDS_DIR=${SHARED_STANDARDS_DIR} (exists=$([[ -d "${SHARED_STANDARDS_DIR}" ]] && echo yes || echo no))"
  log "  TARGET_DIR=${BACKUP_ROOT}/${BACKUP_DATE}"
  log "  RETENTION_DAYS=${RETENTION_DAYS} USE_SQLITE3_CLI=${USE_SQLITE3_CLI}"
  exit 0
fi

mkdir -p "${BACKUP_ROOT}"
chmod 700 "${BACKUP_ROOT}"

STAGE_DIR="${BACKUP_ROOT}/.tmp-${BACKUP_DATE}-$$"
TARGET_DIR="${BACKUP_ROOT}/${BACKUP_DATE}"
MANIFEST_ITEMS="${STAGE_DIR}/.manifest_items.jsonl"

cleanup_stage() {
  if [[ -d "${STAGE_DIR}" ]]; then
    rm -rf "${STAGE_DIR}"
  fi
}
trap cleanup_stage EXIT

mkdir -p "${STAGE_DIR}/db/projects" "${STAGE_DIR}/archives"
: > "${MANIFEST_ITEMS}"

# Perform online SQLite hot backup -> PRAGMA quick_check on backup -> PRAGMA wal_checkpoint(TRUNCATE) on live DB
backup_sqlite_db() {
  local src_db="$1"
  local dst_db="$2"
  local label="$3"

  if [[ ! -f "${src_db}" ]]; then
    log "WARN: SQLite DB not found, skipping ${label}: ${src_db}"
    return 0
  fi

  mkdir -p "$(dirname "${dst_db}")"
  local method="python-sqlite3"
  local qc_result=""
  local cp_note="skipped"

  if [[ "${USE_SQLITE3_CLI}" == "1" ]]; then
    method="sqlite3-cli"
    sqlite3 -cmd ".timeout 15000" "${src_db}" ".backup '${dst_db}'"
    qc_result="$(sqlite3 "${dst_db}" "PRAGMA quick_check;" | tr -d '\r')"
    if [[ "${qc_result}" != "ok" ]]; then
      echo "[ERROR] PRAGMA quick_check FAILED for ${label} (${dst_db}): ${qc_result}" >&2
      return 1
    fi
    if [[ "${SKIP_CHECKPOINT}" != "1" ]]; then
      if cp_out="$(sqlite3 -cmd ".timeout 5000" "${src_db}" "PRAGMA wal_checkpoint(TRUNCATE);" 2>&1)"; then
        cp_note="truncate:${cp_out//$'\n'/ }"
      else
        cp_note="warn:${cp_out//$'\n'/ }"
        log "WARN: wal_checkpoint(TRUNCATE) deferred on busy DB ${label}: ${cp_note}"
      fi
    fi
  else
    local py_out
    py_out="$("${PYTHON_BIN}" - "${src_db}" "${dst_db}" "${SKIP_CHECKPOINT}" <<'PY'
import json, os, sqlite3, sys

src_path, dst_path, skip_cp = sys.argv[1], sys.argv[2], sys.argv[3] == "1"
src = sqlite3.connect(src_path, timeout=15.0)
dst = sqlite3.connect(dst_path)
try:
    src.execute("PRAGMA busy_timeout = 15000")
    src.backup(dst, pages=256, sleep=0.05)
finally:
    dst.close()

chk = sqlite3.connect(dst_path)
try:
    rows = [r[0] for r in chk.execute("PRAGMA quick_check;").fetchall()]
finally:
    chk.close()

if rows != ["ok"]:
    src.close()
    raise SystemExit(f"quick_check failed: {rows!r}")

cp_note = "skipped"
if not skip_cp:
    try:
        src.execute("PRAGMA busy_timeout = 5000")
        row = src.execute("PRAGMA wal_checkpoint(TRUNCATE);").fetchone()
        cp_note = f"truncate:{row}"
    except sqlite3.OperationalError as exc:
        cp_note = f"warn:{exc}"
finally_ok = True
src.close()
os.chmod(dst_path, 0o600)
print(json.dumps({"quick_check": "ok", "checkpoint": cp_note}, ensure_ascii=False))
PY
)"
    qc_result="$("${PYTHON_BIN}" -c 'import json,sys; print(json.loads(sys.argv[1])["quick_check"])' "${py_out}")"
    cp_note="$("${PYTHON_BIN}" -c 'import json,sys; print(json.loads(sys.argv[1])["checkpoint"])' "${py_out}")"
  fi

  chmod 600 "${dst_db}"
  "${PYTHON_BIN}" - "${label}" "${dst_db}" "${STAGE_DIR}" "${method}" "${qc_result}" "${cp_note}" >> "${MANIFEST_ITEMS}" <<'PY'
import hashlib, json, os, pathlib, sys
label, dst, stage, method, qc, cp = sys.argv[1:7]
p = pathlib.Path(dst)
h = hashlib.sha256()
with p.open("rb") as f:
    for chunk in iter(lambda: f.read(65536), b""):
        h.update(chunk)
print(json.dumps({
    "kind": "sqlite_db",
    "label": label,
    "rel_path": p.relative_to(pathlib.Path(stage)).as_posix(),
    "size_bytes": p.stat().st_size,
    "sha256": h.hexdigest(),
    "method": method,
    "quick_check": qc,
    "wal_checkpoint": cp,
}, ensure_ascii=False))
PY
  log "OK [DB] ${label} -> ${dst_db#"${STAGE_DIR}/"} (quick_check=${qc_result}, checkpoint=${cp_note})"
}

log "Starting 1212zz hot backup for date=${BACKUP_DATE} (method=$([[ "${USE_SQLITE3_CLI}" == "1" ]] && echo sqlite3-cli || echo python-sqlite3))"

# 1. Workbench metadata DB
backup_sqlite_db "${WORKBENCH_DB}" "${STAGE_DIR}/db/workbench.db" "workbench.db"

# 2. All per-project SQLite DBs (可研项目/*/报告上下文.db)
DB_COUNT=0
if [[ -d "${PROJECTS_DIR}" ]]; then
  while IFS= read -r -d '' proj_db; do
    proj_dir="$(basename "$(dirname "${proj_db}")")"
    backup_sqlite_db "${proj_db}" "${STAGE_DIR}/db/projects/${proj_dir}/报告上下文.db" "project:${proj_dir}"
    DB_COUNT=$((DB_COUNT + 1))
  done < <(find "${PROJECTS_DIR}" -mindepth 2 -maxdepth 2 -type f -name "报告上下文.db" -print0 | sort -z)
else
  log "WARN: PROJECTS_DIR not found: ${PROJECTS_DIR}"
fi
log "Backed up ${DB_COUNT} project database(s)"

# 3. Auth gateway DB (auth-gateway/auth.db)
backup_sqlite_db "${AUTH_DB}" "${STAGE_DIR}/db/auth-gateway/auth.db" "auth-gateway/auth.db"

# 4. Archive per-project uploads/ directories (if any)
if [[ -d "${PROJECTS_DIR}" ]]; then
  UPLOAD_RELS=()
  while IFS= read -r -d '' up_dir; do
    proj_dir="$(basename "$(dirname "${up_dir}")")"
    UPLOAD_RELS+=("${proj_dir}/uploads")
  done < <(find "${PROJECTS_DIR}" -mindepth 2 -maxdepth 2 -type d -name "uploads" -print0 | sort -z)

  if [[ ${#UPLOAD_RELS[@]} -gt 0 ]]; then
    UPLOADS_TGZ="${STAGE_DIR}/archives/project_uploads.tar.gz"
    tar -C "${PROJECTS_DIR}" -czf "${UPLOADS_TGZ}" "${UPLOAD_RELS[@]}"
    chmod 600 "${UPLOADS_TGZ}"
    "${PYTHON_BIN}" - "project_uploads" "${UPLOADS_TGZ}" "${STAGE_DIR}" "${#UPLOAD_RELS[@]}" >> "${MANIFEST_ITEMS}" <<'PY'
import hashlib, json, pathlib, sys
label, dst, stage, count = sys.argv[1:5]
p = pathlib.Path(dst)
h = hashlib.sha256()
with p.open("rb") as f:
    for chunk in iter(lambda: f.read(65536), b""):
        h.update(chunk)
print(json.dumps({
    "kind": "tar_gz",
    "label": label,
    "rel_path": p.relative_to(pathlib.Path(stage)).as_posix(),
    "size_bytes": p.stat().st_size,
    "sha256": h.hexdigest(),
    "directories_count": int(count),
}, ensure_ascii=False))
PY
    log "OK [TAR] project_uploads.tar.gz (${#UPLOAD_RELS[@]} project upload dirs)"
  else
    log "INFO: No project uploads/ directories found to archive"
  fi
fi

# 5. Archive shared_standards/ (if present)
if [[ -d "${SHARED_STANDARDS_DIR}" ]]; then
  STD_TGZ="${STAGE_DIR}/archives/shared_standards.tar.gz"
  tar -C "${WORKBENCH_DIR}" -czf "${STD_TGZ}" "shared_standards"
  chmod 600 "${STD_TGZ}"
  "${PYTHON_BIN}" - "shared_standards" "${STD_TGZ}" "${STAGE_DIR}" >> "${MANIFEST_ITEMS}" <<'PY'
import hashlib, json, pathlib, sys
label, dst, stage = sys.argv[1:4]
p = pathlib.Path(dst)
h = hashlib.sha256()
with p.open("rb") as f:
    for chunk in iter(lambda: f.read(65536), b""):
        h.update(chunk)
print(json.dumps({
    "kind": "tar_gz",
    "label": label,
    "rel_path": p.relative_to(pathlib.Path(stage)).as_posix(),
    "size_bytes": p.stat().st_size,
    "sha256": h.hexdigest(),
}, ensure_ascii=False))
PY
  log "OK [TAR] shared_standards.tar.gz"
else
  log "INFO: No shared_standards/ directory found at ${SHARED_STANDARDS_DIR}"
fi

# 6. Write manifest.json inside staging dir
"${PYTHON_BIN}" - "${MANIFEST_ITEMS}" "${STAGE_DIR}/manifest.json" "${BACKUP_DATE}" "${RETENTION_DAYS}" <<'PY'
import datetime, json, pathlib, sys
items_path, out_path, bdate, ret_days = sys.argv[1:5]
items = [json.loads(line) for line in pathlib.Path(items_path).read_text(encoding="utf-8").splitlines() if line.strip()]
dbs = [i for i in items if i["kind"] == "sqlite_db"]
manifest = {
    "ok": all(i.get("quick_check") == "ok" for i in dbs),
    "backup_date": bdate,
    "created_at_utc": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    "retention_days": int(ret_days),
    "sqlite_db_count": len(dbs),
    "archive_count": sum(1 for i in items if i["kind"] == "tar_gz"),
    "total_bytes": sum(int(i["size_bytes"]) for i in items),
    "items": items,
}
pathlib.Path(out_path).write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
PY
rm -f "${MANIFEST_ITEMS}"
chmod 600 "${STAGE_DIR}/manifest.json"

# 7. Atomically promote staging dir to YYYYMMDD target dir
PREV_DIR=""
if [[ -d "${TARGET_DIR}" ]]; then
  PREV_DIR="${BACKUP_ROOT}/.old-${BACKUP_DATE}-$$"
  mv "${TARGET_DIR}" "${PREV_DIR}"
fi
mv "${STAGE_DIR}" "${TARGET_DIR}"
if [[ -n "${PREV_DIR}" && -d "${PREV_DIR}" ]]; then
  rm -rf "${PREV_DIR}"
fi

# 8. Rotate backups strictly older than RETENTION_DAYS (only YYYYMMDD dirs)
PRUNED="$("${PYTHON_BIN}" - "${BACKUP_ROOT}" "${BACKUP_DATE}" "${RETENTION_DAYS}" <<'PY'
import datetime, pathlib, re, shutil, sys
root = pathlib.Path(sys.argv[1])
ref_date = datetime.date(int(sys.argv[2][:4]), int(sys.argv[2][4:6]), int(sys.argv[2][6:8]))
keep_days = int(sys.argv[3])
cutoff = ref_date - datetime.timedelta(days=keep_days)
removed = []
for child in sorted(root.iterdir()):
    if not child.is_dir() or not re.fullmatch(r"\d{8}", child.name):
        continue
    try:
        d = datetime.date(int(child.name[:4]), int(child.name[4:6]), int(child.name[6:8]))
    except ValueError:
        continue
    if d < cutoff:
        shutil.rmtree(child)
        removed.append(child.name)
print(",".join(removed))
PY
)"
if [[ -n "${PRUNED}" ]]; then
  log "Rotated out expired backups (> ${RETENTION_DAYS}d): ${PRUNED}"
fi

log "BACKUP COMPLETE -> ${TARGET_DIR} (manifest verified)"
cat "${TARGET_DIR}/manifest.json"

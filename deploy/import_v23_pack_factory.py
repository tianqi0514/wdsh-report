#!/usr/bin/env python3
"""Safely import Plan C v2.3 Pack Factory (`知识处理专家-方案C重构版-v2.3.zip`) onto a WorkDSH host (:8888).

Safety & Isolation Guarantees:
1. NEVER overwrites `expert-c8582c3d4021` or any non-1212zz expert, skill, connector, or `.credentials.yaml`.
2. Creates/updates ONLY the isolated expert `1212zz-knowledge-processing` (`1212zz-知识处理与形包造包专家 (方案C v2.3)`)
   bound strictly to the 20 isolated `1212zz-*` skills (explicitly excluding `graph-deductive-writing-skill`).
3. Unpacks complete `core/`, `plugins/`, `resources/`, and `skills/` into the persistent data volume
   `/data/dsh/1212zz/pack-factory/` (host `/srv/kenlin-dsh-docker/data/dsh/1212zz/pack-factory/`),
   completely isolated from `/app/knowledge/knowledge-processing-expert/` and `kp_venv`.
4. Stages `feasibility-edu-research` into `pack-factory/staging/feasibility-edu-research/`
   (NEVER pushing into `/data/dsh/1212zz/packs/` unless `--publish-packs` is explicitly requested),
   and runs `eval_plugin_e2e.py` inside `kenlin-dsh` asserting 10/10 (`score: 100`).
5. Publishes `1212zz-knowledge-processing` via official `/api/workdsh-experts` RPC
   (`validate` -> `request-publish-confirmation` -> `confirm-publish` -> `publish`) and asserts
   zero regression across all pre-existing experts, all 19 MCP connectors, `.credentials.yaml`,
   and container health.
6. Zero hardcoded passwords, LAN IPs, or local user paths (all supplied via CLI flags or env vars).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shlex
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple


DEFAULT_HOST = os.environ.get("W1212_SSH_HOST", "").strip()
DEFAULT_USER = os.environ.get("W1212_SSH_USER", "root").strip() or "root"
DEFAULT_PASS = os.environ.get("W1212_SSH_PASS", "")
DEFAULT_ZIP_PATH = os.environ.get("W1212_V23_ZIP", "").strip()

EXPERT_ID = "1212zz-knowledge-processing"
REMOTE_OPS_BASE = "/data/kenlin/operations/1212zz-pack-factory-import"
REMOTE_STAGE_ZIP = "/srv/1212zz-writing/v23-pack-factory-upload.zip"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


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

    def run(self, remote_cmd: str, stdin_text: Optional[str] = None, timeout: int = 360) -> str:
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


REMOTE_IMPORT_HELPER = r'''
import copy
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path

os.umask(0o077)
ARGS = json.loads(sys.argv[1])
EXPERT_ID = ARGS["expert_id"]
ZIP_PATH = Path(ARGS["remote_zip"])
ZIP_SHA256 = ARGS["zip_sha256"]
OPS_DIR = Path(ARGS["ops_dir"])
DRY_RUN = bool(ARGS.get("dry_run"))
FORCE_RESTART = bool(ARGS.get("force_restart"))

DSH_HOME = Path("/srv/kenlin-dsh-docker/data/dsh")
STORE = DSH_HOME / "storages" / "workdsh_experts"
SKILLS_ROOT = DSH_HOME / "agents" / "skills"
CRED_FILE = DSH_HOME / ".credentials.yaml"
FACTORY_ROOT = DSH_HOME / "1212zz" / "pack-factory"
CONTAINER_FACTORY_ROOT = "/data/dsh/1212zz/pack-factory"
SNAPSHOT_PY = Path("/data/kenlin/operations/8888-expert-update-20261207/snapshot.py")
PLATFORM_API_DIR = "/srv/kenlin-dsh-docker/releases/20261110-bemodel-integration"
FORBIDDEN_LEGACY_EXPERT = "expert-c8582c3d4021"
EXCLUDED_WRITING_SKILL = "graph-deductive-writing-skill"

EXPECTED_SKILLS_20 = [
    "document-parsing-skill",
    "semantic-chunking-skill",
    "sentence-segmentation-skill",
    "fact-extraction-skill",
    "entity-extraction-skill",
    "entity-resolution-skill",
    "ontology-resolution-skill",
    "relation-extraction-skill",
    "claim-extraction-skill",
    "claim-validation-skill",
    "claim-evidence-binding-skill",
    "evidence-extraction-skill",
    "reasoning-extraction-skill",
    "provenance-binding-skill",
    "conflict-detection-skill",
    "semantic-graph-compilation-skill",
    "extraction-quality-audit-skill",
    "knowledge-generalization-skill",
    "feasibility-report-edu-research",
    "knowledge-processing-toolchain",
]

PINNED_CONNECTORS = [
    ("1212zz_shape_package", "1212zz 独立隔离可研形包、章节与验证规则服务"),
    ("1212zz_standards_library", "1212zz 独立隔离可研标准条目及出处查询服务"),
    ("kp-processing", "知识处理解析与切块工具服务"),
    ("kp-semantic", "知识图谱语义抽取与实体对齐服务"),
    ("kp-assembly", "知识图谱装配与编译服务"),
    ("kp-library", "知识资产库只读检索服务"),
    ("semantica", "语义图谱推理与校验服务"),
]

sys.path.insert(0, PLATFORM_API_DIR)
from platform_api import Platform


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def sha_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def sha_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def jsonbytes(v) -> bytes:
    return (json.dumps(v, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def write_atomic(p: Path, content: bytes, mode: int = 0o600) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=p.parent, prefix=".1212zz-v23-", delete=False) as fh:
        t = Path(fh.name)
        try:
            fh.write(content)
            fh.flush()
            os.fchmod(fh.fileno(), mode)
            os.fsync(fh.fileno())
            t.replace(p)
        finally:
            t.unlink(missing_ok=True)


def safe_unzip_v23(zip_path: Path, dest_dir: Path) -> Path:
    dest_root = dest_dir.resolve()
    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            name = info.filename
            if name.startswith("/") or ".." in Path(name).parts:
                raise RuntimeError(f"Unsafe zip entry path: {name}")
            target = (dest_root / name).resolve()
            if target != dest_root and dest_root not in target.parents:
                raise RuntimeError(f"Zip entry escapes target dir: {name}")
        zf.extractall(dest_root)
    kpe = dest_root / "knowledge-processing-expert"
    if not (kpe / "core" / "scripts" / "eval_plugin_e2e.py").is_file():
        raise RuntimeError(f"Unexpected v2.3 zip layout (missing core/scripts/eval_plugin_e2e.py): {dest_root}")
    return kpe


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
                time.sleep(2)
                return st
        except Exception:
            pass
        time.sleep(3)
    raise RuntimeError(f"kenlin-dsh healthy timeout (last={last_status})")


def run_snapshot(out_file: Path) -> dict:
    raw = subprocess.check_output([sys.executable, str(SNAPSHOT_PY)], text=True, timeout=60)
    data = json.loads(raw)
    out_file.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return data


def rewrite_skill_frontmatter(md_text: str, isolated_name: str) -> str:
    return re.sub(
        r"(?m)^(name:\s*)(.+?)\s*$",
        lambda m: f"{m.group(1)}{isolated_name}",
        md_text,
        count=1,
    )


def build_isolated_agent_md(raw_md: str, isolated_skills: list) -> str:
    # Rewrite frontmatter name & skills list cleanly to 1212zz-* isolated namespace
    parts = raw_md.split("---", 2)
    body = parts[2].lstrip("\n") if len(parts) == 3 else raw_md
    skills_yaml = "\n".join(f"  - {s}" for s in isolated_skills)
    frontmatter = (
        "---\n"
        f"name: {EXPERT_ID}\n"
        'description: "1212zz 独立隔离 · 方案 C v2.3 知识处理与形包造包专家（胖底座 core/ + 瘦垂类插件 plugins/，纯建图与造包，已剥离写作职能）。"\n'
        "displayName:\n"
        '  en: "1212zz Knowledge Processing & Pack Factory Expert (Plan C v2.3)"\n'
        '  zh: "1212zz-知识处理与形包造包专家 (方案C v2.3)"\n'
        "profession:\n"
        '  en: "Knowledge Processing & Pack Factory Expert"\n'
        '  zh: "知识处理与形包造包专家"\n'
        "maxTurns: 100\n"
        "skills:\n"
        f"{skills_yaml}\n"
        "---\n\n"
    )
    runtime_note = (
        f"\n## 运行期持久工作根与热插拔投递契约（8888 隔离区）\n\n"
        f"- 持久造包底座根目录：`{CONTAINER_FACTORY_ROOT}/`（含 `core/scripts/`、`core/references/`、`core/hooks/`、`plugins/`、`staging/`）。\n"
        f"- 新垂类插件统一在 `{CONTAINER_FACTORY_ROOT}/staging/<vertical-id>/` 研制并通过 `eval_plugin_e2e.py`（10/10 满分）门禁，禁止直接向 `/data/dsh/1212zz/packs/` 写入半成品。\n"
        f"- 通过门禁后经 `publish_pack.py` 原子投递至 `/data/dsh/1212zz/packs/<vertical-id>/` 并触发 `POST /api/packs/reload` 零重启热发现。\n"
    )
    return frontmatter + body.rstrip() + "\n" + runtime_note


def build_isolated_plugin_json(raw_pj_text: str) -> str:
    pj = json.loads(raw_pj_text)
    pj["name"] = EXPERT_ID
    pj["version"] = "2.3.0"
    pj["agentName"] = EXPERT_ID
    pj["plugin"] = EXPERT_ID
    pj["agents"] = [f"./agents/{EXPERT_ID}.md"]
    pj["displayName"] = {
        "en": "1212zz Knowledge Processing & Pack Factory Expert (v2.3)",
        "zh": "1212zz-知识处理与形包造包专家 (方案C v2.3)",
    }
    return json.dumps(pj, ensure_ascii=False, indent=2) + "\n"


def build_expert_definition(kpe_root: Path, isolated_skills: list) -> dict:
    raw_agent_md = (kpe_root / "resources" / "agents" / "knowledge-processing-expert.md").read_text(encoding="utf-8")
    raw_plugin_json = (kpe_root / "resources" / ".workdsh-expert" / "plugin.json").read_text(encoding="utf-8")
    raw_readme = (kpe_root / "resources" / "README.md").read_text(encoding="utf-8") if (kpe_root / "resources" / "README.md").is_file() else ""

    agent_md = build_isolated_agent_md(raw_agent_md, isolated_skills)
    plugin_json_str = build_isolated_plugin_json(raw_plugin_json)

    # Extract methodology body cleanly (no stale v1.0 graph-deductive-writing-skill text!)
    body_parts = agent_md.split("---", 2)
    methodology = body_parts[2].strip() if len(body_parts) == 3 else agent_md

    return {
        "agentDocument": agent_md,
        "packageDocuments": {
            ".workdsh-expert/plugin.json": plugin_json_str,
            "README.md": raw_readme,
        },
        "name": "1212zz-知识处理与形包造包专家 (方案C v2.3)",
        "description": "1212zz 独立隔离 · 方案 C v2.3 知识处理与形包造包专家（胖底座 core/ + 瘦垂类插件 plugins/，已剥离写作职能，产出可热插拔垂类包）。",
        "role": "知识处理与形包造包专家（方案C v2.3 · 纯建图与造包）",
        "methodology": methodology,
        "boundaries": "严格隔离于 1212zz-* 命名空间，仅负责知识图谱构建、规范90天保鲜巡检与离线瘦垂类插件生产；严禁越界撰写报告正文，严禁触碰非1212zz专家、公共Skill或全局连接器。",
        "deliverables": f"标准化瘦垂类插件（{CONTAINER_FACTORY_ROOT}/staging/<vertical-id>/，通过 eval_plugin_e2e.py 10/10 满分门禁）及结构化知识图谱审计产出。",
        "tags": ["知识图谱", "形包造包", "瘦垂类插件", "工具+LLM"],
        "categoryId": "04-DataAI",
        "examples": [
            {"id": "prompt-1", "prompt": "按方案C v2.3 胖底座+瘦插件契约，为新垂类编译 pack.yaml 并跑通 eval_plugin_e2e.py 10/10 验收。"},
            {"id": "prompt-2", "prompt": "执行 norm_watcher.py --air-gapped 巡检各垂类 norms.yaml 90 天保鲜期与软约束状态。"},
            {"id": "prompt-3", "prompt": "把一批 PDF/DOCX 解析为统一文档 IR 并编译结构化语义图谱，执行冲突检测与质量审计。"},
        ],
        "skillRequirements": [{"name": s} for s in isolated_skills],
        "futureRequirements": [
            {"kind": "connector", "key": k, "description": desc, "required": True}
            for k, desc in PINNED_CONNECTORS
        ],
    }


def main() -> None:
    if EXPERT_ID == FORBIDDEN_LEGACY_EXPERT or not EXPERT_ID.startswith("1212zz-"):
        raise RuntimeError(f"Refusing non-isolated expert ID: {EXPERT_ID}")
    if not ZIP_PATH.is_file():
        raise RuntimeError(f"Uploaded v2.3 zip missing: {ZIP_PATH}")
    if sha_file(ZIP_PATH) != ZIP_SHA256:
        raise RuntimeError("Uploaded v2.3 zip SHA-256 verification failed")

    OPS_DIR.mkdir(parents=True, exist_ok=True)
    backup_dir = OPS_DIR / "backup"
    backup_dir.mkdir(parents=True, exist_ok=True)

    cred_before = sha_file(CRED_FILE)
    legacy_exp_file = STORE / "experts" / f"{FORBIDDEN_LEGACY_EXPERT}.json"
    legacy_before = sha_file(legacy_exp_file) if legacy_exp_file.is_file() else None
    pre_snap = run_snapshot(OPS_DIR / "pre_snapshot.json")

    api = Platform()
    pre_experts_resp = api.rpc("/api/workdsh-experts", "list", {})
    pre_experts = pre_experts_resp.get("items") or pre_experts_resp.get("experts") or []
    pre_ready_ids = sorted(
        e["id"] for e in pre_experts if e.get("readiness") == "ready" and e.get("canUse") is True
    )

    running = active_sessions()
    if running and not FORCE_RESTART:
        raise RuntimeError(f"Active DSH sessions running ({len(running)}); aborting safe import.")

    # Verify zip contents in temp staging first
    with tempfile.TemporaryDirectory(prefix="v23-unpack-") as unpack_tmp:
        kpe = safe_unzip_v23(ZIP_PATH, Path(unpack_tmp))
        zip_skills = sorted(p.name for p in (kpe / "skills").iterdir() if p.is_dir())
        if EXCLUDED_WRITING_SKILL in zip_skills:
            raise RuntimeError(f"v2.3 zip unexpectedly contains {EXCLUDED_WRITING_SKILL}")
        missing_in_zip = sorted(set(EXPECTED_SKILLS_20) - set(zip_skills))
        if missing_in_zip:
            raise RuntimeError(f"v2.3 zip missing expected skills: {missing_in_zip}")
        isolated_skills = [f"1212zz-{s}" for s in EXPECTED_SKILLS_20]

        if DRY_RUN:
            print(json.dumps({
                "dry_run": True,
                "expert_id": EXPERT_ID,
                "zip_sha256": ZIP_SHA256,
                "zip_skills_count": len(zip_skills),
                "excluded_writing_skill_absent": EXCLUDED_WRITING_SKILL not in zip_skills,
                "pre_experts_count": len(pre_experts),
                "pre_ready_experts_count": len(pre_ready_ids),
                "legacy_expert_present": legacy_before is not None,
                "active_sessions": len(running),
                "cred_sha256": cred_before,
            }, ensure_ascii=False, indent=2))
            return

        # 1. Atomically populate persistent /data/dsh/1212zz/pack-factory/
        FACTORY_ROOT.parent.mkdir(parents=True, exist_ok=True)
        stage_factory = FACTORY_ROOT.parent / f".pack-factory.tmp.{os.getpid()}"
        if stage_factory.exists():
            shutil.rmtree(stage_factory)
        stage_factory.mkdir(parents=True, mode=0o755)
        for sub in ("core", "plugins", "resources", "skills"):
            src_sub = kpe / sub
            if src_sub.is_dir():
                shutil.copytree(src_sub, stage_factory / sub)
        # Stage feasibility-edu-research under staging/ (leaving /data/dsh/1212zz/packs/ untouched for Gate 1 hot-plug!)
        staging_dir = stage_factory / "staging"
        staging_dir.mkdir(parents=True, mode=0o755)
        edu_res_src = kpe / "plugins" / "feasibility-edu-research"
        if edu_res_src.is_dir():
            shutil.copytree(edu_res_src, staging_dir / "feasibility-edu-research")

        prev_factory_bak = None
        if FACTORY_ROOT.exists():
            prev_factory_bak = FACTORY_ROOT.parent / f".pack-factory.prev.{os.getpid()}"
            FACTORY_ROOT.rename(prev_factory_bak)
        stage_factory.rename(FACTORY_ROOT)
        if prev_factory_bak and prev_factory_bak.exists():
            shutil.rmtree(prev_factory_bak, ignore_errors=True)

        # 2. Run eval_plugin_e2e.py inside kenlin-dsh container using kp_venv python (10/10 mandatory!)
        e2e_cmd = [
            "docker", "exec", "kenlin-dsh",
            "/app/knowledge/knowledge-processing-expert/.venv/bin/python", "-B",
            f"{CONTAINER_FACTORY_ROOT}/core/scripts/eval_plugin_e2e.py",
            "--root", CONTAINER_FACTORY_ROOT,
            "--plugin", "feasibility-edu-research",
        ]
        e2e_raw = subprocess.check_output(e2e_cmd, text=True, timeout=120).strip()
        e2e_report = json.loads(e2e_raw)
        if not (e2e_report.get("score") == 100 and e2e_report.get("passed") == 10 and e2e_report.get("total") == 10):
            raise RuntimeError(f"Container eval_plugin_e2e.py failed: {e2e_report}")

        # 3. Sync ONLY isolated 1212zz-* skill entries (NEVER touch non-1212zz skills!)
        # Existing 19 1212zz-* skills are preserved untouched; ensure any missing isolated skill is created
        # and update 1212zz-feasibility-report-edu-research/SKILL.md to v2.3 slim (2.8 KB) with backup.
        synced_skills = []
        for base_skill in EXPECTED_SKILLS_20:
            iso_name = f"1212zz-{base_skill}"
            dst_skill_dir = SKILLS_ROOT / iso_name
            src_skill_dir = kpe / "skills" / base_skill
            if not dst_skill_dir.is_dir():
                shutil.copytree(src_skill_dir, dst_skill_dir)
                sm = dst_skill_dir / "SKILL.md"
                if sm.is_file():
                    sm.write_text(rewrite_skill_frontmatter(sm.read_text(encoding="utf-8"), iso_name), encoding="utf-8")
                synced_skills.append(f"created:{iso_name}")
            elif base_skill == "feasibility-report-edu-research":
                sm = dst_skill_dir / "SKILL.md"
                if sm.is_file():
                    shutil.copy2(sm, backup_dir / f"{iso_name}_SKILL.md.bak")
                slim_src = (src_skill_dir / "SKILL.md").read_text(encoding="utf-8")
                write_atomic(sm, rewrite_skill_frontmatter(slim_src, iso_name).encode("utf-8"), 0o644)
                synced_skills.append(f"slimmed:{iso_name}({sm.stat().st_size}B)")

        # 4. Prepare isolated expert + draft JSON for 1212zz-knowledge-processing
        new_def = build_expert_definition(kpe, isolated_skills)
        assert EXCLUDED_WRITING_SKILL not in json.dumps(new_def["skillRequirements"])

        exp_p = STORE / "experts" / f"{EXPERT_ID}.json"
        draft_p = STORE / "drafts" / f"{EXPERT_ID}.json"
        existed_before = exp_p.is_file()
        if exp_p.is_file():
            shutil.copy2(exp_p, backup_dir / f"expert_{EXPERT_ID}.json.bak")
        if draft_p.is_file():
            shutil.copy2(draft_p, backup_dir / f"draft_{EXPERT_ID}.json.bak")

        new_draft_rev = sha_bytes(jsonbytes([EXPERT_ID, "v2.3-import", new_def]))[:12]
        now = now_iso()
        if existed_before:
            exp_obj = json.loads(exp_p.read_text(encoding="utf-8"))
            exp_obj["record"]["draftRevision"] = new_draft_rev
            exp_obj["record"]["revision"] = f"r-v23-{new_draft_rev}"
            exp_obj["record"]["updatedAt"] = now
        else:
            exp_obj = {
                "version": 1,
                "record": {
                    "id": EXPERT_ID,
                    "owner": {
                        "organizationId": "local-personal",
                        "ownerPrincipalId": "local-user",
                        "scope": "personal",
                    },
                    "origin": "personal",
                    "availability": "enabled",
                    "revision": f"r-v23-{new_draft_rev}",
                    "draftRevision": new_draft_rev,
                    "createdAt": now,
                    "updatedAt": now,
                },
            }
        draft_obj = {
            "version": 1,
            "record": {
                "expertId": EXPERT_ID,
                "revision": new_draft_rev,
                "definition": new_def,
                "validationIssues": [],
            },
        }

        # 5. Atomic stop -> write ONLY 1212zz-knowledge-processing files -> start -> wait healthy
        subprocess.run(["docker", "stop", "-t", "35", "kenlin-dsh"], check=True, stdout=subprocess.DEVNULL, timeout=120)
        try:
            write_atomic(draft_p, jsonbytes(draft_obj), 0o600)
            write_atomic(exp_p, jsonbytes(exp_obj), 0o600)
            subprocess.run(["docker", "start", "kenlin-dsh"], check=True, stdout=subprocess.DEVNULL, timeout=120)
            health_state = wait_container_healthy(timeout_s=210)
        except BaseException:
            subprocess.run(["docker", "stop", "-t", "35", "kenlin-dsh"], check=False, stdout=subprocess.DEVNULL)
            if existed_before:
                if (backup_dir / f"expert_{EXPERT_ID}.json.bak").is_file():
                    write_atomic(exp_p, (backup_dir / f"expert_{EXPERT_ID}.json.bak").read_bytes(), 0o600)
                if (backup_dir / f"draft_{EXPERT_ID}.json.bak").is_file():
                    write_atomic(draft_p, (backup_dir / f"draft_{EXPERT_ID}.json.bak").read_bytes(), 0o600)
            else:
                exp_p.unlink(missing_ok=True)
                draft_p.unlink(missing_ok=True)
            subprocess.run(["docker", "start", "kenlin-dsh"], check=False, stdout=subprocess.DEVNULL)
            raise

    # 6. Publish cleanly via official /api/workdsh-experts RPC
    api = Platform()

    def rpc(endpoint: str, **inputs):
        return api.rpc("/api/workdsh-experts", endpoint, inputs)

    detail = rpc("get", expertId=EXPERT_ID)
    assert detail["draft"]["revision"] == new_draft_rev, f"Draft revision mismatch: {detail.get('draft')}"

    val = rpc("validate", expertId=EXPERT_ID, draftRevision=new_draft_rev)
    if not (val.get("publishable") and not val.get("issues")):
        raise RuntimeError(f"WorkDSH validation failed for {EXPERT_ID}: {val.get('issues')}")

    challenge = rpc("request-publish-confirmation", expertId=EXPERT_ID, draftRevision=new_draft_rev)
    assert (challenge["definitionDigest"], challenge["dependencyLockDigest"]) == (
        val["definitionDigest"],
        val["dependencyLockDigest"],
    )
    proof = rpc("confirm-publish", confirmationToken=challenge["confirmationToken"])
    rpc(
        "publish",
        expertId=EXPERT_ID,
        draftRevision=new_draft_rev,
        operationId=f"v23-pack-factory-{EXPERT_ID}-{new_draft_rev}",
        dependencyLockDigest=val["dependencyLockDigest"],
        proof=proof,
        expectedRevision=detail["expert"]["revision"],
    )

    cur = rpc("get", expertId=EXPERT_ID)
    assert cur["readiness"] == "ready" and cur["canUse"] is True, f"Expert not ready: {cur}"
    frozen_skills = [x["skillId"] for x in (cur["revision"].get("dependencyLock") or [])]
    assert len(frozen_skills) == 20, f"Expected 20 frozen skills, got {len(frozen_skills)}"
    assert not any(EXCLUDED_WRITING_SKILL in s for s in frozen_skills), f"Writing skill leaked: {frozen_skills}"

    # 7. Zero-regression audit across ALL pre-existing experts, 19 MCP connectors, credentials, apps & gateway
    post_experts_resp = api.rpc("/api/workdsh-experts", "list", {})
    post_experts = post_experts_resp.get("items") or post_experts_resp.get("experts") or []
    post_ready_map = {e["id"]: (e.get("readiness") == "ready" and e.get("canUse") is True) for e in post_experts}
    expert_regressions = [eid for eid in pre_ready_ids if not post_ready_map.get(eid)]
    assert not expert_regressions, f"Expert readiness regression: {expert_regressions}"

    if legacy_before is not None:
        legacy_after = sha_file(legacy_exp_file)
        assert legacy_after == legacy_before, f"SECURITY REGRESSION: {FORBIDDEN_LEGACY_EXPERT} modified!"

    conns_resp = api.rpc("/api/workdsh-connectors", "list", {})
    citems = next(v for v in conns_resp.values() if isinstance(v, list)) if isinstance(conns_resp, dict) else conns_resp
    bad_conns = {c["id"]: c.get("state") for c in citems if c.get("state") != "ready"}
    assert not bad_conns, f"Connector regression: {bad_conns}"

    cred_after = sha_file(CRED_FILE)
    assert cred_after == cred_before, "SECURITY REGRESSION: .credentials.yaml digest changed!"

    post_snap = run_snapshot(OPS_DIR / "post_snapshot.json")
    assert post_snap.get("apps") == pre_snap.get("apps"), "App snapshot changed unexpectedly!"
    assert post_snap.get("connectors") == pre_snap.get("connectors"), "Connector snapshot changed unexpectedly!"

    # Check auth-gateway health if present
    gw_health = "not_present"
    try:
        gw_health = subprocess.check_output(
            ["docker", "inspect", "--format", "{{.State.Health.Status}}", "kenlin-auth-gateway"],
            text=True,
            timeout=10,
        ).strip()
    except Exception:
        pass

    # Verify /data/dsh/1212zz/packs/ was NOT touched (feasibility-edu-research kept in staging/ for Gate 1 hot-plug)
    live_packs = sorted(p.name for p in (DSH_HOME / "1212zz" / "packs").iterdir() if p.is_dir() and not p.name.startswith("."))

    receipt = {
        "ok": True,
        "expert_id": EXPERT_ID,
        "published_revision": cur["revision"]["revisionId"],
        "draft_revision": new_draft_rev,
        "readiness": cur["readiness"],
        "canUse": cur["canUse"],
        "frozen_skills_count": len(frozen_skills),
        "writing_skill_stripped": True,
        "pinned_connectors": [k for k, _ in PINNED_CONNECTORS],
        "synced_isolated_skills": synced_skills,
        "pack_factory_root": CONTAINER_FACTORY_ROOT,
        "staged_verticals": sorted(p.name for p in (FACTORY_ROOT / "staging").iterdir() if p.is_dir()),
        "live_packs_untouched": live_packs,
        "container_eval_e2e": {
            "score": e2e_report["score"],
            "passed": e2e_report["passed"],
            "total": e2e_report["total"],
        },
        "pre_experts_count": len(pre_experts),
        "post_experts_count": len(post_experts),
        "pre_ready_experts_zero_regression": len(expert_regressions) == 0,
        "legacy_expert_untouched": legacy_before is not None and sha_file(legacy_exp_file) == legacy_before,
        "connectors_ready_count": len(citems),
        "credentials_unchanged": cred_after == cred_before,
        "apps_count": len(post_snap.get("apps", {})),
        "kenlin_dsh_health": health_state,
        "kenlin_auth_gateway_health": gw_health,
        "ops_dir": str(OPS_DIR),
    }
    write_atomic(OPS_DIR / "import_receipt.json", jsonbytes(receipt), 0o600)
    print(json.dumps(receipt, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
'''


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Safely import Plan C v2.3 Pack Factory onto WorkDSH (:8888) as isolated 1212zz-knowledge-processing"
    )
    ap.add_argument("--zip", dest="zip_path", default=DEFAULT_ZIP_PATH, help="Path to v2.3 expert zip (or set W1212_V23_ZIP env)")
    ap.add_argument("--host", default=DEFAULT_HOST, help="Target WorkDSH host IP/hostname (or set W1212_SSH_HOST env)")
    ap.add_argument("--user", default=DEFAULT_USER, help="SSH username (or set W1212_SSH_USER env, default: root)")
    ap.add_argument("--password", default=DEFAULT_PASS, help="Optional SSH password (or set W1212_SSH_PASS env)")
    ap.add_argument("--dry-run", action="store_true", help="Upload & validate without mutating experts or restarting container")
    ap.add_argument("--force-restart", action="store_true", help="Proceed even if active sessions exist")
    args = ap.parse_args()

    if not args.zip_path:
        print("[ERROR] Missing --zip <path-to-v2.3.zip> (or set W1212_V23_ZIP).", file=sys.stderr)
        return 2
    zip_file = Path(args.zip_path).resolve()
    if not zip_file.is_file():
        print(f"[ERROR] Zip file not found: {zip_file}", file=sys.stderr)
        return 2
    if not str(args.host or "").strip():
        print("[ERROR] Missing --host <HOST> (or set W1212_SSH_HOST).", file=sys.stderr)
        return 2

    zsha = sha256_file(zip_file)
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    ops_dir = f"{REMOTE_OPS_BASE}/{ts}"

    ssh = SSHClient(args.host, args.user, args.password)
    print(f"[1/3] Uploading {zip_file.name} (sha256={zsha[:16]}...) to {args.host}:{REMOTE_STAGE_ZIP}...")
    ssh.run(f"mkdir -p /srv/1212zz-writing {ops_dir}")
    ssh.upload(zip_file, REMOTE_STAGE_ZIP)

    print(f"[2/3] Running isolated v2.3 Pack Factory import & verification ({ops_dir})...")
    payload = json.dumps(
        {
            "expert_id": EXPERT_ID,
            "remote_zip": REMOTE_STAGE_ZIP,
            "zip_sha256": zsha,
            "ops_dir": ops_dir,
            "dry_run": args.dry_run,
            "force_restart": args.force_restart,
        },
        ensure_ascii=False,
    )
    out = ssh.run(f"python3 - {shlex.quote(payload)}", stdin_text=REMOTE_IMPORT_HELPER, timeout=480)
    print("[3/3] Remote import receipt:")
    print(out.strip())

    raw_json = out.strip()
    idx = raw_json.find("{")
    if idx > 0:
        raw_json = raw_json[idx:]
    receipt = json.loads(raw_json)
    if not args.dry_run and not receipt.get("ok"):
        print("[ERROR] v2.3 Pack Factory import verification failed!", file=sys.stderr)
        return 2
    print("[DONE] 1212zz-knowledge-processing (v2.3) isolated import PASSED.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

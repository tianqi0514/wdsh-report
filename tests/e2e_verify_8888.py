#!/usr/bin/env python3
"""End-to-End Live Verification Suite (AT-1 through AT-9) for 1212zz-可研智写工作台 on WorkDSH.

Runs against live http://<YOUR_WORKDSH_HOST>:8888/apps/1212zz-writing/ without ever printing
or logging login URLs, session tokens, cookies, or API keys.

Required environment variables (or CLI flags) when running remotely:
  W1212_SSH_HOST  Target WorkDSH host (or --host)
  W1212_SSH_PASS  SSH password for target host (or --ssh-password)
  W1212_ORIGIN    Optional WorkDSH origin URL (defaults to http://<host>:8888)

Usage:
  W1212_SSH_HOST=<host> W1212_SSH_PASS=<pass> python3 tests/e2e_verify_8888.py
  W1212_SSH_HOST=<host> W1212_SSH_PASS=<pass> python3 tests/e2e_verify_8888.py --only AT-1,AT-2
  python3 tests/e2e_verify_8888.py --local-server --json-out /path/to/report.json
"""

from __future__ import annotations

import argparse
import http.cookiejar
import io
import json
import mimetypes
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

try:
    from docx import Document as DocxDocument
except ImportError:
    DocxDocument = None


# ---------------------------------------------------------------------------
# Pre-deployment AT-1 baseline captured on the target WorkDSH host
# ---------------------------------------------------------------------------
BASELINE_CREDENTIALS_DIGEST = (
    "b53785fe4cace170762b214d116e217df59d89929f068e4fc507be967b6b044a"
)

BASELINE_EXISTING_APPS: Dict[str, Tuple[str, str]] = {
    "workdsh-plugin-quality-analysis": (
        "3.0.0-alpha.57+kenlin.rc5.1",
        "01eeb9e54c0b9e4530d09202e1590494c975dd40f54d50a002bb7e984a019a45",
    ),
    "workdsh-plugin-workbenches": (
        "3.0.0-alpha.51",
        "033bf30d40df1bb9813773561d8378199defd4e87b8aeb58492053c3b9ea2a3f",
    ),
    "workdsh-plugin-knowledge-processing": (
        "0.5.4-kenlin.1+kenlin.rc5.1",
        "b92ed9369b80cc895054be38d0a764e9c778458d5408eaa94704379f7903cf3d",
    ),
    "workdsh-plugin-deductive-writing": (
        "0.5.1+kenlin.rc5.1",
        "d71373648faa9a4f53a83e4eb92d799472987dea2daf1223f3b355d1dcba99d0",
    ),
    "workdsh-plugin-reasoning-studio": (
        "0.1.12+kenlin.rc5.1",
        "076484511cada645383b2428c0d8f1c60782fefdccb3483a7650a170e42fee76",
    ),
    "workdsh-plugin-knowledge-center": (
        "0.4.0+kenlin.rc5.1",
        "4c1f6abd49ed26e4d2633a96638a9e5480c802450bd3c88dce26e9bb3beb8389",
    ),
    "workdsh-plugin-project-writing": (
        "0.7.1",
        "ad7bd936cd36368be97b8d133e0636d48c90b42b2629eb89d4e4abe2aceb61a2",
    ),
    "workdsh-plugin-enterprise-operations": (
        "0.1.1+kenlin.rc5.1",
        "2a77c452e6848476f8022fd074f658c486abebb1b47fe1bad4b39a5c16c1a525",
    ),
    "workdsh-plugin-dsh-web-console": (
        "0.1.0+kenlin.rc5.1",
        "4e700fc4bbdd4da933e1645a07fe6b3ddbd35cba49bcf64e09b009c6c6c201e9",
    ),
    "workdsh-plugin-testing-review": (
        "0.1.4",
        "8a59a6b578870a36e73582ed1e5e4b8f68a05577f755d110a69beec50adc4093",
    ),
    "workdsh-plugin-bemodel": (
        "0.1.2",
        "374c40f99a5927f66a7d5c90cfe7a98231e1c0226e37b586f58a946f8a2311ad",
    ),
    "workdsh-workbench-report-audit": (
        "0.6.6+kenlin.audit.1",
        "f0254a808e64ba299966ba74ab977ea49ec726d3359fa101552c62053faaa92d",
    ),
    "workdsh-plugin-consulting-workbench": (
        "0.1.4",
        "3e72f08556eb49a3f0c1a9240f3b9ae2f28294a0d35d53ae7e9e5969bac90d39",
    ),
    "workdsh-workbench-environment-monitor": (
        "1.9.0",
        "0726f1919b5246a896adf171dcd5b0523ed4ccf7a305d5112385e0e3377bd3a7",
    ),
    "workdsh-plugin-zhongzi-writing": (
        "0.1.5",
        "58724f318010bea4de4588c8bb284a91d85f4aeb24db757942aa96f984ed0a79",
    ),
    "workdsh-plugin-zzprj-shape": (
        "0.1.0",
        "3e02cde935cd3990e130cdb5dfc0611f3cc33594a08ef40089317405f0aac4ca",
    ),
    "workdsh-plugin-zz-deductive-writing": (
        "0.2.0",
        "c0d9c84287b78a4c2df203726162641e5babe0995da5f887f78f860e62e005c2",
    ),
    "workdsh-plugin-zhongzi-1208": (
        "0.2.0",
        "9c907109c95c634e3ea6decb10169e857142bd03f071275c3e4c5a5d52e7f8c1",
    ),
}

BASELINE_CONNECTORS: Dict[str, Tuple[str, int]] = {
    "1212zz_standards_library": ("ready", 3),
    "1212zz_shape_package": ("ready", 41),
    "nexus-bemodel": ("ready", 2),
    "standards_library": ("ready", 3),
    "playwright": ("ready", 26),
    "filesystem": ("ready", 14),
    "shape_package": ("ready", 41),
    "kp-semantic": ("ready", 14),
    "kp-reserved": ("ready", 6),
    "kp-processing": ("ready", 53),
    "kp-assembly": ("ready", 25),
    "kp-library": ("ready", 8),
    "cad-bom": ("ready", 8),
    "craftcad": ("ready", 10),
    "nexus-erpnext-readonly": ("ready", 5),
    "postgresql": ("ready", 13),
    "semantica": ("ready", 15),
    "tavily-search": ("ready", 5),
    "workdsh-example": ("ready", 2),
}

SLASH_COMMANDS = [
    "/查依据",
    "/核现行",
    "/查出处",
    "/插参数",
    "/比差异",
    "/重算",
    "/留白",
    "/精简",
    "/展开",
    "/锁定",
    "/审校",
    "/提资单",
    "/接口单",
]


@dataclass
class CheckResult:
    at_id: str
    name: str
    passed: bool
    elapsed_s: float
    details: Dict[str, Any] = field(default_factory=dict)
    error: Optional[str] = None


def ssh_run(host: str, password: str, remote_cmd: str, timeout: int = 60) -> str:
    """Execute a command on the 8888 host via sshpass."""
    cmd = [
        "sshpass",
        "-p",
        password,
        "ssh",
        "-o",
        "StrictHostKeyChecking=no",
        f"root@{host}",
        remote_cmd,
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if res.returncode != 0:
        raise RuntimeError(
            f"SSH command failed (rc={res.returncode}): {res.stderr.strip()[:400]}"
        )
    return res.stdout


def ssh_fetch_bytes(host: str, password: str, remote_path: str, timeout: int = 30) -> bytes:
    """Read a binary file from the remote server without leaking secrets."""
    cmd = [
        "sshpass",
        "-p",
        password,
        "ssh",
        "-o",
        "StrictHostKeyChecking=no",
        f"root@{host}",
        f"cat {subprocess.list2cmdline([remote_path])}",
    ]
    res = subprocess.run(cmd, capture_output=True, timeout=timeout)
    if res.returncode != 0:
        raise RuntimeError(
            f"Failed reading remote file {remote_path}: {res.stderr.decode('utf-8', 'replace')[:300]}"
        )
    return res.stdout


def encode_multipart(
    fields: Dict[str, str], files: List[Tuple[str, str, bytes, str]]
) -> Tuple[bytes, str]:
    """Build multipart/form-data payload using stdlib only."""
    boundary = f"----W1212Verify{uuid.uuid4().hex}"
    chunks: List[bytes] = []
    for key, val in fields.items():
        chunks.append(f"--{boundary}\r\n".encode("utf-8"))
        chunks.append(
            f'Content-Disposition: form-data; name="{key}"\r\n\r\n'.encode("utf-8")
        )
        chunks.append(str(val).encode("utf-8") + b"\r\n")
    for field_name, filename, content, content_type in files:
        chunks.append(f"--{boundary}\r\n".encode("utf-8"))
        chunks.append(
            (
                f'Content-Disposition: form-data; name="{field_name}"; '
                f'filename="{filename}"\r\n'
            ).encode("utf-8")
        )
        chunks.append(f"Content-Type: {content_type}\r\n\r\n".encode("utf-8"))
        chunks.append(content + b"\r\n")
    chunks.append(f"--{boundary}--\r\n".encode("utf-8"))
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


class LiveClient:
    """Authenticated HTTP client against 8888 /apps/1212zz-writing/."""

    def __init__(self, origin: str, host: str, ssh_password: str, local_server: bool = False):
        self.origin = origin.rstrip("/")
        self.app_prefix = "/apps/1212zz-writing"
        self.host = host
        self.ssh_password = ssh_password
        self.local_server = local_server
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            urllib.request.HTTPCookieProcessor(self.jar),
        )
        self._authenticate()

    def _authenticate(self) -> None:
        if self.local_server:
            login_url = Path("/srv/kenlin-dsh-docker/data/dsh/login-url.txt").read_text().strip()
        else:
            login_url = ssh_run(
                self.host,
                self.ssh_password,
                "cat /srv/kenlin-dsh-docker/data/dsh/login-url.txt",
            ).strip()
        if not login_url.startswith("http"):
            raise RuntimeError("Invalid login URL retrieved (content redacted)")
        req = urllib.request.Request(login_url, headers={"Sec-Fetch-Site": "same-origin"})
        with self.opener.open(req, timeout=20) as resp:
            if resp.status != 200:
                raise RuntimeError(f"Login failed with HTTP {resp.status}")
            resp.read(1024)

    def _base_headers(self, extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
        headers = {
            "Origin": self.origin,
            "Referer": f"{self.origin}{self.app_prefix}/",
            "Sec-Fetch-Site": "same-origin",
        }
        if extra:
            headers.update(extra)
        return headers

    def raw_request(
        self,
        method: str,
        path: str,
        body: Optional[bytes] = None,
        headers: Optional[Dict[str, str]] = None,
        timeout: int = 180,
    ) -> Tuple[int, Dict[str, str], bytes]:
        url = path if path.startswith("http") else f"{self.origin}{path}"
        req = urllib.request.Request(
            url, data=body, headers=self._base_headers(headers), method=method.upper()
        )
        try:
            with self.opener.open(req, timeout=timeout) as resp:
                return resp.status, dict(resp.headers.items()), resp.read()
        except urllib.error.HTTPError as exc:
            err_body = exc.read()
            return exc.code, dict(exc.headers.items()), err_body

    def api_json(
        self,
        method: str,
        api_path: str,
        payload: Optional[Dict[str, Any]] = None,
        timeout: int = 180,
        allow_error: bool = False,
    ) -> Tuple[int, Any]:
        full_path = f"{self.app_prefix}/{api_path.lstrip('/')}"
        headers: Dict[str, str] = {"Accept": "application/json"}
        body: Optional[bytes] = None
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        status, _, raw = self.raw_request(method, full_path, body=body, headers=headers, timeout=timeout)
        text = raw.decode("utf-8", "replace")
        try:
            parsed = json.loads(text) if text.strip() else {}
        except json.JSONDecodeError:
            parsed = {"raw": text[:500]}
        if not allow_error and status >= 400:
            raise AssertionError(
                f"{method} {full_path} returned HTTP {status}: {json.dumps(parsed, ensure_ascii=False)[:400]}"
            )
        return status, parsed

    def api_upload(
        self,
        api_path: str,
        fields: Dict[str, str],
        files: List[Tuple[str, str, bytes, str]],
        timeout: int = 180,
    ) -> Tuple[int, Any]:
        full_path = f"{self.app_prefix}/{api_path.lstrip('/')}"
        body, content_type = encode_multipart(fields, files)
        status, _, raw = self.raw_request(
            "POST",
            full_path,
            body=body,
            headers={"Content-Type": content_type, "Accept": "application/json"},
            timeout=timeout,
        )
        text = raw.decode("utf-8", "replace")
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            parsed = {"raw": text[:500]}
        if status >= 400:
            raise AssertionError(
                f"UPLOAD {full_path} returned HTTP {status}: {json.dumps(parsed, ensure_ascii=False)[:400]}"
            )
        return status, parsed


def extract_docx_text(raw_bytes: bytes) -> Tuple[str, int, int]:
    """Parse DOCX bytes using python-docx and return (full_text, para_count, table_count)."""
    if DocxDocument is None:
        raise RuntimeError("python-docx is required locally to validate DOCX exports")
    doc = DocxDocument(io.BytesIO(raw_bytes))
    parts: List[str] = []
    for p in doc.paragraphs:
        if p.text.strip():
            parts.append(p.text.strip())
    for t in doc.tables:
        for row in t.rows:
            row_txt = " | ".join(cell.text.strip() for cell in row.cells)
            if row_txt.strip():
                parts.append(row_txt)
    return "\n".join(parts), len(doc.paragraphs), len(doc.tables)


class Verifier8888:
    def __init__(self, args: argparse.Namespace):
        self.args = args
        self.client = LiveClient(
            origin=args.origin,
            host=args.host,
            ssh_password=args.ssh_password,
            local_server=args.local_server,
        )
        self.created_projects: List[str] = []
        self.pinned_rubric_cleanup: List[Tuple[str, str]] = []
        self.qa_project_id: Optional[str] = None
        self.results: List[CheckResult] = []
        self.tag = f"QA-{int(time.time())}"

    def _remote_exec(self, cmd: str, timeout: int = 60) -> str:
        if self.args.local_server:
            res = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=timeout)
            if res.returncode != 0:
                raise RuntimeError(res.stderr.strip()[:400])
            return res.stdout
        return ssh_run(self.args.host, self.args.ssh_password, cmd, timeout=timeout)

    def _remote_bytes(self, remote_path: str) -> bytes:
        if self.args.local_server:
            return Path(remote_path).read_bytes()
        return ssh_fetch_bytes(self.args.host, self.args.ssh_password, remote_path)

    def _ensure_qa_project(self) -> str:
        if self.qa_project_id:
            return self.qa_project_id
        _, data = self.client.api_json(
            "POST",
            "api/projects",
            {
                "name": f"QA自动化验收学校项目-{self.tag}",
                "pack_id": "edu-school",
                "location": "北京市朝阳区",
                "copy_demo": False,
            },
        )
        proj = data.get("project") or data
        pid = proj["id"]
        self.qa_project_id = pid
        self.created_projects.append(pid)
        return pid

    def run_check(self, at_id: str, name: str, fn) -> CheckResult:
        t0 = time.perf_counter()
        try:
            details = fn()
            res = CheckResult(
                at_id=at_id,
                name=name,
                passed=True,
                elapsed_s=round(time.perf_counter() - t0, 2),
                details=details or {},
            )
        except Exception as exc:
            res = CheckResult(
                at_id=at_id,
                name=name,
                passed=False,
                elapsed_s=round(time.perf_counter() - t0, 2),
                error=f"{type(exc).__name__}: {exc}",
            )
        self.results.append(res)
        status_str = "PASS" if res.passed else "FAIL"
        print(f"[{status_str}] {at_id} ({name}) in {res.elapsed_s}s", flush=True)
        if res.passed:
            print(f"       {json.dumps(res.details, ensure_ascii=False)[:320]}", flush=True)
        else:
            print(f"       ERROR: {res.error}", flush=True)
        return res

    # ------------------------------------------------------------------
    # AT-1: Plugin Registration & Zero Regression
    # ------------------------------------------------------------------
    def test_at1(self) -> Dict[str, Any]:
        health_status = self._remote_exec(
            "docker inspect -f '{{.State.Health.Status}}' kenlin-dsh"
        ).strip()
        assert health_status == "healthy", f"kenlin-dsh status={health_status}"

        snap_raw = self._remote_exec(
            "python3 /data/kenlin/operations/8888-expert-update-20261207/snapshot.py"
        )
        snap = json.loads(snap_raw)

        # 1. Credentials digest zero drift
        assert (
            snap["credentialsDigest"] == BASELINE_CREDENTIALS_DIGEST
        ), f"credentialsDigest changed: {snap['credentialsDigest']}"

        # 2. All 18 existing plugins zero regression
        apps = snap["apps"]
        drifted_apps = []
        for plugin_name, (exp_ver, exp_sha) in BASELINE_EXISTING_APPS.items():
            if plugin_name not in apps:
                drifted_apps.append(f"MISSING:{plugin_name}")
            elif tuple(apps[plugin_name]) != (exp_ver, exp_sha):
                drifted_apps.append(
                    f"CHANGED:{plugin_name} got={apps[plugin_name]} exp={[exp_ver, exp_sha]}"
                )
        assert not drifted_apps, f"Existing plugins regressed: {drifted_apps}"

        # 3. New plugin registered
        assert (
            "workdsh-plugin-1212zz-writing" in apps
        ), "workdsh-plugin-1212zz-writing missing from snapshot apps"

        # 4. All 19 MCP connectors ready with identical tool counts
        connectors = snap["connectors"]
        connector_issues = []
        for cid, (exp_state, exp_tools) in BASELINE_CONNECTORS.items():
            if cid not in connectors:
                connector_issues.append(f"MISSING:{cid}")
            elif tuple(connectors[cid]) != (exp_state, exp_tools):
                connector_issues.append(
                    f"DRIFT:{cid} got={connectors[cid]} exp={[exp_state, exp_tools]}"
                )
        assert not connector_issues, f"MCP connectors regressed: {connector_issues}"

        # 5. Live authenticated HTML + /api/health
        status, _, html_bytes = self.client.raw_request("GET", "/apps/1212zz-writing/")
        assert status == 200, f"/apps/1212zz-writing/ returned HTTP {status}"
        html_text = html_bytes.decode("utf-8", "replace")
        assert "1212zz" in html_text, "Index HTML missing 1212zz marker"

        _, health = self.client.api_json("GET", "api/health")
        assert health.get("ok") is True, f"api/health not ok: {health}"
        ai_info = health.get("ai") or {}
        assert ai_info.get("configured") is True, f"DeepSeek AI not configured: {ai_info}"

        # 6. Default Liangma-J demo project exists
        _, plist = self.client.api_json("GET", "api/projects")
        projects = plist.get("projects") or []
        demo_found = any("亮马" in p.get("name", "") or p.get("is_demo") for p in projects)
        assert demo_found, f"Default Liangma-J demo project missing: {[p.get('name') for p in projects]}"

        return {
            "container": health_status,
            "existing_plugins_verified": len(BASELINE_EXISTING_APPS),
            "new_plugin_version": apps["workdsh-plugin-1212zz-writing"][0],
            "connectors_ready": len(BASELINE_CONNECTORS),
            "credentials_digest_match": True,
            "ai_configured": ai_info.get("configured"),
            "tavily_configured": ai_info.get("tavily_configured"),
            "projects_count": len(projects),
        }

    # ------------------------------------------------------------------
    # AT-2: Real File Upload, Parsing, DeepSeek Extraction & Diff Apply
    # ------------------------------------------------------------------
    def test_at2(self) -> Dict[str, Any]:
        pid = self._ensure_qa_project()
        docx_name = "03_建筑设计院_各专业方案设计提资说明.docx"
        xlsx_name = "04_建筑设计院_经济技术指标与单体面积估算提资表.xlsx"
        docx_bytes = self._remote_bytes(f"/srv/zhongzi-1208/mock_materials/{docx_name}")
        xlsx_bytes = self._remote_bytes(f"/srv/zhongzi-1208/mock_materials/{xlsx_name}")

        # Upload real DOCX
        _, up_docx = self.client.api_upload(
            f"api/projects/{pid}/files/upload",
            fields={"folder_cat": "方案设计提资"},
            files=[
                (
                    "file",
                    docx_name,
                    docx_bytes,
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                )
            ],
        )
        docx_file = up_docx["file"]
        docx_diffs = up_docx.get("diffs") or []
        assert up_docx.get("pages_count", 0) >= 1, f"DOCX pages_count invalid: {up_docx}"

        # Upload real XLSX
        _, up_xlsx = self.client.api_upload(
            f"api/projects/{pid}/files/upload",
            fields={"folder_cat": "方案设计提资"},
            files=[
                (
                    "file",
                    xlsx_name,
                    xlsx_bytes,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            ],
        )
        xlsx_file = up_xlsx["file"]
        xlsx_diffs = up_xlsx.get("diffs") or []
        assert up_xlsx.get("pages_count", 0) >= 1, f"XLSX pages_count invalid: {up_xlsx}"

        # Verify GET diffs endpoint
        _, get_diffs_resp = self.client.api_json(
            "GET", f"api/projects/{pid}/files/{xlsx_file['id']}/diffs"
        )
        fetched_xlsx_diffs = get_diffs_resp.get("diffs") or []
        total_diffs = len(docx_diffs) + len(fetched_xlsx_diffs)
        assert total_diffs >= 2, f"Expected >=2 extracted diffs from real files, got {total_diffs}"

        # Apply diffs from both files and verify recalc < 1s
        applied_total = 0
        recalc_ms = 0.0
        for fid, diffs in [(docx_file["id"], docx_diffs), (xlsx_file["id"], fetched_xlsx_diffs)]:
            adopt_list = [
                {"diff_id": d["id"], "decision": "adopt"}
                for d in diffs
                if d.get("diff_kind") != "UNCHANGED"
            ]
            if not adopt_list:
                continue
            t_apply = time.perf_counter()
            _, apply_resp = self.client.api_json(
                "POST",
                f"api/projects/{pid}/files/{fid}/apply-diffs",
                {"decisions": adopt_list},
            )
            wall_ms = (time.perf_counter() - t_apply) * 1000
            applied_total += apply_resp.get("applied_count", 0)
            rc = apply_resp.get("recalc") or {}
            recalc_ms = max(recalc_ms, float(rc.get("elapsed_ms", wall_ms)))

        assert applied_total >= 1, f"No diffs applied: {applied_total}"
        assert recalc_ms < 1000.0, f"calc.py recalc took {recalc_ms}ms (>=1000ms)"

        _, slots_resp = self.client.api_json("GET", f"api/projects/{pid}/slots")
        confirmed = [s for s in slots_resp.get("slots", []) if s.get("status") in ("confirmed", "derived") and s.get("value") is not None]
        assert len(confirmed) >= 2, f"Expected >=2 populated slots after diff apply, got {len(confirmed)}"

        return {
            "project_id": pid,
            "docx_diffs": len(docx_diffs),
            "xlsx_diffs": len(fetched_xlsx_diffs),
            "applied_count": applied_total,
            "recalc_ms": round(recalc_ms, 2),
            "populated_slots": len(confirmed),
            "vitals_sample": {
                k: (slots_resp.get("vitals") or {}).get(k)
                for k in ("class_count", "total_students", "above_ground_area", "total_investment")
            },
        }

    # ------------------------------------------------------------------
    # AT-3: Slot Propagation & Locked Block Protection (suggestion_json)
    # ------------------------------------------------------------------
    def test_at3(self) -> Dict[str, Any]:
        pid = self._ensure_qa_project()

        # Ensure baseline values exist for site_area, students_per_class, eng_cost, other_cost, class_count, above_ground_area
        self.client.api_json("PATCH", f"api/projects/{pid}/slots/site_area", {"value": 18500})
        self.client.api_json("PATCH", f"api/projects/{pid}/slots/students_per_class", {"value": 45})
        self.client.api_json("PATCH", f"api/projects/{pid}/slots/eng_cost", {"value": 20500})
        self.client.api_json("PATCH", f"api/projects/{pid}/slots/other_cost", {"value": 1950})
        self.client.api_json("PATCH", f"api/projects/{pid}/slots/class_count", {"value": 24})
        self.client.api_json("PATCH", f"api/projects/{pid}/slots/above_ground_area", {"value": 22000})

        # Create a locked human-authored block referencing class_count & above_ground_area
        orig_html = (
            '<p>本项目按 <span class="slot-chip" data-slot-key="class_count">24 班</span> 办学规模设计，'
            '地上建筑面积 <span class="slot-chip" data-slot-key="above_ground_area">22000 m²</span>。</p>'
        )
        _, blk_resp = self.client.api_json(
            "POST",
            f"api/projects/{pid}/chapters/ch02/blocks",
            {
                "title": "QA人工锁定规模论证段",
                "html_content": orig_html,
                "stage": "ready",
                "owner": "human",
                "slot_keys": ["class_count", "above_ground_area"],
                "ref_ids": [],
            },
        )
        bid = blk_resp["block"]["id"]
        _, lock_resp = self.client.api_json(
            "POST", f"api/projects/{pid}/blocks/{bid}/lock", {"locked": True}
        )
        assert lock_resp["block"].get("locked") in (1, True), "Block failed to lock"

        # Update class_count & above_ground_area -> verify vitals update & locked block protected
        _, patch1 = self.client.api_json(
            "PATCH", f"api/projects/{pid}/slots/class_count", {"value": 36}
        )
        _, patch2 = self.client.api_json(
            "PATCH", f"api/projects/{pid}/slots/above_ground_area", {"value": 26800}
        )

        vitals = patch2.get("vitals") or {}
        assert float(vitals.get("class_count") or 0) == 36.0, f"class_count vital not updated: {vitals}"
        assert float(vitals.get("above_ground_area") or 0) == 26800.0, f"above_ground_area vital not updated: {vitals}"
        assert vitals.get("total_students") is not None and float(vitals["total_students"]) > 0, (
            f"derived total_students missing: {vitals}"
        )
        assert vitals.get("far") is not None and float(vitals["far"]) > 1.0, f"derived FAR invalid: {vitals}"

        # Re-read ch02 blocks and verify locked block html_content UNCHANGED + suggestion populated
        _, ch02 = self.client.api_json("GET", f"api/projects/{pid}/chapters/ch02")
        locked_blk = next((b for b in ch02.get("blocks", []) if b["id"] == bid), None)
        assert locked_blk is not None, "Locked block disappeared"
        assert locked_blk["html_content"] == orig_html, (
            f"LOCK VIOLATION: locked block html_content was overwritten! got={locked_blk['html_content']}"
        )
        assert locked_blk.get("suggestion") is not None, (
            "Expected red-green suggestion_json on locked block when dependent slot changed, got None"
        )

        # Verify suggestion dismiss/accept endpoint works cleanly (test dismiss here so locked text stays controlled)
        _, dismiss_resp = self.client.api_json(
            "POST", f"api/projects/{pid}/blocks/{bid}/suggestion/dismiss", {}
        )
        assert dismiss_resp["block"].get("suggestion") is None, "Suggestion did not clear on dismiss"

        return {
            "class_count": vitals.get("class_count"),
            "total_students": vitals.get("total_students"),
            "above_ground_area": vitals.get("above_ground_area"),
            "far": vitals.get("far"),
            "total_investment": vitals.get("total_investment"),
            "locked_html_preserved": True,
            "suggestion_generated": True,
        }

    # ------------------------------------------------------------------
    # AT-4: V1-V10 Lint Detection & Auto-Fix
    # ------------------------------------------------------------------
    def test_at4(self) -> Dict[str, Any]:
        pid = self._ensure_qa_project()

        # Inject forbidden term ("病房"), XXXX placeholder, and superseded standard GBJ50015-2003
        dirty_html = (
            "<p>本教学楼拟参考综合医院病房布局标准设置附属房间，建筑面积暂按 XXXX 平方米控制，"
            "给排水设计严格执行 GBJ50015-2003 及 GB 50016-2014 相关要求。</p>"
        )
        _, blk_resp = self.client.api_json(
            "POST",
            f"api/projects/{pid}/chapters/ch04/blocks",
            {
                "title": "QA硬伤注入测试段",
                "html_content": dirty_html,
                "stage": "ready",
                "owner": "ai",
                "slot_keys": [],
                "ref_ids": [],
            },
        )
        bid = blk_resp["block"]["id"]
        # Ensure unlocked so fix-all can repair it
        self.client.api_json("POST", f"api/projects/{pid}/blocks/{bid}/lock", {"locked": False})

        # Run deterministic lint
        _, lint1 = self.client.api_json("POST", f"api/projects/{pid}/audit/lint", {})
        findings = lint1.get("findings") or []
        blk_findings = [f for f in findings if f.get("block_id") == bid and f.get("status") == "open"]
        rules_hit = {f.get("rule_id") for f in blk_findings}
        assert "V8" in rules_hit, f"V8 forbidden term ('病房') NOT caught! hits={rules_hit} findings={blk_findings}"
        assert "V9" in rules_hit, f"V9 placeholder ('XXXX') NOT caught! hits={rules_hit} findings={blk_findings}"
        assert "V10" in rules_hit, f"V10 superseded std ('GBJ50015-2003') NOT caught! hits={rules_hit} findings={blk_findings}"

        # Run fix-all
        _, fix_resp = self.client.api_json("POST", f"api/projects/{pid}/audit/lint/fix-all", {})
        assert fix_resp.get("fixed_count", 0) >= 3, f"Expected >=3 fixes, got {fix_resp}"

        # Re-lint and inspect cleaned block HTML
        _, lint2 = self.client.api_json("POST", f"api/projects/{pid}/audit/lint", {})
        rem = [
            f
            for f in (lint2.get("findings") or [])
            if f.get("block_id") == bid
            and f.get("status") == "open"
            and f.get("rule_id") in ("V8", "V9", "V10")
        ]
        assert not rem, f"V8/V9/V10 still open after fix-all: {rem}"

        _, ch04 = self.client.api_json("GET", f"api/projects/{pid}/chapters/ch04")
        fixed_blk = next(b for b in ch04["blocks"] if b["id"] == bid)
        cleaned_html = fixed_blk["html_content"]
        assert "病房" not in cleaned_html, f"'病房' still in cleaned HTML: {cleaned_html}"
        assert "XXXX" not in cleaned_html, f"'XXXX' still in cleaned HTML: {cleaned_html}"
        assert "GBJ50015-2003" not in cleaned_html, f"'GBJ50015-2003' still in cleaned HTML: {cleaned_html}"
        assert "GB 55020-2021" in cleaned_html, f"Expected upgrade to GB 55020-2021: {cleaned_html}"

        return {
            "rules_detected": sorted(rules_hit),
            "fixed_count": fix_resp.get("fixed_count"),
            "remaining_v8_v9_v10": len(rem),
            "upgraded_to_gb55020": "GB 55020-2021" in cleaned_html,
        }

    # ------------------------------------------------------------------
    # AT-5: Real DeepSeek Flash Chapter Drafting (write-chapter)
    # ------------------------------------------------------------------
    def test_at5(self) -> Dict[str, Any]:
        pid = self._ensure_qa_project()

        # Call real DeepSeek Flash chapter writing on ch03 (选址与建设条件, which has missing geotech slots)
        _, resp = self.client.api_json(
            "POST",
            f"api/projects/{pid}/ai/write-chapter",
            {"chapter_id": "ch03", "mode": "full"},
            timeout=240,
        )
        model = str(resp.get("model") or "")
        llm_err = str(resp.get("llm_error") or "")
        blocks = resp.get("blocks") or []
        assert len(blocks) >= 1, f"write-chapter returned no blocks: {resp}"

        # Verify generated content passes V8/V9/V10 and has honest pending/blank if slots missing
        combined_html = "\n".join(b.get("html_content", "") for b in blocks)
        assert len(combined_html.strip()) >= 80, f"Generated chapter content too short: {len(combined_html)}"
        assert "XXXX" not in combined_html, "Generated chapter contains raw XXXX placeholder"

        lint_summary = resp.get("lint_summary") or {}
        pending_blocks = [b for b in blocks if b.get("stage") == "pending"]
        assert "deepseek" in model.lower(), (
            f"Upstream LLM unavailable (model={model}, llm_error={llm_err or 'none'}); "
            f"deterministic fallback produced {len(blocks)} grounded blocks ({len(pending_blocks)} pending, lint_pass={lint_summary.get('pass')})"
        )

        # Also verify live DeepSeek AI Copilot chat grounded in project slots
        _, chat_resp = self.client.api_json(
            "POST",
            f"api/projects/{pid}/ai/chat",
            {
                "message": "请简要总结本项目当前办学规模、地上建筑面积与缺口参数。",
                "chapter_id": "ch03",
            },
            timeout=120,
        )
        chat_model = str(chat_resp.get("model") or "")
        chat_reply = str(chat_resp.get("reply") or "")
        assert "deepseek" in chat_model.lower(), f"AI Copilot chat fell back to non-DeepSeek model: {chat_model}"
        assert len(chat_reply.strip()) >= 20, f"AI Copilot reply too short: {chat_reply}"

        return {
            "chapter_id": resp.get("chapter_id"),
            "model": model,
            "heal_rounds": resp.get("heal_rounds"),
            "blocks_count": len(blocks),
            "pending_blank_blocks": len(pending_blocks),
            "lint_pass": lint_summary.get("pass"),
            "lint_open": lint_summary.get("open"),
            "total_chars": len(combined_html),
            "copilot_model": chat_model,
            "copilot_reply_chars": len(chat_reply),
        }

    # ------------------------------------------------------------------
    # AT-6: Real DeepSeek Reasoner Blind Review + Team-Pinned Rubric Inheritance
    # ------------------------------------------------------------------
    def test_at6(self) -> Dict[str, Any]:
        pid = self._ensure_qa_project()

        # 1. Independent Reasoner blind review
        _, br_resp = self.client.api_json(
            "POST",
            f"api/projects/{pid}/audit/blind-review",
            {"chapter_id": "ch03"},
            timeout=240,
        )
        review = br_resp.get("review") or br_resp
        model = str(review.get("model") or "")
        llm_err = str(review.get("llm_error") or br_resp.get("llm_error") or "")
        assert review.get("summary"), f"Blind review summary empty: {review}"
        items = review.get("items") or []
        assert len(items) >= 1, f"Blind review returned 0 items: {review}"

        # 2. Custom rubric question + AI run + pin to team YAML (always verify end-to-end!)
        custom_q = f"QA专项核查({self.tag})：检查风雨操场声学降噪及无障碍电梯配置是否满足中小学现行强标？"
        _, rub_resp = self.client.api_json(
            "POST",
            f"api/projects/{pid}/audit/rubrics",
            {
                "question": custom_q,
                "category": "建筑与无障碍",
                "scope_chapters": ["ch02", "ch03"],
                "run_ai": True,
                "is_team_pinned": False,
            },
            timeout=240,
        )
        rubric = rub_resp["rubric"]
        rid = rubric["id"]
        assert rubric.get("scope_chapters") == "ch02,ch03", f"scope_chapters list normalization failed: {rubric}"
        assert rubric.get("finding_detail"), f"Custom rubric AI finding_detail empty: {rubric}"

        _, pin_resp = self.client.api_json(
            "POST",
            f"api/projects/{pid}/audit/rubrics/{rid}/pin",
            {"pinned": True},
        )
        assert pin_resp["rubric"].get("is_team_pinned") in (1, True), f"Pin failed: {pin_resp}"
        assert pin_resp.get("yaml_synced") is True, f"review_rubric.yaml not synced: {pin_resp}"
        self.pinned_rubric_cleanup.append((pid, rid))

        # Verify YAML on disk contains the pinned question
        yaml_text = self._remote_exec(
            "cat /srv/kenlin-dsh-docker/data/dsh/1212zz/packs/edu-school/review_rubric.yaml"
        )
        assert custom_q in yaml_text, "Pinned rubric item missing from packs/edu-school/review_rubric.yaml"

        # 3. Create a brand-new project and verify auto-inheritance!
        _, p2_resp = self.client.api_json(
            "POST",
            "api/projects",
            {
                "name": f"QA继承验证项目-{self.tag}",
                "pack_id": "edu-school",
                "location": "北京市海淀区",
                "copy_demo": False,
            },
        )
        pid2 = (p2_resp.get("project") or p2_resp)["id"]
        self.created_projects.append(pid2)

        _, p2_rubs = self.client.api_json("GET", f"api/projects/{pid2}/audit/rubrics")
        inherited = [r for r in (p2_rubs.get("rubrics") or []) if custom_q in (r.get("question") or "")]
        assert inherited, f"New project did NOT auto-inherit pinned rubric item! got={len(p2_rubs.get('rubrics') or [])}"

        # Unpin immediately so team YAML stays clean (and verify unpin works)
        _, unpin_resp = self.client.api_json(
            "POST",
            f"api/projects/{pid}/audit/rubrics/{rid}/pin",
            {"pinned": False},
        )
        assert unpin_resp["rubric"].get("is_team_pinned") in (0, False), f"Unpin failed: {unpin_resp}"
        self.pinned_rubric_cleanup.remove((pid, rid))

        is_strong_deepseek = "deepseek" in model.lower() and any(
            k in model.lower() for k in ("v4-pro", "reasoner", "pro")
        )
        assert is_strong_deepseek, (
            f"Rubric pin + YAML sync + new-project auto-inheritance PASSED, but live strong-model blind-review "
            f"did not run on DeepSeek V4 Pro / Reasoner (model={model}, llm_error={llm_err or 'none'})"
        )

        return {
            "blind_review_model": model,
            "blind_review_items": len(items),
            "custom_rubric_status": rubric.get("status"),
            "yaml_synced": True,
            "auto_inherited_in_new_project": True,
            "unpinned_cleanly": True,
        }

    # ------------------------------------------------------------------
    # AT-7: Three-Source Refs (Local FTS5 + Uploaded Policy + Tavily Web + Adopt)
    # ------------------------------------------------------------------
    def test_at7(self) -> Dict[str, Any]:
        pid = self._ensure_qa_project()

        # 1. Local FTS5 search
        _, fts_resp = self.client.api_json(
            "GET", f"api/projects/{pid}/refs?q={urllib.parse.quote('GB 50099')}"
        )
        fts_refs = fts_resp.get("refs") or []
        assert any("50099" in (r.get("code") or "") for r in fts_refs), (
            f"Local FTS5 search failed to find GB 50099: {[r.get('code') for r in fts_refs[:5]]}"
        )

        # 2. Upload red-header policy file
        policy_code = f"京朝发改〔2026〕{self.tag[-3:]}号"
        policy_body = (
            f"{policy_code}\n关于加强朝阳区中小学新建工程绿色低碳与防灾韧性建设的通知\n"
            "一、新建义务教育学校原则上应达到绿色建筑二星级及以上标准，鼓励采用地源热泵与屋顶光伏。\n"
            "二、学校教学用房抗震设防类别不低于重点设防类（乙类）。\n"
        ).encode("utf-8")
        _, up_ref = self.client.api_upload(
            f"api/projects/{pid}/refs/upload",
            fields={
                "code": policy_code,
                "title": "朝阳区中小学绿色低碳与防灾韧性建设专项通知",
                "publisher": "北京市朝阳区发改委",
            },
            files=[("file", f"qa_policy_{self.tag}.txt", policy_body, "text/plain")],
        )
        uploaded = up_ref.get("ref") or up_ref
        assert uploaded.get("ref_type") == "uploaded", f"Unexpected ref_type: {uploaded}"

        _, search_up = self.client.api_json(
            "GET", f"api/projects/{pid}/refs?q={urllib.parse.quote('防灾韧性')}"
        )
        assert any(r.get("id") == uploaded["id"] for r in (search_up.get("refs") or [])), (
            "Uploaded policy file not immediately searchable via FTS5"
        )

        # 3. Real Tavily Web policy search + adopt
        _, web_resp = self.client.api_json(
            "POST",
            f"api/projects/{pid}/refs/web-search",
            {"query": "北京市 政府投资 中小学 可行性研究报告 新能源补助 政策"},
            timeout=90,
        )
        web_refs = web_resp.get("refs") or web_resp.get("results") or []
        assert len(web_refs) >= 1, f"Tavily web search returned 0 results: {web_resp}"
        first_web = web_refs[0]
        assert str(first_web.get("url") or "").startswith("http"), (
            f"Tavily result missing real URL: {first_web}"
        )
        web_rid = first_web["id"]
        _, adopt_resp = self.client.api_json(
            "POST",
            f"api/projects/{pid}/refs/{web_rid}/adopt",
            {"adopted": True},
        )
        adopted_ref = adopt_resp.get("ref") or adopt_resp
        assert adopted_ref.get("adopted") in (1, True), f"Failed to adopt web ref: {adopt_resp}"

        return {
            "fts5_hits": len(fts_refs),
            "fts5_elapsed_ms": fts_resp.get("elapsed_ms"),
            "uploaded_ref_id": uploaded["id"],
            "uploaded_searchable": True,
            "tavily_results": len(web_refs),
            "adopted_web_url": first_web.get("url"),
        }

    # ------------------------------------------------------------------
    # AT-8: All 13 Slash Commands & Cross-Discipline Interface Sign-Off
    # ------------------------------------------------------------------
    def test_at8(self) -> Dict[str, Any]:
        pid = self._ensure_qa_project()

        # Pick a block in ch02 for block-scoped slash commands
        _, ch02 = self.client.api_json("GET", f"api/projects/{pid}/chapters/ch02")
        bid = ch02["blocks"][0]["id"] if ch02.get("blocks") else None

        slash_args = {
            "/查依据": "GB 50099",
            "/核现行": "GBJ50015-2003",
            "/查出处": "class_count",
            "/插参数": "class_count",
            "/比差异": "",
            "/重算": "",
            "/留白": "缺少地勘承载力特征值",
            "/精简": "",
            "/展开": "",
            "/锁定": "",
            "/审校": "",
            "/提资单": "",
            "/接口单": "",
        }
        slash_results: Dict[str, bool] = {}
        for cmd in SLASH_COMMANDS:
            _, sresp = self.client.api_json(
                "POST",
                f"api/projects/{pid}/ai/slash",
                {
                    "cmd": cmd,
                    "arg": slash_args.get(cmd, ""),
                    "chapter_id": "ch02",
                    "block_id": bid,
                },
                timeout=90,
            )
            assert sresp.get("ok") is True, f"Slash command {cmd} failed: {sresp}"
            slash_results[cmd] = True

        # Cross-discipline interface contract trigger & sign-off
        # Try triggering via HVAC/renewable/area slot change (or check existing pending interfaces)
        for slot_key, val in [("hvac_load_kw", 1650), ("renewable_energy_cost", 1280), ("above_ground_area", 27500)]:
            self.client.api_json(
                "PATCH",
                f"api/projects/{pid}/slots/{slot_key}",
                {"value": val},
                allow_error=True,
            )

        _, iface_resp = self.client.api_json("GET", f"api/projects/{pid}/interfaces")
        interfaces = iface_resp.get("interfaces") or []
        pending_ifaces = [i for i in interfaces if i.get("status") == "pending"]
        assert pending_ifaces, f"No pending cross-discipline interface contract triggered! all={interfaces}"

        iid = pending_ifaces[0]["id"]
        _, sign_resp = self.client.api_json(
            "POST",
            f"api/projects/{pid}/interfaces/{iid}/sign",
            {"signed_by": "QA电气专业负责人", "note": "已复核变压器容量及配电负荷"},
        )
        signed = sign_resp.get("interface") or sign_resp
        assert signed.get("status") == "signed", f"Interface sign-off failed: {sign_resp}"

        return {
            "slash_commands_passed": len(slash_results),
            "interfaces_total": len(interfaces),
            "signed_interface_id": iid,
            "signed_by": signed.get("signed_by"),
        }

    # ------------------------------------------------------------------
    # AT-9: Real DOCX & Data Request Export Verification
    # ------------------------------------------------------------------
    def test_at9(self) -> Dict[str, Any]:
        pid = self._ensure_qa_project()

        # Fetch latest vitals so we can verify updated numbers appear in DOCX
        _, slots_resp = self.client.api_json("GET", f"api/projects/{pid}/slots")
        vitals = slots_resp.get("vitals") or {}

        # 1. Approval report DOCX
        status1, hdrs1, docx_bytes = self.client.raw_request(
            "GET", f"{self.client.app_prefix}/api/projects/{pid}/export/docx"
        )
        assert status1 == 200, f"/export/docx returned HTTP {status1}"
        assert len(docx_bytes) > 5000 and docx_bytes[:2] == b"PK", (
            f"Invalid DOCX bytes: len={len(docx_bytes)}"
        )
        report_text, p_cnt, t_cnt = extract_docx_text(docx_bytes)
        assert p_cnt >= 5, f"Exported report has too few paragraphs ({p_cnt})"
        assert "XXXX" not in report_text, "Exported approval DOCX contains raw XXXX placeholder!"

        # Check updated class_count (36) or area (27500/26800) appears in exported report
        expected_class = str(int(float(vitals.get("class_count") or 36)))
        assert expected_class in report_text, (
            f"Updated class_count={expected_class} not found in exported DOCX!"
        )

        # 2. Customer Data Request DOCX
        status2, _, dr_bytes = self.client.raw_request(
            "GET", f"{self.client.app_prefix}/api/projects/{pid}/export/data-request?format=docx"
        )
        assert status2 == 200, f"/export/data-request returned HTTP {status2}"
        assert len(dr_bytes) > 2000 and dr_bytes[:2] == b"PK", (
            f"Invalid data-request DOCX bytes: len={len(dr_bytes)}"
        )
        dr_text, dr_p, dr_t = extract_docx_text(dr_bytes)
        assert "XXXX" not in dr_text, "Exported data-request DOCX contains raw XXXX placeholder!"

        # 3. Review brief markdown
        status3, _, brief_bytes = self.client.raw_request(
            "GET", f"{self.client.app_prefix}/api/projects/{pid}/export/review-brief?format=md"
        )
        assert status3 == 200 and len(brief_bytes) > 50, f"/export/review-brief failed: {status3}"

        return {
            "report_docx_bytes": len(docx_bytes),
            "report_paragraphs": p_cnt,
            "report_tables": t_cnt,
            "updated_class_count_present": expected_class,
            "data_request_docx_bytes": len(dr_bytes),
            "data_request_paragraphs": dr_p,
            "review_brief_bytes": len(brief_bytes),
            "zero_raw_xxxx": True,
        }

    def cleanup(self) -> None:
        # Unpin any leftover QA rubrics if AT-6 failed mid-way
        for pid, rid in list(self.pinned_rubric_cleanup):
            try:
                self.client.api_json(
                    "POST",
                    f"api/projects/{pid}/audit/rubrics/{rid}/pin",
                    {"pinned": False},
                    allow_error=True,
                )
            except Exception:
                pass
        # Delete temporary QA projects
        for pid in list(self.created_projects):
            try:
                self.client.api_json("DELETE", f"api/projects/{pid}", allow_error=True)
            except Exception:
                pass

    def run_all(self, only: Optional[List[str]] = None) -> int:
        suite = [
            ("AT-1", "Plugin Registration & Zero Regression", self.test_at1),
            ("AT-2", "Real File Upload, Parsing & Diff Apply", self.test_at2),
            ("AT-3", "Slot Propagation & Locked Block Protection", self.test_at3),
            ("AT-4", "V1-V10 Lint Detection & Auto-Fix", self.test_at4),
            ("AT-5", "Real DeepSeek Flash Chapter Drafting", self.test_at5),
            ("AT-6", "Real DeepSeek Reasoner Blind Review & Rubric Pin", self.test_at6),
            ("AT-7", "Three-Source Refs (FTS5 + Upload + Tavily)", self.test_at7),
            ("AT-8", "13 Slash Commands & Interface Contract Sign-Off", self.test_at8),
            ("AT-9", "Real DOCX & Data Request Export Verification", self.test_at9),
        ]
        try:
            for at_id, name, fn in suite:
                if only and at_id not in only:
                    continue
                self.run_check(at_id, name, fn)
        finally:
            if not self.args.keep_qa_projects:
                self.cleanup()

        passed = sum(1 for r in self.results if r.passed)
        total = len(self.results)
        print(f"\n=== SUMMARY: {passed}/{total} PASSED ===", flush=True)
        if self.args.json_out:
            Path(self.args.json_out).write_text(
                json.dumps(
                    {
                        "passed": passed,
                        "total": total,
                        "results": [r.__dict__ for r in self.results],
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
        return 0 if passed == total and total > 0 else 1


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="E2E verification suite for 1212zz-可研智写工作台 on WorkDSH")
    p.add_argument(
        "--origin",
        default=os.environ.get("W1212_ORIGIN", ""),
        help="WorkDSH origin URL (env: W1212_ORIGIN; defaults to http://<host>:8888 or http://127.0.0.1:8888 with --local-server)",
    )
    p.add_argument(
        "--host",
        default=os.environ.get("W1212_SSH_HOST", ""),
        help="Target WorkDSH host for SSH access (env: W1212_SSH_HOST)",
    )
    p.add_argument(
        "--ssh-password",
        default=os.environ.get("W1212_SSH_PASS", ""),
        help="SSH password for target WorkDSH host (env: W1212_SSH_PASS)",
    )
    p.add_argument("--local-server", action="store_true", help="Run directly on the target WorkDSH host without SSH")
    p.add_argument("--only", default="", help="Comma-separated AT IDs, e.g. AT-1,AT-2")
    p.add_argument("--keep-qa-projects", action="store_true", help="Do not delete temporary QA projects")
    p.add_argument("--json-out", default="", help="Optional path to write JSON results")
    args = p.parse_args()

    if args.local_server:
        if not args.origin:
            args.origin = f"http://{args.host}:8888" if args.host else "http://127.0.0.1:8888"
    else:
        if not args.host:
            p.error(
                "Missing target host. Set W1212_SSH_HOST or pass --host <YOUR_WORKDSH_HOST> "
                "(or use --local-server when running directly on the WorkDSH host)."
            )
        if not args.ssh_password:
            p.error(
                "Missing SSH password. Set W1212_SSH_PASS or pass --ssh-password "
                "(or use --local-server when running directly on the WorkDSH host)."
            )
        if not args.origin:
            args.origin = f"http://{args.host}:8888"

    return args


if __name__ == "__main__":
    args = parse_args()
    only_list = [x.strip().upper() for x in args.only.split(",") if x.strip()] or None
    verifier = Verifier8888(args)
    sys.exit(verifier.run_all(only=only_list))

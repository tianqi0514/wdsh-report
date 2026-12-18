"""Unit & static verification tests for v1.1.0 WO-4: Word approval skeleton (staff roster + Ch11-13) & 0-Emoji UI."""
from __future__ import annotations

import io
import json
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

import docx

from backend import exporter
from backend.db import WorkbenchConfig, WorkbenchDB

REPO_ROOT = Path(__file__).resolve().parent.parent
FRONTEND_DIR = REPO_ROOT / "frontend"
PLUGIN_DIR = REPO_ROOT / "plugin"

# Comprehensive Unicode emoji range (pictographs, emoticons, transport, supplemental, dingbat emoji)
_UI_EMOJI_RE = re.compile(
    "["
    "\U0001F300-\U0001F5FF"
    "\U0001F600-\U0001F64F"
    "\U0001F680-\U0001F6FF"
    "\U0001F700-\U0001F77F"
    "\U0001F780-\U0001F7FF"
    "\U0001F800-\U0001F8FF"
    "\U0001F900-\U0001F9FF"
    "\U0001FA00-\U0001FAFF"
    "\u2600-\u2604"
    "\u2614-\u2615"
    "\u2648-\u2653"
    "\u267F"
    "\u2693"
    "\u26A1"
    "\u26AA-\u26AB"
    "\u26BD-\u26BE"
    "\u26C4-\u26C5"
    "\u26CE"
    "\u26D4"
    "\u26EA"
    "\u26F2-\u26F3"
    "\u26F5"
    "\u26FA"
    "\u26FD"
    "\u2705"
    "\u270A-\u270B"
    "\u2728"
    "\u274C"
    "\u274E"
    "\u2753-\u2755"
    "\u2757"
    "\u2795-\u2797"
    "\u27B0"
    "\u27BF"
    "\u231A-\u231B"
    "\u23E9-\u23F3"
    "\u23F8-\u23FA"
    "]"
)

_CDN_RE = re.compile(
    r"https?://(?:cdn\.jsdelivr\.net|unpkg\.com|cdnjs\.cloudflare\.com|fonts\.googleapis\.com|fonts\.gstatic\.com)",
    re.IGNORECASE,
)

_HYGIENE_LEAK_RE = re.compile(
    r"(/Users/[A-Za-z0-9._-]+/|/home/[A-Za-z0-9._-]+/|C:\\\\Users\\\\|sk-[A-Za-z0-9]{20,})",
)


def _extract_docx_text_and_tables(docx_bytes: bytes):
    doc = docx.Document(io.BytesIO(docx_bytes))
    paras = [p.text.strip() for p in doc.paragraphs if p.text.strip()]
    tables = []
    for tbl in doc.tables:
        rows = [[c.text.strip() for c in r.cells] for r in tbl.rows]
        tables.append(rows)
    return paras, tables


class TestV110WordExport(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmpdir.name) / "data"
        self.cfg = WorkbenchConfig(
            host="127.0.0.1",
            port=0,
            data_dir=self.data_dir,
            projects_dir=self.data_dir / "projects",
            packs_dir=REPO_ROOT / "packs",
            mock_dir=REPO_ROOT / "mock",
            static_dir=FRONTEND_DIR,
            credentials_path=self.data_dir / "credentials.json",
            experts_dir=self.data_dir / "experts",
            skills_dir=self.data_dir / "skills",
        )
        self.cfg.ensure_dirs()
        self.db = WorkbenchDB(self.cfg)
        self.db.seed_demo_project("demo-edu", is_demo=True)

    def tearDown(self) -> None:
        self._tmpdir.cleanup()

    def test_docx_includes_staff_roster_and_chapters_11_to_13(self) -> None:
        roster = [
            {"role": "公司领导", "name": "张明华", "title": "正高级工程师", "cert_no": "咨登20210011"},
            {"role": "项目负责人", "name": "李静雅", "title": "高级工程师", "cert_no": "咨登20220088"},
            {"role": "主要编制人员", "name": "王志远", "title": "工程师", "cert_no": "咨登20240166"},
        ]
        # Persist staff_roster inside export_settings_json
        with self.db._connect(self.db.config.meta_db_path) as conn:
            row = conn.execute(
                "SELECT export_settings_json FROM projects WHERE id = ?",
                ("demo-edu",),
            ).fetchone()
            cur = json.loads(row["export_settings_json"]) if (row and row["export_settings_json"]) else {}
            cur["author_org"] = "示例工程咨询研究院"
            cur["staff_roster"] = roster
            conn.execute(
                "UPDATE projects SET export_settings_json = ? WHERE id = ?",
                (json.dumps(cur, ensure_ascii=False), "demo-edu"),
            )

        filename, docx_bytes = exporter.build_report_docx(self.db, "demo-edu", export_mode="clean")
        self.assertTrue(filename.endswith(".docx"))
        self.assertGreater(len(docx_bytes), 10000)

        paras, tables = _extract_docx_text_and_tables(docx_bytes)
        full_text = "\n".join(paras)
        all_table_text = "\n".join(
            " | ".join(cell for cell in row)
            for tbl in tables
            for row in tbl
        )

        # 1. Staff roster sign-off page
        self.assertIn("编 制 人 员 名 单", full_text)
        roster_tbl = next(
            (t for t in tables if t and t[0][:4] == ["职责分工", "姓名", "职称", "执业资格证书号"]),
            None,
        )
        self.assertIsNotNone(roster_tbl, "Staff roster table with standard 4 headers must be present")
        assert roster_tbl is not None
        self.assertEqual(len(roster_tbl), 1 + len(roster))
        self.assertIn("张明华", all_table_text)
        self.assertIn("咨登20220088", all_table_text)

        # 2. Chapter 11: 附表 (Investment summary + edu-school 3 norm tables)
        self.assertIn("第11章 附表", full_text)
        self.assertIn("11.1 投资估算汇总表", full_text)
        self.assertIn("教学及辅助用房定额测算表", full_text)
        self.assertIn("北京市固定资产投资项目招标方案核准表", full_text)
        self.assertIn("工程建设其他费用取费标准明细表", full_text)

        # 3. Chapter 12: 附图 (附图清册)
        self.assertIn("第12章 附图", full_text)
        self.assertIn("附图清册", full_text)
        self.assertIn("总平面布置图", all_table_text)
        self.assertIn("主要建筑立面图", all_table_text)

        # 4. Chapter 13: 附件 (附件目录清册 matching db.list_files)
        self.assertIn("第13章 附件", full_text)
        self.assertIn("附件目录清册", full_text)
        att_tbl = next(
            (t for t in tables if t and t[0][:4] == ["序号", "附件名称", "资料类别", "页数 / 状态"]),
            None,
        )
        self.assertIsNotNone(att_tbl, "Chapter 13 attachment directory table must be present")
        files = self.db.list_files("demo-edu")
        if files:
            self.assertIn(files[0]["filename"], all_table_text)

    def test_docx_skips_staff_roster_when_empty(self) -> None:
        _fname, docx_bytes = exporter.build_report_docx(self.db, "demo-edu", export_mode="clean")
        paras, _tables = _extract_docx_text_and_tables(docx_bytes)
        full_text = "\n".join(paras)
        self.assertNotIn("编 制 人 员 名 单", full_text)
        # Chapters 11-13 still present
        self.assertIn("第11章 附表", full_text)
        self.assertIn("第12章 附图", full_text)
        self.assertIn("第13章 附件", full_text)

    def test_non_school_pack_exports_chapters_11_to_13_gracefully(self) -> None:
        proj = self.db.create_project(name="某综合医院新建工程", location="北京市", pack_id="hospital")
        pid = proj["id"]
        _fname, docx_bytes = exporter.build_report_docx(self.db, pid, export_mode="clean")
        paras, _tables = _extract_docx_text_and_tables(docx_bytes)
        full_text = "\n".join(paras)
        self.assertIn("第11章 附表", full_text)
        self.assertIn("第12章 附图", full_text)
        self.assertIn("第13章 附件", full_text)


class TestV110FrontendAndPluginStatic(unittest.TestCase):
    def test_plugin_version_bumped_to_1_1_1(self) -> None:
        pkg = json.loads((PLUGIN_DIR / "package.json").read_text(encoding="utf-8"))
        ver_tuple = tuple(int(x) for x in pkg["version"].split(".")[:3])
        self.assertGreaterEqual(ver_tuple, (1, 1, 1))
        browser_js = (PLUGIN_DIR / "dist" / "client.browser.js").read_text(encoding="utf-8")
        self.assertIn(f"'data-workbench-version': '{pkg['version']}'", browser_js)

    def test_zero_ui_emoji_hits(self) -> None:
        targets = [
            FRONTEND_DIR / "index.html",
            FRONTEND_DIR / "assets" / "app.js",
            FRONTEND_DIR / "assets" / "app.css",
        ]
        hits = []
        for path in targets:
            text = path.read_text(encoding="utf-8")
            for idx, line in enumerate(text.splitlines(), start=1):
                found = _UI_EMOJI_RE.findall(line)
                if found:
                    hits.append(f"{path.name}:{idx}: {found}")
        self.assertEqual(len(hits), 0, f"UI_EMOJI_HITS must be 0, found: {hits[:10]}")

    def test_node_syntax_check(self) -> None:
        for js_path in (
            FRONTEND_DIR / "assets" / "app.js",
            PLUGIN_DIR / "dist" / "client.browser.js",
        ):
            res = subprocess.run(
                ["node", "--check", str(js_path)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res.returncode, 0, f"node --check failed for {js_path}: {res.stderr}")

    def test_css_brace_balance_undefined_vars_and_min_font_size(self) -> None:
        css_text = (FRONTEND_DIR / "assets" / "app.css").read_text(encoding="utf-8")
        # Strip CSS comments before checking braces and vars
        stripped = re.sub(r"/\*[\s\S]*?\*/", "", css_text)
        self.assertEqual(stripped.count("{"), stripped.count("}"), "CSS braces must be balanced")

        defined_vars = set(re.findall(r"(--[a-zA-Z0-9_-]+)\s*:", stripped))
        used_vars = set(re.findall(r"var\(\s*(--[a-zA-Z0-9_-]+)", stripped))
        undefined_vars = sorted(used_vars - defined_vars)
        self.assertEqual(undefined_vars, [], f"Undefined CSS variables found: {undefined_vars}")

        # Font-size >= 11.5px across CSS, HTML, JS
        small_fonts = []
        for path in (
            FRONTEND_DIR / "assets" / "app.css",
            FRONTEND_DIR / "index.html",
            FRONTEND_DIR / "assets" / "app.js",
        ):
            txt = path.read_text(encoding="utf-8")
            for m in re.finditer(r"font-size\s*:\s*([0-9]+(?:\.[0-9]+)?)px", txt, flags=re.IGNORECASE):
                val = float(m.group(1))
                if val < 11.5:
                    small_fonts.append((path.name, val))
        self.assertEqual(small_fonts, [], f"Found font-size < 11.5px: {small_fonts[:10]}")

    def test_zero_external_cdn_and_zero_hygiene_leaks(self) -> None:
        files_to_scan = [
            REPO_ROOT / "backend" / "exporter.py",
            FRONTEND_DIR / "index.html",
            FRONTEND_DIR / "assets" / "app.js",
            FRONTEND_DIR / "assets" / "app.css",
            PLUGIN_DIR / "package.json",
            PLUGIN_DIR / "dist" / "client.browser.js",
        ]
        cdn_hits = []
        leak_hits = []
        for path in files_to_scan:
            text = path.read_text(encoding="utf-8")
            if _CDN_RE.search(text):
                cdn_hits.append(path.name)
            if _HYGIENE_LEAK_RE.search(text):
                leak_hits.append(path.name)
        self.assertEqual(cdn_hits, [], f"External CDN URLs found in: {cdn_hits}")
        self.assertEqual(leak_hits, [], f"HYGIENE_LEAKS found in: {leak_hits}")

    def test_v110_ui_features_wired(self) -> None:
        html_txt = (FRONTEND_DIR / "index.html").read_text(encoding="utf-8")
        js_txt = (FRONTEND_DIR / "assets" / "app.js").read_text(encoding="utf-8")

        # 1. Dual-mode toggles in new project modal
        self.assertIn("new-proj-construction-mode", js_txt)
        self.assertIn("new-proj-funding-mode", js_txt)
        self.assertIn("construction_mode", js_txt)
        self.assertIn("funding_mode", js_txt)

        # 2. Staff roster editor in export settings modal
        self.assertIn("exp-staff-roster-tbody", js_txt)
        self.assertIn("staff_roster", js_txt)

        # 3. Precedent Vault (PageIndex) bar in progress view
        self.assertIn("precedent-control-bar", html_txt)
        self.assertIn("api/precedents", js_txt)
        self.assertIn("precedent-binding", js_txt)
        self.assertIn("api/precedents/import-docx", js_txt)

        # 4. Defended challenges capsule on block cards
        self.assertIn("defended_challenges", js_txt)
        self.assertIn("openDefendedChallengesModal", js_txt)
        self.assertIn("退审质疑", js_txt)


if __name__ == "__main__":
    unittest.main()

"""Unit & integration tests for v1.2.0: verbatim design-institute ingest, conflict detection, and media asset library."""
from __future__ import annotations

import base64
import io
import json
import sqlite3
import tempfile
import unittest
import zipfile
from pathlib import Path

from docx import Document
from docx.shared import Inches
from PIL import Image

from backend import db as db_mod
from backend import exporter, verbatim_ingest
from backend.config import WorkbenchConfig
from backend.server import WorkbenchApp


def _make_png_bytes(width: int = 480, height: int = 320, color: tuple = (41, 70, 84)) -> bytes:
    import os
    im = Image.frombytes("RGB", (width, height), os.urandom(width * height * 3))
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def _make_sample_design_docx() -> bytes:
    doc = Document()
    doc.add_heading("5.2.3 建筑设计说明", level=2)
    doc.add_paragraph("本项目总建筑面积为 48,000 m²，地上 34,500 m²，地下 13,500 m²，办学规模 54 班。")
    doc.add_paragraph("引用旧版规范 GB 50016-2014 需升级复核。")
    doc.add_paragraph("表5-3 室内装修材料表")
    t1 = doc.add_table(rows=3, cols=3)
    t1.cell(0, 0).text = "房间名称"
    t1.cell(0, 1).text = "楼地面"
    t1.cell(0, 2).text = "墙面"
    t1.cell(1, 0).text = "普通教室"
    t1.cell(1, 1).text = "防滑地砖"
    t1.cell(1, 2).text = "无机涂料"
    t1.cell(2, 0).merge(t1.cell(2, 1)).text = "合计说明（含合并单元格）"
    t1.cell(2, 2).text = "A级材料"

    png = _make_png_bytes()
    p_img = doc.add_paragraph()
    p_img.add_run().add_picture(io.BytesIO(png), width=Inches(3.2))
    doc.add_paragraph("图5-1 总平面布置示意图")

    doc.add_heading("5.2.7 初步能源系统设计方案", level=2)
    doc.add_paragraph("岩土热响应试验报告尚未取得，地层导热系数暂待补。")
    doc.add_paragraph("表6 地源热泵机房配电量估算表")
    tb_a = doc.add_table(rows=2, cols=3)
    tb_a.cell(0, 0).text = "设备名称"
    tb_a.cell(0, 1).text = "配置"
    tb_a.cell(0, 2).text = "合计(kW)"
    tb_a.cell(1, 0).text = "冬季地源热泵主机"
    tb_a.cell(1, 1).text = "192×2 kW + 辅机"
    tb_a.cell(1, 2).text = "502 kW"

    doc.add_paragraph("表6 地源热泵机房配电量估算表")
    tb_b = doc.add_table(rows=2, cols=3)
    tb_b.cell(0, 0).text = "设备名称"
    tb_b.cell(0, 1).text = "配置"
    tb_b.cell(0, 2).text = "合计(kW)"
    tb_b.cell(1, 0).text = "冬季地源热泵主机"
    tb_b.cell(1, 1).text = "126×2 kW + 辅机"
    tb_b.cell(1, 2).text = "414 kW"

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


class TestV120VerbatimAndMedia(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmp.name)
        root_dir = Path(__file__).resolve().parent.parent
        self.cfg = WorkbenchConfig(
            host="127.0.0.1",
            port=0,
            data_dir=self.tmp_path / "data",
            projects_dir=self.tmp_path / "data" / "projects",
            packs_dir=root_dir / "packs",
            mock_dir=self.tmp_path / "mock",
            static_dir=root_dir / "frontend",
            credentials_path=self.tmp_path / "creds.yaml",
            experts_dir=self.tmp_path / "experts",
            skills_dir=self.tmp_path / "skills",
        )
        self.app = WorkbenchApp(self.cfg)
        self.proj = self.app.db.create_project("v120测试学校", pack_id="edu-school")
        self.pid = self.proj["id"]
        self.app.db.upsert_slot(self.pid, "total_area", value=48000, status="confirmed")
        self.app.db.upsert_slot(self.pid, "class_count", value=54, status="confirmed")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_extract_bundle_preserves_merges_conflicts_gaps_and_images(self) -> None:
        raw = _make_sample_design_docx()
        bundle = verbatim_ingest.extract_docx_verbatim_bundle(raw, filename="test_spec.docx")
        self.assertGreaterEqual(len(bundle["sections"]), 2)
        self.assertEqual(bundle["total_tables"], 3)
        self.assertEqual(bundle["total_images"], 1)
        self.assertEqual(bundle["images"][0]["fig_no"], "图5-1")
        self.assertIn("总平面", bundle["images"][0]["caption"])
        # Must preserve colspan="2"
        all_html = "\n".join(s["html_content"] for s in bundle["sections"])
        self.assertIn('colspan="2"', all_html)
        # Must detect 502 vs 414 kW table conflict WITHOUT silently discarding either table
        self.assertEqual(len(bundle["table_conflicts"]), 1)
        self.assertIn("502 kW", all_html)
        self.assertIn("414 kW", all_html)
        self.assertIn("table-conflict-banner", all_html)
        # Must detect missing thermal response test & superseded GB 50016-2014
        self.assertTrue(any(g["gap_type"] == "岩土热响应试验" for g in bundle["missing_gaps"]))
        self.assertTrue(any(s["old_std"] == "GB 50016-2014" for s in bundle["superseded_standards"]))

    def test_db_schema_v3_and_sanitize_preserves_figure(self) -> None:
        db_path = self.app.db.project_db_path(self.pid)
        conn = sqlite3.connect(str(db_path))
        try:
            ver = int(conn.execute("PRAGMA user_version").fetchone()[0])
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            blk_cols = {r[1] for r in conn.execute("PRAGMA table_info(document_blocks)").fetchall()}
        finally:
            conn.close()
        self.assertEqual(ver, 3)
        self.assertIn("media_assets", tables)
        self.assertIn("source_kind", blk_cols)
        self.assertIn("source_file_id", blk_cols)

        html = '<figure class="report-figure" data-asset-id="img_abc"><img src="/apps/1212zz-writing/api/projects/p/media/img_abc/raw" alt="图5-1" /><figcaption>图5-1 总平面图</figcaption></figure>'
        cleaned = db_mod.sanitize_block_html(html)
        self.assertIn("<figure", cleaned)
        self.assertIn("<figcaption>图5-1 总平面图</figcaption>", cleaned)
        self.assertIn('src="/apps/1212zz-writing/api/projects/p/media/img_abc/raw"', cleaned)

        evil = '<figure><img src="javascript:alert(1)" onerror="alert(2)" /><figcaption>x</figcaption></figure>'
        self.assertNotIn("javascript:", db_mod.sanitize_block_html(evil))
        self.assertNotIn("onerror", db_mod.sanitize_block_html(evil))

    def test_upload_verbatim_api_media_crud_and_docx_embed(self) -> None:
        raw = _make_sample_design_docx()
        b64 = base64.b64encode(raw).decode("ascii")
        st, _ct, body, _hdr = self.app.handle_api(
            "POST",
            f"/api/projects/{self.pid}/files/upload-verbatim",
            {},
            {"content-type": "application/json"},
            json.dumps({"filename": "02A_设计说明.docx", "content_base64": b64}).encode("utf-8"),
        )
        self.assertEqual(st, 201)
        data = json.loads(body)
        self.assertEqual(data["sections_assembled"], 2)
        self.assertEqual(data["total_tables"], 3)
        self.assertEqual(data["total_images"], 1)
        self.assertEqual(len(data["table_conflicts"]), 1)

        # Verify ch05 blocks have source_kind='input', live slot-chips, and conflict pending stage
        ch05_blks = self.app.db.get_chapter_blocks(self.pid, "ch05")
        verb_blks = [b for b in ch05_blks if b.get("source_kind") == "input"]
        self.assertEqual(len(verb_blks), 2)
        arch_blk = next(b for b in verb_blks if "建筑设计" in b["title"])
        self.assertIn("slot-chip", arch_blk["html_content"])
        self.assertIn("data-asset-id=", arch_blk["html_content"])
        energy_blk = next(b for b in verb_blks if "能源" in b["title"])
        self.assertEqual(energy_blk["stage"], "pending")
        self.assertEqual((energy_blk.get("blank_meta") or {}).get("kind"), "table_conflict")

        # Verify GET /media & /media/{id}/raw
        st_m, _ct_m, body_m, _ = self.app.handle_api("GET", f"/api/projects/{self.pid}/media", {}, {}, b"")
        self.assertEqual(st_m, 200)
        assets = json.loads(body_m)["assets"]
        self.assertEqual(len(assets), 1)
        aid = assets[0]["id"]
        st_r, ct_r, raw_img, _ = self.app.handle_api("GET", f"/api/projects/{self.pid}/media/{aid}/raw", {}, {}, b"")
        self.assertEqual(st_r, 200)
        self.assertEqual(ct_r, "image/png")
        self.assertTrue(raw_img.startswith(b"\x89PNG"))

        # Verify DOCX export ACTUALLY embeds the PNG image inside word/media/!
        _fname, docx_bytes = exporter.build_report_docx(self.app.db, self.pid, export_mode="clean")
        with zipfile.ZipFile(io.BytesIO(docx_bytes)) as z:
            media_entries = [n for n in z.namelist() if n.startswith("word/media/")]
            self.assertGreaterEqual(len(media_entries), 1)
            doc_xml = z.read("word/document.xml").decode("utf-8", errors="ignore")
            self.assertIn("已入库并自动装订", doc_xml)
            self.assertIn("图5-1", doc_xml)

    def test_media_insert_respects_locked_block_v7(self) -> None:
        png = _make_png_bytes()
        st, _ct, body, _ = self.app.handle_api(
            "POST",
            f"/api/projects/{self.pid}/media/upload",
            {},
            {"content-type": "application/json"},
            json.dumps({"filename": "site.png", "caption": "项目区位图", "content_base64": base64.b64encode(png).decode()}).encode("utf-8"),
        )
        self.assertEqual(st, 201)
        aid = json.loads(body)["asset"]["id"]
        blk = self.app.db.upsert_block(
            self.pid,
            {"id": "blk_lock_t", "chapter_id": "ch05", "seq": 1, "title": "锁定段", "stage": "ready", "locked": True, "html_content": "<p>原始定稿</p>"},
        )
        st_i, _ct_i, body_i, _ = self.app.handle_api(
            "POST",
            f"/api/projects/{self.pid}/media/{aid}/insert",
            {},
            {"content-type": "application/json"},
            json.dumps({"chapter_id": "ch05", "block_id": blk["id"]}).encode("utf-8"),
        )
        self.assertEqual(st_i, 200)
        res = json.loads(body_i)
        self.assertTrue(res["locked_protected"])
        after = self.app.db.get_block(self.pid, blk["id"])
        self.assertEqual(after["html_content"], "<p>原始定稿</p>")
        self.assertIsNotNone(after.get("suggestion"))
        self.assertEqual(after["suggestion"]["source"], "media_insert")

    def test_verbatim_reupload_respects_locked_block(self) -> None:
        raw = _make_sample_design_docx()
        self.app.db.upsert_block(
            self.pid,
            {"id": "blk_arch_lock", "chapter_id": "ch05", "seq": 1, "title": "5.2.3 建筑设计说明", "stage": "ready", "locked": True, "html_content": "<p>总工锁定原文</p>"},
        )
        res = self.app._intake_verbatim_docx(self.pid, "spec.docx", raw)
        self.assertEqual(len(res["locked_suggestions"]), 1)
        after = self.app.db.get_block(self.pid, "blk_arch_lock")
        self.assertEqual(after["html_content"], "<p>总工锁定原文</p>")
        self.assertEqual((after.get("suggestion") or {}).get("source"), "verbatim_ingest")


if __name__ == "__main__":
    unittest.main()

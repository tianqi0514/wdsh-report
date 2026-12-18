"""Thorough unit & HTTP integration test suite for 1212zz-可研智写工作台 deterministic backend."""
from __future__ import annotations

import base64
import concurrent.futures
import http.client
import io
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import docx
import fitz  # PyMuPDF
import openpyxl

import sys

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import backend as backend_pkg
from backend import calc as calc_mod
from backend import doc_parser
from backend import excel_exporter
from backend import exporter
from backend import ref_engine
from backend import verify as verify_mod
from backend.config import load_config
from backend.db import WorkbenchDB
from backend.server import WorkbenchApp, create_server
from backend.standards_graph import StandardsGraphEngine


class MockAIEngine:
    """Deterministic mock AIEngine matching the exact 9-method AIEngine contract."""

    def __init__(self, db: WorkbenchDB, config: Any):
        self.db = db
        self.config = config
        self.calls: List[str] = []

    def is_configured(self) -> Dict[str, Any]:
        return {
            "configured": True,
            "fast_model": "deepseek-chat",
            "strong_model": "deepseek-reasoner",
            "tavily_configured": True,
        }

    def extract_file_slots(
        self,
        project_id: str,
        file_rec: Dict[str, Any],
        parsed_pages: List[Dict[str, str]],
        existing_slots: List[Dict[str, Any]],
    ) -> List[Dict[str, Any]]:
        self.calls.append("extract_file_slots")
        # Return empty to let deterministic regex extractor prove end-to-end extraction,
        # OR inject a mock extraction if filename contains 'ai_mock'
        if "ai_mock" in file_rec.get("filename", ""):
            return [
                {
                    "slot_key": "geotech_bearing",
                    "slot_label": "地基承载力特征值",
                    "value": 185,
                    "unit": "kPa",
                    "page": "P2",
                    "quote": "第四纪粉质黏土层地基承载力特征值 fak=185 kPa。",
                }
            ]
        return []

    def chat(
        self,
        project_id: str,
        message: str,
        chapter_id: Optional[str] = None,
        selected_block_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        self.calls.append("chat")
        if message.startswith("/"):
            parts = message.split(" ", 1)
            sr = self.run_slash_command(project_id, parts[0], parts[1] if len(parts) > 1 else "", chapter_id, selected_block_id)
            return {"reply": sr["message"], "model": "deepseek-chat", "actions": [sr["action"]], "slash_result": sr}
        return {"reply": f"已收到关于 {chapter_id or '全篇'} 的提问：{message}", "model": "deepseek-chat", "actions": []}

    def stream_copilot_chat(
        self,
        project_id: str,
        message: str,
        chapter_id: Optional[str] = None,
        block_id: Optional[str] = None,
    ):
        self.calls.append("stream_copilot_chat")
        yield {"type": "meta", "model": "deepseek-flash", "chapter_id": chapter_id, "block_id": block_id}
        yield {"type": "thinking", "text": "正在核对项目单一真相源指标与专项债 DSCR..."}
        parts = [f"经核查（{chapter_id or '全篇'}）：", f"针对「{message[:16]}」", "，本项目各项强条与 DSCR=1.29× 均合规。"]
        for p in parts:
            yield {"type": "delta", "text": p}
        full_reply = "".join(parts)
        yield {
            "type": "done",
            "reply": full_reply,
            "model": "deepseek-flash",
            "elapsed_ms": 42.5,
            "citations": [{"code": "财预〔2020〕94号"}],
            "actions": [{"label": "执行 V1–V10 审校", "cmd": "/审校"}],
        }

    def run_slash_command(
        self,
        project_id: str,
        cmd: str,
        arg: str = "",
        chapter_id: Optional[str] = None,
        block_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        self.calls.append(f"slash:{cmd}")
        return {"cmd": cmd, "ok": True, "message": f"模拟执行 {cmd} {arg}".strip(), "action": "noop", "data": {"arg": arg}}

    def write_chapter(
        self,
        project_id: str,
        chapter_id: str,
        mode: str = "full",
        verify_fn: Any = None,
    ) -> Dict[str, Any]:
        self.calls.append(f"write_chapter:{chapter_id}")
        blk = self.db.upsert_block(
            project_id,
            {
                "id": f"blk_{chapter_id}_ai",
                "chapter_id": chapter_id,
                "seq": 99,
                "title": f"{chapter_id} AI 生成段落",
                "stage": "ready",
                "owner": "ai",
                "locked": False,
                "html_content": '<p>新建 <span class="slot-chip" data-slot-key="class_count">24 班</span> 学校。<span class="cite-pill" data-ref-id="304-2023">发改投资规〔2023〕304号</span></p>',
                "slot_keys": ["class_count"],
                "ref_ids": ["304-2023"],
            },
        )
        lint_res = verify_fn(project_id, chapter_id) if verify_fn else {"pass": True, "summary": {"pass": True}}
        return {
            "chapter_id": chapter_id,
            "mode": mode,
            "model": "deepseek-chat",
            "heal_rounds": 0,
            "lint_summary": lint_res.get("summary", {"pass": True}),
            "blocks": self.db.get_chapter_blocks(project_id, chapter_id),
            "suggestions_created": 0,
        }

    def start_wave_job(self, project_id: str, chapters: Optional[List[str]] = None, mode: str = "full") -> Dict[str, Any]:
        self.calls.append(f"start_wave_job:{mode}")
        chs = [
            {
                "chapter_id": c["id"],
                "wave": c["wave"],
                "status": "done",
                "model": "deepseek-chat",
                "elapsed_s": 0.2,
                "heal_rounds": 0,
                "lint_pass": True,
                "error": "",
            }
            for c in self.db.list_chapters(project_id)
        ]
        job = self.db.create_wave_job(project_id, chs)
        return self.db.update_wave_job(project_id, job["id"], status="done", current_wave=3, chapters=chs) or job

    def process_docx_comments(self, project_id: str, matched_comments: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        self.calls.append("process_docx_comments")
        out: List[Dict[str, Any]] = []
        for c in matched_comments:
            bid = c.get("block_id")
            blk = self.db.get_block(project_id, bid) if bid else None
            if not blk:
                continue
            sug = {
                "id": f"sug_ai_{c['comment_id']}",
                "reason": f"AI 回应 {c['author']} 批注：{c['comment_text']}",
                "comment_id": c["comment_id"],
                "old_excerpt": blk["html_content"][:100],
                "new_excerpt": f"已按批注完善：{c['comment_text']}",
                "proposed_html": blk["html_content"] + f"<p>【AI补强】{c['comment_text']}</p>",
                "changed_slots": [],
                "verdict": "待人工确认",
            }
            self.db.set_block_suggestion(project_id, bid, sug)
            out.append({**c, "suggestion_created": True, "suggestion": sug})
        return out

    def run_blind_review(self, project_id: str, chapter_id: Optional[str] = None) -> Dict[str, Any]:
        self.calls.append("run_blind_review")
        return {
            "chapter_id": chapter_id or "",
            "model": "deepseek-reasoner",
            "summary": "独立盲审完成：核心指标口径一致，发现 1 项待补强建议。",
            "items": [
                {
                    "id": "br_item_1",
                    "chapter_id": chapter_id or "ch05",
                    "block_id": "blk_ch05_2",
                    "severity": "warn",
                    "clause_code": "GB 50099-2011 §4.3.2",
                    "verdict": "建议补强",
                    "detail": "建议补充屋面运动场隔声减振定量指标（≤55dB）。",
                    "suggested_patch_html": "<p>屋面运动场采用浮筑隔声楼板（≤55dB）及2.4m防攀爬护栏。</p>",
                }
            ],
        }

    def run_custom_rubric(self, project_id: str, rubric_item: Dict[str, Any]) -> Dict[str, Any]:
        self.calls.append("run_custom_rubric")
        return {
            "status": "warn",
            "finding_detail": f"AI 已针对「{rubric_item['question']}」完成全篇核查：建议在施工组织章节补充古树保护围挡要求。",
            "suggested_patch_block_id": "blk_ch05_2",
            "suggested_patch_html": "<p><strong>5.2.10 古树专项保护补强：</strong>严格划定两棵260年清代古树树冠外5m保护围挡。</p>",
        }

    def tavily_policy_search(self, project_id: str, query: Optional[str] = None) -> List[Dict[str, Any]]:
        self.calls.append("tavily_policy_search")
        self.last_web_query = str(query or "")
        return [
            {
                "id": "web_bj_2025_edu",
                "code": "京发改〔2025〕88号",
                "title": "北京市2025年公办中小学绿色低碳校园建设资金补助办法",
                "status": "current",
                "publisher": "北京市发改委官网",
                "pub_date": "2025-02-15",
                "url": "https://fgw.beijing.gov.cn/zwgk/2025_edu_green.html",
                "summary": "鼓励新建学校实施绿建三星与100%可再生能源供热系统，符合条件给予30%市级资金补助。",
                "clauses": [
                    {
                        "clause_no": "第5条",
                        "title": "补助标准",
                        "text": "可再生能源供热占比达到60%及以上项目给予30%市级资金支持。",
                        "pdf_pages": "Web",
                    }
                ],
            }
        ]

    def rewrite_block(
        self,
        project_id: str,
        block_id: str,
        action: str = "simplify",
        instruction: str = "",
        selected_text: str = "",
        apply_mode: str = "commit",
    ) -> Dict[str, Any]:
        self.calls.append(f"rewrite_block:{action}:{block_id}:{apply_mode}")
        blk = self.db.get_block(project_id, block_id)
        if not blk:
            return {"ok": False, "llm_error": "block not found"}
        if action == "simplify":
            summary_html = f"<p><strong>【AI精简摘要】</strong>{blk['title']}核心要点已凝练。</p>"
            upd = self.db.upsert_block(project_id, {"id": block_id, "raw_summary_html": summary_html})
            return {"ok": True, "action": action, "block": upd, "message": "精简摘要生成完成"}
        sel_tag = f"（选区：{selected_text[:20]}）" if selected_text else ""
        proposed_html = (blk.get("html_content") or "") + f"<p>【AI {action} 改写】{instruction or '已补全合规论证'}{sel_tag}</p>"
        if apply_mode == "preview":
            return {"ok": True, "action": action, "apply_mode": "preview", "proposed_html": proposed_html, "block": blk, "message": "预览生成完成"}
        if blk.get("locked"):
            sug = {
                "id": f"sug_rw_{block_id}",
                "reason": f"AI {action} 改写建议（人工锁定保护）",
                "old_excerpt": (blk.get("html_content") or "")[:120],
                "new_excerpt": proposed_html[:160],
                "proposed_html": proposed_html,
                "source": "rewrite",
            }
            upd = self.db.set_block_suggestion(project_id, block_id, sug)
            return {"ok": True, "action": action, "block": upd, "suggestion": sug, "message": "段落已锁定，已生成红绿建议卡"}
        upd = self.db.upsert_block(
            project_id,
            {"id": block_id, "html_content": proposed_html, "stage": "ready", "blank_meta": None},
        )
        return {"ok": True, "action": action, "block": upd, "message": "改写完成"}

    def stream_plate_command(self, project_id: str, payload: Dict[str, Any]):
        self.calls.append("stream_plate_command")
        ctx = payload.get("ctx") if isinstance(payload.get("ctx"), dict) else {}
        tool_name = str(ctx.get("toolName") or "generate")
        yield {"type": "start", "messageId": "msg_plate_01"}
        yield {"type": "data-toolName", "data": tool_name}
        yield {"type": "text-start", "id": "txt_1"}
        for chunk in ("依据 GB 50099-2011 与项目台账，", "本工程总体布局与疏散指标均满足强条要求。"):
            yield {"type": "text-delta", "id": "txt_1", "delta": chunk}
        yield {"type": "text-end", "id": "txt_1"}
        yield {"type": "finish", "finishReason": "stop"}

    def complete_plate_copilot(
        self,
        project_id: str,
        prompt: str,
        system: str = "",
        block_id: Optional[str] = None,
        chapter_id: Optional[str] = None,
    ) -> str:
        self.calls.append("complete_plate_copilot")
        if not prompt:
            return "0"
        return "并严格落实 GB 55037-2022 防火分隔及安全疏散要求。"

    def stream_rewrite_block(
        self,
        project_id: str,
        block_id: str,
        action: str = "polish",
        instruction: str = "",
        selected_text: str = "",
        apply_mode: str = "preview",
    ):
        self.calls.append(f"stream_rewrite_block:{action}:{block_id}")
        blk = self.db.get_block(project_id, block_id)
        yield {"type": "meta", "action": action, "block_id": block_id, "locked": bool(blk and blk.get("locked"))}
        part1 = f"<p>【流式 {action}】"
        part2 = f"{instruction or '专业润色完成'}。</p>"
        yield {"type": "delta", "text": part1}
        yield {"type": "delta", "text": part2}
        yield {"type": "done", "ok": True, "action": action, "apply_mode": apply_mode, "proposed_html": part1 + part2}


def _make_sample_docx_bytes(text: str) -> bytes:
    d = docx.Document()
    d.add_heading("模拟工程设计提资说明", level=1)
    d.add_paragraph(text)
    t = d.add_table(rows=2, cols=2)
    t.rows[0].cells[0].text = "指标"
    t.rows[0].cells[1].text = "数值"
    t.rows[1].cells[0].text = "建设工期"
    t.rows[1].cells[1].text = "建设工期 30 个月"
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


def _make_sample_xlsx_bytes() -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "投资估算表"
    ws.append(["项目", "金额", "说明"])
    ws.append(["工程费用", "工程费用 21000.50 万元", "含绿建三星与减震阻尼器"])
    ws.append(["工程建设其他费", "工程建设其他费 1950.25 万元", "按最新取费标准"])
    ws.append(["人防停车位", "人防停车位 48 个", "地下一层柱网优化"])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _make_sample_pdf_bytes(lines: List[str]) -> bytes:
    pdf = fitz.open()
    page = pdf.new_page()
    y = 72
    for ln in lines:
        page.insert_text((72, y), ln, fontsize=11)
        y += 20
    data = pdf.tobytes()
    pdf.close()
    return data


def _build_multipart(fields: Dict[str, str], files: List[Tuple[str, str, bytes, str]]) -> Tuple[str, bytes]:
    boundary = "----W1212TestBoundary7MA4YWxkTrZu0gW"
    parts: List[bytes] = []
    for k, v in fields.items():
        parts.append(
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{k}"\r\n\r\n'
            f"{v}\r\n".encode("utf-8")
        )
    for field_name, filename, content, ctype in files:
        parts.append(
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{field_name}"; filename="{filename}"\r\n'
            f"Content-Type: {ctype}\r\n\r\n".encode("utf-8")
            + content
            + b"\r\n"
        )
    parts.append(f"--{boundary}--\r\n".encode("utf-8"))
    return f"multipart/form-data; boundary={boundary}", b"".join(parts)


class CoreBackendTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = Path(tempfile.mkdtemp(prefix="w1212_test_"))
        self.packs_dir = self.tmpdir / "packs"
        src_packs = _REPO_ROOT / "packs"
        if src_packs.exists():
            shutil.copytree(src_packs, self.packs_dir)
        self.cfg = load_config(
            {
                "host": "127.0.0.1",
                "port": 0,
                "data_dir": self.tmpdir / "workbench",
                "projects_dir": self.tmpdir / "projects",
                "packs_dir": self.packs_dir,
                "mock_dir": self.tmpdir / "mock_materials",
                "static_dir": _REPO_ROOT / "frontend",
            }
        )
        self.db = WorkbenchDB(self.cfg)
        self.ai = MockAIEngine(self.db, self.cfg)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    # ---- 1. DB & Pack Seeding ----
    def test_demo_seeding_and_blank_project_inheritance(self) -> None:
        demo = self.db.ensure_demo_seeded()
        self.assertEqual(demo["id"], "liangma-demo")
        self.assertTrue(demo["is_demo"])

        chapters = self.db.list_chapters("liangma-demo")
        self.assertEqual(len(chapters), 10)

        slots = {s["slot_key"]: s for s in self.db.list_slots("liangma-demo")}
        self.assertEqual(slots["class_count"]["value"], 24)
        self.assertEqual(slots["total_students"]["value"], 1080)
        self.assertEqual(slots["total_area"]["value"], 27428)
        self.assertEqual(slots["far"]["value"], 0.8)
        self.assertEqual(slots["civil_defense_area"]["value"], 1728)
        self.assertAlmostEqual(slots["total_investment"]["value"], 22652.79, places=2)
        self.assertIsNone(slots["geotech_bearing"]["value"])
        self.assertEqual(slots["geotech_bearing"]["status"], "missing")

        refs = self.db.list_refs("liangma-demo")
        self.assertGreaterEqual(len(refs), 10)

        # Create blank project -> 10 chapters, all pending, inherits team-pinned rubrics
        blank = self.db.create_project("海淀区新建九年一贯制学校项目", location="北京市海淀区")
        b_chapters = self.db.list_chapters(blank["id"])
        self.assertEqual(len(b_chapters), 10)
        self.assertTrue(all(c["status"] == "pending" for c in b_chapters))
        b_rubrics = self.db.list_rubrics(blank["id"])
        self.assertGreaterEqual(len(b_rubrics), 5)
        self.assertTrue(all(r["is_team_pinned"] for r in b_rubrics))

    # ---- 2. Multi-format doc_parser + deterministic extraction ----
    def test_doc_parser_pdf_docx_xlsx_and_regex_extractor(self) -> None:
        docx_bytes = _make_sample_docx_bytes(
            "本项目新建36班九年一贯制学校，每班40人。总用地面积3.2公顷，地上建筑面积24000m²，地下建筑面积9500m²，建筑控制高度20m。地基承载力特征值190kPa。"
        )
        docx_pages = doc_parser.parse_document_bytes("方案提资.docx", docx_bytes)
        self.assertGreaterEqual(len(docx_pages), 1)
        cands = {c["slot_key"]: c for c in doc_parser.extract_slots_deterministic(docx_pages)}
        self.assertEqual(cands["class_count"]["value"], 36)
        self.assertEqual(cands["students_per_class"]["value"], 40)
        self.assertEqual(cands["site_area"]["value"], 32000)  # 3.2 公顷 -> 32000 m²
        self.assertEqual(cands["above_ground_area"]["value"], 24000)
        self.assertEqual(cands["underground_area"]["value"], 9500)
        self.assertEqual(cands["duration_months"]["value"], 30)
        self.assertEqual(cands["geotech_bearing"]["value"], 190)

        xlsx_bytes = _make_sample_xlsx_bytes()
        xlsx_pages = doc_parser.parse_document_bytes("投资估算.xlsx", xlsx_bytes)
        self.assertEqual(xlsx_pages[0]["page"], "Sheet:投资估算表")
        xcands = {c["slot_key"]: c for c in doc_parser.extract_slots_deterministic(xlsx_pages)}
        self.assertAlmostEqual(xcands["eng_cost"]["value"], 21000.5, places=2)
        self.assertAlmostEqual(xcands["other_cost"]["value"], 1950.25, places=2)
        self.assertEqual(xcands["air_defense_parking"]["value"], 48)

        pdf_bytes = _make_sample_pdf_bytes(["Site area 24000 m2", "fak=185 kPa", "hvac 520 kW"])
        pdf_pages = doc_parser.parse_document_bytes("geo.pdf", pdf_bytes)
        self.assertEqual(pdf_pages[0]["page"], "P1")
        self.assertIn("fak=185 kPa", pdf_pages[0]["text"])

    # ---- 3. Calc Engine: Strict MISSING Propagation + Locked Block Protection + Sensitivity ----
    def test_calc_strict_missing_and_locked_suggestion(self) -> None:
        # Strict MISSING propagation on blank project (NEVER fill 0!)
        blank = self.db.create_project("空白测算校验项目")
        res_blank = calc_mod.recalc_project(self.db, blank["id"])
        self.assertIsNone(res_blank["derived"]["total_students"])
        self.assertIsNone(res_blank["derived"]["total_investment"])
        self.assertIsNone(res_blank["derived"]["far"])
        self.assertIsNone(res_blank["derived"]["civil_defense_area"])
        # Partial input: set eng_cost ONLY, leave other_cost MISSING -> total_investment MUST remain None!
        self.db.upsert_slot(blank["id"], "eng_cost", value=10000, status="confirmed")
        res_partial = calc_mod.recalc_project(self.db, blank["id"])
        self.assertIsNone(res_partial["derived"]["contingency_cost"])
        self.assertIsNone(res_partial["derived"]["total_investment"])

        # Now test Liangma-J demo: locked block protection + unlocked chip sync + interface trigger + sensitivity
        self.db.ensure_demo_seeded()
        locked_before = self.db.get_block("liangma-demo", "blk_ch05_2")
        self.assertIsNotNone(locked_before)
        self.assertTrue(locked_before["locked"])
        orig_locked_html = locked_before["html_content"]

        # Update class_count 24 -> 30 and hvac_load_kw 502 -> 560
        self.db.upsert_slot("liangma-demo", "class_count", value=30, status="confirmed", owner="human")
        self.db.upsert_slot("liangma-demo", "hvac_load_kw", value=560, status="confirmed", owner="human")
        recalc = calc_mod.recalc_project(
            self.db,
            "liangma-demo",
            explicit_changed={"class_count": (24, 30), "hvac_load_kw": (502, 560)},
            create_suggestions_for_locked=True,
        )
        self.assertLess(recalc["elapsed_ms"], 500.0)
        self.assertEqual(recalc["derived"]["total_students"], 1350)
        self.assertEqual(recalc["derived"]["staff_count"], 105)
        self.assertGreaterEqual(len(recalc["sensitivity"]), 4)

        # Locked block html_content MUST NOT be overwritten, and MUST receive red-green suggestion_json
        locked_after = self.db.get_block("liangma-demo", "blk_ch05_2")
        self.assertEqual(locked_after["html_content"], orig_locked_html)
        self.assertIsNotNone(locked_after["suggestion"])
        self.assertIn("30 班", locked_after["suggestion"]["proposed_html"])

        # Unlocked block blk_ch05_1 MUST have refreshed chip text
        unlocked_after = self.db.get_block("liangma-demo", "blk_ch05_1")
        self.assertIn("30 班", unlocked_after["html_content"])
        self.assertIn("1,350 人", unlocked_after["html_content"])

        # HVAC load change MUST trigger pending interface contract
        self.assertTrue(any(i["param_key"] == "hvac_load_kw" and i["status"] == "pending" for i in recalc["triggered_interfaces"]))

    # ---- 4. Verify V1-V10 + Auto-Fix ----
    def test_verify_v1_v10_and_auto_fix(self) -> None:
        self.db.ensure_demo_seeded()
        # Inject V8 (病房), V9 (XXXX + Error!), V10 (GBJ50015-2003 & GB 50016-2014), V1 (ungrounded ref), V4 (13928)
        self.db.upsert_block(
            "liangma-demo",
            {
                "id": "blk_ch05_test_defects",
                "chapter_id": "ch05",
                "seq": 99,
                "title": "测试缺陷段",
                "stage": "ready",
                "owner": "human",
                "locked": True,  # Simulate human-edited locked block (AT-4!)
                "html_content": (
                    "<p>拟建病房及住院部区域，投资约 XXXX 万元，给排水按 GBJ50015-2003 与 GB 50016-2014 执行，"
                    "旧校 13928 平方米数据，详见表 X，Error! Reference source not found "
                    '<span class="cite-pill" data-ref-id="FAKE-REF-999">不存在规范</span></p>'
                ),
            },
        )
        lint = verify_mod.run_lint(self.db, "liangma-demo", persist=True)
        rules_hit = {f["rule_id"] for f in lint["findings"]}
        self.assertIn("V1", rules_hit)
        self.assertIn("V4", rules_hit)
        self.assertIn("V8", rules_hit)
        self.assertIn("V9", rules_hit)
        self.assertIn("V10", rules_hit)
        self.assertFalse(lint["summary"]["pass"])

        # Auto-fix V8 / V9 / V10 cleanly even when user edited the block
        fixed = verify_mod.fix_lint_issues(self.db, "liangma-demo", respect_lock=False)
        self.assertGreaterEqual(fixed["fixed_count"], 5)
        blk_after = self.db.get_block("liangma-demo", "blk_ch05_test_defects")
        self.assertNotIn("病房", blk_after["html_content"])
        self.assertNotIn("住院部", blk_after["html_content"])
        self.assertNotIn("XXXX", blk_after["html_content"])
        self.assertNotIn("GBJ50015-2003", blk_after["html_content"])
        self.assertNotIn("GB 50016-2014", blk_after["html_content"])
        self.assertIn("GB 55020-2021", blk_after["html_content"])
        self.assertIn("GB 55037-2022", blk_after["html_content"])

        remaining_rules = {f["rule_id"] for f in fixed["findings"] if f["block_id"] == "blk_ch05_test_defects"}
        self.assertNotIn("V8", remaining_rules)
        self.assertNotIn("V9", remaining_rules)
        self.assertNotIn("V10", remaining_rules)

    # ---- 5. Three-Source Ref Engine (FTS5 + Upload + Web + Adopt) ----
    def test_ref_engine_fts5_upload_and_precedence(self) -> None:
        self.db.ensure_demo_seeded()
        # Local FTS5 search for Chinese terms & GB 55xxx precedence
        res_fire = ref_engine.search_refs(self.db, "liangma-demo", query="建筑防火")
        self.assertGreater(len(res_fire), 0)
        # Current GB 55037-2022 MUST rank above superseded GB 50016-2014
        codes = [r["code"] for r in res_fire]
        if "GB 55037-2022" in codes and "GB 50016-2014" in codes:
            self.assertLess(codes.index("GB 55037-2022"), codes.index("GB 50016-2014"))

        # Upload red-header policy -> highest priority ref_type='uploaded'
        pol_bytes = "朝发改〔2025〕99号\n朝阳区高密度校园屋面运动场声学隔振专项造价指导意见。".encode("utf-8")
        up_ref = ref_engine.upload_policy_file(self.db, "liangma-demo", "朝阳2025专项通知.txt", pol_bytes)
        self.assertEqual(up_ref["ref_type"], "uploaded")
        self.assertEqual(up_ref["code"], "朝发改〔2025〕99号")
        res_up = ref_engine.search_refs(self.db, "liangma-demo", query="屋面运动场")
        self.assertGreater(len(res_up), 0)
        self.assertEqual(res_up[0]["id"], up_ref["id"])

        # Web search via mock Tavily + adopt
        web_res = ref_engine.run_web_policy_search(self.db, self.ai, "liangma-demo", query="北京 新能源 30% 补助")
        self.assertEqual(len(web_res["results"]), 1)
        self.assertIn("https://fgw.beijing.gov.cn", web_res["results"][0]["url"])
        adopted = ref_engine.adopt_ref(self.db, "liangma-demo", web_res["results"][0]["id"], adopted=True)
        self.assertTrue(adopted["ref"]["adopted"])

    # ---- 6. Exporter DOCX & Data Request Round-Trip ----
    def test_exporter_docx_and_data_request_round_trip(self) -> None:
        self.db.ensure_demo_seeded()
        # Update eng_cost to verify updated number appears in exported DOCX
        self.db.upsert_slot("liangma-demo", "eng_cost", value=20491.64, status="confirmed", owner="human")
        calc_mod.recalc_project(self.db, "liangma-demo", create_suggestions_for_locked=False)

        fname, docx_bytes = exporter.build_report_docx(self.db, "liangma-demo")
        self.assertTrue(fname.endswith(".docx"))
        self.assertGreater(len(docx_bytes), 5000)

        # Round-trip parse with python-docx
        parsed_doc = docx.Document(io.BytesIO(docx_bytes))
        full_text = "\n".join(p.text for p in parsed_doc.paragraphs)
        for t in parsed_doc.tables:
            for row in t.rows:
                full_text += "\n" + " ".join(c.text for c in row.cells)
        self.assertIn("20,491.64", full_text)
        self.assertIn("23,515.56", full_text)  # (20491.64 + 1904.13) * 1.05
        self.assertNotIn("XXXX", full_text)

        # Data Request DOCX + MD
        dr = exporter.build_data_request(self.db, "liangma-demo")
        self.assertGreater(len(dr["items"]), 0)
        # Verify priority descending sort
        scores = [it["priority_score"] for it in dr["items"]]
        self.assertEqual(scores, sorted(scores, reverse=True))
        dr_doc = docx.Document(io.BytesIO(dr["docx_bytes"]))
        self.assertGreaterEqual(len(dr_doc.tables), 1)

        # Review brief MD
        rb = exporter.build_review_brief(self.db, "liangma-demo")
        self.assertIn("风险分级审校简报", rb["markdown"])
        self.assertIn("V1–V10", rb["markdown"])

    # ---- 6b. Exporter Rich HTML -> Native Word Tables, Subheadings, Lists & Live SlotChips ----
    def test_exporter_rich_html_native_tables_lists_and_chips(self) -> None:
        self.db.ensure_demo_seeded()
        # Update live slot values so chip rendering inside BOTH paragraphs & tables is verified
        self.db.upsert_slot("liangma-demo", "class_count", value=36, status="confirmed", owner="human")
        self.db.upsert_slot("liangma-demo", "eng_cost", value=20491.64, status="confirmed", owner="human")
        calc_mod.recalc_project(self.db, "liangma-demo", create_suggestions_for_locked=False)

        rich_html = (
            "<h3>5.3.1 单体方案比选与投资汇总</h3>"
            "<h4>关键设计要点</h4>"
            "<p>本项目按 <strong><span class=\"slot-chip\" data-slot-key=\"class_count\">24 班</span></strong> "
            "（<em>在校生 <span class=\"slot-chip\" data-slot-key=\"total_students\">1,080 人</span></em>）统筹布局，"
            "预留专项参数 XXXX 待详勘核实。</p>"
            "<ul>"
            "<li>教学楼：地上4层，满足 <span class=\"cite-pill\" data-ref-id=\"GB50099\">GB 50099-2011 §4.3.2</span>。</li>"
            "<li>新能源系统：可再生能源占比 100%，满足京发改〔2023〕1309号。</li>"
            "</ul>"
            "<ol>"
            "<li>完成前期立项审批</li>"
            "<li>开展施工图设计与财评审核</li>"
            "</ol>"
            "<table>"
            "<caption>表 5-99 方案经济指标实时对照表</caption>"
            "<thead><tr><th>指标项</th><th>实时口径</th><th>备注</th></tr></thead>"
            "<tbody>"
            "<tr><td>办学规模</td><td><span class=\"slot-chip\" data-slot-key=\"class_count\">24 班</span></td><td>完中</td></tr>"
            "<tr><td>估算总投资</td><td><span class=\"slot-chip\" data-slot-key=\"total_investment\">22,652.79 万元</span></td><td>含5%预备费</td></tr>"
            "<tr><td>待补地勘</td><td colspan=\"2\">参数 XXXX 转提资单</td></tr>"
            "</tbody>"
            "</table>"
            "<div><table>"
            "<tr><td>无表头第一列</td><td>无表头第二列</td><td>无表头第三列</td></tr>"
            "<tr><td>不规则行仅一列</td></tr>"
            "</table></div>"
        )
        self.db.upsert_block(
            "liangma-demo",
            {
                "id": "blk_ch05_rich_export_test",
                "chapter_id": "ch05",
                "seq": 98,
                "title": "5.3 富媒体表格与列表导出验证段",
                "stage": "ready",
                "owner": "ai",
                "locked": False,
                "html_content": rich_html,
                "slot_keys": ["class_count", "total_students", "total_investment"],
                "ref_ids": ["GB50099"],
            },
        )

        _fname, docx_bytes = exporter.build_report_docx(self.db, "liangma-demo")
        parsed_doc = docx.Document(io.BytesIO(docx_bytes))

        para_texts = [p.text for p in parsed_doc.paragraphs]
        all_para_joined = "\n".join(para_texts)
        all_table_texts: List[str] = []
        for tbl in parsed_doc.tables:
            tbl_rows = ["\t".join(c.text for c in r.cells) for r in tbl.rows]
            all_table_texts.append("\n".join(tbl_rows))
        all_tables_joined = "\n\n".join(all_table_texts)

        # Verify native Word tables were created for our 2 HTML tables (plus cover/summary/demo/appendix tables)
        # Cover + summary + 3 liangma_demo body tables + 2 new body tables + sensitivity + refs + files >= 10
        self.assertGreaterEqual(len(parsed_doc.tables), 9)

        # Find our specific injected table in native Word tables and verify LIVE recalculated SlotChips inside cells!
        matched_tbl = next((t for t in parsed_doc.tables if t.rows[0].cells[0].text == "指标项"), None)
        self.assertIsNotNone(matched_tbl, "HTML <table> with <thead> must render as a native Word table")
        self.assertEqual(len(matched_tbl.rows), 4)
        self.assertEqual(len(matched_tbl.columns), 3)
        self.assertEqual(matched_tbl.rows[1].cells[1].text, "36 班")
        self.assertEqual(matched_tbl.rows[2].cells[1].text, "23,515.56 万元")
        self.assertNotIn("XXXX", matched_tbl.rows[3].cells[1].text)
        self.assertIn("资料待补", matched_tbl.rows[3].cells[1].text)

        # Verify headerless uneven-column table rendered cleanly as a native Word table
        uneven_tbl = next((t for t in parsed_doc.tables if t.rows[0].cells[0].text == "无表头第一列"), None)
        self.assertIsNotNone(uneven_tbl, "Headerless uneven-column HTML <table> must render as native Word table")
        self.assertEqual(len(uneven_tbl.rows), 2)
        self.assertEqual(len(uneven_tbl.columns), 3)
        self.assertEqual(uneven_tbl.rows[1].cells[0].text, "不规则行仅一列")

        # Verify NO '|'-flattened table lines leaked into body paragraphs!
        for pt in para_texts:
            self.assertNotIn("指标项 |", pt)
            self.assertNotIn("无表头第一列 |", pt)
            self.assertNotIn("实验楼（带连廊） |", pt)
            self.assertNotIn("地源热泵机组 |", pt)

        # Verify subheadings (h3/h4), lists (ul/ol), live chips in paragraphs, caption, and ZERO raw XXXX!
        self.assertIn("5.3.1 单体方案比选与投资汇总", all_para_joined)
        self.assertIn("关键设计要点", all_para_joined)
        self.assertIn("表 5-99 方案经济指标实时对照表", all_para_joined)
        self.assertIn("36 班", all_para_joined)
        self.assertIn("1,620 人", all_para_joined)
        self.assertIn("完成前期立项审批", all_para_joined)
        self.assertIn("教学楼：地上4层", all_para_joined)
        self.assertNotIn("XXXX", all_para_joined)
        self.assertNotIn("XXXX", all_tables_joined)

    # ---- 6c. Concurrent 4-Thread Wave DB Write Stress Test ----
    def test_db_concurrent_wave_writes_stress(self) -> None:
        proj = self.db.create_project("四线程并发波次压测项目")
        pid = proj["id"]

        # Verify SQLite PRAGMAs (WAL + busy_timeout >= 30000)
        with self.db._connect(self.db.project_db_path(pid)) as conn:
            jm = conn.execute("PRAGMA journal_mode").fetchone()[0]
            bt = conn.execute("PRAGMA busy_timeout").fetchone()[0]
        self.assertEqual(str(jm).lower(), "wal")
        self.assertGreaterEqual(int(bt), 30000)

        wave1_chapters = ["ch02", "ch03", "ch04", "ch05"]
        job = self.db.create_wave_job(
            pid,
            [{"chapter_id": cid, "wave": 1, "status": "running"} for cid in wave1_chapters],
        )
        job_id = job["id"]
        iterations = 20

        def worker(cid: str) -> int:
            for i in range(iterations):
                self.db.upsert_block(
                    pid,
                    {
                        "id": f"blk_{cid}_w_{i}",
                        "chapter_id": cid,
                        "title": f"{cid} 并发段落 {i}",
                        "stage": "ready",
                        "owner": "ai",
                        "html_content": f"<p>{cid} 第 {i} 次并发写入正文。</p>",
                    },
                )
                self.db.update_wave_job(
                    pid,
                    job_id,
                    append_log=f"[{cid}] step {i}",
                )
                if i % 5 == 0:
                    self.db.upsert_slot(pid, f"stress_{cid}_{i}", label=f"压测{cid}-{i}", value=i + 1, status="confirmed")
                    self.db.log_decision(pid, "stress_write", "block", f"blk_{cid}_w_{i}", {"i": i}, actor="ai")
            return iterations

        errors: List[Exception] = []
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            futs = [pool.submit(worker, cid) for cid in wave1_chapters]
            for f in concurrent.futures.as_completed(futs):
                try:
                    self.assertEqual(f.result(), iterations)
                except Exception as exc:
                    errors.append(exc)

        self.assertEqual(errors, [], f"Concurrent Wave writes must have zero lock errors, got: {errors}")

        # Verify every single block and log entry landed intact without lost updates
        for cid in wave1_chapters:
            blks = self.db.get_chapter_blocks(pid, cid)
            written = [b for b in blks if b["id"].startswith(f"blk_{cid}_w_")]
            self.assertEqual(len(written), iterations)

        final_job = self.db.get_latest_wave_job(pid)
        self.assertIsNotNone(final_job)
        # 1 initial log from create_wave_job + 4 * iterations appended logs
        self.assertEqual(len(final_job["logs"]), 1 + 4 * iterations)

    # ---- 6d. v0.2.0: Dimensionless Units & 4 Deterministic CIECC Schedules ----
    def test_dimensionless_units_and_four_standard_tables(self) -> None:
        # 1. Dimensionless unit suffix suppression
        self.assertEqual(calc_mod.format_slot_display({"value": 0.85, "unit": "无", "status": "derived"}), "0.85")
        self.assertEqual(calc_mod.format_slot_display({"value": "重点设防类（乙类）", "unit": "无", "status": "confirmed"}), "重点设防类（乙类）")
        self.assertEqual(calc_mod.format_slot_display({"value": 0.8, "unit": "—", "status": "derived"}), "0.8")
        self.assertEqual(calc_mod.format_slot_display({"value": 0.8, "unit": "None", "status": "derived"}), "0.8")
        self.assertEqual(calc_mod.format_slot_display({"value": None, "unit": "无", "status": "missing"}), "待补充")
        html_in = '<p>容积率 <span class="slot-chip" data-slot-key="far">0.85 无</span>，设防 <span class="slot-chip" data-slot-key="seismic_category">乙类 无</span></p>'
        rendered, _ = calc_mod.render_slot_chips_in_html(
            html_in,
            {
                "far": {"value": 0.85, "unit": "无", "status": "derived"},
                "seismic_category": {"value": "重点设防类（乙类）", "unit": "无", "status": "confirmed"},
            },
        )
        self.assertIn(">0.85<", rendered)
        self.assertIn(">重点设防类（乙类）<", rendered)
        self.assertNotIn(" 无", rendered)

        # 2. Five deterministic schedules (T1..T5) on populated Liangma-J demo
        self.db.ensure_demo_seeded()
        slots = self.db.list_slots("liangma-demo")
        vitals = calc_mod.compute_vitals(self.db, "liangma-demo")
        refs = self.db.list_refs("liangma-demo")
        tables = calc_mod.build_standard_tables(slots, vitals=vitals, refs=refs, pack_id="edu-school")
        self.assertEqual([t["id"] for t in tables], ["T1", "T2", "T3", "T4", "T5"])
        self.assertEqual([t["table_no"] for t in tables], ["表 1-1", "表 3-1", "表 7-1", "表 7-2", "表 7-3"])
        self.assertEqual([t["chapter_id"] for t in tables], ["ch01", "ch03", "ch07", "ch07", "ch07"])

        # T2 exact area closure: above-ground parts sum == 19,200; under parts sum == 8,228
        t2 = tables[1]
        above_parts = [float(r[3].replace(",", "")) for r in t2["rows"][:5]]
        self.assertAlmostEqual(sum(above_parts), 19200.0, places=2)
        under_parts = [float(r[3].replace(",", "")) for r in t2["rows"][6:9]]
        self.assertAlmostEqual(sum(under_parts), 8228.0, places=2)
        self.assertEqual(t2["rows"][-1][3], "27,428")

        # T3 exact investment closure: eng sub-items == eng_cost, other sub-items == other_cost, total == 22,652.79
        t3 = tables[2]
        eng_parts = [float(r[2].replace(",", "")) for r in t3["rows"][1:4]]
        self.assertAlmostEqual(sum(eng_parts), 19669.96, places=2)
        other_parts = [float(r[2].replace(",", "")) for r in t3["rows"][5:8]]
        self.assertAlmostEqual(sum(other_parts), 1904.13, places=2)
        self.assertEqual(t3["rows"][-1][2], "22,652.79")

        # T4 balanced multi-year funding with 30% renewable subsidy
        t4 = tables[3]
        self.assertIn("第1年 (万元)", t4["headers"])
        self.assertIn("第2年 (万元)", t4["headers"])
        self.assertEqual(t4["rows"][-1][2], "0.00")

        # 3. Blank project strict 待补充 propagation in schedules
        blank = self.db.create_project("空白附表测试")
        b_tables = calc_mod.build_standard_tables(self.db.list_slots(blank["id"]), vitals=calc_mod.compute_vitals(self.db, blank["id"]))
        self.assertEqual(b_tables[1]["rows"][-1][3], "待补充")
        self.assertEqual(b_tables[2]["rows"][-1][2], "待补充")

    # ---- 6e. v0.2.0: Zero-False-Positive V1 Citation Alias Matching ----
    def test_v1_citation_alias_matching(self) -> None:
        self.db.ensure_demo_seeded()
        # Register GB 55019-2021, 京教建〔2018〕11号, 京人防发〔2020〕106号 (if not already seeded)
        self.db.upsert_ref(
            "liangma-demo",
            {"id": "GB55019-2021", "ref_type": "standard", "code": "GB 55019-2021", "title": "建筑与市政工程无障碍通用规范", "status": "current", "adopted": 1},
        )
        self.db.upsert_ref(
            "liangma-demo",
            {"id": "EDU-01", "ref_type": "local", "code": "京教建〔2018〕11号", "title": "北京市中小学校办学条件标准", "status": "current", "adopted": 1},
        )
        self.db.upsert_block(
            "liangma-demo",
            {
                "id": "blk_ch05_v1_alias_test",
                "chapter_id": "ch05",
                "seq": 97,
                "title": "V1 别名引文验证段",
                "stage": "ready",
                "html_content": (
                    '<p>依据 <span class="cite-pill" data-ref-id="GB55019">GB 55019-2021</span>、'
                    '<span class="cite-pill" data-ref-id="ref_GB50099">GB 50099-2011</span>、'
                    '<span class="cite-pill" data-ref-id="京教建2018_11号">京教建〔2018〕11号</span>、'
                    '<span class="cite-pill" data-ref-id="京人防发2020_106号">京人防发〔2020〕106号</span> 及 '
                    '<span class="cite-pill" data-ref-id="DB11-685">DB11/685-2021</span>，'
                    '以及一个故意伪造的 <span class="cite-pill" data-ref-id="FAKE-UNREGISTERED-999">伪造规范</span>。</p>'
                ),
            },
        )
        res = verify_mod.run_lint_for_chapter(self.db, "liangma-demo", "ch05")
        v1_hits = [f for f in res["findings"] if f["rule_id"] == "V1" and f["block_id"] == "blk_ch05_v1_alias_test"]
        # ONLY the fake citation should fail V1; all 5 valid alias citations MUST pass with 0 false positives!
        self.assertEqual(len(v1_hits), 1)
        self.assertIn("FAKE-UNREGISTERED-999", v1_hits[0]["title"])

    # ---- 6f. v0.2.0: CIECC DOCX (TOC, Headers/Footers, 4 Schedules) + Real OOXML Word Comment Round-Trip ----
    def test_ciecc_docx_and_ooxml_word_comments_roundtrip(self) -> None:
        self.db.ensure_demo_seeded()
        # Ensure a dimensionless slot with unit='无' does NOT emit '无' in exported DOCX
        self.db.upsert_slot("liangma-demo", "far", value=0.8, unit="无", status="derived")
        _fname, docx_bytes = exporter.build_report_docx(self.db, "liangma-demo")

        # 1. Inspect raw OOXML structure for TOC, PAGE/NUMPAGES, header, and updateFields
        with zipfile.ZipFile(io.BytesIO(docx_bytes)) as zf:
            names = set(zf.namelist())
            doc_xml = zf.read("word/document.xml").decode("utf-8")
            settings_xml = zf.read("word/settings.xml").decode("utf-8")
            hdr_xml = "".join(zf.read(n).decode("utf-8") for n in names if n.startswith("word/header"))
            ftr_xml = "".join(zf.read(n).decode("utf-8") for n in names if n.startswith("word/footer"))

        self.assertIn('TOC \\o "1-3"', doc_xml)
        self.assertIn("updateFields", settings_xml)
        self.assertIn("亮马J", hdr_xml)
        self.assertIn("PAGE", ftr_xml)
        self.assertIn("NUMPAGES", ftr_xml)

        parsed_doc = docx.Document(io.BytesIO(docx_bytes))
        all_paras = "\n".join(p.text for p in parsed_doc.paragraphs)
        all_tbls = "\n".join(c.text for t in parsed_doc.tables for r in t.rows for c in r.cells)
        self.assertIn("表 1-1 主要技术经济指标与规范对标表", all_paras)
        self.assertIn("表 3-1 主要教学及辅助用房建筑面积分配表", all_paras)
        self.assertIn("表 7-1 建设投资估算总表", all_paras)
        self.assertIn("表 7-2 分年资金使用计划与筹措平衡表", all_paras)
        self.assertNotIn("0.8 无", all_paras)
        self.assertNotIn("0.8 无", all_tbls)
        self.assertNotIn("XXXX", all_paras)
        self.assertNotIn("XXXX", all_tbls)

        # 2. Inject 2 real OOXML Word comments (word/comments.xml + w:commentRangeStart/End) into the exported DOCX
        W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
        W = f"{{{W_NS}}}"
        ET.register_namespace("w", W_NS)

        out_buf = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(docx_bytes), "r") as zin, zipfile.ZipFile(out_buf, "w", zipfile.ZIP_DEFLATED) as zout:
            doc_root = ET.fromstring(zin.read("word/document.xml"))
            injected_targets = []
            for p_elem in doc_root.iter(f"{W}p"):
                txt = "".join(t.text or "" for t in p_elem.iter(f"{W}t"))
                if "抗震设防" in txt and "c1" not in injected_targets:
                    rs = ET.Element(f"{W}commentRangeStart", {f"{W}id": "1"})
                    re_el = ET.Element(f"{W}commentRangeEnd", {f"{W}id": "1"})
                    r_ref = ET.Element(f"{W}r")
                    ET.SubElement(r_ref, f"{W}commentReference", {f"{W}id": "1"})
                    p_elem.insert(0, rs)
                    p_elem.append(re_el)
                    p_elem.append(r_ref)
                    injected_targets.append("c1")
                elif "投资估算" in txt and "基本预备费" in txt and "c2" not in injected_targets:
                    rs = ET.Element(f"{W}commentRangeStart", {f"{W}id": "2"})
                    re_el = ET.Element(f"{W}commentRangeEnd", {f"{W}id": "2"})
                    r_ref = ET.Element(f"{W}r")
                    ET.SubElement(r_ref, f"{W}commentReference", {f"{W}id": "2"})
                    p_elem.insert(0, rs)
                    p_elem.append(re_el)
                    p_elem.append(r_ref)
                    injected_targets.append("c2")

            self.assertEqual(len(injected_targets), 2)
            comments_xml = (
                f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                f'<w:comments xmlns:w="{W_NS}">'
                f'<w:comment w:id="1" w:author="杨帆总工" w:date="2026-12-13T12:00:00Z">'
                f'<w:p><w:r><w:t>请补充8度区金属阻尼器与屈曲约束支撑的减震增量造价估算。</w:t></w:r></w:p>'
                f'</w:comment>'
                f'<w:comment w:id="2" w:author="财评专家" w:date="2026-12-13T12:05:00Z">'
                f'<w:p><w:r><w:t>请明确5%基本预备费计费基数及新能源30%市级补助资金到位节点。</w:t></w:r></w:p>'
                f'</w:comment>'
                f'</w:comments>'
            ).encode("utf-8")

            for item in zin.infolist():
                if item.filename == "word/document.xml":
                    zout.writestr(item, ET.tostring(doc_root, encoding="utf-8", xml_declaration=True))
                else:
                    zout.writestr(item, zin.read(item.filename))
            zout.writestr("word/comments.xml", comments_xml)

        commented_bytes = out_buf.getvalue()
        extracted = doc_parser.extract_docx_comments(commented_bytes)
        self.assertEqual(len(extracted), 2)
        self.assertEqual(extracted[0]["author"], "杨帆总工")
        self.assertIn("减震增量造价", extracted[0]["comment_text"])
        self.assertIn("第5章", extracted[0]["chapter_hint"])
        self.assertEqual(extracted[1]["author"], "财评专家")
        self.assertIn("第7章", extracted[1]["chapter_hint"])

        # 3. End-to-end HTTP test for GET /tables, POST /import-docx-comments, and POST /ai/waves/start {mode:'detailed'}
        server = create_server(self.cfg, ai_engine=self.ai, auto_seed_demo=True)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{port}"
        try:
            with urllib.request.urlopen(f"{base}/api/projects/liangma-demo/tables", timeout=10) as r:
                t_res = json.loads(r.read())
                self.assertEqual(len(t_res["tables"]), 5)
                self.assertEqual(t_res["tables"][0]["table_no"], "表 1-1")
                self.assertEqual(t_res["tables"][4]["table_no"], "表 7-3")

            # Preserve original locked block content check
            orig_ch5_blks = {b["id"]: b["html_content"] for b in self.db.get_chapter_blocks("liangma-demo", "ch05")}

            ctype, mp_body = _build_multipart(
                {"generate_patches": "true"},
                [("file", "亮马J_总工批注版.docx", commented_bytes, "application/vnd.openxmlformats-officedocument.wordprocessingml.document")],
            )
            req_imp = urllib.request.Request(
                f"{base}/api/projects/liangma-demo/import-docx-comments",
                data=mp_body,
                headers={"Content-Type": ctype},
                method="POST",
            )
            with urllib.request.urlopen(req_imp, timeout=10) as r:
                imp_res = json.loads(r.read())
            self.assertEqual(imp_res["imported_count"], 2)
            self.assertEqual(imp_res["comments"][0]["chapter_id"], "ch05")
            self.assertEqual(imp_res["comments"][1]["chapter_id"], "ch07")
            self.assertTrue(all(c["suggestion_created"] for c in imp_res["comments"]))

            # Verify html_content was NOT overwritten directly — suggestion card persisted instead!
            for bid, orig_html in orig_ch5_blks.items():
                cur_b = self.db.get_block("liangma-demo", bid)
                self.assertEqual(cur_b["html_content"], orig_html)
            matched_bid = imp_res["comments"][0]["block_id"]
            self.assertIsNotNone(self.db.get_block("liangma-demo", matched_bid)["suggestion"])

            # Verify mode="detailed" forwarded to start_wave_job
            req_w = urllib.request.Request(
                f"{base}/api/projects/liangma-demo/ai/waves/start",
                data=json.dumps({"mode": "detailed"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req_w, timeout=10) as r:
                self.assertEqual(r.status, 202)
            self.assertIn("start_wave_job:detailed", self.ai.calls)
        finally:
            server.shutdown()
            server.server_close()

    # ---- 6g. v0.3.0: Hospital Multi-Industry Pack, T1-T5 FIRR/FNPV, V8 Hospital Guard & DOCX ----
    def test_hospital_pack_calc_firr_fnpv_v8_and_docx(self) -> None:
        packs = self.db.list_packs()
        pack_ids = [p["pack_id"] for p in packs]
        self.assertIn("edu-school", pack_ids)
        self.assertIn("hospital", pack_ids)

        hosp = self.db.create_project("海淀区综合医院新建工程", pack_id="hospital", location="北京市海淀区")
        hid = hosp["id"]
        self.assertEqual(hosp["pack_id"], "hospital")

        # Hospital project must NOT leak school GB 50099-2011 standard
        h_refs = self.db.list_refs(hid)
        self.assertGreaterEqual(len(h_refs), 10)
        self.assertFalse(any("中小学校设计规范" in r["title"] for r in h_refs))
        self.assertTrue(any("GB 51039-2014" in r["code"] or "建标 110-2021" in r["code"] for r in h_refs))

        # Populate realistic 600-bed hospital slots
        hosp_inputs = {
            "bed_count": 600,
            "outpatient_daily": 2400,
            "site_area": 42000,
            "above_ground_area": 52000,
            "underground_area": 24000,
            "building_floors": 9,
            "building_height": 42,
            "eng_cost": 46000,
            "medical_equip_cost": 12000,
            "other_cost": 6500,
            "annual_medical_revenue": 14500,
            "annual_operating_cost": 7200,
            "duration_months": 24,
            "seismic_intensity": 8,
            "seismic_category": "重点设防类（乙类）",
            "green_star": "二星级",
        }
        for k, v in hosp_inputs.items():
            self.db.upsert_slot(hid, k, value=v, status="confirmed", owner="human", _touch=False)

        recalc = calc_mod.recalc_project(self.db, hid, create_suggestions_for_locked=False)
        self.assertEqual(recalc["derived"]["total_area"], 76000)
        self.assertAlmostEqual(recalc["derived"]["far"], 1.24, places=2)
        self.assertAlmostEqual(recalc["derived"]["area_per_bed"], 126.67, places=2)
        self.assertEqual(recalc["derived"]["civil_defense_area"], 4680)
        self.assertAlmostEqual(recalc["derived"]["contingency_cost"], 3225.0, places=2)
        self.assertAlmostEqual(recalc["derived"]["total_investment"], 67725.0, places=2)
        self.assertEqual(recalc["vitals"]["primary_scale_label"], "600 床")
        self.assertIsNotNone(recalc["vitals"]["firr"])
        self.assertIsNotNone(recalc["vitals"]["fnpv"])
        self.assertIsNotNone(recalc["vitals"]["payback_years"])

        # Verify bisection FIRR accuracy: true root lies strictly within ±0.01% of rounded 2-decimal FIRR
        smap = {s["slot_key"]: s for s in self.db.list_slots(hid)}
        cf_res = calc_mod.compute_financial_cashflow(smap, pack_id="hospital")
        self.assertTrue(cf_res["complete"])
        cfs = [y["net_cf"] for y in cf_res["yearly"]]
        npv_lo = calc_mod._npv((cf_res["firr"] - 0.01) / 100.0, cfs)
        npv_hi = calc_mod._npv((cf_res["firr"] + 0.01) / 100.0, cfs)
        self.assertLessEqual(npv_lo * npv_hi, 0.0)

        # Verify all 5 hospital tables T1..T5 exact closures
        tables = calc_mod.build_standard_tables(recalc["slots"], vitals=recalc["vitals"], refs=h_refs, pack_id="hospital")
        self.assertEqual([t["id"] for t in tables], ["T1", "T2", "T3", "T4", "T5"])
        # T2 7 medical departments sum == 52,000; underground 3 items sum == 24,000; grand total == 76,000
        t2_above = [float(r[3].replace(",", "")) for r in tables[1]["rows"][:7]]
        self.assertAlmostEqual(sum(t2_above), 52000.0, places=2)
        t2_under = [float(r[3].replace(",", "")) for r in tables[1]["rows"][8:11]]
        self.assertAlmostEqual(sum(t2_under), 24000.0, places=2)
        self.assertEqual(tables[1]["rows"][-1][3], "76,000")
        # T3 investment total == 67,725.00 with medical equipment separately listed
        self.assertEqual(tables[2]["rows"][-1][2], "67,725.00")
        self.assertIn("大型医疗设备", tables[2]["rows"][4][1])
        # T5 includes FIRR & FNPV
        self.assertIn("FIRR", tables[4]["rows"][-1][1])

        # Verify V8 hospital forbidden terms catch school contamination and fix-all clears it
        self.db.upsert_block(
            hid,
            {
                "id": "blk_ch05_hosp_v8",
                "chapter_id": "ch05",
                "seq": 2,
                "title": "5.2 医疗工艺核查",
                "stage": "ready",
                "owner": "ai",
                "html_content": "<p>本院区拟设30个教学班，生均建筑面积达标，配套标准操场。</p>",
            },
        )
        lint = verify_mod.run_lint(self.db, hid, persist=True)
        v8_hits = [f for f in lint["findings"] if f["rule_id"] == "V8" and f["block_id"] == "blk_ch05_hosp_v8"]
        self.assertGreaterEqual(len(v8_hits), 3)
        fixed = verify_mod.fix_lint_issues(self.db, hid)
        blk_fixed = self.db.get_block(hid, "blk_ch05_hosp_v8")
        self.assertNotIn("教学班", blk_fixed["html_content"])
        self.assertNotIn("生均建筑面积", blk_fixed["html_content"])
        self.assertNotIn("标准操场", blk_fixed["html_content"])

        # Export hospital DOCX and verify 5 schedules (T1..T5), 600 床 cover, 0 '无' leaks, 0 'XXXX'
        _hfname, h_docx = exporter.build_report_docx(self.db, hid)
        hdoc = docx.Document(io.BytesIO(h_docx))
        h_paras = "\n".join(p.text for p in hdoc.paragraphs)
        h_tbls = "\n".join(c.text for t in hdoc.tables for r in t.rows for c in r.cells)
        self.assertIn("600 床", h_tbls)
        self.assertNotIn("办学规模", h_tbls)
        self.assertIn("表 7-3 项目全投资财务现金流量与效益测算表", h_paras)
        self.assertIn("FIRR", h_tbls)
        self.assertNotIn(" 无", h_tbls)
        self.assertNotIn("XXXX", h_paras + h_tbls)

    # ---- 6h. v0.3.0: Quality Moats (ai_baseline_html Migration, Expert Edit Rate, Metamorphic Testing) ----
    def test_quality_metrics_migration_and_metamorphic_both_packs(self) -> None:
        # 1. Simulate legacy pre-v0.3.0 DB without ai_baseline_html -> verify auto-migration via ALTER TABLE!
        legacy = self.db.create_project("旧库迁移验证项目", pack_id="edu-school")
        lid = legacy["id"]
        db_path = self.db.project_db_path(lid)
        # Drop and recreate document_blocks without ai_baseline_html to mimic legacy 8888 DB
        from backend import db as db_mod
        db_mod._BLOCK_SCHEMA_MIGRATED.discard(str(db_path.resolve()))
        conn = sqlite3.connect(str(db_path))
        conn.execute("ALTER TABLE document_blocks RENAME TO document_blocks_old")
        conn.execute(
            """
            CREATE TABLE document_blocks (
                id TEXT PRIMARY KEY, chapter_id TEXT NOT NULL, seq INTEGER NOT NULL DEFAULT 1,
                title TEXT NOT NULL, stage TEXT NOT NULL DEFAULT 'pending', owner TEXT NOT NULL DEFAULT 'ai',
                locked INTEGER NOT NULL DEFAULT 0, html_content TEXT NOT NULL DEFAULT '',
                raw_summary_html TEXT DEFAULT '', is_collapsed INTEGER NOT NULL DEFAULT 0,
                slot_keys_json TEXT DEFAULT '[]', ref_ids_json TEXT DEFAULT '[]',
                blank_meta_json TEXT, verdict_json TEXT, suggestion_json TEXT, updated_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            INSERT INTO document_blocks
            SELECT id, chapter_id, seq, title, stage, owner, locked, html_content,
                   raw_summary_html, is_collapsed, slot_keys_json, ref_ids_json,
                   blank_meta_json, verdict_json, suggestion_json, updated_at
            FROM document_blocks_old
            """
        )
        conn.execute("DROP TABLE document_blocks_old")
        conn.commit()
        conn.close()

        # Reading via WorkbenchDB triggers automatic ALTER TABLE migration
        blk_before = self.db.get_block(lid, "blk_ch01_1")
        self.assertIsNotNone(blk_before)
        self.assertIn("ai_baseline_html", blk_before)

        # Now test HTTP routes: GET /api/packs, GET /metrics/quality, POST /audit/metamorphic on BOTH packs
        self.db.ensure_demo_seeded()
        hosp = self.db.create_project("蜕变测试医院项目", pack_id="hospital")
        hid = hosp["id"]
        for k, v in {
            "bed_count": 600, "site_area": 42000, "above_ground_area": 52000, "underground_area": 24000,
            "eng_cost": 46000, "medical_equip_cost": 12000, "other_cost": 6500,
            "annual_medical_revenue": 14500, "annual_operating_cost": 7200, "duration_months": 24,
        }.items():
            self.db.upsert_slot(hid, k, value=v, status="confirmed", _touch=False)
        calc_mod.recalc_project(self.db, hid, create_suggestions_for_locked=False)

        server = create_server(self.cfg, ai_engine=self.ai, auto_seed_demo=True)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{port}"
        try:
            # GET /api/packs
            with urllib.request.urlopen(f"{base}/api/packs", timeout=10) as r:
                p_res = json.loads(r.read())
                self.assertEqual([p["pack_id"] for p in p_res["packs"][:2]], ["edu-school", "hospital"])

            # Simulate human edit on AI block blk_ch05_1 of liangma-demo -> Expert Edit Rate > 0!
            orig_b = self.db.get_block("liangma-demo", "blk_ch05_1")
            req_edit = urllib.request.Request(
                f"{base}/api/projects/liangma-demo/blocks/blk_ch05_1",
                data=json.dumps({"html_content": orig_b["html_content"] + "<p>总工补充：北侧实验楼屋顶预留光伏荷载与声学隔振详图。</p>"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="PATCH",
            )
            with urllib.request.urlopen(req_edit, timeout=10) as r:
                self.assertEqual(r.status, 200)

            with urllib.request.urlopen(f"{base}/api/projects/liangma-demo/metrics/quality", timeout=10) as r:
                q_res = json.loads(r.read())
                self.assertGreater(q_res["overall_edit_rate_per_1k"], 0.0)
                self.assertGreaterEqual(q_res["edited_blocks"], 1)
                self.assertGreaterEqual(q_res["locked_blocks"], 1)
                self.assertEqual(len(q_res["per_chapter"]), 10)
                ch5_q = next(c for c in q_res["per_chapter"] if c["chapter_id"] == "ch05")
                self.assertGreater(ch5_q["diff_chars"], 0)

            # Regression test (#74): PATCH /blocks/:bid sending BOTH html_content AND locked=1 on an AI block
            # must still switch owner to 'human' and preserve ai_baseline_html (never overwrite baseline!).
            ai_orig_html = "<p>本院区按照三级综合医院标准建设，设置600张床位，统筹门急诊、医技及住院流线。</p>"
            self.db.upsert_block(
                hid,
                {
                    "id": "blk_ch01_ai_edit",
                    "chapter_id": "ch01",
                    "seq": 2,
                    "title": "1.2 建设方案概述",
                    "stage": "ready",
                    "owner": "ai",
                    "locked": False,
                    "html_content": ai_orig_html,
                },
            )
            hosp_edited_html = ai_orig_html + "<p>总工复核：发热门诊严格落实三区两通道独立排风与负压留观病房。</p>"
            req_edit_locked = urllib.request.Request(
                f"{base}/api/projects/{hid}/blocks/blk_ch01_ai_edit",
                data=json.dumps({"html_content": hosp_edited_html, "locked": 1}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="PATCH",
            )
            with urllib.request.urlopen(req_edit_locked, timeout=10) as r:
                self.assertEqual(r.status, 200)
                ed_blk = json.loads(r.read())["block"]
                self.assertEqual(ed_blk["owner"], "human")
                self.assertTrue(ed_blk["locked"])
                self.assertEqual(ed_blk["ai_baseline_html"], ai_orig_html)
                self.assertEqual(ed_blk["html_content"], hosp_edited_html)

            with urllib.request.urlopen(f"{base}/api/projects/{hid}/metrics/quality", timeout=10) as r:
                hq_res = json.loads(r.read())
                self.assertGreater(hq_res["overall_edit_rate_per_1k"], 0.0)
                self.assertEqual(hq_res["edited_blocks"], 1)
                self.assertGreaterEqual(hq_res["locked_blocks"], 1)

            # Metamorphic test on edu-school (liangma-demo) — verify 4/4 PASS & ZERO live DB mutation!
            slots_school_before = {s["slot_key"]: s["value"] for s in self.db.list_slots("liangma-demo")}
            req_mt1 = urllib.request.Request(
                f"{base}/api/projects/liangma-demo/audit/metamorphic",
                data=b"{}",
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req_mt1, timeout=10) as r:
                mt1 = json.loads(r.read())
                self.assertEqual(mt1["pack_id"], "edu-school")
                self.assertEqual(mt1["passed"], 4)
                self.assertEqual(mt1["total"], 4)
                self.assertEqual(mt1["pass_rate"], 100.0)
                self.assertFalse(mt1["db_mutated"])
            slots_school_after = {s["slot_key"]: s["value"] for s in self.db.list_slots("liangma-demo")}
            self.assertEqual(slots_school_before, slots_school_after)

            # Metamorphic test on hospital — verify 4/4 PASS & ZERO live DB mutation!
            slots_hosp_before = {s["slot_key"]: s["value"] for s in self.db.list_slots(hid)}
            req_mt2 = urllib.request.Request(
                f"{base}/api/projects/{hid}/audit/metamorphic",
                data=b"{}",
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req_mt2, timeout=10) as r:
                mt2 = json.loads(r.read())
                self.assertEqual(mt2["pack_id"], "hospital")
                self.assertEqual(mt2["passed"], 4)
                self.assertEqual(mt2["total"], 4)
                self.assertEqual(mt2["pass_rate"], 100.0)
                self.assertFalse(mt2["db_mutated"])
            slots_hosp_after = {s["slot_key"]: s["value"] for s in self.db.list_slots(hid)}
            self.assertEqual(slots_hosp_before, slots_hosp_after)
        finally:
            server.shutdown()
            server.server_close()

    # ---- 7. End-to-End HTTP Server Route Tests ----
    def test_http_server_full_api_lifecycle(self) -> None:
        server = create_server(self.cfg, ai_engine=self.ai, auto_seed_demo=True)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{port}"

        def req(
            method: str,
            path: str,
            payload: Any = None,
            raw_body: Optional[bytes] = None,
            content_type: Optional[str] = None,
        ) -> Tuple[int, bytes, Dict[str, str]]:
            data = raw_body
            hdrs: Dict[str, str] = {}
            if payload is not None:
                data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                hdrs["Content-Type"] = "application/json"
            if content_type:
                hdrs["Content-Type"] = content_type
            r = urllib.request.Request(f"{base}{path}", data=data, headers=hdrs, method=method)
            try:
                with urllib.request.urlopen(r, timeout=30) as resp:
                    return resp.status, resp.read(), dict(resp.headers.items())
            except urllib.error.HTTPError as e:
                return e.code, e.read(), dict(e.headers.items())

        try:
            # 1. Health & both /api/* and /apps/1212zz-writing/api/* prefixes
            st, body, _ = req("GET", "/api/health")
            self.assertEqual(st, 200)
            h = json.loads(body)
            self.assertTrue(h["ok"])
            self.assertTrue(h["ai"]["configured"])

            st2, _, _ = req("GET", "/apps/1212zz-writing/api/projects")
            self.assertEqual(st2, 200)

            # 2. Create new blank project
            st, body, _ = req("POST", "/api/projects", {"name": "朝阳测试学校项目", "location": "北京市朝阳区"})
            self.assertEqual(st, 201)
            pid = json.loads(body)["project"]["id"]

            # 3. Multipart upload .docx -> diffs -> apply-diffs -> recalc
            docx_b = _make_sample_docx_bytes(
                "拟建24班中学，每班45人，总用地面积24000m²，地上建筑面积19200m²，地下建筑面积8228m²，工程费用19669.96万元，工程建设其他费1904.13万元。"
            )
            ctype, mp_body = _build_multipart(
                {"folder_cat": "方案设计提资"},
                [("file", "提资说明.docx", docx_b, "application/vnd.openxmlformats-officedocument.wordprocessingml.document")],
            )
            st, body, _ = req("POST", f"/api/projects/{pid}/files/upload", raw_body=mp_body, content_type=ctype)
            self.assertEqual(st, 201)
            up = json.loads(body)
            fid = up["file"]["id"]
            self.assertGreaterEqual(len(up["diffs"]), 5)

            decisions = [{"diff_id": d["id"], "decision": "adopt"} for d in up["diffs"]]
            st, body, _ = req("POST", f"/api/projects/{pid}/files/{fid}/apply-diffs", {"decisions": decisions})
            self.assertEqual(st, 200)
            applied = json.loads(body)
            self.assertEqual(applied["vitals"]["class_count"], 24)
            self.assertEqual(applied["vitals"]["total_students"], 1080)
            self.assertAlmostEqual(applied["vitals"]["total_investment"], 22652.79, places=2)

            # 4. Slot PATCH lock guard (409 SLOT_LOCKED when frozen) -> unlock -> PATCH & locked block suggestion accept/dismiss
            st, body, _ = req("PATCH", "/api/projects/liangma-demo/slots/class_count", {"value": 30})
            self.assertEqual(st, 409)
            self.assertEqual(json.loads(body)["code"], "SLOT_LOCKED")

            st, body, _ = req("PATCH", "/api/projects/liangma-demo/slots/class_count", {"locked": False})
            self.assertEqual(st, 200)

            st, body, _ = req("PATCH", "/api/projects/liangma-demo/slots/class_count", {"value": 30})
            self.assertEqual(st, 200)
            s_upd = json.loads(body)
            self.assertEqual(s_upd["vitals"]["total_students"], 1350)
            self.assertIn("sensitivity", s_upd)

            st, body, _ = req("GET", "/api/projects/liangma-demo/chapters/ch05")
            ch5 = json.loads(body)
            locked_blk = next(b for b in ch5["blocks"] if b["id"] == "blk_ch05_2")
            self.assertIsNotNone(locked_blk["suggestion"])

            # Accept suggestion via API
            st, body, _ = req("POST", "/api/projects/liangma-demo/blocks/blk_ch05_2/suggestion/accept", {})
            self.assertEqual(st, 200)
            acc = json.loads(body)
            self.assertIsNone(acc["block"]["suggestion"])
            self.assertIn("30 班", acc["block"]["html_content"])

            # PATCH block with optional suggestion (frontend #8 request!)
            st, body, _ = req(
                "PATCH",
                "/api/projects/liangma-demo/blocks/blk_ch05_2",
                {"suggestion": {"id": "sug_br", "reason": "盲审建议", "proposed_html": "<p>补强</p>"}},
            )
            self.assertEqual(st, 200)
            self.assertEqual(json.loads(body)["block"]["suggestion"]["id"], "sug_br")
            self.assertIn("30 班", json.loads(body)["block"]["html_content"])

            # 5. Audit: rubrics creation (including list scope_chapters!) + pin -> new project auto-inherits from review_rubric.yaml!
            custom_q = "屋顶分布式光伏装机与校园建筑一体化设计是否核算发电收益？"
            st, body, _ = req(
                "POST",
                f"/api/projects/{pid}/audit/rubrics",
                {"question": custom_q, "category": "光伏专项", "scope_chapters": ["ch05", "ch07"]},
            )
            self.assertEqual(st, 201)
            rub_created = json.loads(body)["rubric"]
            self.assertEqual(rub_created["scope_chapters"], "ch05,ch07")
            rid = rub_created["id"]

            st, body, _ = req("POST", f"/api/projects/{pid}/audit/rubrics/{rid}/pin", {"pinned": True})
            self.assertEqual(st, 200)
            self.assertTrue(json.loads(body)["yaml_synced"])

            st, body, _ = req("POST", "/api/projects", {"name": "继承常驻清单验证项目"})
            self.assertEqual(st, 201)
            pid2 = json.loads(body)["project"]["id"]
            st, body, _ = req("GET", f"/api/projects/{pid2}/audit/rubrics")
            self.assertEqual(st, 200)
            questions = [r["question"] for r in json.loads(body)["rubrics"]]
            self.assertIn(custom_q, questions)

            # 6. Blind review, Interfaces sign-off, AI chat, slash, write-chapter, waves
            st, body, _ = req("POST", "/api/projects/liangma-demo/audit/blind-review", {"chapter_id": "ch05"})
            self.assertEqual(st, 200)
            self.assertEqual(json.loads(body)["review"]["model"], "deepseek-reasoner")

            st, body, _ = req("GET", "/api/projects/liangma-demo/interfaces")
            self.assertEqual(st, 200)
            ifcs = json.loads(body)["interfaces"]
            self.assertGreaterEqual(len(ifcs), 1)
            ifc_id = ifcs[0]["id"]
            st, body, _ = req("POST", f"/api/projects/liangma-demo/interfaces/{ifc_id}/sign", {"signed_by": "电气总工"})
            self.assertEqual(st, 200)
            self.assertEqual(json.loads(body)["interface"]["status"], "signed")

            st, body, _ = req("POST", "/api/projects/liangma-demo/ai/chat", {"message": "地源热泵补助比例是多少？", "chapter_id": "ch05"})
            self.assertEqual(st, 200)
            self.assertIn("地源热泵", json.loads(body)["reply"])

            st, body, _ = req("POST", "/api/projects/liangma-demo/ai/slash", {"cmd": "/重算", "chapter_id": "ch05"})
            self.assertEqual(st, 200)
            self.assertTrue(json.loads(body)["ok"])

            st, body, _ = req("POST", f"/api/projects/{pid}/ai/write-chapter", {"chapter_id": "ch02", "mode": "full"})
            self.assertEqual(st, 200)
            self.assertTrue(json.loads(body)["lint_summary"]["pass"])

            st, body, _ = req("POST", f"/api/projects/{pid}/ai/waves/start", {})
            self.assertEqual(st, 202)
            st, body, _ = req("GET", f"/api/projects/{pid}/ai/waves/status")
            self.assertEqual(st, 200)
            self.assertEqual(json.loads(body)["job"]["status"], "done")

            # 7. Binary DOCX & Data Request & Review Brief downloads
            st, docx_raw, hdrs = req("GET", "/api/projects/liangma-demo/export/docx")
            self.assertEqual(st, 200)
            self.assertIn("wordprocessingml", hdrs.get("Content-Type", ""))
            self.assertIn("attachment", hdrs.get("Content-Disposition", ""))
            d_obj = docx.Document(io.BytesIO(docx_raw))
            self.assertGreater(len(d_obj.paragraphs), 10)

            st, dr_raw, _ = req("GET", "/api/projects/liangma-demo/export/data-request?format=docx")
            self.assertEqual(st, 200)
            self.assertGreater(len(dr_raw), 2000)

            st, rb_raw, _ = req("GET", "/api/projects/liangma-demo/export/review-brief?format=md")
            self.assertEqual(st, 200)
            self.assertIn("风险分级审校简报", rb_raw.decode("utf-8"))

            # 8. Delete temp project cleanup
            st, body, _ = req("DELETE", f"/api/projects/{pid2}")
            self.assertEqual(st, 200)
            self.assertTrue(json.loads(body)["ok"])
        finally:
            server.shutdown()
            server.server_close()

    # ---- 8. v0.4.0: Industrial Park Pack, Special-Bond DSCR, T1-T5, V8 Dual Guard, MT-P01..P04 & Illustrated DOCX ----
    def test_industrial_park_calc_dscr_v8_metamorphic_and_illustrated_docx(self) -> None:
        packs = self.db.list_packs()
        pack_ids = [p["pack_id"] for p in packs]
        self.assertIn("edu-school", pack_ids)
        self.assertIn("hospital", pack_ids)
        self.assertIn("industrial-park", pack_ids)

        park = self.db.create_project("大兴区智造产业园专项债新建工程", pack_id="industrial-park", location="北京市大兴区")
        pid = park["id"]
        self.assertEqual(park["pack_id"], "industrial-park")

        # Must NOT leak school or hospital core standards
        p_refs = self.db.list_refs(pid)
        self.assertGreaterEqual(len(p_refs), 10)
        self.assertFalse(any("中小学校设计规范" in r["title"] for r in p_refs))
        self.assertFalse(any("综合医院建筑设计规范" in r["title"] for r in p_refs))
        self.assertTrue(any("72号" in r["code"] for r in p_refs))
        self.assertTrue(any("94号" in r["code"] for r in p_refs))

        park_inputs = {
            "site_area_mu": 80,
            "above_ground_area": 96000,
            "underground_area": 24000,
            "factory_area": 72000,
            "rd_office_area": 18000,
            "support_area": 6000,
            "admin_land_ratio_pct": 5.8,
            "building_floors": 5,
            "building_height": 24,
            "eng_cost": 36000,
            "infra_cost": 4800,
            "other_cost": 4200,
            "special_bond_amount": 28000,
            "bond_interest_rate_pct": 3.2,
            "bond_term_years": 10,
            "annual_rent_revenue": 5400,
            "annual_service_revenue": 900,
            "annual_operating_cost": 1350,
            "occupancy_rate_pct": 90,
            "duration_months": 24,
            "seismic_intensity": 8,
            "green_star": "二星级",
            "geotech_bearing": 200,
        }
        for k, v in park_inputs.items():
            self.db.upsert_slot(pid, k, value=v, status="confirmed", owner="human", _touch=False)

        recalc = calc_mod.recalc_project(self.db, pid, create_suggestions_for_locked=False)
        self.assertAlmostEqual(recalc["derived"]["site_area"], 53333.6, places=1)
        self.assertEqual(recalc["derived"]["total_area"], 120000)
        self.assertEqual(recalc["derived"]["leasable_area"], 90000)
        self.assertAlmostEqual(recalc["derived"]["far"], 1.8, places=2)
        self.assertAlmostEqual(recalc["derived"]["contingency_cost"], 2250.0, places=2)
        self.assertAlmostEqual(recalc["derived"]["total_investment"], 47250.0, places=2)
        self.assertAlmostEqual(recalc["derived"]["investment_intensity"], 590.62, delta=0.02)
        self.assertGreaterEqual(recalc["derived"]["dscr"], 1.20)
        self.assertEqual(recalc["vitals"]["primary_scale_label"], "80 亩")
        self.assertIsNotNone(recalc["vitals"]["firr"])
        self.assertIsNotNone(recalc["vitals"]["fnpv"])
        self.assertIsNotNone(recalc["vitals"]["payback_years"])
        self.assertGreaterEqual(recalc["vitals"]["dscr"], 1.20)

        # Verify bisection FIRR root accuracy
        smap = {s["slot_key"]: s for s in self.db.list_slots(pid)}
        cf_res = calc_mod.compute_financial_cashflow(smap, pack_id="industrial-park")
        self.assertTrue(cf_res["complete"])
        self.assertEqual(cf_res["mode"], "special_bond_dscr")
        self.assertTrue(cf_res["dscr_compliant"])
        cfs = [y["net_cf"] for y in cf_res["yearly"]]
        self.assertLessEqual(
            calc_mod._npv((cf_res["firr"] - 0.01) / 100.0, cfs) * calc_mod._npv((cf_res["firr"] + 0.01) / 100.0, cfs),
            0.0,
        )

        # Verify all 5 industrial-park schedules T1..T5 exact closures
        tables = calc_mod.build_standard_tables(recalc["slots"], vitals=recalc["vitals"], refs=p_refs, pack_id="industrial-park")
        self.assertEqual([t["id"] for t in tables], ["T1", "T2", "T3", "T4", "T5"])
        self.assertEqual(tables[1]["rows"][-1][3], "120,000")
        self.assertEqual(tables[2]["rows"][-1][2], "47,250.00")
        self.assertIn("市政管网", tables[2]["rows"][4][1])
        self.assertEqual(tables[4]["summary_metrics"]["mode"], "special_bond_dscr")
        self.assertGreaterEqual(tables[4]["summary_metrics"]["dscr"], 1.20)

        # Verify V8 catches BOTH school & hospital contamination and fix-all clears both
        self.db.upsert_block(
            pid,
            {
                "id": "blk_ch05_park_v8",
                "chapter_id": "ch05",
                "seq": 2,
                "title": "5.2 产业园建筑工艺核查",
                "stage": "ready",
                "owner": "ai",
                "html_content": "<p>本园区拟设24个教学班，并配套三层洁净手术部与住院部设施。</p>",
            },
        )
        lint = verify_mod.run_lint(self.db, pid, persist=True)
        v8_hits = [f for f in lint["findings"] if f["rule_id"] == "V8" and f["block_id"] == "blk_ch05_park_v8"]
        self.assertGreaterEqual(len(v8_hits), 3)
        verify_mod.fix_lint_issues(self.db, pid)
        blk_fixed = self.db.get_block(pid, "blk_ch05_park_v8")
        self.assertNotIn("教学班", blk_fixed["html_content"])
        self.assertNotIn("洁净手术部", blk_fixed["html_content"])
        self.assertNotIn("住院部", blk_fixed["html_content"])

        # Verify MT-P01..P04 metamorphic tests pass 4/4 with ZERO live DB mutation
        slots_before = {s["slot_key"]: s["value"] for s in self.db.list_slots(pid)}
        mt = verify_mod.run_metamorphic_tests(self.db, pid)
        self.assertEqual(mt["pack_id"], "industrial-park")
        self.assertEqual(mt["passed"], 4)
        self.assertEqual(mt["total"], 4)
        self.assertEqual(mt["pass_rate"], 100.0)
        self.assertFalse(mt["db_mutated"])
        self.assertEqual([c["id"] for c in mt["cases"]], ["MT-P01", "MT-P02", "MT-P03", "MT-P04"])
        self.assertEqual(slots_before, {s["slot_key"]: s["value"] for s in self.db.list_slots(pid)})

        # Export illustrated DOCX -> verify 3 embedded high-DPI PNG images (word/media/image*.png) + T1..T5 + captions
        import zipfile
        _pfname, p_docx = exporter.build_report_docx(self.db, pid)
        with zipfile.ZipFile(io.BytesIO(p_docx)) as zf:
            media_pngs = [n for n in zf.namelist() if n.startswith("word/media/") and n.lower().endswith(".png")]
            self.assertEqual(len(media_pngs), 3)
            for mp in media_pngs:
                raw_img = zf.read(mp)
                self.assertTrue(raw_img.startswith(b"\x89PNG\r\n\x1a\n"))
                self.assertGreater(len(raw_img), 5000)

        pdoc = docx.Document(io.BytesIO(p_docx))
        p_paras = "\n".join(p.text for p in pdoc.paragraphs)
        p_tbls = "\n".join(c.text for t in pdoc.tables for r in t.rows for c in r.cells)
        self.assertIn("80 亩", p_tbls)
        self.assertIn("DSCR", p_tbls)
        self.assertIn("图 3-1", p_paras)
        self.assertIn("图 7-1", p_paras)
        self.assertIn("图 7-2", p_paras)
        self.assertNotIn("XXXX", p_paras + p_tbls)
        self.assertNotIn(" 无", p_tbls)

    # ---- 9. v0.4.0: Charts SVG/PNG HTTP Routes & Version Snapshots Diff/Restore Round-Trip ----
    def test_charts_http_svg_png_and_snapshots_diff_restore_roundtrip(self) -> None:
        park = self.db.create_project("快照与图表验证产业园", pack_id="industrial-park", location="北京市大兴区")
        pid = park["id"]
        for k, v in {
            "site_area_mu": 80,
            "above_ground_area": 96000,
            "underground_area": 24000,
            "factory_area": 72000,
            "rd_office_area": 18000,
            "support_area": 6000,
            "eng_cost": 36000,
            "infra_cost": 4800,
            "other_cost": 4200,
            "special_bond_amount": 28000,
            "annual_rent_revenue": 5400,
            "annual_service_revenue": 900,
            "annual_operating_cost": 1350,
            "occupancy_rate_pct": 90,
            "duration_months": 24,
        }.items():
            self.db.upsert_slot(pid, k, value=v, status="confirmed", owner="human", _touch=False)
        calc_mod.recalc_project(self.db, pid, create_suggestions_for_locked=False)

        server = create_server(self.cfg, ai_engine=self.ai, auto_seed_demo=True)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{port}"
        try:
            # 1. GET /api/packs discovers all 3 packs in canonical order
            with urllib.request.urlopen(f"{base}/api/packs", timeout=10) as r:
                packs_res = json.loads(r.read())
                self.assertEqual([p["pack_id"] for p in packs_res["packs"][:3]], ["edu-school", "hospital", "industrial-park"])

            # 2. GET /charts -> 3 crisp SVG charts + valid PNG URLs
            with urllib.request.urlopen(f"{base}/api/projects/{pid}/charts", timeout=10) as r:
                ch_res = json.loads(r.read())
                self.assertEqual(ch_res["pack_id"], "industrial-park")
                self.assertEqual([c["id"] for c in ch_res["charts"]], ["C1", "C2", "C3"])
                for c in ch_res["charts"]:
                    self.assertIn("<svg", c["svg"])
                    self.assertIn("</svg>", c["svg"])
                    self.assertTrue(c["has_png"])
                    self.assertTrue(c["png_url"].endswith(f"{c['id']}.png"))

            # 3. GET /charts/C1.png, C2.png, C3.png -> valid image/png binaries
            for cid in ("C1", "C2", "C3"):
                with urllib.request.urlopen(f"{base}/api/projects/{pid}/charts/{cid}.png", timeout=30) as r:
                    self.assertEqual(r.status, 200)
                    self.assertEqual(r.headers.get("Content-Type"), "image/png")
                    png_raw = r.read()
                    self.assertTrue(png_raw.startswith(b"\x89PNG\r\n\x1a\n"))
                    self.assertGreater(len(png_raw), 5000)

            # 4. Create baseline snapshot -> mutate slot & block -> verify diff -> restore & verify safety snapshot
            orig_blk = self.db.get_block(pid, "blk_ch01_1")
            orig_html = orig_blk["html_content"]
            req_snap = urllib.request.Request(
                f"{base}/api/projects/{pid}/snapshots",
                data=json.dumps({"label": "v1-baseline"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req_snap, timeout=10) as r:
                self.assertEqual(r.status, 201)
                snap_obj = json.loads(r.read())["snapshot"]
                sid = snap_obj["id"]
                self.assertEqual(snap_obj["label"], "v1-baseline")
                self.assertEqual(snap_obj["trigger_type"], "manual")

            # Mutate site_area_mu: 80 -> 95 & modify blk_ch01_1
            req_mut_slot = urllib.request.Request(
                f"{base}/api/projects/{pid}/slots/site_area_mu",
                data=json.dumps({"value": 95}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="PATCH",
            )
            with urllib.request.urlopen(req_mut_slot, timeout=10) as r:
                self.assertEqual(json.loads(r.read())["vitals"]["site_area_mu"], 95)

            req_mut_blk = urllib.request.Request(
                f"{base}/api/projects/{pid}/blocks/blk_ch01_1",
                data=json.dumps({"html_content": orig_html + "<p>临时扩充至95亩方案说明。</p>"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="PATCH",
            )
            with urllib.request.urlopen(req_mut_blk, timeout=10) as r:
                self.assertEqual(r.status, 200)

            # GET diff -> must catch BOTH slot_diffs (site_area_mu: 80 -> 95) AND block_diffs (blk_ch01_1 modified)
            with urllib.request.urlopen(f"{base}/api/projects/{pid}/snapshots/{sid}/diff", timeout=10) as r:
                diff_res = json.loads(r.read())
                mu_diff = next((d for d in diff_res["slot_diffs"] if d["slot_key"] == "site_area_mu"), None)
                self.assertIsNotNone(mu_diff)
                self.assertEqual(mu_diff["snap_val"], 80)
                self.assertEqual(mu_diff["current_val"], 95)
                blk_diff = next((d for d in diff_res["block_diffs"] if d["block_id"] == "blk_ch01_1"), None)
                self.assertIsNotNone(blk_diff)
                self.assertEqual(blk_diff["status"], "modified")
                self.assertGreater(blk_diff["current_chars"], blk_diff["snap_chars"])

            # POST restore -> creates pre_restore safety snapshot & restores site_area_mu=80 and orig_html!
            req_rest = urllib.request.Request(
                f"{base}/api/projects/{pid}/snapshots/{sid}/restore",
                data=b"{}",
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req_rest, timeout=10) as r:
                self.assertEqual(r.status, 200)
                rest_res = json.loads(r.read())
                self.assertEqual(rest_res["restored_snapshot_id"], sid)
                self.assertTrue(rest_res["safety_snapshot_id"].startswith("snap_"))
                self.assertEqual(rest_res["vitals"]["site_area_mu"], 80)
                self.assertEqual(rest_res["vitals"]["primary_scale_label"], "80 亩")
                self.assertAlmostEqual(rest_res["vitals"]["site_area"], 53333.6, places=1)

            self.assertEqual(self.db.get_block(pid, "blk_ch01_1")["html_content"], orig_html)

            with urllib.request.urlopen(f"{base}/api/projects/{pid}/snapshots", timeout=10) as r:
                snaps = json.loads(r.read())["snapshots"]
                self.assertGreaterEqual(len(snaps), 2)
                self.assertTrue(any(s["trigger_type"] == "pre_restore" for s in snaps))
        finally:
            server.shutdown()
            server.server_close()

    # ---- 10. v0.5.0: Live-Formula Excel (.xlsx) Workbook across ALL 3 Industry Packs ----
    def test_v050_live_formula_xlsx_all_three_packs(self) -> None:
        self.db.ensure_demo_seeded()

        hosp = self.db.create_project("海淀三甲医院公式模型验证", pack_id="hospital", location="北京市海淀区")
        hid = hosp["id"]
        for k, v in {
            "bed_count": 600, "outpatient_daily": 2400, "site_area": 42000, "above_ground_area": 52000,
            "underground_area": 24000, "building_floors": 9, "building_height": 42, "eng_cost": 46000,
            "medical_equip_cost": 12000, "other_cost": 6500, "annual_medical_revenue": 14500,
            "annual_operating_cost": 7200, "duration_months": 24,
        }.items():
            self.db.upsert_slot(hid, k, value=v, status="confirmed", owner="human", _touch=False)

        park = self.db.create_project("大兴智造园专项债公式验证", pack_id="industrial-park", location="北京市大兴区")
        pid = park["id"]
        for k, v in {
            "site_area_mu": 80, "above_ground_area": 96000, "underground_area": 24000,
            "factory_area": 72000, "rd_office_area": 18000, "support_area": 6000,
            "admin_land_ratio_pct": 5.8, "building_floors": 5, "building_height": 24,
            "eng_cost": 36000, "infra_cost": 4800, "other_cost": 4200, "special_bond_amount": 28000,
            "bond_interest_rate_pct": 3.2, "bond_term_years": 10, "annual_rent_revenue": 5400,
            "annual_service_revenue": 900, "annual_operating_cost": 1350, "occupancy_rate_pct": 90,
            "duration_months": 24,
        }.items():
            self.db.upsert_slot(pid, k, value=v, status="confirmed", owner="human", _touch=False)

        expected_sheets = [
            "01_项目参数总览",
            "02_T1_指标对标表",
            "03_T2_功能面积分配表",
            "04_T3_投资估算表",
            "05_T4_资金筹措与分年计划",
            "06_T5_12年现金流与财务评价",
            "07_敏感性分析矩阵",
        ]
        bad_tokens = ("#REF!", "#DIV/0!", "#VALUE!", "#NAME?", "#N/A")

        for proj_id, pack_id in [("liangma-demo", "edu-school"), (hid, "hospital"), (pid, "industrial-park")]:
            fname, raw = excel_exporter.build_financial_xlsx(self.db, proj_id)
            self.assertTrue(fname.endswith(".xlsx"))
            self.assertTrue(raw.startswith(b"PK\x03\x04"))
            wb = openpyxl.load_workbook(io.BytesIO(raw), data_only=False)
            self.assertEqual(wb.sheetnames, expected_sheets)

            all_formulas: List[str] = []
            for sname in wb.sheetnames:
                ws = wb[sname]
                for row in ws.iter_rows(values_only=True):
                    for cell_v in row:
                        if cell_v is None:
                            continue
                        sval = str(cell_v)
                        for bt in bad_tokens:
                            self.assertNotIn(bt, sval, f"Found {bt} in {pack_id}/{sname}: {sval}")
                        if sval.startswith("="):
                            all_formulas.append(sval)

            joined = "\n".join(all_formulas)
            self.assertGreater(len(all_formulas), 80, f"{pack_id} expected >80 live formulas, got {len(all_formulas)}")
            self.assertIn("=SUM(", joined)
            self.assertIn("=ROUND(", joined)
            self.assertIn("=IF(", joined)
            self.assertIn("NPV(", joined)

            if pack_id in {"hospital", "industrial-park"}:
                self.assertIn("IRR(F5:F16)", joined)
            if pack_id == "industrial-park":
                self.assertIn("SUM(K7:K16)/SUM(J7:J16)", joined)
                self.assertIn("<=0.07", joined)
                self.assertIn(">=1.2", joined)
            if pack_id == "edu-school":
                self.assertIn("ABS(SUM(E5:E16))<0.01", joined)

    # ---- 11. v0.5.0: HTTP /export/xlsx, /export/archive-zip & Real Chunked SSE /ai/chat/stream ----
    def test_v050_archive_zip_and_sse_streaming_http(self) -> None:
        park = self.db.create_project("v050归档与流式验证产业园", pack_id="industrial-park", location="北京市大兴区")
        pid = park["id"]
        for k, v in {
            "site_area_mu": 80, "above_ground_area": 96000, "underground_area": 24000,
            "factory_area": 72000, "rd_office_area": 18000, "support_area": 6000,
            "admin_land_ratio_pct": 5.8, "eng_cost": 36000, "infra_cost": 4800, "other_cost": 4200,
            "special_bond_amount": 28000, "bond_interest_rate_pct": 3.2, "bond_term_years": 10,
            "annual_rent_revenue": 5400, "annual_service_revenue": 900, "annual_operating_cost": 1350,
            "occupancy_rate_pct": 90, "duration_months": 24,
        }.items():
            self.db.upsert_slot(pid, k, value=v, status="confirmed", owner="human", _touch=False)
        calc_mod.recalc_project(self.db, pid, create_suggestions_for_locked=False)

        server = create_server(self.cfg, ai_engine=self.ai, auto_seed_demo=True)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{port}"
        try:
            # 1. GET /export/xlsx
            with urllib.request.urlopen(f"{base}/api/projects/{pid}/export/xlsx", timeout=20) as r:
                self.assertEqual(r.status, 200)
                self.assertIn("spreadsheetml.sheet", r.headers.get("Content-Type", ""))
                self.assertIn("attachment", r.headers.get("Content-Disposition", ""))
                xlsx_raw = r.read()
                wb = openpyxl.load_workbook(io.BytesIO(xlsx_raw), data_only=False)
                self.assertEqual(len(wb.sheetnames), 7)

            # 2. GET /export/archive-zip
            with urllib.request.urlopen(f"{base}/api/projects/{pid}/export/archive-zip", timeout=30) as r:
                self.assertEqual(r.status, 200)
                self.assertEqual(r.headers.get("Content-Type"), "application/zip")
                self.assertIn("attachment", r.headers.get("Content-Disposition", ""))
                zip_raw = r.read()
                self.assertTrue(zip_raw.startswith(b"PK\x03\x04"))

            with zipfile.ZipFile(io.BytesIO(zip_raw)) as zf:
                names = set(zf.namelist())
                expected_members = {
                    "00_交付清单与元数据_manifest.json",
                    "01_可行性研究报告_报批详稿.docx",
                    "02_投资估算与财务评价底稿_公式版.xlsx",
                    "03_客户补充提资与确认单.docx",
                    "04_风险分级审校简报.md",
                    "05_图表原图/图3-1_面积构成.png",
                    "05_图表原图/图7-1_投资构成.png",
                    "05_图表原图/图7-2_12年现金流.png",
                }
                self.assertTrue(expected_members.issubset(names), f"Missing archive members: {expected_members - names}")

                manifest = json.loads(zf.read("00_交付清单与元数据_manifest.json").decode("utf-8"))
                self.assertEqual(manifest["project_id"], pid)
                self.assertEqual(manifest["pack_id"], "industrial-park")
                self.assertEqual(manifest["version"], backend_pkg.__version__)
                self.assertEqual(manifest["tables_count"], 5)
                self.assertEqual(manifest["charts_count"], 3)

                # Verify nested DOCX opens cleanly with 3 PNGs
                rep_bytes = zf.read("01_可行性研究报告_报批详稿.docx")
                self.assertGreater(len(docx.Document(io.BytesIO(rep_bytes)).paragraphs), 10)
                with zipfile.ZipFile(io.BytesIO(rep_bytes)) as dzip:
                    d_pngs = [n for n in dzip.namelist() if n.startswith("word/media/") and n.endswith(".png")]
                    self.assertEqual(len(d_pngs), 3)

                # Verify nested XLSX opens cleanly with 7 sheets
                wb2 = openpyxl.load_workbook(io.BytesIO(zf.read("02_投资估算与财务评价底稿_公式版.xlsx")), data_only=False)
                self.assertEqual(len(wb2.sheetnames), 7)

                # Verify nested Data Request DOCX & Review Brief MD & 3 raw PNGs
                self.assertGreater(len(docx.Document(io.BytesIO(zf.read("03_客户补充提资与确认单.docx"))).paragraphs), 1)
                self.assertIn("风险分级审校简报", zf.read("04_风险分级审校简报.md").decode("utf-8"))
                for pth in (
                    "05_图表原图/图3-1_面积构成.png",
                    "05_图表原图/图7-1_投资构成.png",
                    "05_图表原图/图7-2_12年现金流.png",
                ):
                    img_b = zf.read(pth)
                    self.assertTrue(img_b.startswith(b"\x89PNG\r\n\x1a\n"))
                    self.assertGreater(len(img_b), 5000)

            # 3. POST /api/projects/:id/ai/chat/stream (both /api/* and /apps/1212zz-writing/api/*)
            for prefix in ("/api", "/apps/1212zz-writing/api"):
                req_sse = urllib.request.Request(
                    f"{base}{prefix}/projects/{pid}/ai/chat/stream",
                    data=json.dumps({"message": "请核对专项债 DSCR 与 7% 配套红线", "chapter_id": "ch07"}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req_sse, timeout=15) as r:
                    self.assertEqual(r.status, 200)
                    self.assertIn("text/event-stream", r.headers.get("Content-Type", ""))
                    self.assertEqual(r.headers.get("X-Accel-Buffering"), "no")
                    raw_sse = r.read().decode("utf-8")

                events = []
                for chunk in raw_sse.strip().split("\n\n"):
                    for ln in chunk.splitlines():
                        if ln.startswith("data: "):
                            events.append(json.loads(ln[6:]))

                etypes = [e["type"] for e in events]
                self.assertEqual(etypes[0], "meta")
                self.assertIn("thinking", etypes)
                self.assertGreaterEqual(etypes.count("delta"), 2)
                self.assertEqual(etypes[-1], "done")
                self.assertIn("DSCR=1.29×", events[-1]["reply"])

            # Verify streamed conversation persisted to chat_messages (including interactive actions!)
            msgs = self.db.list_chat_messages(pid)
            a_msg = next((m for m in msgs if m["role"] == "assistant" and "DSCR=1.29×" in m["content"]), None)
            self.assertIsNotNone(a_msg)
            self.assertTrue(len((a_msg.get("meta") or {}).get("actions") or []) >= 1)

            # Empty message returns 400 JSON cleanly before opening stream
            req_bad = urllib.request.Request(
                f"{base}/api/projects/{pid}/ai/chat/stream",
                data=json.dumps({"message": "   "}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(req_bad, timeout=10)
            self.assertEqual(ctx.exception.code, 400)
        finally:
            server.shutdown()
            server.server_close()

    # ---- 12. v0.6.0: StandardsGraphEngine (<20ms), Neighbor Expansion & Chapter Precedence Pruning ----
    def test_v060_standards_graph_precedence_and_sub20ms_lookup(self) -> None:
        # Build a clean STANDARD_JSONL_RUNTIME_V1 fixture in temp packs dir to test every edge type
        tmp_packs = self.tmpdir / "test_jsonl_packs"
        edu_dir = tmp_packs / "edu-school"
        gb_dir = edu_dir / "jsonl_standards" / "GB-50099-2011"
        rf_dir = edu_dir / "jsonl_standards" / "JING-RENFANG-2020-106"
        gb_dir.mkdir(parents=True, exist_ok=True)
        rf_dir.mkdir(parents=True, exist_ok=True)

        (gb_dir / "standard.json").write_text(
            json.dumps(
                {
                    "metadata": {"standard_code": "GB 50099-2011", "standard_title": "中小学校设计规范", "aliases": ["GB50099-2011"]},
                    "runtime_contract": {"database": "DERIVED_NOT_STORED"},
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        (gb_dir / "mind_map.jsonl").write_text(
            json.dumps({"node_id": "MM-4-3-2", "clause_no": "4.3.2", "title": "主要教学用房层数限制", "business_path": "4 场地和总平面 → 4.3 总平面 → 4.3.2"}, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        (gb_dir / "sources.jsonl").write_text(
            "\n".join(
                [
                    json.dumps({"source_text_id": "STX-4-3-2", "source_kind": "clause", "clause_no": "4.3.2", "normalized_text_candidate": "各类小学的主要教学用房不应设在四层以上，各类中学的主要教学用房不应设在五层以上，建筑高度宜≤24m。", "pdf_pages": [17]}, ensure_ascii=False),
                    json.dumps({"source_text_id": "EXP-4-3-2", "source_kind": "explanation", "clause_no": "4.3.2", "normalized_text_candidate": "为保障中小学生课间上下楼安全与紧急疏散速度，严格限定教学楼层数上限。", "pdf_pages": [86]}, ensure_ascii=False),
                ]
            ) + "\n",
            encoding="utf-8",
        )
        (gb_dir / "rules.jsonl").write_text(
            json.dumps({"rule_id": "R-4-3-2", "source_text_id": "STX-4-3-2", "clause_no": "4.3.2", "modality": "MANDATORY"}, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        (gb_dir / "tables.jsonl").write_text(
            json.dumps({"table_id": "TBL-5-1-1", "table_no": "表 5.1.1", "title": "普通教室使用面积指标表", "headers": ["学校类型", "每班人数", "生均使用面积(m²)"], "rows": [["小学", "40", "1.36"], ["中学", "45", "1.39"]], "pdf_pages": [21]}, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        (gb_dir / "formulas.jsonl").write_text("", encoding="utf-8")
        (gb_dir / "relations.jsonl").write_text(
            "\n".join(
                [
                    json.dumps({"source_id": "EXP-4-3-2", "target_id": "STX-4-3-2", "relation_type": "EXPLAINS"}, ensure_ascii=False),
                    json.dumps({"source_id": "R-4-3-2", "target_id": "TBL-5-1-1", "relation_type": "USES_TABLE"}, ensure_ascii=False),
                    json.dumps({"source_id": "R-4-3-2", "target_id": "COND-1", "relation_type": "CONDITIONAL_ON", "note": "仅适用于主要教学用房（普通教室与实验室）"}, ensure_ascii=False),
                    json.dumps({"source_id": "R-4-3-2", "target_id": "ch05", "relation_type": "SUPPORTS_REPORT_SECTION"}, ensure_ascii=False),
                ]
            ) + "\n",
            encoding="utf-8",
        )

        (rf_dir / "standard.json").write_text(
            json.dumps({"metadata": {"standard_code": "京人防发〔2020〕106号", "standard_title": "北京市结合民用建筑修建防空地下室审批管理规定"}}, ensure_ascii=False),
            encoding="utf-8",
        )
        (rf_dir / "mind_map.jsonl").write_text(
            json.dumps({"node_id": "MM-RF-1", "clause_no": "1", "title": "人防面积配建比例", "business_path": "京人防发〔2020〕106号 → 第1条"}, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        (rf_dir / "sources.jsonl").write_text(
            json.dumps({"source_text_id": "STX-RF-1", "source_kind": "clause", "clause_no": "1", "normalized_text_candidate": "北京市新建民用建筑规划容积率≤1.5时，应按地上总建筑面积的9%配建防空地下室。", "pdf_pages": [1]}, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        (rf_dir / "rules.jsonl").write_text(
            json.dumps({"rule_id": "R-RF-1", "source_text_id": "STX-RF-1", "clause_no": "1", "modality": "MANDATORY"}, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        (rf_dir / "formulas.jsonl").write_text(
            json.dumps({"formula_id": "FRM-RF-9PCT", "formula_name": "北京人防配建面积公式", "linear_expression": "civil_defense_area >= above_ground_area * 0.09", "pdf_pages": [1]}, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        (rf_dir / "tables.jsonl").write_text("", encoding="utf-8")
        (rf_dir / "relations.jsonl").write_text(
            "\n".join(
                [
                    json.dumps({"source_id": "STX-RF-1", "target_id": "FRM-RF-9PCT", "relation_type": "USES_FORMULA"}, ensure_ascii=False),
                    json.dumps({"source_id": "STX-RF-1", "target_id": "EXC-RF-1", "relation_type": "HAS_EXCEPTION", "note": "地质条件受限且经区人防办批准的，可申请易地建设"}, ensure_ascii=False),
                    json.dumps({"source_id": "STX-RF-1", "target_id": "ch03", "relation_type": "SUPPORTS_REPORT_SECTION"}, ensure_ascii=False),
                ]
            ) + "\n",
            encoding="utf-8",
        )
        (edu_dir / "standard_precedence.yaml").write_text(
            """
pack_id: edu-school
version: "0.6.0"
supersedes:
  - old_code: "GB 50016-2014"
    new_code: "GB 55037-2022"
    new_title: "建筑防火通用规范"
    reason: "全文强制替代旧版"
local_overrides_national:
  - id: "LOV-BJ-RF106"
    local_code: "京人防发〔2020〕106号"
    national_code: "GB 50038-2005"
    alert_badge: "⚡ 优先适用：京人防发〔2020〕106号 优先于 GB 50038-2005（北京9%配建底线）"
    rule_summary: "北京地区优先按地上总建面9%核定配建人防面积。"
    chapter_scope: ["ch03", "ch05"]
chapter_pruning_map:
  ch05:
    chapter_title: "第5章 项目建设方案"
    pruning_summary: "102本 -> 5本核心建筑/消防/人防规范"
    priority_standards:
      - code: "GB 50099-2011"
        title: "中小学校设计规范"
        key_clauses: ["4.3.2"]
      - code: "京人防发〔2020〕106号"
        title: "北京市人防审批规定"
        key_clauses: ["1"]
    superseded_watch: ["GB 50016-2014"]
    local_overrides: ["LOV-BJ-RF106"]
""",
            encoding="utf-8",
        )

        engine = StandardsGraphEngine(tmp_packs)
        # Warm cache once, then assert <20ms lookup across normalized code variants!
        _ = engine.get_clause_graph("edu-school", "GB 50099-2011", "4.3.2")
        for code_var, cl_var in [("GB 50099-2011", "4.3.2"), ("GB50099-2011", "§4.3.2"), ("GB 50099—2011", "第4.3.2条")]:
            res = engine.get_clause_graph("edu-school", code_var, cl_var)
            self.assertLess(res["latency_ms"], 20.0)
            self.assertEqual(len(res["clauses"]), 1)
            cl = res["clauses"][0]
            self.assertEqual(cl["modality"], "MANDATORY")
            self.assertIn("4.3.2", cl["business_path"])
            self.assertEqual(len(cl["explains"]), 1)
            self.assertEqual(len(cl["tables"]), 1)
            self.assertEqual(cl["tables"][0]["table_no"], "表 5.1.1")
            self.assertEqual(len(cl["conditions"]), 1)

        # Verify USES_FORMULA, HAS_EXCEPTION & local_overrides_national precedence notes
        rf_res = engine.get_clause_graph("edu-school", "京人防发〔2020〕106号")
        self.assertEqual(len(rf_res["clauses"]), 1)
        rf_cl = rf_res["clauses"][0]
        self.assertEqual(len(rf_cl["formulas"]), 1)
        self.assertIn("0.09", rf_cl["formulas"][0]["linear_expression"])
        self.assertEqual(len(rf_cl["exceptions"]), 1)
        self.assertTrue(any("GB 50038-2005" in pn["text"] for pn in rf_cl["precedence_notes"]))

        # Verify chapter pruning and graceful non-crash on packs without JSONL dirs
        pruned = engine.prune_standards_for_chapter("edu-school", "ch05")
        self.assertEqual(len(pruned["priority_standards"]), 2)
        self.assertEqual(len(pruned["superseded_warnings"]), 1)
        self.assertEqual(len(pruned["local_overrides"]), 1)
        hosp_res = engine.search_clauses("hospital", query="床位")
        self.assertEqual(hosp_res["clauses"], [])

        # Also validate real repo packs/edu-school/standard_precedence.yaml & 5 JSONL packs load cleanly (<20ms)!
        repo_engine = StandardsGraphEngine(_REPO_ROOT / "packs")
        repo_prec = repo_engine.get_precedence("edu-school")
        self.assertGreaterEqual(len(repo_prec["chapter_pruning_map"]), 10)
        self.assertGreaterEqual(len(repo_prec["local_overrides_national"]), 3)
        self.assertEqual(len(repo_engine.list_loaded_standards("edu-school")), 5)
        real_gb = repo_engine.get_clause_graph("edu-school", "GB 50099-2011", "4.3.2")
        self.assertLess(real_gb["latency_ms"], 20.0)
        self.assertEqual(len(real_gb["clauses"]), 1)
        self.assertGreaterEqual(len(real_gb["clauses"][0]["explains"]), 1)
        self.assertGreaterEqual(len(real_gb["clauses"][0]["tables"]), 1)
        real_rf = repo_engine.get_clause_graph("edu-school", "京人防发〔2020〕106号", "2.1")
        self.assertLess(real_rf["latency_ms"], 20.0)
        self.assertGreaterEqual(len(real_rf["clauses"][0]["formulas"]), 1)
        self.assertTrue(any("GB 50038-2005" in pn["text"] for pn in real_rf["precedence_notes"]))

    # ---- 13. v0.6.0: Batch Multi-File Upload, Blind-Review Patch Loop (V7 Lock) & Branded Cover DOCX ----
    def test_v060_batch_upload_blind_review_patch_and_custom_cover_docx(self) -> None:
        self.db.ensure_demo_seeded()
        server = create_server(self.cfg, ai_engine=self.ai, auto_seed_demo=True)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{port}"
        try:
            # 1. /refs/precedence & /refs/graph HTTP endpoints
            with urllib.request.urlopen(f"{base}/api/projects/liangma-demo/refs/precedence?chapter_id=ch05", timeout=10) as r:
                self.assertEqual(r.status, 200)
                pr = json.loads(r.read())
                self.assertIn("supersedes", pr)
                self.assertIn("chapter_pruned", pr)

            with urllib.request.urlopen(f"{base}/api/projects/liangma-demo/refs/graph?chapter_id=ch05", timeout=10) as r:
                self.assertEqual(r.status, 200)
                gr = json.loads(r.read())
                self.assertIn("clauses", gr)
                self.assertIn("latency_ms", gr)

            # 2. Multi-file batch upload with repeated 'files' multipart field & folder_cat=auto
            req_np = urllib.request.Request(
                f"{base}/api/projects",
                data=json.dumps({"name": "批量提资验收学校", "pack_id": "edu-school"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req_np, timeout=10) as r:
                pid = json.loads(r.read())["project"]["id"]

            f1 = _make_sample_docx_bytes("立项批复：拟建36班中学，每班45人，规划总用地面积32000m²。")
            f2 = _make_sample_docx_bytes("建筑方案提资：地上建筑面积28000m²，地下建筑面积9000m²，工程费用26000万元，工程建设其他费3200万元。")
            f3 = _make_sample_docx_bytes("专家评审纪要v2变更：地下建筑面积调整为11000m²，建设工期24个月。")
            ctype, mp_body = _build_multipart(
                {"folder_cat": "auto"},
                [
                    ("files", "01_发改立项与规划条件批复.docx", f1, "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
                    ("files", "02_建筑方案设计提资.docx", f2, "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
                    ("files", "03_专家评审会优化纪要_v2变更.docx", f3, "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
                ],
            )
            req_batch = urllib.request.Request(
                f"{base}/api/projects/{pid}/files/upload-batch",
                data=mp_body,
                headers={"Content-Type": ctype},
                method="POST",
            )
            with urllib.request.urlopen(req_batch, timeout=20) as r:
                self.assertEqual(r.status, 201)
                bres = json.loads(r.read())
                self.assertEqual(bres["uploaded_count"], 3)
                self.assertEqual(bres["errors"], [])
                cats = [x["folder_cat"] for x in bres["files"]]
                self.assertEqual(cats, ["立项与规划批复", "方案设计提资", "专家评审纪要"])
                self.assertGreaterEqual(bres["total_diffs"], 5)

            # 3. Blind-review apply-patch on LOCKED block blk_ch05_2 -> V7 lock MUST preserve html_content!
            orig_locked = self.db.get_block("liangma-demo", "blk_ch05_2")
            self.assertTrue(orig_locked["locked"])
            orig_html = orig_locked["html_content"]

            req_patch = urllib.request.Request(
                f"{base}/api/projects/liangma-demo/audit/blind-review/apply-patch",
                data=json.dumps(
                    {
                        "chapter_id": "ch05",
                        "block_id": "blk_ch05_2",
                        "finding_title": "补充教学楼层数与控高强条核查",
                        "finding_detail": "须明确引用 GB 50099-2011 §4.3.2 核验中学主要教学用房不超过五层。",
                        "standard_code": "GB 50099-2011",
                        "clause_no": "4.3.2",
                    }
                ).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req_patch, timeout=15) as r:
                self.assertEqual(r.status, 200)
                pres = json.loads(r.read())
                self.assertEqual(pres["block_id"], "blk_ch05_2")
                self.assertTrue(pres["locked"])
                self.assertEqual(pres["suggestion"]["source"], "blind_review")
                self.assertIn("proposed_html", pres["suggestion"])

            # Verify locked block's live html_content was NOT mutated before human accept!
            after_patch_blk = self.db.get_block("liangma-demo", "blk_ch05_2")
            self.assertEqual(after_patch_blk["html_content"], orig_html)
            self.assertIsNotNone(after_patch_blk["suggestion"])

            # Human clicks Accept Suggestion -> block updates cleanly!
            req_acc = urllib.request.Request(
                f"{base}/api/projects/liangma-demo/blocks/blk_ch05_2/suggestion/accept",
                data=b"{}",
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req_acc, timeout=10) as r:
                self.assertEqual(r.status, 200)
                acc_blk = json.loads(r.read())["block"]
                self.assertIsNone(acc_blk["suggestion"])
                self.assertIn("GB 50099-2011", acc_blk["html_content"])

            # 4. Custom Word Report Cover & Typography Settings -> Verified in exported .docx!
            custom_cfg = {
                "client_org": "北京市丰台区教育委员会",
                "author_org": "1212zz 智能工程咨询研究院",
                "qualification_grade": "工程咨询单位甲级资信（建筑）",
                "project_code": "FT-LZ-2026-001",
                "report_date": "2026年12月",
                "typography_preset": "modern_yahei",
            }
            req_es = urllib.request.Request(
                f"{base}/api/projects/liangma-demo/settings/export",
                data=json.dumps(custom_cfg, ensure_ascii=False).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="PATCH",
            )
            with urllib.request.urlopen(req_es, timeout=10) as r:
                self.assertEqual(r.status, 200)
                es_saved = json.loads(r.read())
                for k, v in custom_cfg.items():
                    self.assertEqual(es_saved[k], v)

            with urllib.request.urlopen(f"{base}/api/projects/liangma-demo/settings/export", timeout=10) as r:
                es_get = json.loads(r.read())
                self.assertEqual(es_get["project_code"], "FT-LZ-2026-001")
                self.assertEqual(es_get["typography_preset"], "modern_yahei")

            with urllib.request.urlopen(f"{base}/api/projects/liangma-demo/export/docx", timeout=20) as r:
                self.assertEqual(r.status, 200)
                branded_docx = r.read()

            bdoc = docx.Document(io.BytesIO(branded_docx))
            all_text = "\n".join(
                [p.text for p in bdoc.paragraphs]
                + [c.text for t in bdoc.tables for row in t.rows for c in row.cells]
                + [p.text for sec in bdoc.sections for p in sec.header.paragraphs]
            )
            for expected_str in (
                "北京市丰台区教育委员会",
                "1212zz 智能工程咨询研究院",
                "工程咨询单位甲级资信（建筑）",
                "FT-LZ-2026-001",
                "2026年12月",
            ):
                self.assertIn(expected_str, all_text)
            # Confirm modern_yahei applied to Normal style
            self.assertEqual(bdoc.styles["Normal"].font.name, "Microsoft YaHei")
        finally:
            server.shutdown()
            server.server_close()

    # ---- 14. v0.7.0: 4-Type Full-Chain Provenance Engine (All 3 Industry Packs) ----
    def test_v070_four_type_provenance_all_packs(self) -> None:
        from backend import provenance as provenance_mod

        self.db.ensure_demo_seeded()
        server = create_server(self.cfg, ai_engine=self.ai, auto_seed_demo=True)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{port}"
        try:
            # 1. Full 4-type provenance on edu-school (liangma-demo)
            with urllib.request.urlopen(f"{base}/api/projects/liangma-demo/provenance?category=all", timeout=15) as r:
                self.assertEqual(r.status, 200)
                prov = json.loads(r.read())

            self.assertEqual(prov["pack_id"], "edu-school")
            self.assertGreater(prov["counts"]["fact"], 0)
            self.assertGreaterEqual(prov["counts"]["formula"], 10)
            self.assertGreater(prov["counts"]["constraint"], 0)
            self.assertGreaterEqual(prov["counts"]["other"], 2)

            # Fact: eng_cost has multi-round v1 -> v2 diff history and chapter usage
            eng_fact = next((f for f in prov["facts"] if f["slot_key"] == "eng_cost"), None)
            self.assertIsNotNone(eng_fact)
            self.assertGreaterEqual(len(eng_fact["history"]), 2)
            self.assertTrue(any(str(h.get("new_val")) == "20491.64" for h in eng_fact["history"]))
            self.assertTrue(any(u["chapter_id"] == "ch07" for u in eng_fact["used_in_chapters"]))

            # Formula: civil_defense_area live substitution & 京人防发〔2020〕106号 basis
            cd_f = next((f for f in prov["formulas"] if f["slot_key"] == "civil_defense_area"), None)
            self.assertIsNotNone(cd_f)
            self.assertIn("air_defense_area", cd_f["aliases"])
            self.assertIn("19,200 × 9% = 1,728", cd_f["substituted_expr"])
            self.assertIn("106号", cd_f["standard_ref"]["code"])
            self.assertEqual(cd_f["upstream_inputs"][0]["slot_key"], "above_ground_area")

            # Formula: total_investment recursive multi-hop upstream chain -> contingency_cost -> eng_cost
            inv_f = next((f for f in prov["formulas"] if f["slot_key"] == "total_investment"), None)
            self.assertIsNotNone(inv_f)
            cont_node = next((u for u in inv_f["upstream_inputs"] if u["slot_key"] == "contingency_cost"), None)
            self.assertIsNotNone(cont_node)
            self.assertEqual(cont_node["kind"], "formula")
            self.assertTrue(any(sub["slot_key"] == "eng_cost" for sub in cont_node.get("upstream_inputs") or []))

            # Alias focus resolution: slot_key=air_defense_area -> civil_defense_area formula
            with urllib.request.urlopen(
                f"{base}/api/projects/liangma-demo/provenance?category=formula&slot_key=air_defense_area", timeout=10
            ) as r:
                f_alias = json.loads(r.read())
                self.assertEqual(f_alias["focus"]["category"], "formula")
                self.assertEqual(f_alias["focus"]["item"]["slot_key"], "civil_defense_area")
                self.assertEqual(f_alias["facts"], [])  # category=formula filtered cleanly
                self.assertGreater(f_alias["counts"]["fact"], 0)  # counts still reflect full totals

            # Constraint focus resolution: GB 50099-2011 §4.3.2 -> JSONL clause + affected_blocks
            qs = urllib.parse.urlencode({"category": "constraint", "code": "GB 50099-2011", "clause": "4.3.2"})
            with urllib.request.urlopen(f"{base}/api/projects/liangma-demo/provenance?{qs}", timeout=10) as r:
                c_res = json.loads(r.read())
                self.assertIsNotNone(c_res["focus"])
                self.assertEqual(c_res["focus"]["category"], "constraint")
                c_item = c_res["focus"]["item"]
                self.assertEqual(c_item["clause_no"], "4.3.2")
                self.assertTrue(any(a["block_id"] == "blk_ch05_1" for a in c_item["affected_blocks"]))

            # Block focus resolution: blk_ch05_2 (locked human block)
            with urllib.request.urlopen(
                f"{base}/api/projects/liangma-demo/provenance?block_id=blk_ch05_2", timeout=10
            ) as r:
                b_res = json.loads(r.read())
                self.assertEqual(b_res["focus"]["category"], "other")
                self.assertEqual(b_res["focus"]["item"]["block_id"], "blk_ch05_2")
                self.assertTrue(b_res["focus"]["item"]["locked"])
                self.assertGreaterEqual(len(b_res["focus"]["related"]["facts"]), 1)
        finally:
            server.shutdown()
            server.server_close()

        # 2. Verify provenance on hospital pack (area_per_bed + FIRR + FNPV)
        hosp = self.db.create_project("溯源验证综合医院", pack_id="hospital")
        hid = hosp["id"]
        for k, v in {
            "bed_count": 600, "site_area": 42000, "above_ground_area": 52000, "underground_area": 24000,
            "eng_cost": 46000, "medical_equip_cost": 12000, "other_cost": 6500,
            "annual_medical_revenue": 14500, "annual_operating_cost": 7200, "duration_months": 24,
        }.items():
            self.db.upsert_slot(hid, k, value=v, status="confirmed", owner="human", _touch=False)
        calc_mod.recalc_project(self.db, hid, create_suggestions_for_locked=False)
        h_prov = provenance_mod.build_project_provenance(self.db, hid, category="all")
        h_fkeys = {f["slot_key"]: f for f in h_prov["formulas"]}
        self.assertIn("area_per_bed", h_fkeys)
        self.assertIn("firr", h_fkeys)
        self.assertIn("fnpv", h_fkeys)
        self.assertIn("建标 110-2021", h_fkeys["area_per_bed"]["standard_ref"]["code"])
        self.assertIsNotNone(h_fkeys["firr"]["value"])

        # 3. Verify provenance on industrial-park pack (DSCR + investment_intensity + leasable_area)
        park = self.db.create_project("溯源验证产业园区", pack_id="industrial-park")
        pid = park["id"]
        for k, v in {
            "site_area_mu": 80, "above_ground_area": 96000, "underground_area": 24000,
            "factory_area": 72000, "rd_office_area": 18000, "support_area": 6000,
            "eng_cost": 36000, "infra_cost": 4800, "other_cost": 4200,
            "special_bond_amount": 28000, "bond_interest_rate_pct": 3.2, "bond_term_years": 10,
            "annual_rent_revenue": 5400, "annual_service_revenue": 900, "annual_operating_cost": 1350,
            "occupancy_rate_pct": 90,
        }.items():
            self.db.upsert_slot(pid, k, value=v, status="confirmed", owner="human", _touch=False)
        calc_mod.recalc_project(self.db, pid, create_suggestions_for_locked=False)
        p_prov = provenance_mod.build_project_provenance(self.db, pid, category="all")
        p_fkeys = {f["slot_key"]: f for f in p_prov["formulas"]}
        self.assertIn("dscr", p_fkeys)
        self.assertIn("investment_intensity", p_fkeys)
        self.assertIn("leasable_area", p_fkeys)
        self.assertEqual(p_fkeys["dscr"]["compliance"]["status"], "ok")
        self.assertIn("财预〔2020〕94号", p_fkeys["dscr"]["standard_ref"]["code"])
        self.assertGreaterEqual(p_fkeys["dscr"]["value"], 1.2)

    # ---- 15. v0.7.0: Scoped Upload Hard-Filter, Per-Block/Batch Lock Audit & Zero-Downtime Migration ----
    def test_v070_scoped_upload_block_lock_batch_and_legacy_migration(self) -> None:
        # 1. Verify zero-downtime migration on a simulated legacy pre-v0.7.0 DB
        legacy = self.db.create_project("v070旧库自动迁移测试", pack_id="edu-school")
        lid = legacy["id"]
        db_path = self.db.project_db_path(lid)
        from backend import db as db_mod
        db_mod._BLOCK_SCHEMA_MIGRATED.discard(str(db_path.resolve()))
        conn = sqlite3.connect(str(db_path))
        conn.execute("DROP TABLE IF EXISTS block_lock_logs")
        conn.execute("ALTER TABLE project_files RENAME TO project_files_old")
        conn.execute(
            """
            CREATE TABLE project_files (
                id TEXT PRIMARY KEY, project_id TEXT NOT NULL, folder_cat TEXT NOT NULL DEFAULT '方案设计提资',
                filename TEXT NOT NULL, stored_path TEXT DEFAULT '', ext TEXT DEFAULT '',
                size_bytes INTEGER DEFAULT 0, page_count INTEGER DEFAULT 0, sha256 TEXT DEFAULT '',
                status TEXT NOT NULL DEFAULT 'active', note TEXT DEFAULT '', uploaded_at TEXT NOT NULL,
                extracted_text_json TEXT DEFAULT '[]'
            )
            """
        )
        conn.execute("DROP TABLE project_files_old")
        conn.execute("ALTER TABLE document_blocks RENAME TO document_blocks_old")
        conn.execute(
            """
            CREATE TABLE document_blocks (
                id TEXT PRIMARY KEY, chapter_id TEXT NOT NULL, seq INTEGER NOT NULL DEFAULT 1,
                title TEXT NOT NULL, stage TEXT NOT NULL DEFAULT 'pending', owner TEXT NOT NULL DEFAULT 'ai',
                locked INTEGER NOT NULL DEFAULT 0, html_content TEXT NOT NULL DEFAULT '',
                ai_baseline_html TEXT DEFAULT '', raw_summary_html TEXT DEFAULT '',
                is_collapsed INTEGER NOT NULL DEFAULT 0, slot_keys_json TEXT DEFAULT '[]',
                ref_ids_json TEXT DEFAULT '[]', blank_meta_json TEXT, verdict_json TEXT,
                suggestion_json TEXT, updated_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            INSERT INTO document_blocks
            SELECT id, chapter_id, seq, title, stage, owner, locked, html_content, ai_baseline_html,
                   raw_summary_html, is_collapsed, slot_keys_json, ref_ids_json,
                   blank_meta_json, verdict_json, suggestion_json, updated_at
            FROM document_blocks_old
            """
        )
        conn.execute("DROP TABLE document_blocks_old")
        conn.commit()
        conn.close()

        # Touching WorkbenchDB auto-migrates target_scope_json, locked_at/locked_by/lock_reason & block_lock_logs!
        blk_mig = self.db.get_block(lid, "blk_ch01_1")
        self.assertIsNotNone(blk_mig)
        self.assertIn("locked_at", blk_mig)
        self.assertIn("lock_reason", blk_mig)
        self.assertEqual(self.db.list_lock_audit(lid), [])

        # 2. HTTP tests: /scope-options, scoped /files/upload, scoped /files/upload-batch, /blocks/:bid/lock, /chapters/:cid/lock-batch
        self.db.ensure_demo_seeded()
        server = create_server(self.cfg, ai_engine=self.ai, auto_seed_demo=True)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{port}"
        try:
            # 2a. GET /scope-options
            with urllib.request.urlopen(f"{base}/api/projects/liangma-demo/scope-options", timeout=10) as r:
                self.assertEqual(r.status, 200)
                sopt = json.loads(r.read())
                self.assertEqual(sopt["pack_id"], "edu-school")
                self.assertEqual(len(sopt["chapters"]), 10)
                ch04_opt = next(c for c in sopt["chapters"] if c["chapter_id"] == "ch04")
                self.assertIn("geotech_bearing", ch04_opt["slot_keys"])
                self.assertIn("site_area", ch04_opt["slot_keys"])
                self.assertGreaterEqual(len(ch04_opt["subsections"]), 2)

            # 2b. Scoped upload targeting ONLY ch04 (document deliberately contains out-of-scope class_count/eng_cost/duration_months!)
            scoped_txt = (
                "补充地勘及选址说明：规划总用地面积26000m²，地基承载力特征值 fak=210 kPa。\n"
                "附带背景摘录（非本章范围）：新建36班完全中学，工程费用35000万元，建设工期36个月。"
            )
            target_scope = {"mode": "scoped", "chapters": ["ch04"], "subsections": []}
            req_up = urllib.request.Request(
                f"{base}/api/projects/liangma-demo/files/upload",
                data=json.dumps(
                    {
                        "filename": "第4章_正式地勘与选址补充.txt",
                        "folder_cat": "地勘与专项评估",
                        "text_content": scoped_txt,
                        "target_scope": target_scope,
                    },
                    ensure_ascii=False,
                ).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req_up, timeout=15) as r:
                self.assertEqual(r.status, 201)
                up_res = json.loads(r.read())
                self.assertEqual(up_res["target_scope"]["mode"], "scoped")
                self.assertEqual(up_res["target_scope"]["chapters"], ["ch04"])
                self.assertEqual(up_res["file"]["target_scope"]["chapters"], ["ch04"])
                self.assertGreater(up_res["scoped_slot_count"], 0)
                diff_keys = {d["slot_key"] for d in up_res["diffs"]}
                # In-scope ch04 slots MUST be extracted
                self.assertIn("geotech_bearing", diff_keys)
                self.assertIn("site_area", diff_keys)
                # Out-of-scope ch03/ch05/ch07 slots MUST be hard-filtered out (0 leakage!)
                self.assertNotIn("class_count", diff_keys)
                self.assertNotIn("eng_cost", diff_keys)
                self.assertNotIn("duration_months", diff_keys)

            # 2c. Scoped multipart /files/upload-batch targeting ONLY ch07
            batch_scope_json = json.dumps({"mode": "scoped", "chapters": ["ch07"], "subsections": []})
            f_ch7 = _make_sample_docx_bytes(
                "财评投资复核：工程费用21800万元，工程建设其他费2050万元；参考背景28班、地基承载力特征值195kPa。"
            )
            ctype, mp_body = _build_multipart(
                {"folder_cat": "auto", "target_scope": batch_scope_json},
                [("files", "第7章_财评估算复核.docx", f_ch7, "application/vnd.openxmlformats-officedocument.wordprocessingml.document")],
            )
            req_b = urllib.request.Request(
                f"{base}/api/projects/liangma-demo/files/upload-batch",
                data=mp_body,
                headers={"Content-Type": ctype},
                method="POST",
            )
            with urllib.request.urlopen(req_b, timeout=15) as r:
                self.assertEqual(r.status, 201)
                b_res = json.loads(r.read())
                self.assertEqual(b_res["target_scope"]["chapters"], ["ch07"])
                b_keys = {d["slot_key"] for d in b_res["combined_diffs"]}
                self.assertIn("eng_cost", b_keys)
                self.assertNotIn("geotech_bearing", b_keys)
                self.assertNotIn("class_count", b_keys)

            # 2d. Enhanced per-block POST /blocks/:bid/lock with reason & audit_entry
            req_lk = urllib.request.Request(
                f"{base}/api/projects/liangma-demo/blocks/blk_ch05_1/lock",
                data=json.dumps({"locked": True, "reason": "总工审定总体布局定稿", "actor": "杨总工"}, ensure_ascii=False).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req_lk, timeout=10) as r:
                self.assertEqual(r.status, 200)
                lk_res = json.loads(r.read())
                self.assertTrue(lk_res["block"]["locked"])
                self.assertEqual(lk_res["block"]["locked_by"], "杨总工")
                self.assertEqual(lk_res["block"]["lock_reason"], "总工审定总体布局定稿")
                self.assertTrue(bool(lk_res["block"]["locked_at"]))
                self.assertEqual(lk_res["audit_entry"]["action"], "lock")

            # 2e. Chapter batch lock: lock_ready (skips pending blk_ch05_5!), lock_all, unlock_all
            def _post_batch_lock(action: str, reason: str) -> Dict[str, Any]:
                rq = urllib.request.Request(
                    f"{base}/api/projects/liangma-demo/chapters/ch05/lock-batch",
                    data=json.dumps({"action": action, "reason": reason}, ensure_ascii=False).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(rq, timeout=10) as resp:
                    self.assertEqual(resp.status, 200)
                    return json.loads(resp.read())

            r_ready = _post_batch_lock("lock_ready", "第5章已成稿段落批量锁定")
            self.assertGreaterEqual(r_ready["updated_count"], 2)  # blk_ch05_3 & blk_ch05_4 newly locked
            self.assertIn("blk_ch05_3", r_ready["locked_block_ids"])
            self.assertIn("blk_ch05_4", r_ready["locked_block_ids"])
            self.assertNotIn("blk_ch05_5", r_ready["locked_block_ids"])  # pending blank MUST stay unlocked!

            r_all = _post_batch_lock("lock_all", "整章冻结封版")
            self.assertIn("blk_ch05_5", r_all["locked_block_ids"])
            self.assertEqual(r_all["locked_count"], r_all["total_blocks"])

            r_unlock = _post_batch_lock("unlock_all", "解锁以便AI重跑")
            self.assertEqual(r_unlock["locked_count"], 0)
            self.assertEqual(r_unlock["locked_block_ids"], [])

            # 2f. Verify provenance?category=other includes full lock_audit_log trail!
            with urllib.request.urlopen(f"{base}/api/projects/liangma-demo/provenance?category=other", timeout=10) as r:
                o_prov = json.loads(r.read())
                audit_log = o_prov["others"]["lock_audit_log"]
                self.assertGreaterEqual(len(audit_log), 5)
                self.assertTrue(any(e["reason"] == "总工审定总体布局定稿" for e in audit_log))
                self.assertTrue(any(e["action"] == "unlock" for e in audit_log))
        finally:
            server.shutdown()
            server.server_close()

    # ---- 16. v0.8.0: What-If Scheme Comparator (0 DB Mutation!), Insert-to-Chapter & Sheet 8 Excel ----
    def test_v080_whatif_schemes_insert_to_chapter_and_sheet8_excel(self) -> None:
        self.db.ensure_demo_seeded()
        live_slots_before = {s["slot_key"]: s["value"] for s in self.db.list_slots("liangma-demo")}
        locked_blk_before = self.db.get_block("liangma-demo", "blk_ch05_2")["html_content"]

        server = create_server(self.cfg, ai_engine=self.ai, auto_seed_demo=True)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{port}"
        try:
            # 1. POST /schemes -> creates Scheme 2 in sandbox without touching live project_slots!
            req_c = urllib.request.Request(
                f"{base}/api/projects/liangma-demo/schemes",
                data=json.dumps(
                    {
                        "name": "方案二：20班集约节能比选方案",
                        "description": "压缩地下室并优化建安造价",
                        "overrides": {"class_count": 20, "underground_area": 7000, "eng_cost": 17500},
                        "is_recommended": False,
                    },
                    ensure_ascii=False,
                ).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req_c, timeout=15) as r:
                self.assertEqual(r.status, 201)
                cres = json.loads(r.read())

            sid = cres["scheme"]["id"]
            self.assertEqual(cres["baseline"]["metrics"]["class_count"], 24)
            self.assertAlmostEqual(cres["baseline"]["metrics"]["total_investment"], 22652.79, places=2)
            self.assertEqual(cres["scheme"]["metrics"]["class_count"], 20)
            self.assertEqual(cres["scheme"]["metrics"]["total_students"], 900)
            # (17500 + 1904.13) * 1.05 = 20374.34 (contingency=970.21)
            self.assertAlmostEqual(cres["scheme"]["metrics"]["total_investment"], 20374.34, places=2)
            self.assertLess(cres["scheme"]["deltas"]["total_investment"]["delta"], 0)
            self.assertLess(cres["scheme"]["deltas"]["total_investment"]["delta_pct"], -9.0)

            # Confirm ZERO live DB slot mutation!
            live_slots_after = {s["slot_key"]: s["value"] for s in self.db.list_slots("liangma-demo")}
            self.assertEqual(live_slots_before, live_slots_after)

            # 2. PATCH /schemes/:sid -> mark recommended
            req_p = urllib.request.Request(
                f"{base}/api/projects/liangma-demo/schemes/{sid}",
                data=json.dumps({"is_recommended": True}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="PATCH",
            )
            with urllib.request.urlopen(req_p, timeout=10) as r:
                pres = json.loads(r.read())
                self.assertTrue(pres["scheme"]["is_recommended"])
                self.assertFalse(pres["baseline"]["is_recommended"])

            # 3. POST /schemes/insert-to-chapter (ch05) -> inserts HTML comparison table & leaves locked block intact!
            req_ins = urllib.request.Request(
                f"{base}/api/projects/liangma-demo/schemes/insert-to-chapter",
                data=json.dumps({"chapter_id": "ch05"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req_ins, timeout=15) as r:
                self.assertEqual(r.status, 200)
                ires = json.loads(r.read())
                self.assertEqual(ires["chapter_id"], "ch05")
                self.assertIn("<table", ires["block"]["html_content"])
                self.assertIn("方案二：20班集约节能比选方案", ires["block"]["html_content"])
            self.assertEqual(self.db.get_block("liangma-demo", "blk_ch05_2")["html_content"], locked_blk_before)

            # 4. GET /export/xlsx -> now has 8 sheets including 08_多方案比选分析 with live Excel delta formulas!
            with urllib.request.urlopen(f"{base}/api/projects/liangma-demo/export/xlsx", timeout=20) as r:
                self.assertEqual(r.status, 200)
                xlsx_bytes = r.read()
            wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes), data_only=False)
            self.assertEqual(len(wb.sheetnames), 8)
            self.assertEqual(wb.sheetnames[-1], "08_多方案比选分析")
            ws8 = wb["08_多方案比选分析"]
            s8_formulas = []
            for row in ws8.iter_rows(values_only=True):
                for val in row:
                    if isinstance(val, str):
                        for err_tok in ("#REF!", "#NAME?", "#DIV/0!", "#VALUE!", "#N/A"):
                            self.assertNotIn(err_tok, val)
                        if val.startswith("="):
                            s8_formulas.append(val)
            self.assertGreaterEqual(len(s8_formulas), 30)
            self.assertTrue(any("-$C" in f for f in s8_formulas))
            self.assertTrue(any("/$C" in f for f in s8_formulas))

            # 5. DELETE /schemes/:sid -> removes scheme cleanly
            req_del = urllib.request.Request(f"{base}/api/projects/liangma-demo/schemes/{sid}", method="DELETE")
            with urllib.request.urlopen(req_del, timeout=10) as r:
                dres = json.loads(r.read())
                self.assertTrue(dres["ok"])
                self.assertEqual(len(dres["schemes"]), 0)
        finally:
            server.shutdown()
            server.server_close()

    # ---- 17. v0.8.0: JSONL .zip Hot-Import (Zip-Slip Guard + <20ms), Scanned-PDF Detector & Dual-Mode DOCX ----
    def test_v080_jsonl_zip_hot_import_scanned_pdf_and_dual_mode_docx(self) -> None:
        import fitz  # PyMuPDF

        self.db.ensure_demo_seeded()
        # Add a lock audit record so review-mode quality audit trail appendix has real lock logs
        self.db.log_block_lock("liangma-demo", "blk_ch05_2", "ch05", "5.2.2 空间组织与清华文脉", "lock", actor="杨总工", reason="总工定稿审定")

        server = create_server(self.cfg, ai_engine=self.ai, auto_seed_demo=True)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{port}"
        try:
            # 1. Zip-slip security test: malicious ../escape.txt MUST be rejected with HTTP 400!
            evil_buf = io.BytesIO()
            with zipfile.ZipFile(evil_buf, "w") as zf:
                zf.writestr("../escape.txt", "evil")
                zf.writestr("standard.json", "{}")
            ctype, mp_evil = _build_multipart({}, [("file", "evil.zip", evil_buf.getvalue(), "application/zip")])
            req_evil = urllib.request.Request(
                f"{base}/api/projects/liangma-demo/refs/import-jsonl-pack",
                data=mp_evil,
                headers={"Content-Type": ctype},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(req_evil, timeout=10)
            self.assertEqual(ctx.exception.code, 400)

            # 2. Real hot-import of DB11/685-2021 .zip pack from mock-intake-kit!
            sample_zip_path = _REPO_ROOT / "mock-intake-kit" / "标准图谱包示例-DB11_685-2021海绵城市.zip"
            self.assertTrue(sample_zip_path.exists(), f"Expected sample zip at {sample_zip_path}")
            zip_bytes = sample_zip_path.read_bytes()
            ctype, mp_ok = _build_multipart({}, [("file", sample_zip_path.name, zip_bytes, "application/zip")])
            req_imp = urllib.request.Request(
                f"{base}/api/projects/liangma-demo/refs/import-jsonl-pack",
                data=mp_ok,
                headers={"Content-Type": ctype},
                method="POST",
            )
            with urllib.request.urlopen(req_imp, timeout=15) as r:
                self.assertEqual(r.status, 201)
                imp = json.loads(r.read())
                self.assertEqual(imp["standard_code"], "DB11/685-2021")
                self.assertGreaterEqual(imp["clauses_count"], 5)
                self.assertGreaterEqual(imp["tables_count"], 2)
                self.assertGreaterEqual(imp["formulas_count"], 2)

            # Immediately query GET /refs/graph?code=DB11/685-2021 -> <20ms with formulas/tables/explains!
            qs = urllib.parse.urlencode({"code": "DB11/685-2021"})
            # Warm once then measure warm lookup <20ms
            with urllib.request.urlopen(f"{base}/api/projects/liangma-demo/refs/graph?{qs}", timeout=10) as r:
                g1 = json.loads(r.read())
                self.assertGreaterEqual(len(g1["clauses"]), 5)
            with urllib.request.urlopen(f"{base}/api/projects/liangma-demo/refs/graph?{qs}", timeout=10) as r:
                g2 = json.loads(r.read())
                self.assertLess(g2["latency_ms"], 20.0)
                self.assertTrue(any(c.get("formulas") for c in g2["clauses"]))
                self.assertTrue(any(c.get("tables") for c in g2["clauses"]))
                self.assertTrue(any(c.get("explains") for c in g2["clauses"]))

            # Verify hot-imported DB11/685-2021 also appears in 4-type provenance!
            pqs = urllib.parse.urlencode({"category": "constraint", "code": "DB11/685-2021"})
            with urllib.request.urlopen(f"{base}/api/projects/liangma-demo/provenance?{pqs}", timeout=10) as r:
                p_res = json.loads(r.read())
                self.assertIsNotNone(p_res["focus"])
                self.assertEqual(p_res["focus"]["item"]["code"], "DB11/685-2021")

            # 3. Genuine image-only scanned PDF detection (raster PNG inserted into blank page -> 0 text chars!)
            src_doc = fitz.open()
            p0 = src_doc.new_page(width=400, height=200)
            p0.insert_text((36, 80), "Scanned Image Only PDF Test", fontsize=16)
            raster_png = p0.get_pixmap(dpi=120).tobytes("png")
            src_doc.close()

            scan_doc = fitz.open()
            sp = scan_doc.new_page(width=400, height=200)
            sp.insert_image(fitz.Rect(0, 0, 400, 200), stream=raster_png)
            scanned_pdf_bytes = scan_doc.tobytes()
            scan_doc.close()

            ctype, mp_pdf = _build_multipart(
                {"folder_cat": "立项与规划批复"},
                [("file", "扫描件批复.pdf", scanned_pdf_bytes, "application/pdf")],
            )
            req_pdf = urllib.request.Request(
                f"{base}/api/projects/liangma-demo/files/upload",
                data=mp_pdf,
                headers={"Content-Type": ctype},
                method="POST",
            )
            with urllib.request.urlopen(req_pdf, timeout=20) as r:
                self.assertEqual(r.status, 201)
                pdf_res = json.loads(r.read())
                self.assertTrue(pdf_res["is_scanned_pdf"])
                self.assertEqual(pdf_res["scanned_pages"], [1])
                self.assertIn(pdf_res["ocr_status"], {"needs_ocr", "tesseract", "ai_ocr"})

            # 4. Dual-Mode Word Export: ?mode=clean vs ?mode=review
            with urllib.request.urlopen(f"{base}/api/projects/liangma-demo/export/docx?mode=clean", timeout=30) as r:
                self.assertEqual(r.status, 200)
                clean_bytes = r.read()
            with urllib.request.urlopen(f"{base}/api/projects/liangma-demo/export/docx?mode=review", timeout=30) as r:
                self.assertEqual(r.status, 200)
                review_bytes = r.read()

            def _extract_docx_all_text(b: bytes) -> str:
                d = docx.Document(io.BytesIO(b))
                return "\n".join(
                    [p.text for p in d.paragraphs]
                    + [c.text for t in d.tables for row in t.rows for c in row.cells]
                )

            clean_txt = _extract_docx_all_text(clean_bytes)
            review_txt = _extract_docx_all_text(review_bytes)

            # Both include Table & Figure Index
            for txt in (clean_txt, review_txt):
                self.assertIn("表目录与图目录", txt)
                self.assertIn("一、表目录", txt)
                self.assertIn("二、图目录", txt)
                self.assertIn("表 1-1", txt)
                self.assertIn("图 3-1", txt)

            # Clean mode strips internal gap callouts, lock tags & audit appendix
            self.assertIn("送审清洁版", clean_txt)
            self.assertNotIn("【内部校审留白提示】", clean_txt)
            self.assertNotIn("编制与三级校审质量追溯表", clean_txt)
            self.assertNotIn("[人工定稿锁定]", clean_txt)

            # Review mode retains internal gap callouts & appends Quality Audit Trail appendix
            self.assertIn("内部校审版", review_txt)
            self.assertIn("【内部校审留白提示】", review_txt)
            self.assertIn("编制与三级校审质量追溯表", review_txt)
            self.assertIn("总工定稿审定", review_txt)
            self.assertIn("[人工定稿锁定]", review_txt)
        finally:
            server.shutdown()
            server.server_close()

    # ---- 18. v0.8.1: Full Audit Fixes (V7 Lint/Rubric Locks, Slot Freeze/Unfreeze, CRUD, Multi-Pack, Zero Mocks) ----
    def test_v081_audit_fixes_locks_crud_rubrics_and_no_mocks(self) -> None:
        from backend.db import DEFAULT_STANDARDS_KB

        # [B-12] Zero hardcoded "亮马J学校" commentary in generic DEFAULT_STANDARDS_KB
        self.assertFalse(any("亮马J" in json.dumps(r, ensure_ascii=False) for r in DEFAULT_STANDARDS_KB))

        self.db.ensure_demo_seeded()
        server = create_server(self.cfg, ai_engine=self.ai, auto_seed_demo=True)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{port}"

        def req(method: str, path: str, payload: Any = None) -> Tuple[int, Dict[str, Any]]:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
            hdrs = {"Content-Type": "application/json"} if payload is not None else {}
            r = urllib.request.Request(f"{base}{path}", data=data, headers=hdrs, method=method)
            try:
                with urllib.request.urlopen(r, timeout=20) as resp:
                    return resp.status, json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                return e.code, json.loads(e.read().decode("utf-8"))

        try:
            # 1. [B-01]/[V-01] Non-edu-school import-mock-materials MUST return HTTP 400 NO_PACK_SAMPLE (ZERO school leak!)
            st, h_proj = req("POST", "/api/projects", {"name": "v081医院零泄漏项目", "pack_id": "hospital", "location": "北京市海淀区"})
            self.assertEqual(st, 201)
            hid = h_proj["project"]["id"]
            st, err_mock = req("POST", f"/api/projects/{hid}/import-mock-materials", {})
            self.assertEqual(st, 400)
            self.assertEqual(err_mock["code"], "NO_PACK_SAMPLE")
            self.assertEqual(len(self.db.list_files(hid)), 0)

            st, p_proj = req("POST", "/api/projects", {"name": "v081产业园零泄漏项目", "pack_id": "industrial-park", "location": "北京市大兴区"})
            self.assertEqual(st, 201)
            park_id = p_proj["project"]["id"]
            st, err_park_mock = req("POST", f"/api/projects/{park_id}/import-mock-materials", {})
            self.assertEqual(st, 400)
            self.assertEqual(err_park_mock["code"], "NO_PACK_SAMPLE")

            # [B-06] Pack-aware default web search query must NEVER leak "学校" onto hospital/industrial-park
            st, w_hosp = req("POST", f"/api/projects/{hid}/refs/web-search", {})
            self.assertEqual(st, 200)
            self.assertNotIn("学校", w_hosp["query"])
            self.assertIn("医院", w_hosp["query"])

            st, w_park = req("POST", f"/api/projects/{park_id}/refs/web-search", {})
            self.assertEqual(st, 200)
            self.assertNotIn("学校", w_park["query"])
            self.assertIn("产业园", w_park["query"])

            # [B-07] Deterministic regex extraction for hospital & industrial-park
            hosp_pages = [{"page": "P1", "text": "拟新建综合医院，总床位数800床，日门急诊量3200人次/日，总用地面积52000m²，建安工程费用58000万元，大型医疗设备购置费15000万元，抗震设防烈度8度。"}]
            h_ext = {x["slot_key"]: x["value"] for x in doc_parser.extract_slots_deterministic(hosp_pages, existing_slots=self.db.list_slots(hid))}
            self.assertEqual(h_ext.get("bed_count"), 800)
            self.assertEqual(h_ext.get("outpatient_daily"), 3200)
            self.assertEqual(h_ext.get("medical_equip_cost"), 15000)
            self.assertEqual(h_ext.get("seismic_intensity"), 8)

            park_pages = [{"page": "P1", "text": "产业园项目占地面积120亩，标准厂房建筑面积110000m²，研发办公建筑面积25000m²，行政办公及生活服务设施用地占比6.2%，拟申请专项债额度35000万元，专项债发行利率3.1%，专项债存续期限10年，稳定期出租率88%。"}]
            p_ext = {x["slot_key"]: x["value"] for x in doc_parser.extract_slots_deterministic(park_pages, existing_slots=self.db.list_slots(park_id))}
            self.assertEqual(p_ext.get("site_area_mu"), 120)
            self.assertEqual(p_ext.get("factory_area"), 110000)
            self.assertEqual(p_ext.get("special_bond_amount"), 35000)
            self.assertAlmostEqual(float(p_ext.get("admin_land_ratio_pct")), 6.2, places=2)
            self.assertEqual(p_ext.get("occupancy_rate_pct"), 88)

            # [B-01] On edu-school, POST /import-mock-materials imports real files from mock-intake-kit (NOT hardcoded 亮马J!)
            edu_mock_proj = self.db.create_project("v081学校真实模拟提资包验证", pack_id="edu-school")
            st, m_edu = req("POST", f"/api/projects/{edu_mock_proj['id']}/import-mock-materials", {})
            self.assertEqual(st, 200)
            self.assertGreaterEqual(m_edu["count"], 3)
            self.assertFalse(any("亮马J" in (it["file"]["filename"]) for it in m_edu["imported"]))

            # 2. [B-02]/[V-03] POST /audit/lint/fix-all MUST respect V7 lock: locked block gets suggestion, html untouched!
            edu_proj = self.db.create_project("v081锁定与审校测试学校", pack_id="edu-school")
            eid = edu_proj["id"]
            locked_dirty = "<p>新建住院部教学楼，执行 GBJ50015-2003 标准，造价待定 XXXX。</p>"
            unlocked_dirty = "<p>辅助区含病房表述，采用 GBJ50015-2003。</p>"
            self.db.upsert_block(eid, {"id": "blk_lock_dirty", "chapter_id": "ch05", "seq": 1, "title": "5.1 锁定测试段", "stage": "ready", "owner": "human", "locked": True, "html_content": locked_dirty})
            self.db.upsert_block(eid, {"id": "blk_unlock_dirty", "chapter_id": "ch05", "seq": 2, "title": "5.2 未锁测试段", "stage": "ready", "owner": "ai", "locked": False, "html_content": unlocked_dirty})

            st, fix_res = req("POST", f"/api/projects/{eid}/audit/lint/fix-all", {})
            self.assertEqual(st, 200)
            self.assertIn("blk_lock_dirty", [x["block_id"] for x in fix_res["locked_suggested_blocks"]])
            b_locked_after = self.db.get_block(eid, "blk_lock_dirty")
            self.assertEqual(b_locked_after["html_content"], locked_dirty)  # NEVER overwritten!
            self.assertIsNotNone(b_locked_after["suggestion"])
            self.assertEqual(b_locked_after["suggestion"]["source"], "lint_fix")
            self.assertIn("GB 55020-2021", b_locked_after["suggestion"]["proposed_html"])
            self.assertNotIn("住院部", b_locked_after["suggestion"]["proposed_html"])

            b_unlocked_after = self.db.get_block(eid, "blk_unlock_dirty")
            self.assertIn("GB 55020-2021", b_unlocked_after["html_content"])
            self.assertNotIn("病房", b_unlocked_after["html_content"])

            # 3. [B-03]/[V-04] Slot freeze-all -> 409 SLOT_LOCKED -> apply-diffs skips locked -> unfreeze-all -> 200
            self.db.upsert_slot(eid, "class_count", value=24, status="confirmed", owner="human")
            self.db.upsert_slot(eid, "students_per_class", value=45, status="confirmed", owner="human")
            st, frz = req("POST", f"/api/projects/{eid}/slots/freeze-all", {})
            self.assertEqual(st, 200)
            self.assertIn("vitals", frz)
            self.assertIn("sensitivity", frz)

            st, err_lk = req("PATCH", f"/api/projects/{eid}/slots/class_count", {"value": 36})
            self.assertEqual(st, 409)
            self.assertEqual(err_lk["code"], "SLOT_LOCKED")

            # Upload conflicting file & try apply-diffs while frozen -> locked class_count MUST be skipped!
            st, up_res = req("POST", f"/api/projects/{eid}/files/upload", {"filename": "v2变更.txt", "text_content": "建设规模调整为36班完全中学，总用地面积28000m²。"})
            self.assertEqual(st, 201)
            fid_v2 = up_res["file"]["id"]
            st, ap_res = req("POST", f"/api/projects/{eid}/files/{fid_v2}/apply-diffs", {})
            self.assertEqual(st, 200)
            self.assertIn("class_count", ap_res["skipped_locked_slots"])
            self.assertEqual(str(self.db.get_slot(eid, "class_count")["value"]), "24")

            st, unfrz = req("POST", f"/api/projects/{eid}/slots/unfreeze-all", {})
            self.assertEqual(st, 200)
            self.assertGreater(unfrz["unfrozen_count"], 0)
            self.assertIn("vitals", unfrz)
            self.assertIn("sensitivity", unfrz)

            # 9-year school class_count sync with primary_classes + middle_classes
            self.db.upsert_slot(eid, "primary_classes", value=36, unit="班", status="confirmed", owner="human", locked=False)
            self.db.upsert_slot(eid, "middle_classes", value=18, unit="班", status="confirmed", owner="human", locked=False)
            self.db.upsert_slot(eid, "class_count", value=54, unit="班", status="confirmed", owner="human", locked=False)
            st, cc_upd = req("PATCH", f"/api/projects/{eid}/slots/class_count", {"value": 60})
            self.assertEqual(st, 200)
            self.assertEqual(int(float(self.db.get_slot(eid, "primary_classes")["value"])), 40)
            self.assertEqual(int(float(self.db.get_slot(eid, "middle_classes")["value"])), 20)
            self.assertEqual(cc_upd["vitals"]["total_students"], 2500)  # 40*40 + 20*45

            # 4. [B-04] POST /clone-demo creates brand-new project copy by default (NEVER overwrites liangma-demo!)
            st, cloned = req("POST", "/api/projects/liangma-demo/clone-demo", {})
            self.assertEqual(st, 201)
            self.assertNotEqual(cloned["project"]["id"], "liangma-demo")
            self.assertTrue(cloned["project"]["id"].startswith("proj_"))

            # 5. [B-05]/[V-05]/[B-08]/[V-10] Full CRUD & Actions: DELETE file, DELETE block (409 locked), rewrite, rubrics run/delete/apply-patch V7, POST interfaces
            st, del_f = req("DELETE", f"/api/projects/{eid}/files/{fid_v2}")
            self.assertEqual(st, 200)
            self.assertTrue(del_f["ok"])
            self.assertIsNone(self.db.get_file(eid, fid_v2))

            st, del_blk_err = req("DELETE", f"/api/projects/{eid}/blocks/blk_lock_dirty")
            self.assertEqual(st, 409)
            self.assertEqual(del_blk_err["code"], "BLOCK_LOCKED")

            st, del_blk_ok = req("DELETE", f"/api/projects/{eid}/blocks/blk_unlock_dirty")
            self.assertEqual(st, 200)
            self.assertIsNone(self.db.get_block(eid, "blk_unlock_dirty"))

            # POST /blocks/:bid/rewrite on locked block -> simplify updates summary, expand creates suggestion without touching html!
            st, rw_simp = req("POST", f"/api/projects/{eid}/blocks/blk_lock_dirty/rewrite", {"action": "simplify"})
            self.assertEqual(st, 200)
            self.assertIn("AI精简摘要", rw_simp["block"]["raw_summary_html"])
            st, rw_exp = req("POST", f"/api/projects/{eid}/blocks/blk_lock_dirty/rewrite", {"action": "expand", "instruction": "补充抗震说明"})
            self.assertEqual(st, 200)
            self.assertEqual(self.db.get_block(eid, "blk_lock_dirty")["html_content"], locked_dirty)
            self.assertIsNotNone(rw_exp["suggestion"])

            # Rubrics: run pending rubric -> apply-patch attaches V7 red/green suggestion card (onto locked blk_lock_dirty!) -> delete rubric
            rubs = self.db.list_rubrics(eid)
            self.assertGreaterEqual(len(rubs), 1)
            rid0 = rubs[0]["id"]
            st, r_run = req("POST", f"/api/projects/{eid}/audit/rubrics/{rid0}/run", {})
            self.assertEqual(st, 200)
            self.assertEqual(r_run["rubric"]["status"], "warn")
            self.assertIn("古树", r_run["rubric"]["suggested_patch_html"])
            # Point rubric explicitly at locked block blk_lock_dirty to prove V7 lock preservation!
            self.db.update_rubric(eid, rid0, suggested_patch_block_id="blk_lock_dirty")

            st, r_patch = req("POST", f"/api/projects/{eid}/audit/rubrics/{rid0}/apply-patch", {})
            self.assertEqual(st, 200)
            self.assertEqual(r_patch["block_id"], "blk_lock_dirty")
            self.assertEqual(r_patch["chapter_id"], "ch05")
            self.assertEqual(r_patch["suggestion"]["source"], "rubric")
            self.assertEqual(self.db.get_block(eid, "blk_lock_dirty")["html_content"], locked_dirty)  # V7 preserved!

            st, r_del = req("DELETE", f"/api/projects/{eid}/audit/rubrics/{rid0}")
            self.assertEqual(st, 200)
            self.assertIsNone(self.db.get_rubric(eid, rid0))

            # POST /interfaces -> create manual cross-discipline handoff (both UI impact_note + legacy payload_text!)
            st, ifc_res = req(
                "POST",
                f"/api/projects/{eid}/interfaces",
                {
                    "from_discipline": "暖通",
                    "to_discipline": "电气",
                    "from_chapter": "ch05",
                    "to_chapter": "ch05",
                    "param_key": "hvac_load_kw",
                    "old_val": "502 kW",
                    "new_val": "560 kW",
                    "impact_note": "地源热泵冬季峰值配电负荷需复核至 560kW",
                },
            )
            self.assertEqual(st, 201)
            self.assertEqual(ifc_res["interface"]["from_discipline"], "暖通")
            self.assertEqual(ifc_res["interface"]["param_key"], "hvac_load_kw")
            self.assertEqual(ifc_res["interface"]["old_val"], "502 kW")
            self.assertEqual(ifc_res["interface"]["new_val"], "560 kW")
            self.assertIn("560kW", ifc_res["interface"]["impact_note"])

            st, ifc_alias = req(
                "POST",
                f"/api/projects/{eid}/interfaces",
                {"from_discipline": "建筑", "to_discipline": "结构", "payload_text": "屋面运动场增设隔声楼板荷载复核"},
            )
            self.assertEqual(st, 201)
            self.assertIn("隔声楼板", ifc_alias["interface"]["impact_note"])

            # 6. [B-09]/[B-10]/[B-14] blank_meta auto-clear + slash chat persistence + dynamic idle wave model
            self.db.upsert_block(eid, {"id": "blk_blank_auto", "chapter_id": "ch03", "seq": 1, "title": "3.1 留白测试", "stage": "blank", "blank_meta": {"missing_slot": "site_area", "title": "待补用地"}, "html_content": "<p>待补</p>"})
            st, s_fill = req("PATCH", f"/api/projects/{eid}/slots/site_area", {"value": 24000})
            self.assertEqual(st, 200)
            self.assertIsNone(self.db.get_block(eid, "blk_blank_auto")["blank_meta"])

            st, sl1 = req("POST", f"/api/projects/{eid}/ai/slash", {"cmd": "/重算", "chapter_id": "ch05"})
            self.assertEqual(st, 200)
            st, sl2 = req("POST", f"/api/projects/{eid}/ai/slash", {"cmd": "/审校", "arg": "ch05"})
            self.assertEqual(st, 200)
            self.assertIn("CH05", sl2["message"])
            chat_msgs = self.db.list_chat_messages(eid)
            self.assertTrue(any(m["role"] == "user" and m["content"] == "/重算" for m in chat_msgs))
            self.assertTrue(any(m["role"] == "assistant" and "CH05" in m["content"] for m in chat_msgs))

            st, w_idle = req("GET", f"/api/projects/{eid}/ai/waves/status")
            self.assertEqual(st, 200)
            self.assertEqual(w_idle["job"]["chapters"][0]["model"], self.ai.is_configured()["fast_model"])
        finally:
            server.shutdown()
            server.server_close()

    # ---- 19. v0.8.2: Round 2 Zero-Tolerance Fixes ([R2-B01]–[R2-B12]) ----
    def test_v082_round2_fixes_rubric_pin_comments_excel_slash_and_location(self) -> None:
        from backend.server import _FallbackAIEngine

        self.db.ensure_demo_seeded()
        server = create_server(self.cfg, ai_engine=self.ai, auto_seed_demo=True)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{port}"

        def req(method: str, path: str, payload: Any = None, raw_body: Optional[bytes] = None, content_type: Optional[str] = None) -> Tuple[int, Dict[str, Any]]:
            data = raw_body if raw_body is not None else (json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None)
            hdrs: Dict[str, str] = {}
            if content_type:
                hdrs["Content-Type"] = content_type
            elif payload is not None:
                hdrs["Content-Type"] = "application/json"
            r = urllib.request.Request(f"{base}{path}", data=data, headers=hdrs, method=method)
            try:
                with urllib.request.urlopen(r, timeout=20) as resp:
                    return resp.status, json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                return e.code, json.loads(e.read().decode("utf-8"))

        try:
            # 1. [R2-B04]/[R2-V03] POST /api/projects preserves empty location="" (NEVER forces 北京市朝阳区!)
            st, h_res = req("POST", "/api/projects", {"name": "上海新建综合医院", "pack_id": "hospital", "location": ""})
            self.assertEqual(st, 201)
            self.assertEqual(h_res["project"]["location"], "")
            hid = h_res["project"]["id"]

            # 2. [R2-B01] Pinning a rubric on hospital writes to persistent PACKS_DIR/hospital/review_rubric.yaml (0 school leak!)
            hosp_q = "医院污水处理站预消毒与医疗废物暂存间负压防渗是否达标？"
            st, r_new = req("POST", f"/api/projects/{hid}/audit/rubrics", {"category": "院感环保", "question": hosp_q, "scope_chapters": ["ch08"], "is_team_pinned": True})
            self.assertEqual(st, 201)
            hosp_yaml = self.cfg.packs_dir / "hospital" / "review_rubric.yaml"
            self.assertTrue(hosp_yaml.exists())
            yaml_txt = hosp_yaml.read_text(encoding="utf-8")
            self.assertIn(hosp_q, yaml_txt)
            self.assertIn("rb_hosp_01", yaml_txt)
            self.assertNotIn("rb_edu_", yaml_txt)
            self.assertNotIn("新建学校", yaml_txt)  # edu-school rubric must NOT leak!
            # Newly created hospital project inherits the pinned rubric cleanly
            st, h2 = req("POST", "/api/projects", {"name": "继承医院常驻审校验证", "pack_id": "hospital", "location": "上海市"})
            self.assertEqual(st, 201)
            st, h2_rubs = req("GET", f"/api/projects/{h2['project']['id']}/audit/rubrics")
            self.assertTrue(any(r["question"] == hosp_q for r in h2_rubs["rubrics"]))

            # 3. [R2-B02]/[R2-V07] Multi-comment merge on SAME block + GET /import-docx-comments persistence + accept/dismiss status sync!
            edu = self.db.create_project("v082批注合并与持久化验证", pack_id="edu-school", location="")
            eid = edu["id"]
            self.db.upsert_block(
                eid,
                {
                    "id": "blk_ch05_1",
                    "chapter_id": "ch05",
                    "seq": 1,
                    "title": "5.1 总体布局与建筑方案",
                    "stage": "blank",
                    "owner": "ai",
                    "locked": False,
                    "blank_meta": {"missing_slot": "class_count", "title": "待补规模"},
                    "html_content": "<p>第5章 5.1 总体布局与建筑方案：本工程按高标准规划建设。</p>",
                },
            )
            # Build a real OOXML DOCX with 2 comments BOTH targeting the SAME ch05 paragraph!
            d_base = docx.Document()
            d_base.add_heading("第5章 项目建设方案", level=1)
            d_base.add_paragraph("5.1 总体布局与建筑方案：本工程按高标准规划建设。")
            buf0 = io.BytesIO()
            d_base.save(buf0)
            W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
            W = f"{{{W_NS}}}"
            ET.register_namespace("w", W_NS)
            out_buf = io.BytesIO()
            with zipfile.ZipFile(io.BytesIO(buf0.getvalue()), "r") as zin, zipfile.ZipFile(out_buf, "w", zipfile.ZIP_DEFLATED) as zout:
                doc_root = ET.fromstring(zin.read("word/document.xml"))
                for p_elem in doc_root.iter(f"{W}p"):
                    txt = "".join(t.text or "" for t in p_elem.iter(f"{W}t"))
                    if "总体布局" in txt:
                        for cid_s in ("1", "2"):
                            p_elem.insert(0, ET.Element(f"{W}commentRangeStart", {f"{W}id": cid_s}))
                            p_elem.append(ET.Element(f"{W}commentRangeEnd", {f"{W}id": cid_s}))
                            rr = ET.Element(f"{W}r")
                            ET.SubElement(rr, f"{W}commentReference", {f"{W}id": cid_s})
                            p_elem.append(rr)
                        break
                comments_xml = (
                    f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                    f'<w:comments xmlns:w="{W_NS}">'
                    f'<w:comment w:id="1" w:author="张总工" w:date="2026-12-14T10:00:00Z"><w:p><w:r><w:t>请核验教学楼层数不超过5层</w:t></w:r></w:p></w:comment>'
                    f'<w:comment w:id="2" w:author="李专委" w:date="2026-12-14T10:05:00Z"><w:p><w:r><w:t>请补充屋面光伏覆盖率说明</w:t></w:r></w:p></w:comment>'
                    f'</w:comments>'
                ).encode("utf-8")
                for item in zin.infolist():
                    if item.filename == "word/document.xml":
                        zout.writestr(item, ET.tostring(doc_root, encoding="utf-8", xml_declaration=True))
                    else:
                        zout.writestr(item, zin.read(item.filename))
                zout.writestr("word/comments.xml", comments_xml)

            st, c_imp = req(
                "POST",
                f"/api/projects/{eid}/import-docx-comments",
                {"filename": "双专家批注.docx", "content_base64": base64.b64encode(out_buf.getvalue()).decode("ascii"), "generate_patches": True},
            )
            self.assertEqual(st, 200)
            self.assertEqual(c_imp["imported_count"], 2)
            # Both comments hit blk_ch05_1 -> MUST merge into ONE suggestion with BOTH comment_ids & source="docx_comment"!
            b5_after = self.db.get_block(eid, "blk_ch05_1")
            sug5 = b5_after["suggestion"]
            self.assertIsNotNone(sug5)
            self.assertEqual(sug5["source"], "docx_comment")
            self.assertEqual(len(sug5["comment_ids"]), 2)
            self.assertIn("不超过5层", sug5["proposed_html"])
            self.assertIn("屋面光伏", sug5["proposed_html"])

            # GET /import-docx-comments persists across reloads!
            st, c_list = req("GET", f"/api/projects/{eid}/import-docx-comments")
            self.assertEqual(st, 200)
            self.assertEqual(len(c_list["comments"]), 2)
            self.assertTrue(all(c["status"] == "pending" for c in c_list["comments"]))

            # [R2-B03] Accept suggestion clears blank_meta AND marks persisted comments "accepted"!
            st, acc_res = req("POST", f"/api/projects/{eid}/blocks/blk_ch05_1/suggestion/accept", {})
            self.assertEqual(st, 200)
            self.assertIsNone(acc_res["block"]["blank_meta"])
            st, c_list2 = req("GET", f"/api/projects/{eid}/import-docx-comments")
            self.assertTrue(all(c["status"] == "accepted" for c in c_list2["comments"]))

            # [R2-B03] Suggestion lacking proposed_html MUST NOT overwrite html_content with truncated new_excerpt!
            keep_html = "<p>这是完整保留的正文内容，绝不可被截断摘要覆盖。</p>"
            self.db.upsert_block(eid, {"id": "blk_ch05_1", "html_content": keep_html})
            self.db.set_block_suggestion(eid, "blk_ch05_1", {"id": "sug_trunc", "new_excerpt": "仅截断预览"})
            acc_safe = self.db.accept_block_suggestion(eid, "blk_ch05_1")
            self.assertEqual(acc_safe["html_content"], keep_html)

            # 4. [R2-B05]/[R2-B06]/[R2-B07]/[R2-B08] 9-year school Excel formula + Blank Park Excel + Real T5 slots + Transparent T2/T3 notes
            ny = self.db.create_project("朝阳东坝九年一贯制实测", pack_id="edu-school", location="北京市朝阳区")
            nyid = ny["id"]
            for k, v in {
                "primary_classes": 30, "primary_per_class": 40, "middle_classes": 18, "middle_per_class": 45,
                "class_count": 48, "site_area": 32000, "above_ground_area": 34500, "underground_area": 11000,
                "eng_cost": 29600, "other_cost": 4100, "renewable_energy_cost": 1800,
                "annual_operating_cost": 860, "annual_energy_saving": 96, "duration_months": 24,
            }.items():
                self.db.upsert_slot(nyid, k, value=v, status="confirmed", owner="human", _touch=False)
            calc_mod.recalc_project(self.db, nyid, create_suggestions_for_locked=False)
            smap_ny = {s["slot_key"]: s for s in self.db.list_slots(nyid)}
            cf_ny = calc_mod.compute_financial_cashflow(smap_ny, pack_id="edu-school")
            self.assertEqual(cf_ny["annual_fiscal_grant"], 860.0)
            self.assertEqual(cf_ny["annual_energy_saving"], 96.0)
            tbls_ny = calc_mod.build_standard_tables(smap_ny, pack_id="edu-school")
            self.assertIn("行业经验比例参考拆算", tbls_ny[1]["notes"])
            self.assertIn("行业经验比例参考拆算", tbls_ny[2]["notes"])

            _fn, ny_xlsx = excel_exporter.build_financial_xlsx(self.db, nyid)
            wb_ny = openpyxl.load_workbook(io.BytesIO(ny_xlsx), data_only=False)
            ws1_ny = wb_ny["01_项目参数总览"]
            s1_rows = {ws1_ny.cell(r, 2).value: ws1_ny.cell(r, 3).value for r in range(5, ws1_ny.max_row + 1)}
            self.assertIn("+", str(s1_rows.get("在校生总人数") or ""))  # Weighted primary*p + middle*m formula!
            self.assertEqual(s1_rows.get("小学部班数"), 30)
            self.assertEqual(s1_rows.get("初中部班数"), 18)

            # Blank industrial park Excel MUST leave missing admin_land_ratio_pct blank (None) and use ISBLANK in Sheet 2!
            blank_park = self.db.create_project("空白产业园Excel校验", pack_id="industrial-park", location="")
            _fp, bp_xlsx = excel_exporter.build_financial_xlsx(self.db, blank_park["id"])
            wb_bp = openpyxl.load_workbook(io.BytesIO(bp_xlsx), data_only=False)
            ws1_bp = wb_bp["01_项目参数总览"]
            bp_s1 = {ws1_bp.cell(r, 2).value: ws1_bp.cell(r, 3).value for r in range(5, ws1_bp.max_row + 1)}
            self.assertIsNone(bp_s1.get("行政办公及配套用地占比"))
            ws2_bp = wb_bp["02_T1_指标对标表"]
            self.assertIn("ISBLANK", str(ws2_bp.cell(11, 7).value))

            # 5. [R2-B09] POST /refs/upload detects scanned image-only PDF!
            src_d = fitz.open()
            p0 = src_d.new_page(width=360, height=180)
            p0.insert_text((30, 80), "Scanned Policy Notice", fontsize=14)
            png_b = p0.get_pixmap(dpi=120).tobytes("png")
            src_d.close()
            sc_d = fitz.open()
            sc_d.new_page(width=360, height=180).insert_image(fitz.Rect(0, 0, 360, 180), stream=png_b)
            sc_pdf = sc_d.tobytes()
            sc_d.close()
            ctype, mp_pol = _build_multipart({}, [("file", "红头扫描件.pdf", sc_pdf, "application/pdf")])
            st, pol_res = req("POST", f"/api/projects/{eid}/refs/upload", raw_body=mp_pol, content_type=ctype)
            self.assertEqual(st, 201)
            self.assertTrue(pol_res["is_scanned_pdf"])
            self.assertEqual(pol_res["scanned_pages"], [1])

            # 6. [R2-B10] POST /ai/slash splits embedded args & /重算 returns slots/vitals/sensitivity + normalized actions[]
            st, sl_sp = req("POST", f"/api/projects/{eid}/ai/slash", {"cmd": "/查依据 容积率", "arg": ""})
            self.assertEqual(st, 200)
            self.assertEqual(sl_sp["cmd"], "/查依据")
            self.assertEqual(sl_sp["data"]["arg"], "容积率")

            st, sl_rc = req("POST", f"/api/projects/{nyid}/ai/slash", {"cmd": "/重算"})
            self.assertEqual(st, 200)
            self.assertIn("slots", sl_rc)
            self.assertIn("vitals", sl_rc)
            self.assertIn("sensitivity", sl_rc)
            self.assertIsInstance(sl_rc["action"], dict)
            self.assertEqual(sl_rc["action"]["type"], "refresh_all")
            self.assertEqual(len(sl_rc["actions"]), 1)
            msgs_ny = self.db.list_chat_messages(nyid)
            rc_msg = next(m for m in msgs_ny if m["role"] == "assistant" and "确定性重算完成" in m["content"])
            self.assertEqual(rc_msg["meta"]["actions"][0]["type"], "refresh_all")

            # 7. [R2-B11]/[R2-B12] Rubric apply-patch -> patch_ready -> dismiss -> warn -> accept -> ok; pre_restore vitals; honest _FallbackAIEngine
            rubs_ny = self.db.list_rubrics(nyid)
            rid_ny = rubs_ny[0]["id"]
            self.db.update_rubric(nyid, rid_ny, status="warn", suggested_patch_block_id="blk_ch05_1", suggested_patch_html="<p>补强论证段。</p>")
            st, rp1 = req("POST", f"/api/projects/{nyid}/audit/rubrics/{rid_ny}/apply-patch", {})
            self.assertEqual(st, 200)
            self.assertEqual(rp1["rubric"]["status"], "patch_ready")  # NOT prematurely ok!
            st, _ = req("POST", f"/api/projects/{nyid}/blocks/blk_ch05_1/suggestion/dismiss", {})
            self.assertEqual(st, 200)
            self.assertEqual(self.db.get_rubric(nyid, rid_ny)["status"], "warn")
            st, _ = req("POST", f"/api/projects/{nyid}/audit/rubrics/{rid_ny}/apply-patch", {})
            st, _ = req("POST", f"/api/projects/{nyid}/blocks/blk_ch05_1/suggestion/accept", {})
            self.assertEqual(self.db.get_rubric(nyid, rid_ny)["status"], "ok")

            # pre_restore safety snapshot records non-empty vitals summary
            st, sn = req("POST", f"/api/projects/{nyid}/snapshots", {"label": "r2-base"})
            self.assertEqual(st, 201)
            st, rst = req("POST", f"/api/projects/{nyid}/snapshots/{sn['snapshot']['id']}/restore", {})
            self.assertEqual(st, 200)
            self.assertTrue(bool(rst["safety_snapshot"].get("summary")))

            # _FallbackAIEngine honestly reports failure (never fake ok/done)
            fb = _FallbackAIEngine(self.db, self.cfg)
            self.assertFalse(fb.run_slash_command(eid, "/精简")["ok"])
            self.assertEqual(fb.start_wave_job(eid)["status"], "error")
        finally:
            server.shutdown()
            server.server_close()

    # ---- 20. v0.8.3: Round 3 Stress, Validation, SSOT & Snapshot-Schemes Hardening ----
    def test_v083_round3_stress_validation_ssot_and_snapshot_schemes(self) -> None:
        import time
        from backend.db import format_slot_value, parse_numeric

        self.db.ensure_demo_seeded()
        server = create_server(self.cfg, ai_engine=self.ai, auto_seed_demo=True)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{port}"

        def req(
            method: str,
            path: str,
            payload: Any = None,
            raw_body: Optional[bytes] = None,
            content_type: Optional[str] = None,
        ) -> Tuple[int, Dict[str, Any]]:
            data = (
                raw_body
                if raw_body is not None
                else (json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None)
            )
            hdrs: Dict[str, str] = {}
            if content_type:
                hdrs["Content-Type"] = content_type
            elif payload is not None:
                hdrs["Content-Type"] = "application/json"
            r = urllib.request.Request(f"{base}{path}", data=data, headers=hdrs, method=method)
            try:
                with urllib.request.urlopen(r, timeout=20) as resp:
                    return resp.status, json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                return e.code, json.loads(e.read().decode("utf-8"))

        try:
            # 1. [R3-B02] Non-finite guards in parse_numeric & format_slot_value (0 ValueError/OverflowError)
            for bad in ("NaN", "nan", "inf", "-inf", "Infinity", "-Infinity", float("nan"), float("inf"), float("-inf")):
                self.assertIsNone(parse_numeric(bad))
            self.assertIsNone(format_slot_value(float("nan")))
            self.assertIsNone(format_slot_value(float("inf")))

            # 2. [R3-B01] Direct calc DoS clamp on bond_term_years=1e308 finishes in <50ms
            dos_smap = {
                "site_area_mu": {"value": 100, "status": "confirmed"},
                "above_ground_area": {"value": 120000, "status": "confirmed"},
                "underground_area": {"value": 20000, "status": "confirmed"},
                "eng_cost": {"value": 40000, "status": "confirmed"},
                "infra_cost": {"value": 8000, "status": "confirmed"},
                "other_cost": {"value": 5000, "status": "confirmed"},
                "special_bond_amount": {"value": 30000, "status": "confirmed"},
                "bond_interest_rate_pct": {"value": 3.2, "status": "confirmed"},
                "bond_term_years": {"value": 1e308, "status": "confirmed"},
                "annual_rent_revenue": {"value": 6500, "status": "confirmed"},
                "annual_service_revenue": {"value": 900, "status": "confirmed"},
                "annual_operating_cost": {"value": 1400, "status": "confirmed"},
                "occupancy_rate_pct": {"value": 90, "status": "confirmed"},
            }
            t0 = time.perf_counter()
            cf_dos = calc_mod.compute_financial_cashflow(dos_smap, pack_id="industrial-park")
            self.assertLess((time.perf_counter() - t0) * 1000.0, 200.0)
            self.assertEqual(cf_dos["bond_term_years"], 50)
            self.assertTrue(cf_dos["complete"])

            # 3. [R3-V04]/[R3-B06]/[R3-B01] HTTP input validation on PATCH /slots/:sk and POST/PATCH /schemes
            edu = self.db.create_project("v083压力校验学校", pack_id="edu-school", location="北京市朝阳区")
            eid = edu["id"]
            st, _ = req("PATCH", f"/api/projects/{eid}/slots/class_count", {"value": 36})
            self.assertEqual(st, 200)
            for bad_v in (-50, "abc", "NaN", "inf", True, 1e15):
                st, err = req("PATCH", f"/api/projects/{eid}/slots/class_count", {"value": bad_v})
                self.assertEqual(st, 400, f"Expected 400 for {bad_v!r}, got {st}: {err}")
                self.assertEqual(err.get("code"), "INVALID_SLOT_VALUE")
            # Original confirmed value preserved!
            self.assertEqual(self.db.get_slot(eid, "class_count")["value"], 36)

            # Clearing to None / "" MUST remain allowed (MISSING propagation)
            st, clr = req("PATCH", f"/api/projects/{eid}/slots/class_count", {"value": ""})
            self.assertEqual(st, 200)
            self.assertEqual(clr["slot"]["status"], "missing")
            st, _ = req("PATCH", f"/api/projects/{eid}/slots/class_count", {"value": 36})
            self.assertEqual(st, 200)

            # Text slots (location, seismic_intensity) MUST accept free text
            st, _ = req("PATCH", f"/api/projects/{eid}/slots/seismic_intensity", {"value": "8度(0.20g)"})
            self.assertEqual(st, 200)

            # Huge bond_term_years & duration_months rejected with HTTP 400
            st, e_dur = req("PATCH", f"/api/projects/{eid}/slots/duration_months", {"value": 99999})
            self.assertEqual(st, 400)
            self.assertEqual(e_dur.get("code"), "INVALID_SLOT_VALUE")

            # Scheme overrides validation on POST & PATCH
            st, e_sc = req("POST", f"/api/projects/{eid}/schemes", {"name": "非法方案", "overrides": {"class_count": -10}})
            self.assertEqual(st, 400)
            self.assertEqual(e_sc.get("code"), "INVALID_SLOT_VALUE")
            st, ok_sc = req("POST", f"/api/projects/{eid}/schemes", {"name": "方案A-扩容", "overrides": {"class_count": 48}})
            self.assertEqual(st, 201)
            sid_a = ok_sc["scheme"]["id"]
            st, e_sc2 = req("PATCH", f"/api/projects/{eid}/schemes/{sid_a}", {"overrides": {"eng_cost": "NaN"}})
            self.assertEqual(st, 400)
            self.assertEqual(e_sc2.get("code"), "INVALID_SLOT_VALUE")

            # 4. [R3-V03] Snapshots include & atomically restore project_schemes (plus backwards compat)
            st, sn1 = req("POST", f"/api/projects/{eid}/snapshots", {"label": "含方案A快照"})
            self.assertEqual(st, 201)
            snap1_id = sn1["snapshot"]["id"]
            self.assertEqual(sn1["snapshot"]["summary"].get("scheme_count"), 1)

            st, sc_b = req("POST", f"/api/projects/{eid}/schemes", {"name": "方案B-缩容", "overrides": {"class_count": 24}})
            self.assertEqual(st, 201)
            st, _ = req("DELETE", f"/api/projects/{eid}/schemes/{sid_a}")
            self.assertEqual(st, 200)
            self.assertEqual([s["name"] for s in self.db.list_schemes(eid)], ["方案B-缩容"])

            st, rst1 = req("POST", f"/api/projects/{eid}/snapshots/{snap1_id}/restore", {})
            self.assertEqual(st, 200)
            restored_names = [s["name"] for s in self.db.list_schemes(eid)]
            self.assertEqual(restored_names, ["方案A-扩容"])
            # Backwards compatibility: older snapshot lacking "schemes" key does not crash or erase schemes
            with self.db._connect(self.db.project_db_path(eid)) as conn:
                row_sn = conn.execute("SELECT payload_json FROM project_snapshots WHERE id = ?", (snap1_id,)).fetchone()
                old_payload = json.loads(row_sn["payload_json"])
                old_payload.pop("schemes", None)
                conn.execute(
                    "UPDATE project_snapshots SET payload_json = ? WHERE id = ?",
                    (json.dumps(old_payload, ensure_ascii=False), snap1_id),
                )
            st, _ = req("POST", f"/api/projects/{eid}/snapshots/{snap1_id}/restore", {})
            self.assertEqual(st, 200)
            self.assertEqual([s["name"] for s in self.db.list_schemes(eid)], ["方案A-扩容"])

            # 5. [R3-B03]/[R3-V01]/[R3-V05]/[R3-B07] Corrupted / 0-byte docs -> HTTP 400 INVALID_DOCUMENT (0 HTTP 500)
            bad_docs = [
                ("empty.pdf", b"", "application/pdf"),
                ("corrupt.pdf", b"%PDF-1.7-broken-payload", "application/pdf"),
                ("empty.docx", b"", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
                ("corrupt.docx", b"not-a-valid-zip-docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
                ("empty.xlsx", b"", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
                ("corrupt.xlsx", b"not-a-valid-xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
            ]
            for fn, raw_b, mime in bad_docs:
                ctype, mp = _build_multipart({"folder_cat": "方案设计提资"}, [("file", fn, raw_b, mime)])
                st, err = req("POST", f"/api/projects/{eid}/files/upload", raw_body=mp, content_type=ctype)
                self.assertEqual(st, 400, f"/files/upload {fn} expected 400, got {st}: {err}")
                self.assertEqual(err.get("code"), "INVALID_DOCUMENT")

            # Batch upload: all-corrupt -> 400 INVALID_DOCUMENT; mixed valid+corrupt -> 201 with 1 uploaded & 1 error
            ctype, mp_bad_batch = _build_multipart({}, [("files", "bad.pdf", b"%PDF-bad", "application/pdf")])
            st, err_b = req("POST", f"/api/projects/{eid}/files/upload-batch", raw_body=mp_bad_batch, content_type=ctype)
            self.assertEqual(st, 400)
            self.assertEqual(err_b.get("code"), "INVALID_DOCUMENT")

            ctype, mp_mix = _build_multipart(
                {},
                [
                    ("files", "ok.txt", "总用地面积 25000 平方米".encode("utf-8"), "text/plain"),
                    ("files", "bad.pdf", b"%PDF-bad", "application/pdf"),
                ],
            )
            st, mix_res = req("POST", f"/api/projects/{eid}/files/upload-batch", raw_body=mp_mix, content_type=ctype)
            self.assertEqual(st, 201)
            self.assertEqual(mix_res["uploaded_count"], 1)
            self.assertEqual(len(mix_res["errors"]), 1)

            # Policy /refs/upload with 0-byte PDF & corrupt DOCX -> 400 INVALID_DOCUMENT
            for fn, raw_b, mime in (
                ("empty_pol.pdf", b"", "application/pdf"),
                ("bad_pol.docx", b"corrupt-docx-bytes", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
            ):
                ctype, mp_p = _build_multipart({}, [("file", fn, raw_b, mime)])
                st, err_p = req("POST", f"/api/projects/{eid}/refs/upload", raw_body=mp_p, content_type=ctype)
                self.assertEqual(st, 400, f"/refs/upload {fn} expected 400, got {st}: {err_p}")
                self.assertEqual(err_p.get("code"), "INVALID_DOCUMENT")

            # /import-docx-comments: 0-byte multipart + corrupt / malformed XML -> 400 INVALID_DOCUMENT; valid 0-comment DOCX -> 200
            ctype_z, mp_z = _build_multipart(
                {}, [("file", "empty.docx", b"", "application/vnd.openxmlformats-officedocument.wordprocessingml.document")]
            )
            st, err_z = req("POST", f"/api/projects/{eid}/import-docx-comments", raw_body=mp_z, content_type=ctype_z)
            self.assertEqual(st, 400)
            self.assertEqual(err_z.get("code"), "INVALID_DOCUMENT")

            bad_xml_zip = io.BytesIO()
            with zipfile.ZipFile(bad_xml_zip, "w") as zbad:
                zbad.writestr("word/document.xml", b"<w:document/>")
                zbad.writestr("word/comments.xml", b"<w:comments><broken")
            for label_c, raw_c in (
                ("garbage.docx", b"not-a-zip"),
                ("bad_xml.docx", bad_xml_zip.getvalue()),
            ):
                st, err_c = req(
                    "POST",
                    f"/api/projects/{eid}/import-docx-comments",
                    {"filename": label_c, "content_base64": base64.b64encode(raw_c).decode("ascii")},
                )
                self.assertEqual(st, 400, f"/import-docx-comments {label_c} expected 400, got {st}: {err_c}")
                self.assertEqual(err_c.get("code"), "INVALID_DOCUMENT")

            valid_zero_doc = docx.Document()
            valid_zero_doc.add_paragraph("无批注的合法 Word 文档。")
            vz_buf = io.BytesIO()
            valid_zero_doc.save(vz_buf)
            st, vz_res = req(
                "POST",
                f"/api/projects/{eid}/import-docx-comments",
                {"filename": "无批注合法.docx", "content_base64": base64.b64encode(vz_buf.getvalue()).decode("ascii")},
            )
            self.assertEqual(st, 200)
            self.assertEqual(vz_res["imported_count"], 0)

            # 6. [R3-V02] Hospital MT-H01 genuinely flips T1 table conclusion to "低于建标"
            hosp = self.db.create_project("v083医院蜕变验真", pack_id="hospital", location="北京市海淀区")
            hid = hosp["id"]
            for k, v in {
                "bed_count": 500, "outpatient_daily": 1500, "site_area": 40000,
                "above_ground_area": 60000, "underground_area": 20000,
                "eng_cost": 45000, "medical_equip_cost": 12000, "other_cost": 6000,
                "annual_medical_revenue": 38000, "annual_operating_cost": 26000, "duration_months": 36,
            }.items():
                self.db.upsert_slot(hid, k, value=v, status="confirmed", owner="human", _touch=False)
            calc_mod.recalc_project(self.db, hid, create_suggestions_for_locked=False)
            st, mt_res = req("POST", f"/api/projects/{hid}/audit/metamorphic", {})
            self.assertEqual(st, 200)
            self.assertEqual(mt_res["passed"], mt_res["total"])
            mt_h01 = next(t for t in mt_res["cases"] if t["id"] == "MT-H01")
            self.assertTrue(mt_h01["passed"])
            self.assertIn("低于建标", mt_h01["actual"])
            # [R3-B08] Hospital 36-month T5 horizon note clarifies 2+10 baseline & 表 7-2
            st, h_tbls = req("GET", f"/api/projects/{hid}/tables")
            self.assertEqual(st, 200)
            t5_h = next(t for t in h_tbls["tables"] if t["id"] == "T5")
            self.assertIn("按标准2年建设期+10年运营期基准测算", t5_h["notes"])
            self.assertIn("36 个月", t5_h["notes"])
            self.assertIn("表 7-2", t5_h["notes"])

            # 7. [R3-B04] Edu-school Excel Sheet 6 prefers real annual_operating_cost & annual_energy_saving slots
            for k, v in {
                "class_count": 48, "students_per_class": 42, "site_area": 32000,
                "above_ground_area": 34500, "underground_area": 11000,
                "eng_cost": 29600, "other_cost": 4100, "renewable_energy_cost": 1800,
                "annual_operating_cost": 860, "annual_energy_saving": 96, "duration_months": 30,
            }.items():
                self.db.upsert_slot(eid, k, value=v, status="confirmed", owner="human", _touch=False)
            calc_mod.recalc_project(self.db, eid, create_suggestions_for_locked=False)
            _fn_e, e_xlsx = excel_exporter.build_financial_xlsx(self.db, eid)
            wb_e = openpyxl.load_workbook(io.BytesIO(e_xlsx), data_only=False)
            ws1_e = wb_e["01_项目参数总览"]
            ws6_e = wb_e["06_T5_12年现金流与财务评价"]
            op_row = next(r for r in range(5, ws1_e.max_row + 1) if ws1_e.cell(r, 2).value == "实测年运维经费")
            sav_row = next(r for r in range(5, ws1_e.max_row + 1) if ws1_e.cell(r, 2).value == "实测新能源年节电节费")
            self.assertEqual(ws1_e.cell(op_row, 3).value, 860)
            self.assertEqual(ws1_e.cell(sav_row, 3).value, 96)
            self.assertIn(f"$C${op_row}", str(ws6_e.cell(7, 3).value))
            self.assertIn(f"$C${sav_row}", str(ws6_e.cell(7, 6).value))
            # [R3-B08] Edu-school 30-month T5 note
            st, e_tbls = req("GET", f"/api/projects/{eid}/tables")
            t5_e = next(t for t in e_tbls["tables"] if t["id"] == "T5")
            self.assertIn("30 个月", t5_e["notes"])

            # 8. [R3-B05] & [R3-V06] Industrial-park Excel dynamic bond_term_years=15 + firr provenance inputs
            park = self.db.create_project("v083产业园15年期专项债", pack_id="industrial-park", location="北京市亦庄")
            pid_p = park["id"]
            for k, v in {
                "site_area_mu": 100, "above_ground_area": 120000, "underground_area": 20000,
                "factory_area": 90000, "rd_office_area": 22000, "support_area": 8000,
                "admin_land_ratio_pct": 6.2, "eng_cost": 40000, "infra_cost": 8000, "other_cost": 5000,
                "special_bond_amount": 30000, "bond_interest_rate_pct": 3.2, "bond_term_years": 15,
                "annual_rent_revenue": 6500, "annual_service_revenue": 900, "annual_operating_cost": 1400,
                "occupancy_rate_pct": 90, "duration_months": 30,
            }.items():
                self.db.upsert_slot(pid_p, k, value=v, status="confirmed", owner="human", _touch=False)
            calc_mod.recalc_project(self.db, pid_p, create_suggestions_for_locked=False)

            _fn_p, p_xlsx = excel_exporter.build_financial_xlsx(self.db, pid_p)
            wb_p = openpyxl.load_workbook(io.BytesIO(p_xlsx), data_only=False)
            ws1_p = wb_p["01_项目参数总览"]
            ws6_p = wb_p["06_T5_12年现金流与财务评价"]
            bt_row = next(r for r in range(5, ws1_p.max_row + 1) if ws1_p.cell(r, 2).value == "专项债存续期限")
            self.assertEqual(ws1_p.cell(bt_row, 3).value, 15)
            bt_ref_tok = f"$C${bt_row}"
            for r_op in range(7, 17):
                h_fml = str(ws6_p.cell(r_op, 8).value)
                self.assertNotIn("/10", h_fml)
                self.assertIn(bt_ref_tok, h_fml)
            dscr_fml = str(ws6_p.cell(23, 3).value)
            self.assertIn(bt_ref_tok, dscr_fml)
            self.assertIn("SUM(K7:K16)/SUM(J7:J16)", dscr_fml)

            # [R3-V06] Provenance for park firr includes annual_service_revenue & occupancy_rate_pct
            st, prov_p = req("GET", f"/api/projects/{pid_p}/provenance?category=formula&slot_key=firr")
            self.assertEqual(st, 200)
            firr_item = next(it for it in prov_p["formulas"] if it["slot_key"] == "firr")
            up_keys = {u["slot_key"] for u in firr_item["upstream_inputs"]}
            self.assertIn("annual_service_revenue", up_keys)
            self.assertIn("occupancy_rate_pct", up_keys)
            self.assertIn("配套服务 900", firr_item["substituted_expr"])
            self.assertIn("出租率 90%", firr_item["substituted_expr"])
        finally:
            server.shutdown()
            server.server_close()

    # ---- 21. v0.9.0: Plate AI SSE/Copilot Routes, 8-Action Rewrite & Merged-Cell Rich Word Export ----
    def test_v090_plate_ai_routes_and_rich_merged_docx_export(self) -> None:
        import http.client
        from backend.server import _FallbackAIEngine

        self.db.ensure_demo_seeded()
        proj = self.db.create_project("v090-Plate富文本与流式AI验真学校", pack_id="edu-school", location="北京市朝阳区")
        pid = proj["id"]
        for k, v in {
            "class_count": 36, "students_per_class": 40, "site_area": 24000,
            "above_ground_area": 22000, "underground_area": 6000,
            "eng_cost": 18000, "other_cost": 2400, "renewable_energy_cost": 1200, "duration_months": 24,
        }.items():
            self.db.upsert_slot(pid, k, value=v, status="confirmed", owner="human", _touch=False)
        calc_mod.recalc_project(self.db, pid, create_suggestions_for_locked=False)

        # 1. Rich Plate HTML with merged colspan+rowspan table, u/s/sup/sub, align, blockquote, callout, toggle & KaTeX math
        rich_plate_html = (
            '<p style="text-align:center;"><strong><u>居中下划线标题</u>与<s>删除旧口径</s>H<sub>2</sub>O / m<sup>2</sup></strong>'
            ' <span style="color:#B45309;font-size:11pt;">琥珀强调</span>'
            ' <span style="color:var(--invalid);font-size:bad;">安全降级色</span></p>'
            '<p style="text-align:right;">右对齐落款：共设 <span class="slot-chip" data-slot-key="class_count">36 班</span></p>'
            '<blockquote><p>引用强条要点：教学楼不应超过五层。<span class="cite-pill" data-ref-id="GB50099">GB 50099-2011 §4.3.2</span></p></blockquote>'
            '<div class="plate-callout" data-icon="📌"><p>关键设计提示：采用隔震支座满足 8 度设防要求。</p></div>'
            '<details><summary>展开查看地源热泵能效明细</summary><p>地源热泵 COP ≥ 4.2，年节电显著。</p></details>'
            '<p>行内公式：<span class="plate-math" data-tex="FAR = A / S"><span class="katex-mathml">FAR = A / S</span><span class="katex-html">FAR=A/S</span></span> 满足控规。</p>'
            '<div class="plate-equation" data-tex="DSCR = CF_{op} / D_{bond}"><span class="katex-html">DSCR</span></div>'
            '<table>'
            '<thead><tr><th colspan="3">建筑经济指标分组总表</th></tr></thead>'
            '<tbody>'
            '<tr><td rowspan="2">地上工程</td><td>教学楼</td><td>15000 m²</td></tr>'
            '<tr><td>综合实验楼</td><td>7000 m²</td></tr>'
            '<tr><td colspan="2">合计地上面积</td><td>22000 m²</td></tr>'
            '</tbody></table>'
        )
        self.db.upsert_block(
            pid,
            {
                "id": "blk_plate_rich",
                "chapter_id": "ch05",
                "seq": 1,
                "title": "5.1 Plate 富文本与合并表格专项",
                "stage": "ready",
                "owner": "human",
                "locked": False,
                "html_content": rich_plate_html,
                "slot_keys": ["class_count"],
                "ref_ids": ["GB50099"],
            },
        )
        self.db.upsert_block(
            pid,
            {
                "id": "blk_plate_locked",
                "chapter_id": "ch05",
                "seq": 2,
                "title": "5.2 人工定稿锁定段",
                "stage": "ready",
                "owner": "human",
                "locked": True,
                "html_content": "<p>人工定稿原文，绝不可被 AI 直接覆写。</p>",
            },
        )

        # Export Word DOCX (clean mode) and inspect raw OOXML for true w:gridSpan + w:vMerge + formatting!
        _fname, docx_bytes = exporter.build_report_docx(self.db, pid, export_mode="clean")
        with zipfile.ZipFile(io.BytesIO(docx_bytes), "r") as zf:
            doc_xml = zf.read("word/document.xml").decode("utf-8")
        self.assertIn("w:gridSpan", doc_xml)
        self.assertIn('w:val="3"', doc_xml)
        self.assertIn('w:val="2"', doc_xml)
        self.assertIn("w:vMerge", doc_xml)
        self.assertIn('w:val="restart"', doc_xml)
        self.assertIn("<w:u ", doc_xml)
        self.assertIn("<w:strike", doc_xml)
        self.assertIn('w:val="superscript"', doc_xml)
        self.assertIn('w:val="subscript"', doc_xml)
        self.assertIn('w:val="right"', doc_xml)
        self.assertIn("B45309", doc_xml)
        self.assertIn("关键设计提示：采用隔震支座", doc_xml)
        self.assertIn("▸ 展开查看地源热泵能效明细", doc_xml)
        self.assertIn("地源热泵 COP ≥ 4.2", doc_xml)
        self.assertIn("DSCR = CF_{op} / D_{bond}", doc_xml)
        # KaTeX data-tex must NOT double-print inner katex-mathml + katex-html!
        self.assertEqual(doc_xml.count("FAR = A / S"), 1)
        self.assertNotIn("FAR=A/S", doc_xml)

        # 2. HTTP tests for /ai/plate-command (UI Message Stream v1 SSE), /ai/plate-copilot, 8-action /rewrite & /rewrite/stream
        server = create_server(self.cfg, ai_engine=self.ai, auto_seed_demo=True)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{port}"

        def req_json(method: str, path: str, payload: Any = None) -> Tuple[int, Dict[str, Any]]:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
            hdrs = {"Content-Type": "application/json"} if payload is not None else {}
            r = urllib.request.Request(f"{base}{path}", data=data, headers=hdrs, method=method)
            try:
                with urllib.request.urlopen(r, timeout=20) as resp:
                    return resp.status, json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                return e.code, json.loads(e.read().decode("utf-8"))

        try:
            # 2a. POST /ai/plate-command real chunked SSE with x-vercel-ai-ui-message-stream: v1
            for prefix in ("", "/apps/1212zz-writing"):
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
                payload_cmd = json.dumps(
                    {
                        "id": "chat_1",
                        "messages": [{"role": "user", "parts": [{"type": "text", "text": "续写校园总体布局合规论证"}]}],
                        "ctx": {"blockId": "blk_plate_rich", "chapterId": "ch05", "toolName": "generate", "mode": "insert"},
                    },
                    ensure_ascii=False,
                ).encode("utf-8")
                conn.request("POST", f"{prefix}/api/projects/{pid}/ai/plate-command", body=payload_cmd, headers={"Content-Type": "application/json"})
                resp = conn.getresponse()
                raw_sse = resp.read().decode("utf-8")
                self.assertEqual(resp.status, 200)
                self.assertEqual(resp.getheader("x-vercel-ai-ui-message-stream"), "v1")
                self.assertIn("text/event-stream", resp.getheader("Content-Type") or "")
                self.assertEqual(resp.getheader("X-Accel-Buffering"), "no")
                conn.close()
                self.assertIn('"type": "start"', raw_sse)
                self.assertIn('"type": "data-toolName"', raw_sse)
                self.assertIn('"type": "text-start"', raw_sse)
                self.assertIn('"type": "text-delta"', raw_sse)
                self.assertIn('"delta":', raw_sse)
                self.assertIn('"type": "text-end"', raw_sse)
                self.assertIn('"type": "finish"', raw_sse)
                self.assertIn("data: [DONE]", raw_sse)

            # 2b. POST /ai/plate-copilot returns JSON {"text": "..."} by default (for @platejs/ai callCompletionApi) and text/plain on format="text"
            st, cp_json = req_json(
                "POST",
                f"/api/projects/{pid}/ai/plate-copilot",
                {"prompt": "本项目教学楼按二级耐火等级设计，", "blockId": "blk_plate_rich", "chapterId": "ch05"},
            )
            self.assertEqual(st, 200)
            self.assertIn("GB 55037-2022", cp_json["text"])

            r_txt = urllib.request.Request(
                f"{base}/api/projects/{pid}/ai/plate-copilot",
                data=json.dumps({"prompt": "测试文本模式", "format": "text"}, ensure_ascii=False).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(r_txt, timeout=15) as resp_t:
                self.assertEqual(resp_t.status, 200)
                self.assertIn("text/plain", resp_t.getheader("Content-Type") or "")
                self.assertIn("GB 55037-2022", resp_t.read().decode("utf-8"))

            # 2c. 8-action POST /blocks/:bid/rewrite (continue/polish/compliance_rewrite/strengthen_clause + preview + V7 lock)
            for act in ("continue", "polish", "compliance_rewrite", "strengthen_clause"):
                st, rw = req_json(
                    "POST",
                    f"/api/projects/{pid}/blocks/blk_plate_rich/rewrite",
                    {"action": act, "instruction": "强化规范依据", "selected_text": "总体布局", "apply_mode": "preview"},
                )
                self.assertEqual(st, 200)
                self.assertEqual(rw["action"], act)
                self.assertEqual(rw["apply_mode"], "preview")
                self.assertIn(f"【AI {act} 改写】", rw.get("proposed_html") or "")

            # Locked block V7 protection on commit
            st, rw_lk = req_json(
                "POST",
                f"/api/projects/{pid}/blocks/blk_plate_locked/rewrite",
                {"action": "compliance_rewrite", "instruction": "补强强条", "apply_mode": "commit"},
            )
            self.assertEqual(st, 200)
            self.assertIsNotNone(rw_lk["suggestion"])
            self.assertEqual(self.db.get_block(pid, "blk_plate_locked")["html_content"], "<p>人工定稿原文，绝不可被 AI 直接覆写。</p>")

            # 2d. POST /blocks/:bid/rewrite/stream chunked SSE
            conn2 = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
            conn2.request(
                "POST",
                f"/api/projects/{pid}/blocks/blk_plate_rich/rewrite/stream",
                body=json.dumps({"action": "strengthen_clause", "instruction": "补充抗震强条", "apply_mode": "preview"}, ensure_ascii=False).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            resp2 = conn2.getresponse()
            raw_rw_sse = resp2.read().decode("utf-8")
            self.assertEqual(resp2.status, 200)
            self.assertIn("text/event-stream", resp2.getheader("Content-Type") or "")
            self.assertIn('"type": "meta"', raw_rw_sse)
            self.assertIn('"type": "delta"', raw_rw_sse)
            self.assertIn('"type": "done"', raw_rw_sse)
            conn2.close()

            # 2e. _FallbackAIEngine honest stubs
            fb = _FallbackAIEngine(self.db, self.cfg)
            fb_evts = list(fb.stream_plate_command(pid, {}))
            self.assertTrue(any(e.get("type") == "error" for e in fb_evts))
            self.assertEqual(fb.complete_plate_copilot(pid, "hello"), "0")
            fb_rw = list(fb.stream_rewrite_block(pid, "blk_plate_rich"))
            self.assertEqual(fb_rw[0]["type"], "error")
        finally:
            server.shutdown()
            server.server_close()

    # ---- 22. v0.9.0 Hardening: Server XSS Sanitizer, Discussions CRUD, 6 Word OOXML Fixes & API Bounds ----
    def test_v090_hardening_xss_discussions_ooxml_and_api_bounds(self) -> None:
        from backend.server import sanitize_block_html

        self.db.ensure_demo_seeded()
        proj = self.db.create_project("v090-安全净化与批注持久化验真", pack_id="edu-school", location="北京市朝阳区")
        pid = proj["id"]
        self.db.upsert_slot(pid, "class_count", value=48, status="confirmed", owner="human", _touch=False)

        # 1. [P0] Unit check on sanitize_block_html: strip ALL XSS vectors while preserving Plate + domain tags 100%
        dirty_html = (
            '<p style="text-align:center; color:#B45309; background:url(javascript:alert(1));">'
            '<script>window.__xss=1</script>'
            '<iframe src="https://evil.example"></iframe>'
            '<svg onload="window.__xss=2"><circle/></svg>'
            '<img src="x" onerror="window.__xss=3">'
            '<img src="javascript:alert(1)">'
            '<img src="data:image/svg+xml;base64,PHN2Zy8+">'
            '<img src="https://safe.example/pic.png" alt="ok">'
            '<a href="javascript:alert(1)">badlink</a>'
            '<a href="  JaVaScRiPt:window.__xss=4">badlink2</a>'
            '<a href="data:text/html,<script>1</script>">badlink3</a>'
            '<a href="https://example.org/spec" target="_blank">goodlink</a>'
            '<span class="slot-chip" data-slot-key="class_count" data-locked="true" onclick="window.__xss=5">48 班</span>'
            '<span class="cite-pill" data-ref-id="GB50099" onmouseover="alert(1)">GB 50099-2011</span>'
            '<span class="plate-comment-leaf" data-comment-id="disc_1" style="background-color:#FEF08A; font-size:14px;">批注锚点</span>'
            '<mark>荧光高亮</mark>'
            '</p>'
            '<div class="blank-block" data-blank-type="pending" data-slot-key="geotech_bearing">待补地勘</div>'
            '<ul class="plate-todo-list"><li data-checked="true"><input type="checkbox" checked>已完成项</li>'
            '<li data-checked="false"><input type="checkbox">待完成项</li></ul>'
            '<details open><summary>折叠标题</summary><p>折叠正文</p></details>'
            '<div class="plate-callout" data-icon="📌" style="background-color:url(javascript:alert(1))"><p>提示内容</p></div>'
            '<span class="plate-math" data-tex="FAR = A / S">FAR</span>'
            '<hr>'
            '<table class="scheme-compare-table"><tbody><tr><td colspan="2" rowspan="2"><strong>合并加粗</strong></td><td>右侧</td></tr><tr><td>右下</td></tr></tbody></table>'
            '<img src=x onerror="window.__xss=9"'
        )
        clean_html = sanitize_block_html(dirty_html)
        for forbidden in ("<script", "<iframe", "<svg", "onerror", "onclick", "onmouseover", "javascript:", "data:text/html", "data:image/svg+xml", "url(", "__xss"):
            self.assertNotIn(forbidden, clean_html.lower(), f"Forbidden token leaked: {forbidden} in {clean_html}")
        for preserved in (
            'class="slot-chip"',
            'data-slot-key="class_count"',
            'data-locked="true"',
            'class="cite-pill"',
            'data-ref-id="GB50099"',
            'class="plate-comment-leaf"',
            'data-comment-id="disc_1"',
            'class="blank-block"',
            'data-blank-type="pending"',
            'class="plate-todo-list"',
            'type="checkbox"',
            'data-checked="true"',
            "<details",
            "<summary>",
            'class="plate-callout"',
            'data-tex="FAR = A / S"',
            'href="https://example.org/spec"',
            'src="https://safe.example/pic.png"',
            'colspan="2"',
            'rowspan="2"',
            "color:#B45309",
            "background-color:#FEF08A",
            "text-align:center",
            "<mark>",
            "<hr>",
        ):
            self.assertIn(preserved, clean_html, f"Expected preserved token missing: {preserved}")

        # 2. HTTP tests: sanitized block POST/PATCH, discussions CRUD, API bounds
        server = create_server(self.cfg, ai_engine=self.ai, auto_seed_demo=True)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{port}"

        def req_raw(method: str, path: str, raw_body: Optional[bytes] = None) -> Tuple[int, Dict[str, Any]]:
            hdrs = {"Content-Type": "application/json"} if raw_body is not None else {}
            r = urllib.request.Request(f"{base}{path}", data=raw_body, headers=hdrs, method=method)
            try:
                with urllib.request.urlopen(r, timeout=20) as resp:
                    return resp.status, json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                return e.code, json.loads(e.read().decode("utf-8"))

        def req(method: str, path: str, payload: Any = None) -> Tuple[int, Dict[str, Any]]:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
            return req_raw(method, path, raw)

        try:
            # 2a. POST /blocks & PATCH /blocks/:bid sanitize html_content server-side
            st, b_post = req(
                "POST",
                f"/api/projects/{pid}/blocks",
                {"id": "blk_xss_1", "chapter_id": "ch05", "title": "5.1 净化测试", "html_content": dirty_html},
            )
            self.assertEqual(st, 201)
            self.assertNotIn("onerror", b_post["block"]["html_content"].lower())
            self.assertNotIn("javascript:", b_post["block"]["html_content"].lower())
            self.assertIn('data-slot-key="class_count"', b_post["block"]["html_content"])

            st, b_patch = req(
                "PATCH",
                f"/api/projects/{pid}/blocks/blk_xss_1",
                {"html_content": '<p>安全文本<script>alert(9)</script><a href="javascript:alert(2)">点我</a></p>', "locked": False},
            )
            self.assertEqual(st, 200)
            self.assertNotIn("<script", b_patch["block"]["html_content"].lower())
            self.assertNotIn("javascript:", b_patch["block"]["html_content"].lower())

            # 2b. [P1 / DEEP-V03] Discussions CRUD + chapter_id filtering + 404 guards
            st, d_empty = req("GET", f"/api/projects/{pid}/discussions")
            self.assertEqual(st, 200)
            self.assertEqual(d_empty["discussions"], [])

            st, d1 = req(
                "POST",
                f"/api/projects/{pid}/discussions",
                {
                    "id": "disc_ch05_1",
                    "chapter_id": "ch05",
                    "block_id": "blk_xss_1",
                    "anchor_text": "总体布局需核实消防间距",
                    "comments": [{"author": "张总工", "text": "请补充北侧退线距离"}],
                },
            )
            self.assertEqual(st, 201)
            self.assertEqual(d1["discussion"]["id"], "disc_ch05_1")
            self.assertEqual(d1["discussion"]["project_id"], pid)
            self.assertFalse(d1["discussion"]["resolved"])
            self.assertEqual(len(d1["discussion"]["comments"]), 1)

            st, d2 = req(
                "POST",
                f"/api/projects/{pid}/discussions",
                {
                    "chapter_id": "ch01",
                    "block_id": "blk_ch01_1",
                    "anchor_text": "项目概述",
                    "comments": [{"author": "李专委", "text": "核实总投口径"}],
                },
            )
            self.assertEqual(st, 201)
            d2_id = d2["discussion"]["id"]

            st, d_all = req("GET", f"/api/projects/{pid}/discussions")
            self.assertEqual(st, 200)
            self.assertEqual(len(d_all["discussions"]), 2)
            st, d_ch05 = req("GET", f"/api/projects/{pid}/discussions?chapter_id=ch05")
            self.assertEqual(st, 200)
            self.assertEqual([x["id"] for x in d_ch05["discussions"]], ["disc_ch05_1"])

            st, d_upd = req(
                "PATCH",
                f"/api/projects/{pid}/discussions/disc_ch05_1",
                {"append_comment": {"author": "主创建筑师", "text": "已核实退线满足 12m 要求"}, "resolved": True},
            )
            self.assertEqual(st, 200)
            self.assertTrue(d_upd["discussion"]["resolved"])
            self.assertEqual(len(d_upd["discussion"]["comments"]), 2)

            st, d_404 = req("PATCH", f"/api/projects/{pid}/discussions/disc_missing", {"resolved": True})
            self.assertEqual(st, 404)

            st, d_del = req("DELETE", f"/api/projects/{pid}/discussions/{d2_id}")
            self.assertEqual(st, 200)
            self.assertTrue(d_del["deleted"])
            self.assertEqual(d_del["id"], d2_id)
            st, d_del404 = req("DELETE", f"/api/projects/{pid}/discussions/{d2_id}")
            self.assertEqual(st, 404)

            # 2c. [P2] API boundary checks for /ai/plate-command & /ai/plate-copilot
            st, e_empty = req("POST", f"/api/projects/{pid}/ai/plate-command", {})
            self.assertEqual(st, 400)
            self.assertEqual(e_empty.get("code"), "EMPTY_PROMPT")

            st, e_arr1 = req_raw("POST", f"/api/projects/{pid}/ai/plate-command", b"[1, 2]")
            self.assertEqual(st, 400)
            self.assertEqual(e_arr1.get("code"), "INVALID_JSON")

            st, e_blk404 = req(
                "POST",
                f"/api/projects/{pid}/ai/plate-command",
                {
                    "messages": [{"role": "user", "parts": [{"type": "text", "text": "润色此段"}]}],
                    "ctx": {"blockId": "blk_nonexistent_999"},
                },
            )
            self.assertEqual(st, 404)
            self.assertEqual(e_blk404.get("code"), "BLOCK_NOT_FOUND")

            st, e_arr2 = req_raw("POST", f"/api/projects/{pid}/ai/plate-copilot", b"[1, 2]")
            self.assertEqual(st, 400)
            self.assertEqual(e_arr2.get("code"), "INVALID_JSON")

            # 3. [P2] 6 Word .docx OOXML fixes verified directly on word/document.xml & word/_rels/document.xml.rels
            ooxml_html = (
                '<p><mark>荧光标黄</mark> 与 <span style="background-color:#BFDBFE;">浅蓝高亮</span> '
                '详见 <a href="https://example.org/spec-304">304号文官网</a></p>'
                '<hr />'
                '<ul class="plate-todo-list">'
                '<li data-checked="true"><input type="checkbox" checked />完成地勘复核</li>'
                '<li data-checked="false"><input type="checkbox" />补充日照分析</li>'
                '</ul>'
                '<table>'
                '<thead><tr><th>项目</th><th colspan="2">指标汇总</th></tr></thead>'
                '<tbody>'
                '<tr><td rowspan="2"><strong>主体工程加粗</strong></td><td>教学楼</td><td><span class="slot-chip" data-slot-key="class_count">48 班</span></td></tr>'
                '<tr><td>实验楼</td><td>6,000 m²</td></tr>'
                '<tr><td colspan="2"><strong>合并合计加粗</strong></td><td>全部达标</td></tr>'
                '</tbody></table>'
                '<p>正常文本<script>window.__xss="script"</script>后续文本</p>'
                '<p>尾部正文<img src=x onerror="window.__xss=1"</p>'
                '<p>未闭合脚本<script>window.__xss="unclosed"</p>'
            )
            self.db.upsert_block(
                pid,
                {
                    "id": "blk_ooxml_6",
                    "chapter_id": "ch05",
                    "seq": 2,
                    "title": "5.2 Word OOXML 六项专项验真",
                    "stage": "ready",
                    "owner": "human",
                    "locked": False,
                    "html_content": ooxml_html,
                    "slot_keys": ["class_count"],
                },
            )
            _fn, d_bytes = exporter.build_report_docx(self.db, pid, export_mode="clean")
            with zipfile.ZipFile(io.BytesIO(d_bytes), "r") as zf:
                doc_xml = zf.read("word/document.xml").decode("utf-8")
                rels_xml = zf.read("word/_rels/document.xml.rels").decode("utf-8")

            # 1) <hr/> -> w:pBdr/w:bottom with CBD5E1
            self.assertIn('w:color="CBD5E1"', doc_xml)
            # 2) <mark> + background-color -> w:rPr/w:shd FEF08A & BFDBFE
            self.assertIn('w:fill="FEF08A"', doc_xml)
            self.assertIn('w:fill="BFDBFE"', doc_xml)
            # 3) Checklist -> ☑ & ☐ prefixes
            self.assertIn("☑ ", doc_xml)
            self.assertIn("完成地勘复核", doc_xml)
            self.assertIn("☐ ", doc_xml)
            self.assertIn("补充日照分析", doc_xml)
            # 4) <a href="https://..."> -> real w:hyperlink + external HYPERLINK rel
            self.assertIn("<w:hyperlink ", doc_xml)
            self.assertIn("304号文官网", doc_xml)
            self.assertIn("https://example.org/spec-304", rels_xml)
            self.assertIn("relationships/hyperlink", rels_xml)
            # 5) Bold <strong> preserved inside merged colspan & rowspan cells + real w:gridSpan & w:vMerge
            self.assertIn("w:gridSpan", doc_xml)
            self.assertIn("w:vMerge", doc_xml)
            self.assertIn("主体工程加粗", doc_xml)
            self.assertIn("合并合计加粗", doc_xml)
            # Confirm <w:b/> appears inside the run containing 合并合计加粗
            doc_root = ET.fromstring(doc_xml.encode("utf-8"))
            W_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
            bold_merged_ok = False
            for r_el in doc_root.iter(f"{W_NS}r"):
                r_txt = "".join(t.text or "" for t in r_el.iter(f"{W_NS}t"))
                if "合并合计加粗" in r_txt:
                    rpr = r_el.find(f"{W_NS}rPr")
                    if rpr is not None and rpr.find(f"{W_NS}b") is not None:
                        bold_merged_ok = True
                        break
            self.assertTrue(bold_merged_ok, "Expected <w:b/> bold mark on merged cell text '合并合计加粗'")
            # 6) Paired/unclosed <script> bodies and malformed unclosed <img src=x onerror="..."> MUST NOT leak into Word text
            self.assertNotIn("onerror", doc_xml)
            self.assertNotIn("<img", doc_xml)
            self.assertNotIn("__xss", doc_xml)
            self.assertIn("正常文本", doc_xml)
            self.assertIn("后续文本", doc_xml)
        finally:
            server.shutdown()
            server.server_close()

    # ---- 29. v0.9.6: Bidirectional Word comments.xml <-> block_discussions, Snapshot Prose Diff, WAL & Read Cache ----
    def test_v096_word_comments_roundtrip_snapshot_prose_diff_and_wal_cache(self) -> None:
        proj = self.db.create_project("v096全闭环验收学校项目", pack_id="edu-school", location="北京市朝阳区")
        pid = proj["id"]
        self.db.upsert_slot(pid, "class_count", value=36, unit="班", status="confirmed", owner="human")
        self.db.upsert_slot(pid, "site_area", value=24000, unit="m²", status="confirmed", owner="human")
        self.db.upsert_slot(pid, "above_ground_area", value=26000, unit="m²", status="confirmed", owner="human")
        calc_mod.recalc_project(self.db, pid, create_suggestions_for_locked=False)

        ch01_blocks = self.db.get_chapter_blocks(pid, "ch01")
        self.assertGreaterEqual(len(ch01_blocks), 1)
        target_blk = ch01_blocks[0]
        bid = target_blk["id"]
        self.db.upsert_block(
            pid,
            {
                "id": bid,
                "chapter_id": "ch01",
                "seq": target_blk.get("seq", 1),
                "title": target_blk.get("title") or "1.1 项目背景与建设必要性",
                "stage": "ready",
                "owner": "human",
                "locked": False,
                "html_content": "<p>本项目拟建36班九年一贯制学校，定位为区域示范教育配套工程。</p><p>建设内容涵盖教学楼、实验楼及地下车库。</p>",
            },
        )

        # 1. Verify SQLite WAL mode on both meta DB and project DB
        with self.db._connect(self.db.config.meta_db_path, readonly=True) as conn:
            self.assertEqual(str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower(), "wal")
        with self.db._connect(self.db.project_db_path(pid), readonly=True) as conn:
            self.assertEqual(str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower(), "wal")

        # 2. [LIFE-P1-2] Create open + resolved Plate discussions and verify real OOXML word/comments.xml
        d_open = self.db.create_discussion(
            pid,
            {
                "id": "qa_c1",
                "chapter_id": "ch01",
                "block_id": bid,
                "anchor_text": "36班九年一贯制学校",
                "resolved": False,
                "comments": [
                    {"author": "张总工", "text": "请核对36班小学与初中配比口径"},
                    {"author": "李工", "text": "已与教委核实为24班小学+12班初中"},
                ],
            },
        )
        d_res = self.db.create_discussion(
            pid,
            {
                "id": "qa_c2",
                "chapter_id": "ch01",
                "block_id": bid,
                "anchor_text": "地下车库",
                "resolved": True,
                "comments": [{"author": "王审校", "text": "地下车库人防配建面积已闭合"}],
            },
        )
        self.assertEqual(d_open["id"], "qa_c1")
        self.assertTrue(d_res["resolved"])

        # Clean mode must NOT emit word/comments.xml
        _fn_clean, clean_bytes = exporter.build_report_docx(self.db, pid, export_mode="clean")
        with zipfile.ZipFile(io.BytesIO(clean_bytes), "r") as zf_clean:
            self.assertNotIn("word/comments.xml", zf_clean.namelist())

        # Review mode MUST emit valid OOXML word/comments.xml + anchors + [Content_Types] + rels
        _fn_rev, rev_bytes = exporter.build_report_docx(self.db, pid, export_mode="review")
        # python-docx must re-open cleanly with 0 errors
        reopened_doc = docx.Document(io.BytesIO(rev_bytes))
        self.assertGreater(len(reopened_doc.paragraphs), 5)

        with zipfile.ZipFile(io.BytesIO(rev_bytes), "r") as zf_rev:
            names = set(zf_rev.namelist())
            self.assertIn("word/comments.xml", names)
            comments_xml = zf_rev.read("word/comments.xml").decode("utf-8")
            ct_xml = zf_rev.read("[Content_Types].xml").decode("utf-8")
            rels_xml = zf_rev.read("word/_rels/document.xml.rels").decode("utf-8")
            doc_xml = zf_rev.read("word/document.xml").decode("utf-8")

        self.assertIn('PartName="/word/comments.xml"', ct_xml)
        self.assertIn("application/vnd.openxmlformats-officedocument.wordprocessingml.comments+xml", ct_xml)
        self.assertIn("http://schemas.openxmlformats.org/officeDocument/2006/relationships/comments", rels_xml)
        self.assertIn('Target="comments.xml"', rels_xml)
        self.assertIn("w:commentRangeStart", doc_xml)
        self.assertIn("w:commentRangeEnd", doc_xml)
        self.assertIn("w:commentReference", doc_xml)
        self.assertIn("请核对36班小学与初中配比口径", comments_xml)
        self.assertIn("↳ 李工：已与教委核实为24班小学+12班初中", comments_xml)
        self.assertIn("[已解决] 地下车库人防配建面积已闭合", comments_xml)

        parsed_back = doc_parser.extract_docx_comments(rev_bytes)
        self.assertEqual(len(parsed_back), 2)
        self.assertTrue(any("36班小学与初中配比口径" in c["comment_text"] for c in parsed_back))
        self.assertTrue(any("[已解决]" in c["comment_text"] for c in parsed_back))

        # 3. Start real HTTP server to test import-docx-comments bidirectional sync, snapshot prose diff & read cache
        server = create_server(self.cfg, ai_engine=self.ai, auto_seed_demo=False)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{port}"
        try:
            def req(method: str, path: str, body_obj: Any = None) -> Tuple[int, Dict[str, Any], Dict[str, str]]:
                raw = json.dumps(body_obj, ensure_ascii=False).encode("utf-8") if body_obj is not None else None
                hdrs = {"Content-Type": "application/json"} if raw is not None else {}
                r = urllib.request.Request(f"{base}{path}", data=raw, headers=hdrs, method=method)
                try:
                    with urllib.request.urlopen(r, timeout=20) as resp:
                        rh = {k.lower(): v for k, v in resp.headers.items()}
                        return resp.status, json.loads(resp.read().decode("utf-8")), rh
                except urllib.error.HTTPError as e:
                    rh = {k.lower(): v for k, v in e.headers.items()}
                    return e.code, json.loads(e.read().decode("utf-8")), rh

            # 3a. Re-importing our own review.docx must NOT duplicate existing native Plate discussions qa_c1 / qa_c2
            st, imp_self, _ = req(
                "POST",
                f"/api/projects/{pid}/import-docx-comments",
                {
                    "filename": "self_review.docx",
                    "content_base64": base64.b64encode(rev_bytes).decode("ascii"),
                    "generate_patches": False,
                },
            )
            self.assertEqual(st, 200)
            self.assertEqual(imp_self["imported_count"], 2)
            self.assertEqual(imp_self["synced_discussions_count"], 0)
            self.assertEqual(len(self.db.list_discussions(pid)), 2)

            # 3b. Import an external Word review DOCX with a brand-new reviewer comment -> syncs idempotently into block_discussions
            ext_docx = self._make_commented_docx(
                "第1章 概述",
                target_blk.get("title") or "1.1 项目背景与建设必要性",
                "本项目拟建36班九年一贯制学校，定位为区域示范教育配套工程。",
                "请补充抗震设防烈度8度与绿色建筑二星级核查结论",
                author="外部评审总工",
            )
            st, imp_ext1, _ = req(
                "POST",
                f"/api/projects/{pid}/import-docx-comments",
                {
                    "filename": "expert_markup.docx",
                    "content_base64": base64.b64encode(ext_docx).decode("ascii"),
                    "generate_patches": False,
                },
            )
            self.assertEqual(st, 200)
            self.assertEqual(imp_ext1["imported_count"], 1)
            self.assertEqual(imp_ext1["synced_discussions_count"], 1)
            new_disc_id = imp_ext1["synced_discussion_ids"][0]
            self.assertTrue(new_disc_id.startswith("disc_docx_"))
            all_discs = self.db.list_discussions(pid)
            self.assertEqual(len(all_discs), 3)
            self.assertTrue(any(d["id"] == "qa_c1" for d in all_discs))
            self.assertTrue(any(d["id"] == new_disc_id and "抗震设防烈度8度" in d["comments"][0]["text"] for d in all_discs))

            # Re-importing the exact same external DOCX a 2nd time MUST be idempotent (0 new block_discussions)
            st, imp_ext2, _ = req(
                "POST",
                f"/api/projects/{pid}/import-docx-comments",
                {
                    "filename": "expert_markup.docx",
                    "content_base64": base64.b64encode(ext_docx).decode("ascii"),
                    "generate_patches": False,
                },
            )
            self.assertEqual(st, 200)
            self.assertEqual(imp_ext2["synced_discussions_count"], 0)
            self.assertEqual(len(self.db.list_discussions(pid)), 3)

            # 4. [LIFE-P2-2] Snapshot Diff returns prose line-level diff (including SENTINEL_SNAP_98765)
            st, snap_res, _ = req("POST", f"/api/projects/{pid}/snapshots", {"label": "基线快照"})
            self.assertEqual(st, 201)
            snap_id = snap_res["snapshot"]["id"]

            st, _, _ = req(
                "PATCH",
                f"/api/projects/{pid}/blocks/{bid}",
                {
                    "html_content": (
                        "<p>本项目拟建36班九年一贯制学校，定位为区域示范教育配套工程。</p>"
                        "<p>建设内容新增 SENTINEL_SNAP_98765 专项绿色低碳示范条款。</p>"
                    )
                },
            )
            self.assertEqual(st, 200)

            st, diff_res, _ = req("GET", f"/api/projects/{pid}/snapshots/{snap_id}/diff")
            self.assertEqual(st, 200)
            bdiffs = diff_res["block_diffs"]
            self.assertEqual(len(bdiffs), 1)
            bd = bdiffs[0]
            self.assertEqual(bd["block_id"], bid)
            self.assertEqual(bd["chapter_id"], "ch01")
            self.assertEqual(bd["status"], "modified")
            self.assertTrue(any("地下车库" in ln for ln in bd["removed_lines"]))
            self.assertTrue(any("SENTINEL_SNAP_98765" in ln for ln in bd["added_lines"]))
            self.assertTrue(any(ln.startswith("+") and "SENTINEL_SNAP_98765" in ln for ln in bd["diff_lines"]))
            self.assertTrue(any(ln.startswith("-") and "地下车库" in ln for ln in bd["diff_lines"]))

            # 5. [LIFE-P1-3] Project-rev read-only cache HIT & automatic invalidation on write
            for ep in ("/provenance", "/scope-options", "/schemes", "/charts", "/tables", "/import-docx-comments"):
                st1, d1, h1 = req("GET", f"/api/projects/{pid}{ep}")
                self.assertEqual(st1, 200)
                self.assertEqual(h1.get("x-read-cache"), "MISS", f"1st GET {ep} should MISS")

                t0 = time.perf_counter()
                st2, d2, h2 = req("GET", f"/api/projects/{pid}{ep}")
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                self.assertEqual(st2, 200)
                self.assertEqual(h2.get("x-read-cache"), "HIT", f"2nd GET {ep} should HIT")
                self.assertEqual(d1, d2)
                self.assertLess(elapsed_ms, 100.0, f"Cached GET {ep} took {elapsed_ms:.1f}ms")

            # Mutate a slot -> cache MUST invalidate immediately so /schemes & /charts return fresh values (MISS)
            st_upd, _, _ = req("PATCH", f"/api/projects/{pid}/slots/class_count", {"value": 48})
            self.assertEqual(st_upd, 200)

            st_ch, ch_after, h_ch = req("GET", f"/api/projects/{pid}/charts")
            self.assertEqual(st_ch, 200)
            self.assertEqual(h_ch.get("x-read-cache"), "MISS")

            st_sc, sc_after, h_sc = req("GET", f"/api/projects/{pid}/schemes")
            self.assertEqual(st_sc, 200)
            self.assertEqual(h_sc.get("x-read-cache"), "MISS")
            self.assertEqual(sc_after["baseline"]["metrics"]["class_count"], 48)
        finally:
            server.shutdown()
            server.server_close()

    # ---- 30. v0.9.9: Three-Tier Shared Graph, Export/Delete Packs, Build-Graph & Panoramic Atlas ----
    def test_v099_global_shared_graph_atlas_export_delete_and_build_graph(self) -> None:
        from backend.standards_graph import evaluate_formula_hint

        # 0. Safe AST evaluator security & missing-slot guard (ZERO eval())
        slots_ok = {
            "above_ground_area": {"label": "地上总建筑面积", "value": 26000, "unit": "m²", "status": "confirmed"},
            "civil_defense_area": {"label": "人防面积", "value": 2500, "unit": "m²", "status": "confirmed"},
            "site_area": {"label": "规划净用地面积", "value": 30000, "unit": "m²", "status": "confirmed"},
            "missing_metric": {"label": "缺失指标", "value": None, "unit": "m²", "status": "missing"},
        }
        hint_ok = evaluate_formula_hint(
            {
                "linear_expression": "civil_defense_area >= above_ground_area * 0.09",
                "variables": [
                    {"symbol": "civil_defense_area", "meaning": "人防面积", "unit": "m²", "slot_key": "civil_defense_area"},
                    {"symbol": "above_ground_area", "meaning": "地上总建筑面积", "unit": "m²", "slot_key": "above_ground_area"},
                ],
            },
            slots_ok,
        )
        self.assertIn("2,340", hint_ok)
        self.assertIn("满足", hint_ok)

        # Missing slot MUST return empty string (NEVER substitute 0!)
        hint_miss = evaluate_formula_hint(
            {
                "linear_expression": "V = 50 * (missing_metric / 1000)",
                "variables": [{"symbol": "missing_metric", "meaning": "缺失指标", "unit": "m²", "slot_key": "missing_metric"}],
            },
            slots_ok,
        )
        self.assertEqual(hint_miss, "")

        # Malicious payloads MUST be rejected cleanly by AST whitelist
        for evil in (
            "__import__('os').system('echo pwned')",
            "(1).__class__.__mro__",
            "9 ** 9 ** 9",
            "site_area / 0",
        ):
            self.assertEqual(evaluate_formula_hint({"linear_expression": evil, "variables": []}, slots_ok), "")

        # Create two sibling edu-school projects to test global shared inheritance & cross-project graph_rev cache invalidation
        p1 = self.db.create_project("图谱2.0共享源项目", pack_id="edu-school", location="北京市朝阳区")["id"]
        p2 = self.db.create_project("图谱2.0继承验证项目", pack_id="edu-school", location="北京市海淀区")["id"]
        self.db.upsert_slot(p1, "above_ground_area", value=26000, unit="m²", status="confirmed", owner="human")
        self.db.upsert_slot(p1, "civil_defense_area", value=2500, unit="m²", status="confirmed", owner="human")
        self.db.upsert_slot(p1, "site_area", value=30000, unit="m²", status="confirmed", owner="human")

        def _make_sample_jsonl_zip(std_code: str, title: str, clause_text: str) -> bytes:
            buf = io.BytesIO()
            std_json = {
                "schema_version": "STANDARD_JSONL_RUNTIME_V1",
                "metadata": {"standard_code": std_code, "standard_title": title, "standard_id": "STD-RAIN-685"},
            }
            sources = [
                {
                    "source_text_id": "RAIN-STX-4-1-1",
                    "source_kind": "clause",
                    "clause_no": "4.1.1",
                    "title": "硬化面积雨水调蓄池强制要求",
                    "normalized_text_candidate": clause_text,
                    "pdf_pages": [12],
                }
            ]
            rules = [
                {
                    "rule_id": "RULE-RAIN-4-1-1",
                    "clause_no": "4.1.1",
                    "source_text_id": "RAIN-STX-4-1-1",
                    "modality": "MANDATORY",
                    "summary": "每千平米硬化面积配建不小于50立方米调蓄设施",
                    "check_slots": ["site_area"],
                    "report_sections": ["ch05"],
                }
            ]
            formulas = [
                {
                    "formula_id": "FRM-RAIN-4-1-1",
                    "clause_no": "4.1.1",
                    "formula_name": "雨水调蓄容积估算公式",
                    "linear_expression": "V = 50 * (site_area / 1000)",
                    "variables": [
                        {"symbol": "V", "meaning": "雨水调蓄池最小有效容积", "unit": "m³", "slot_key": ""},
                        {"symbol": "site_area", "meaning": "规划净用地面积", "unit": "m²", "slot_key": "site_area"},
                    ],
                    "source_text_ids": ["RAIN-STX-4-1-1"],
                    "pdf_pages": [12],
                }
            ]
            relations = [
                {"relation_type": "DERIVED_FROM", "source_id": "RULE-RAIN-4-1-1", "target_id": "RAIN-STX-4-1-1"},
                {"relation_type": "USES_FORMULA", "source_id": "RULE-RAIN-4-1-1", "target_id": "FRM-RAIN-4-1-1"},
                {"relation_type": "SUPPORTS_REPORT_SECTION", "source_id": "RULE-RAIN-4-1-1", "target_id": "ch05"},
            ]
            with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("standard.json", json.dumps(std_json, ensure_ascii=False))
                zf.writestr("sources.jsonl", "\n".join(json.dumps(x, ensure_ascii=False) for x in sources))
                zf.writestr("rules.jsonl", "\n".join(json.dumps(x, ensure_ascii=False) for x in rules))
                zf.writestr("formulas.jsonl", "\n".join(json.dumps(x, ensure_ascii=False) for x in formulas))
                zf.writestr("tables.jsonl", "")
                zf.writestr("mind_map.jsonl", "")
                zf.writestr("relations.jsonl", "\n".join(json.dumps(x, ensure_ascii=False) for x in relations))
            return buf.getvalue()

        server = create_server(self.cfg, ai_engine=self.ai, auto_seed_demo=False)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{port}"
        try:
            def req_json(method: str, path: str, body_obj: Any = None) -> Tuple[int, Dict[str, Any], Dict[str, str]]:
                raw = json.dumps(body_obj, ensure_ascii=False).encode("utf-8") if body_obj is not None else None
                hdrs = {"Content-Type": "application/json"} if raw is not None else {}
                r = urllib.request.Request(f"{base}{path}", data=raw, headers=hdrs, method=method)
                try:
                    with urllib.request.urlopen(r, timeout=20) as resp:
                        return resp.status, json.loads(resp.read().decode("utf-8")), {k.lower(): v for k, v in resp.headers.items()}
                except urllib.error.HTTPError as e:
                    return e.code, json.loads(e.read().decode("utf-8")), {k.lower(): v for k, v in e.headers.items()}

            def req_bin(method: str, path: str) -> Tuple[int, bytes, Dict[str, str]]:
                r = urllib.request.Request(f"{base}{path}", method=method)
                with urllib.request.urlopen(r, timeout=20) as resp:
                    return resp.status, resp.read(), {k.lower(): v for k, v in resp.headers.items()}

            # 1. Verify initial /refs/graph returns loaded_packs, complete atlas & AST project_eval_hint
            st, g1, h1 = req_json("GET", f"/api/projects/{p1}/refs/graph")
            self.assertEqual(st, 200)
            self.assertEqual(h1.get("x-read-cache"), "MISS")
            self.assertGreaterEqual(len(g1["loaded_packs"]), 5)
            self.assertTrue(all(pk["scope"] == "builtin" and pk["can_delete"] is False for pk in g1["loaded_packs"]))
            atlas = g1["atlas"]
            self.assertEqual(atlas["project_node"]["id"], f"proj:{p1}")
            self.assertGreaterEqual(atlas["stats"]["standards"], 5)
            self.assertGreaterEqual(atlas["stats"]["clauses"], 10)
            self.assertGreaterEqual(atlas["stats"]["edges"], 10)
            self.assertTrue(any("2,340" in (f.get("project_eval_hint") or "") for f in atlas["formulas"]))

            # Warm cache on p2 BEFORE global import so we verify graph_rev cross-project invalidation
            st_p2_a, g2_a, _ = req_json("GET", f"/api/projects/{p2}/refs/graph")
            self.assertEqual(st_p2_a, 200)
            st_p2_b, _g2_b, h2_b = req_json("GET", f"/api/projects/{p2}/refs/graph")
            self.assertEqual(st_p2_b, 200)
            self.assertEqual(h2_b.get("x-read-cache"), "HIT")

            # 2. Import global shared pack via p1 -> p2 MUST auto-inherit immediately (MISS + present in loaded_packs & atlas)
            rain_zip = _make_sample_jsonl_zip(
                "DB11/T 685-2021",
                "雨水控制与利用工程设计规范（全局版）",
                "新建项目每千平方米硬化面积应配建不小于50立方米的雨水调蓄设施。",
            )
            st_imp, imp_g, _ = req_json(
                "POST",
                f"/api/projects/{p1}/refs/import-jsonl-pack",
                {
                    "filename": "DB11_685_2021.zip",
                    "scope": "global",
                    "content_base64": base64.b64encode(rain_zip).decode("ascii"),
                },
            )
            self.assertEqual(st_imp, 201)
            self.assertEqual(imp_g["scope"], "global")
            rain_slug = imp_g["slug"]

            st_p2_c, g2_c, h2_c = req_json("GET", f"/api/projects/{p2}/refs/graph")
            self.assertEqual(st_p2_c, 200)
            self.assertEqual(h2_c.get("x-read-cache"), "MISS")
            p2_rain = next((pk for pk in g2_c["loaded_packs"] if pk["standard_code"] == "DB11/T 685-2021"), None)
            self.assertIsNotNone(p2_rain)
            self.assertEqual(p2_rain["scope"], "global")
            self.assertTrue(p2_rain["can_delete"])

            # 3. Project override on p1 MUST shadow global on p1 with 0 duplicate clauses, while p2 stays global
            rain_proj_zip = _make_sample_jsonl_zip(
                "DB11/T 685-2021",
                "雨水控制与利用工程设计规范（项目覆盖版）",
                "本项目专项按每千平方米硬化面积配建55立方米雨水调蓄池。",
            )
            st_ov, imp_p, _ = req_json(
                "POST",
                f"/api/projects/{p1}/refs/import-jsonl-pack",
                {
                    "filename": "DB11_685_override.zip",
                    "scope": "project",
                    "content_base64": base64.b64encode(rain_proj_zip).decode("ascii"),
                },
            )
            self.assertEqual(st_ov, 201)
            self.assertEqual(imp_p["scope"], "project")
            st_g1_ov, g1_ov, _ = req_json("GET", f"/api/projects/{p1}/refs/graph?code=DB11/T%20685-2021")
            self.assertEqual(st_g1_ov, 200)
            self.assertEqual(len(g1_ov["clauses"]), 1)
            self.assertIn("55立方米", g1_ov["clauses"][0]["text"])
            self.assertIn("1,500", g1_ov["clauses"][0]["formulas"][0]["project_eval_hint"])
            p1_rain = next(pk for pk in g1_ov["loaded_packs"] if pk["standard_code"] == "DB11/T 685-2021")
            self.assertEqual(p1_rain["scope"], "project")

            # 4. Export .zip -> valid ZIP -> re-import into a 3rd project p3
            st_exp, exp_bytes, exp_hdrs = req_bin("GET", f"/api/projects/{p1}/refs/jsonl-packs/{urllib.parse.quote(rain_slug)}/export-zip")
            self.assertEqual(st_exp, 200)
            self.assertIn("application/zip", exp_hdrs.get("content-type", ""))
            self.assertTrue(exp_bytes.startswith(b"PK\x03\x04"))
            with zipfile.ZipFile(io.BytesIO(exp_bytes), "r") as zf:
                znames = set(zf.namelist())
                self.assertTrue(any(n.endswith("standard.json") for n in znames))
                self.assertTrue(any(n.endswith("formulas.jsonl") for n in znames))

            p3 = self.db.create_project("图谱2.0导入复用项目", pack_id="edu-school")["id"]
            st_reimp, reimp_res, _ = req_json(
                "POST",
                f"/api/projects/{p3}/refs/import-jsonl-pack",
                {
                    "filename": f"{rain_slug}.zip",
                    "scope": "project",
                    "content_base64": base64.b64encode(exp_bytes).decode("ascii"),
                },
            )
            self.assertEqual(st_reimp, 201)
            self.assertEqual(reimp_res["clauses_count"], 1)

            # 5. Delete protection: built-in pack MUST return 400 BUILTIN_PROTECTED; user packs delete cleanly
            st_del_bi, del_bi, _ = req_json("DELETE", f"/api/projects/{p1}/refs/jsonl-packs/GB-50099-2011")
            self.assertEqual(st_del_bi, 400)
            self.assertEqual(del_bi.get("code"), "BUILTIN_PROTECTED")

            # Delete project override on p1 -> falls back to global
            st_del_p, del_p, _ = req_json("DELETE", f"/api/projects/{p1}/refs/jsonl-packs/{urllib.parse.quote(rain_slug)}?scope=project")
            self.assertEqual(st_del_p, 200)
            self.assertTrue(del_p["deleted"])
            self.assertEqual(del_p["scope"], "project")
            self.assertTrue(any(pk["standard_code"] == "DB11/T 685-2021" and pk["scope"] == "global" for pk in del_p["loaded_packs"]))

            # Delete global pack -> removed from both p1 and p2
            st_del_g, del_g, _ = req_json("DELETE", f"/api/projects/{p1}/refs/jsonl-packs/{urllib.parse.quote(rain_slug)}?scope=global")
            self.assertEqual(st_del_g, 200)
            self.assertEqual(del_g["scope"], "global")
            st_p2_after, g2_after, _ = req_json("GET", f"/api/projects/{p2}/refs/graph")
            self.assertEqual(st_p2_after, 200)
            self.assertFalse(any(pk["standard_code"] == "DB11/T 685-2021" for pk in g2_after["loaded_packs"]))

            # 6. POST /refs/build-graph: scanned image-only PDF -> 400 INVALID_DOCUMENT; text standard -> 201 + searchable!
            scanned_pdf_doc = fitz.open()
            scanned_pdf_doc.new_page(width=595, height=842)
            scanned_pdf_bytes = scanned_pdf_doc.tobytes()
            scanned_pdf_doc.close()

            st_scan, scan_err, _ = req_json(
                "POST",
                f"/api/projects/{p1}/refs/build-graph",
                {
                    "filename": "scanned_only.pdf",
                    "scope": "project",
                    "content_base64": base64.b64encode(scanned_pdf_bytes).decode("ascii"),
                },
            )
            self.assertEqual(st_scan, 400)
            self.assertEqual(scan_err.get("code"), "INVALID_DOCUMENT")

            sample_std_text = (
                "DB11/T 9999-2025 北京市绿色校园节水专项技术规程\n\n"
                "4.1.1 新建中小学校必须采用一级水效节水器具，雨水回用率不应低于30%。\n"
                "4.2.1 校园雨水调蓄设施最小有效容积应满足 V >= 50 * (site_area / 1000)，其中 site_area 为规划净用地面积(m²)。\n"
                "4.3.1 教学楼屋顶宜同步设置雨水收集与下凹式绿地衔接设施。\n"
            )
            st_bg, bg_res, _ = req_json(
                "POST",
                f"/api/projects/{p1}/refs/build-graph",
                {
                    "filename": "DB11_9999_2025.txt",
                    "scope": "project",
                    "standard_code": "DB11/T 9999-2025",
                    "title": "北京市绿色校园节水专项技术规程",
                    "content_base64": base64.b64encode(sample_std_text.encode("utf-8")).decode("ascii"),
                },
            )
            self.assertEqual(st_bg, 201)
            self.assertEqual(bg_res["standard_code"], "DB11/T 9999-2025")
            self.assertGreaterEqual(bg_res["clauses_count"], 2)
            self.assertTrue(any(pk["standard_code"] == "DB11/T 9999-2025" for pk in bg_res["loaded_packs"]))

            # Clean up extracted pack via DELETE
            st_bg_del, bg_del_res, _ = req_json(
                "DELETE",
                f"/api/projects/{p1}/refs/jsonl-packs/{urllib.parse.quote(bg_res['slug'])}?scope=project",
            )
            self.assertEqual(st_bg_del, 200)
            self.assertTrue(bg_del_res["deleted"])

            # 7. [V099-P1-1] Regression: Chinese-slug red-header standard build-graph + export-zip (strict ASCII fallback + UTF-8 filename*)
            cn_std_text = (
                "朝发改〔2026〕88号 朝阳区绿色低碳校园建设实施细则\n\n"
                "第1条 朝阳区新建中小学校须全面执行二星级及以上绿色建筑标准。\n"
                "第2条 校园屋顶可利用面积光伏铺设比例不应低于50%，并同步核计地源热泵补助资金。\n"
            )
            st_cn, cn_res, _ = req_json(
                "POST",
                f"/api/projects/{p1}/refs/build-graph",
                {
                    "filename": "07_朝阳区绿色低碳校园建设实施细则_2026红头文件.txt",
                    "scope": "project",
                    "standard_code": "朝发改-2026-88号",
                    "title": "朝阳区绿色低碳校园建设实施细则",
                    "content_base64": base64.b64encode(cn_std_text.encode("utf-8")).decode("ascii"),
                },
            )
            self.assertEqual(st_cn, 201)
            cn_slug = cn_res["slug"]
            self.assertIn("朝发改", cn_slug)

            st_cn_exp, cn_zip, cn_hdrs = req_bin(
                "GET",
                f"/api/projects/{p1}/refs/jsonl-packs/{urllib.parse.quote(cn_slug)}/export-zip",
            )
            self.assertEqual(st_cn_exp, 200)
            self.assertIn("application/zip", cn_hdrs.get("content-type", ""))
            cd_val = cn_hdrs.get("content-disposition", "")
            cd_val.encode("ascii")  # Header MUST be 100% pure ASCII / latin-1 safe
            self.assertIn("filename*=UTF-8''", cd_val)
            self.assertTrue(cn_zip.startswith(b"PK\x03\x04"))

            st_cn_del, cn_del_res, _ = req_json(
                "DELETE",
                f"/api/projects/{p1}/refs/jsonl-packs/{urllib.parse.quote(cn_slug)}?scope=project",
            )
            self.assertEqual(st_cn_del, 200)
            self.assertTrue(cn_del_res["deleted"])
        finally:
            server.shutdown()
            server.server_close()

    # ---- 31. v0.9.12: Project Unit Text Slots, Lossless Sync, Ban Waived Bypass & 4-Field Intake ----
    def test_v0912_unit_slots_lossless_sync_ban_waive_and_intake(self) -> None:
        from backend.db import _PACK_SLOTS_SYNCED

        # 1. All 3 packs seed project_unit_name & project_unit_nature as required text slots on new projects
        for pk in ("edu-school", "hospital", "industrial-park"):
            p_new = self.db.create_project(f"单位槽位验证-{pk}", pack_id=pk, location="北京市朝阳区")
            smap_pk = {s["slot_key"]: s for s in self.db.list_slots(p_new["id"])}
            for ukey in ("project_unit_name", "project_unit_nature"):
                self.assertIn(ukey, smap_pk, f"{pk} missing {ukey}")
                self.assertEqual(smap_pk[ukey]["type"], "text")
                self.assertEqual(smap_pk[ukey]["unit"], "")
                self.assertTrue(smap_pk[ukey]["required"])
                self.assertEqual(smap_pk[ukey]["status"], "missing")
                self.assertIsNone(smap_pk[ukey]["value"])

        # 2. Existing legacy project lossless backfill (never overwrites existing slots)
        proj = self.db.create_project("存量项目无损补齐验证", pack_id="edu-school", location="北京市朝阳区")
        pid = proj["id"]
        self.db.upsert_slot(pid, "class_count", value=54, unit="班", status="confirmed", owner="human")
        self.db.upsert_slot(pid, "site_area", value=32000, unit="m²", status="confirmed", owner="human")
        self.db.upsert_slot(pid, "above_ground_area", value=36000, unit="m²", status="confirmed", owner="human")

        # Simulate legacy DB lacking the 2 new slots + having a legacy 'waived' slot
        db_path = self.db.project_db_path(pid)
        with self.db._connect(db_path) as conn:
            conn.execute("DELETE FROM project_slots WHERE slot_key IN ('project_unit_name', 'project_unit_nature')")
            conn.execute("UPDATE project_slots SET status='waived', value=NULL, num_value=NULL WHERE slot_key='hvac_load_kw'")
        for k in [x for x in _PACK_SLOTS_SYNCED if x[0] == str(db_path.resolve())]:
            _PACK_SLOTS_SYNCED.discard(k)

        p_reloaded = self.db.get_project(pid)
        self.assertIsNotNone(p_reloaded)
        smap = {s["slot_key"]: s for s in self.db.list_slots(pid)}
        self.assertIn("project_unit_name", smap)
        self.assertIn("project_unit_nature", smap)
        self.assertEqual(smap["project_unit_name"]["status"], "missing")
        self.assertEqual(smap["project_unit_nature"]["status"], "missing")
        # Existing confirmed slot MUST NOT be overwritten
        self.assertEqual(smap["class_count"]["value"], 54)
        self.assertEqual(smap["class_count"]["status"], "confirmed")
        # Legacy 'waived' slot MUST count in missing_slots stat
        self.assertGreaterEqual(p_reloaded["stats"]["missing_slots"], 3)

        # 3. Deterministic extraction for project_unit_name, project_unit_nature (incl. A4 PDF soft wrap!), air_defense_parking, hvac_load_kw
        intake_text = (
            "关于朝阳东坝实验学校新建工程立项与方案提资汇总\n"
            "3. 项目单位（建设单位）名称：北京市朝阳区教育委员会\n"
            "4. 项目单位性质与建设管理职责：区级政府教育行政主管部门（机关法人），负责区域内公办义\n"
            "务教育学校规划建设、政府投资项目组织实施与建成后移交运维管理。\n"
            "5. 平战结合人防地下停车位：120 个\n"
            "暖通地源热泵负荷（kW） | 520\n"
        )
        cands = doc_parser.extract_slots_deterministic([{"page": "P1", "text": intake_text}], self.db.list_slots(pid))
        cmap = {c["slot_key"]: c for c in cands}
        self.assertEqual(cmap["project_unit_name"]["value"], "北京市朝阳区教育委员会")
        self.assertEqual(
            cmap["project_unit_nature"]["value"],
            "区级政府教育行政主管部门（机关法人），负责区域内公办义务教育学校规划建设、政府投资项目组织实施与建成后移交运维管理",
        )
        self.assertEqual(cmap["air_defense_parking"]["value"], 120)
        self.assertEqual(cmap["hvac_load_kw"]["value"], 520)

        # Legacy 'waived' hvac_load_kw MUST classify as FILL_BLANK in intake diffs
        diffs_preview = doc_parser.build_intake_diffs({"id": "f_test"}, cands, self.db.list_slots(pid))
        dmap = {d["slot_key"]: d for d in diffs_preview}
        self.assertEqual(dmap["hvac_load_kw"]["diff_kind"], "FILL_BLANK")
        self.assertEqual(dmap["project_unit_name"]["diff_kind"], "FILL_BLANK")
        self.assertEqual(dmap["project_unit_nature"]["diff_kind"], "FILL_BLANK")

        # 4. HTTP checks: ban waived bypass (400 WAIVE_NOT_ALLOWED), text slot PATCH, upload + diffs/apply + DOCX export
        server = create_server(self.cfg, ai_engine=self.ai, auto_seed_demo=False)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{port}"
        try:
            def req_json(method: str, path: str, body_obj: Any = None) -> Tuple[int, Dict[str, Any]]:
                raw = json.dumps(body_obj, ensure_ascii=False).encode("utf-8") if body_obj is not None else None
                hdrs = {"Content-Type": "application/json"} if raw is not None else {}
                r = urllib.request.Request(f"{base}{path}", data=raw, headers=hdrs, method=method)
                try:
                    with urllib.request.urlopen(r, timeout=20) as resp:
                        return resp.status, json.loads(resp.read().decode("utf-8"))
                except urllib.error.HTTPError as e:
                    return e.code, json.loads(e.read().decode("utf-8"))

            # Ban waived via both {"waived": true} and {"status": "waived"}
            st_w1, res_w1 = req_json("PATCH", f"/api/projects/{pid}/slots/air_defense_parking", {"waived": True})
            self.assertEqual(st_w1, 400)
            self.assertEqual(res_w1.get("code"), "WAIVE_NOT_ALLOWED")

            st_w2, res_w2 = req_json("PATCH", f"/api/projects/{pid}/slots/project_unit_name", {"status": "waived"})
            self.assertEqual(st_w2, 400)
            self.assertEqual(res_w2.get("code"), "WAIVE_NOT_ALLOWED")

            # Direct PATCH for Chinese text slots works cleanly without float cast errors
            st_t1, res_t1 = req_json(
                "PATCH",
                f"/api/projects/{pid}/slots/project_unit_name",
                {"value": "北京市朝阳区教育委员会"},
            )
            self.assertEqual(st_t1, 200)
            self.assertEqual(res_t1["slot"]["status"], "confirmed")
            self.assertEqual(res_t1["slot"]["value"], "北京市朝阳区教育委员会")
            self.assertEqual(res_t1["slot"]["type"], "text")

            # Upload intake file -> apply diffs -> confirm all 4 fields applied cleanly (including legacy waived hvac_load_kw!)
            st_up, up_res = req_json(
                "POST",
                f"/api/projects/{pid}/files/upload",
                {
                    "filename": "01_立项与提资汇总.txt",
                    "folder_cat": "立项与规划批复",
                    "content_base64": base64.b64encode(intake_text.encode("utf-8")).decode("ascii"),
                },
            )
            self.assertEqual(st_up, 201)
            fid = up_res["file"]["id"]
            st_app, app_res = req_json("POST", f"/api/projects/{pid}/files/{fid}/apply-diffs", {})
            self.assertEqual(st_app, 200)
            self.assertGreaterEqual(app_res["applied_count"], 3)

            st_sl, sl_res = req_json("GET", f"/api/projects/{pid}/slots")
            self.assertEqual(st_sl, 200)
            smap_after = {s["slot_key"]: s for s in sl_res["slots"]}
            self.assertEqual(smap_after["project_unit_name"]["status"], "confirmed")
            self.assertEqual(smap_after["project_unit_nature"]["status"], "confirmed")
            self.assertEqual(smap_after["air_defense_parking"]["value"], 120)
            self.assertEqual(smap_after["hvac_load_kw"]["value"], 520)
            self.assertEqual(smap_after["hvac_load_kw"]["status"], "confirmed")

            # Confirm calc.py & exporter.py handle the new Chinese text slots cleanly with 0 errors
            _fn, docx_bytes = exporter.build_report_docx(self.db, pid, export_mode="clean")
            self.assertTrue(docx_bytes.startswith(b"PK\x03\x04"))
        finally:
            server.shutdown()
            server.server_close()

    def test_v0914_security_export_gate_citations_and_semantics(self) -> None:
        """Verify v0.9.14 #3/#5/#7/#8: zip-bomb/XXE/magic-byte guards, no wildcard CORS, DB XSS defense-in-depth,
        clean-mode Word zero-UI-prompt export, GET /export-readiness, validate_citation_pill + V1 clause grounding,
        expanded V2 naked metrics, and semantic class-sum & school-stage consistency checks.
        """
        proj = self.db.create_project("v0914 安全与质量闭环测试学校", pack_id="edu-school")
        pid = proj["id"]

        # ---- 1. [D-04] Zip Bomb (20KB -> 20MB, ~1000x), XXE, and forged extensions/magic bytes ----
        bomb_buf = io.BytesIO()
        with zipfile.ZipFile(bomb_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("word/document.xml", b"0" * (20 * 1024 * 1024))
        bomb_bytes = bomb_buf.getvalue()
        self.assertLess(len(bomb_bytes), 40 * 1024)
        with self.assertRaises(ValueError):
            doc_parser.parse_document_bytes_with_meta("bomb.docx", bomb_bytes)
        with self.assertRaises(ValueError):
            doc_parser.extract_docx_comments(bomb_bytes)

        xxe_buf = io.BytesIO()
        with zipfile.ZipFile(xxe_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr(
                "word/document.xml",
                b'<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><w:document/>',
            )
        xxe_bytes = xxe_buf.getvalue()
        with self.assertRaises(ValueError):
            doc_parser.parse_document_bytes_with_meta("xxe.docx", xxe_bytes)
        with self.assertRaises(ValueError):
            doc_parser.extract_docx_comments(xxe_bytes)

        with self.assertRaises(ValueError):
            doc_parser.validate_uploaded_file("evil.exe", b"MZ\x90\x00hello")
        with self.assertRaises(ValueError):
            doc_parser.validate_uploaded_file("fake.pdf", b"NOT_A_PDF_HEADER")
        with self.assertRaises(ValueError):
            doc_parser.validate_uploaded_file("shell.sh", b"#!/bin/sh\nrm -rf /")
        with self.assertRaises(ValueError):
            doc_parser.validate_uploaded_file("bin.txt", b"\x7fELF\x02\x01\x01\x00")

        # ---- 2. [D-06] Server-side defense-in-depth HTML sanitization in db.upsert_block & set_block_suggestion ----
        xss_blk = self.db.upsert_block(
            pid,
            {
                "id": "blk_ch01_xss",
                "chapter_id": "ch01",
                "seq": 1,
                "title": "1.1 项目概况",
                "stage": "ready",
                "html_content": (
                    '<p>新建 <span class="slot-chip" data-slot-key="class_count">54 班</span> 示范学校'
                    '<script>alert("xss1")</script><img src=x onerror="alert(2)">'
                    '，本章衔接 ch05 建筑方案并由 calc.py 核算槽位。</p>'
                ),
            },
        )
        self.assertNotIn("<script", xss_blk["html_content"].lower())
        self.assertNotIn("onerror", xss_blk["html_content"].lower())
        self.assertIn('data-slot-key="class_count"', xss_blk["html_content"])

        sug_blk = self.db.set_block_suggestion(
            pid,
            "blk_ch01_xss",
            {
                "id": "sug_xss_test",
                "reason": "test",
                "proposed_html": '<p>安全修订<svg onload="alert(3)"></svg><iframe src="javascript:alert(4)"></iframe></p>',
            },
        )
        assert sug_blk is not None and sug_blk.get("suggestion") is not None
        self.assertNotIn("<svg", sug_blk["suggestion"]["proposed_html"].lower())
        self.assertNotIn("<iframe", sug_blk["suggestion"]["proposed_html"].lower())
        self.assertIn("安全修订", sug_blk["suggestion"]["proposed_html"])

        # ---- 3. #8 [B-03] Contract 1 validate_citation_pill() + V1 clause verification ----
        refs = self.db.list_refs(pid)
        sg = StandardsGraphEngine(self.cfg.packs_dir)
        v_ok = verify_mod.validate_citation_pill("GB50099", "GB 50099-2011 §4.3.2", refs, graph_engine=sg)
        self.assertTrue(v_ok["ref_valid"])
        self.assertTrue(v_ok["clause_valid"])
        self.assertEqual(v_ok["canonical_ref_id"], "GB50099")

        v_art = verify_mod.validate_citation_pill("GWY-744", "国务院令第744号 §16", refs, graph_engine=sg)
        self.assertTrue(v_art["ref_valid"])
        self.assertTrue(v_art["clause_valid"])

        v_fake_ref = verify_mod.validate_citation_pill("GB50797", "GB 50797-2012", refs, graph_engine=sg)
        self.assertFalse(v_fake_ref["ref_valid"])
        self.assertFalse(v_fake_ref["clause_valid"])

        v_pseudo = verify_mod.validate_citation_pill("GB50099", "GB 50099-2011 §7%红线", refs, graph_engine=sg)
        self.assertTrue(v_pseudo["ref_valid"])
        self.assertFalse(v_pseudo["clause_valid"])
        self.assertEqual(v_pseudo["clean_label"], "GB 50099-2011")

        v_pseudo2 = verify_mod.validate_citation_pill("GWY-744", "国务院令第744号 §2021年修正", refs, graph_engine=sg)
        self.assertTrue(v_pseudo2["ref_valid"])
        self.assertFalse(v_pseudo2["clause_valid"])
        self.assertEqual(v_pseudo2["clean_label"], "国务院令第744号")

        v_bad_cl = verify_mod.validate_citation_pill("GB50099", "GB 50099-2011 §99.9.9", refs, graph_engine=sg)
        self.assertTrue(v_bad_cl["ref_valid"])
        self.assertFalse(v_bad_cl["clause_valid"])
        self.assertEqual(v_bad_cl["clean_label"], "GB 50099-2011")

        # ---- 4. #7 [B-04] / [E-05] Semantic class sum (30+18!=54), school-stage mismatch, expanded V2 & V1 in lint ----
        self.db.upsert_slot(pid, "class_count", value=54, status="confirmed", unit="班")
        self.db.upsert_slot(pid, "hvac_load_kw", value=520, status="confirmed", unit="kW")
        self.db.upsert_slot(pid, "air_defense_parking", value=120, status="confirmed", unit="个")
        self.db.upsert_slot(pid, "school_type", value="九年一贯制学校（小学30班+初中18班）", status="confirmed", unit="")

        self.db.upsert_block(
            pid,
            {
                "id": "blk_ch02_sem",
                "chapter_id": "ch02",
                "seq": 1,
                "title": "2.1 办学规模与规范引用",
                "stage": "ready",
                "html_content": (
                    '<p>本项目按完全中学及普通高中标准建设（非普通高中对比除外），总冷热负荷 520 kW，人防车位 120 个，'
                    '依据 <span class="cite-pill" data-ref-id="GB50797">GB 50797-2012</span> 及 '
                    '<span class="cite-pill" data-ref-id="GB50099">GB 50099-2011 §7%红线</span>。</p>'
                ),
            },
        )
        lint_res = verify_mod.run_lint(self.db, pid)
        findings = lint_res["findings"]
        v5_sem = [f for f in findings if f["rule_id"] == "V5" and f["severity"] == "error" and "语义算术矛盾" in f["title"]]
        v8_stage = [f for f in findings if f["rule_id"] == "V8" and f["severity"] == "error" and "学段口径错引" in f["title"]]
        v1_errs = [f for f in findings if f["rule_id"] == "V1" and f["severity"] == "error"]
        v2_naked = [f for f in findings if f["rule_id"] == "V2" and ("520 kW" in f["title"] or "120 个" in f["title"])]
        self.assertGreaterEqual(len(v5_sem), 1, f"Expected 30+18!=54 V5 error, got {findings}")
        self.assertGreaterEqual(len(v8_stage), 1, f"Expected school-stage V8 error, got {findings}")
        self.assertGreaterEqual(len(v1_errs), 2, f"Expected fake ref_id + pseudo § V1 errors, got {v1_errs}")
        self.assertGreaterEqual(len(v2_naked), 2, f"Expected expanded V2 naked metrics, got {v2_naked}")

        # Verify school_type deterministic extraction resolves the 36+18=54 consistency cleanly
        cands_v2 = doc_parser.extract_slots_deterministic(
            [{"page": "P1", "text": "办学规模调整为 54 班。\n办学类型：九年一贯制学校（小学36班+初中18班）。"}],
            self.db.list_slots(pid),
        )
        cands_map = {c["slot_key"]: c["value"] for c in cands_v2}
        self.assertEqual(cands_map.get("class_count"), 54)
        self.assertEqual(cands_map.get("school_type"), "九年一贯制学校（小学36班+初中18班）")
        self.db.upsert_slot(pid, "school_type", value=cands_map["school_type"], status="confirmed", unit="")
        lint_after_fix = verify_mod.run_lint(self.db, pid)
        v5_sem_after = [f for f in lint_after_fix["findings"] if f["rule_id"] == "V5" and "语义算术矛盾" in f["title"]]
        self.assertEqual(len(v5_sem_after), 0)

        # ---- 5. #3 [E-01] Clean Word export filters out skeleton UI prompts & legacy jargon ----
        _fn, clean_docx = exporter.build_report_docx(self.db, pid, export_mode="clean")
        with zipfile.ZipFile(io.BytesIO(clean_docx), "r") as zf:
            doc_xml = zf.read("word/document.xml").decode("utf-8", errors="ignore")
        for forbidden_clean in (
            "尚未导入项目基础提资文件",
            "点击「AI 写本章」启动生成",
            "（骨架留白）",
            "calc.py",
            "槽位",
            "ch05",
        ):
            self.assertNotIn(forbidden_clean, doc_xml, f"Clean DOCX leaked: {forbidden_clean}")

        # ---- 6. HTTP Integration: GET /export-readiness, upload guards, OPTIONS no '*', comment XSS escape ----
        server = create_server(self.cfg, ai_engine=self.ai, auto_seed_demo=False)
        port = server.server_address[1]
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        try:
            import http.client

            def _http(method: str, path: str, body_obj: Optional[Dict[str, Any]] = None) -> Tuple[int, Dict[str, str], Any]:
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
                raw_b = json.dumps(body_obj, ensure_ascii=False).encode("utf-8") if body_obj is not None else b""
                hdrs = {"Content-Type": "application/json"} if body_obj is not None else {}
                conn.request(method, path, body=raw_b, headers=hdrs)
                resp = conn.getresponse()
                data_raw = resp.read()
                resp_hdrs = {k.lower(): v for k, v in resp.getheaders()}
                conn.close()
                try:
                    parsed = json.loads(data_raw.decode("utf-8")) if data_raw else {}
                except Exception:
                    parsed = data_raw
                return resp.status, resp_hdrs, parsed

            # OPTIONS must NOT return Access-Control-Allow-Origin: *
            st_opt, hdrs_opt, _ = _http("OPTIONS", f"/api/projects/{pid}/export-readiness")
            self.assertEqual(st_opt, 204)
            self.assertNotIn("access-control-allow-origin", hdrs_opt)

            # GET /export-readiness contract check
            st_rd, _, rd = _http("GET", f"/api/projects/{pid}/export-readiness")
            self.assertEqual(st_rd, 200)
            self.assertFalse(rd["ready"])
            self.assertEqual(len(rd["undrafted_chapters"]), 8)  # ch01 & ch02 drafted; ch03..ch10 undrafted
            self.assertGreaterEqual(rd["open_lint_errors"], 2)
            self.assertGreater(rd["missing_slots"], 0)
            self.assertEqual(
                rd["blocker_count"],
                len(rd["undrafted_chapters"])
                + rd["open_lint_errors"]
                + rd["pending_interfaces"]
                + rd["pending_diffs"]
                + rd["missing_slots"],
            )

            # POST /files/upload rejects zip bomb, XXE, and forged .exe / .pdf with 400 and writes 0 files
            uploads_before = list(self.db.project_uploads_dir(pid).iterdir())
            st_b, _, res_b = _http(
                "POST",
                f"/api/projects/{pid}/files/upload",
                {"filename": "bomb.docx", "content_base64": base64.b64encode(bomb_bytes).decode("ascii")},
            )
            self.assertEqual(st_b, 400)
            self.assertEqual(res_b.get("code"), "INVALID_DOCUMENT")

            st_x, _, res_x = _http(
                "POST",
                f"/api/projects/{pid}/files/upload",
                {"filename": "xxe.docx", "content_base64": base64.b64encode(xxe_bytes).decode("ascii")},
            )
            self.assertEqual(st_x, 400)

            st_e, _, res_e = _http(
                "POST",
                f"/api/projects/{pid}/files/upload",
                {"filename": "malware.exe", "content_base64": base64.b64encode(b"MZ123456").decode("ascii")},
            )
            self.assertEqual(st_e, 400)
            self.assertEqual(res_e.get("code"), "INVALID_FILE_TYPE")

            st_fp, _, res_fp = _http(
                "POST",
                f"/api/projects/{pid}/files/upload",
                {"filename": "forged.pdf", "content_base64": base64.b64encode(b"<html>fake</html>").decode("ascii")},
            )
            self.assertEqual(st_fp, 400)
            self.assertEqual(res_fp.get("code"), "INVALID_FILE_TYPE")
            self.assertEqual(list(self.db.project_uploads_dir(pid).iterdir()), uploads_before)

            # Comment import fallback HTML escapes author/comment_text XSS cleanly (force offline fallback via app.ai=None)
            xss_docx = self._make_commented_docx(
                "第1章 概述",
                "1.1 项目概况",
                "新建 54 班示范学校。",
                comment_text='请核查<script>alert("cmt")</script><img src=x onerror=alert(9)>条款',
                author='专家<img src=x onerror=alert(8)>',
            )
            orig_app_ai = server.app.ai
            server.app.ai = None
            try:
                st_cm, _, res_cm = _http(
                    "POST",
                    f"/api/projects/{pid}/import-docx-comments",
                    {"filename": "xss_review.docx", "content_base64": base64.b64encode(xss_docx).decode("ascii")},
                )
            finally:
                server.app.ai = orig_app_ai
            self.assertEqual(st_cm, 200)
            blk_after_cm = self.db.get_block(pid, "blk_ch01_xss")
            assert blk_after_cm is not None and blk_after_cm.get("suggestion") is not None
            prop_html = blk_after_cm["suggestion"]["proposed_html"]
            self.assertNotIn("<script", prop_html.lower())
            self.assertNotIn("<img", prop_html.lower())
            self.assertIn("&lt;script&gt;", prop_html)
            self.assertIn("&lt;img ", prop_html)
        finally:
            server.shutdown()
            server.server_close()

    # ---- 34. v0.9.16 M1: SQLite v2 Migration, Optimistic Lock 409, Presence, Security Floor & Ops ----
    def test_v0916_m1_sqlite_v2_optimistic_lock_presence_security_and_ops(self) -> None:
        # 1. [R-B-01] Dynamic __version__ matches plugin/package.json
        pkg_json = json.loads((_REPO_ROOT / "plugin" / "package.json").read_text(encoding="utf-8"))
        self.assertEqual(backend_pkg.__version__, pkg_json["version"])

        # 2. Lossless SQLite v1 -> v2 migration with .pre_v2.bak + PRAGMA user_version=2 + 11 tables + 9 indexes
        legacy_root = Path(tempfile.mkdtemp(prefix="w1212_legacy_v1_"))
        try:
            legacy_cfg = load_config(
                {
                    "host": "127.0.0.1",
                    "port": 0,
                    "data_dir": legacy_root / "workbench",
                    "projects_dir": legacy_root / "projects",
                    "packs_dir": _REPO_ROOT / "packs",
                    "static_dir": _REPO_ROOT / "frontend",
                }
            )
            legacy_cfg.ensure_dirs()
            # Build genuine pre-v2 meta DB (user_version=0, missing security_mode/pack_version/export_settings_json)
            mconn = sqlite3.connect(str(legacy_cfg.meta_db_path))
            mconn.executescript(
                """
                CREATE TABLE projects (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    pack_id TEXT NOT NULL DEFAULT 'edu-school',
                    location TEXT DEFAULT '',
                    stage_summary TEXT DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    is_demo INTEGER NOT NULL DEFAULT 0
                );
                INSERT INTO projects (id, name, pack_id, location, stage_summary, created_at, updated_at, is_demo)
                VALUES ('legacy-p1', '既有线上老项目测试', 'edu-school', '北京市朝阳区', '已定稿', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z', 0);
                PRAGMA user_version = 0;
                """
            )
            mconn.commit()
            mconn.close()

            # Build genuine pre-v2 project DB (user_version=0, missing version/value_type/meta_json/claim_status/target_scope_json)
            legacy_proj_dir = legacy_cfg.projects_dir / "legacy-p1"
            legacy_proj_dir.mkdir(parents=True, exist_ok=True)
            legacy_pdb = legacy_proj_dir / "报告上下文.db"
            pconn = sqlite3.connect(str(legacy_pdb))
            pconn.executescript(
                """
                CREATE TABLE project_files (
                    id TEXT PRIMARY KEY, project_id TEXT NOT NULL, folder_cat TEXT NOT NULL DEFAULT '方案设计提资',
                    filename TEXT NOT NULL, stored_path TEXT DEFAULT '', ext TEXT DEFAULT '',
                    size_bytes INTEGER DEFAULT 0, page_count INTEGER DEFAULT 0, sha256 TEXT DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'active', note TEXT DEFAULT '', uploaded_at TEXT NOT NULL,
                    extracted_text_json TEXT DEFAULT '[]'
                );
                CREATE TABLE project_slots (
                    slot_key TEXT PRIMARY KEY, group_name TEXT NOT NULL DEFAULT '基础参数',
                    label TEXT NOT NULL, value TEXT, num_value REAL, unit TEXT DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'missing', owner TEXT NOT NULL DEFAULT 'ai',
                    locked INTEGER NOT NULL DEFAULT 0, source_file TEXT DEFAULT '',
                    source_page TEXT DEFAULT '', source_quote TEXT DEFAULT '',
                    formula TEXT DEFAULT '', updated_at TEXT NOT NULL
                );
                CREATE TABLE document_blocks (
                    id TEXT PRIMARY KEY, chapter_id TEXT NOT NULL, seq INTEGER NOT NULL DEFAULT 1,
                    title TEXT NOT NULL, stage TEXT NOT NULL DEFAULT 'pending', owner TEXT NOT NULL DEFAULT 'ai',
                    locked INTEGER NOT NULL DEFAULT 0, html_content TEXT NOT NULL DEFAULT '',
                    raw_summary_html TEXT DEFAULT '', is_collapsed INTEGER NOT NULL DEFAULT 0,
                    slot_keys_json TEXT DEFAULT '[]', ref_ids_json TEXT DEFAULT '[]',
                    blank_meta_json TEXT, verdict_json TEXT, suggestion_json TEXT,
                    updated_at TEXT NOT NULL
                );
                INSERT INTO project_slots (slot_key, group_name, label, value, num_value, unit, status, owner, locked, updated_at)
                VALUES ('class_count', '办学规模', '教学班数', '36', 36.0, '班', 'confirmed', 'human', 0, '2026-01-01T00:00:00Z');
                INSERT INTO document_blocks (id, chapter_id, seq, title, stage, owner, locked, html_content, updated_at)
                VALUES ('blk_legacy_1', 'ch01', 1, '1.1 既有段落', 'ready', 'human', 1, '<p>既有历史正文内容不可丢失。</p>', '2026-01-01T00:00:00Z');
                PRAGMA user_version = 0;
                """
            )
            pconn.commit()
            pconn.close()

            # Trigger automatic lossless migration by opening via WorkbenchDB
            legacy_db = WorkbenchDB(legacy_cfg)
            lp = legacy_db.get_project("legacy-p1")
            self.assertIsNotNone(lp)
            assert lp is not None
            self.assertEqual(lp["security_mode"], "cloud_sanitized")
            self.assertEqual(lp["pack_version"], "")

            ls = legacy_db.get_slot("legacy-p1", "class_count")
            self.assertIsNotNone(ls)
            assert ls is not None
            self.assertEqual(ls["value"], 36)
            self.assertEqual(ls["version"], 1)

            lb = legacy_db.get_block("legacy-p1", "blk_legacy_1")
            self.assertIsNotNone(lb)
            assert lb is not None
            self.assertIn("既有历史正文内容不可丢失", lb["html_content"])
            self.assertEqual(lb["version"], 1)
            self.assertEqual(lb["claim_status"], "clean")

            # Verify .pre_v2.bak files exist and pass PRAGMA quick_check
            meta_bak = legacy_cfg.meta_db_path.with_name("workbench.db.pre_v2.bak")
            proj_bak = legacy_pdb.with_name("报告上下文.db.pre_v2.bak")
            self.assertTrue(meta_bak.is_file() and meta_bak.stat().st_size > 0)
            self.assertTrue(proj_bak.is_file() and proj_bak.stat().st_size > 0)
            for bak in (meta_bak, proj_bak):
                bconn = sqlite3.connect(str(bak))
                self.assertEqual(bconn.execute("PRAGMA quick_check").fetchone()[0], "ok")
                self.assertEqual(bconn.execute("PRAGMA user_version").fetchone()[0], 0)
                bconn.close()

            # Verify PRAGMA user_version == 2, all 11 new tables + system_settings, and all 9 secondary indexes
            mchk = sqlite3.connect(str(legacy_cfg.meta_db_path))
            self.assertEqual(mchk.execute("PRAGMA user_version").fetchone()[0], 2)
            meta_tables = {r[0] for r in mchk.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            meta_indexes = {r[0] for r in mchk.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()}
            mchk.close()
            self.assertTrue({"projects", "system_settings", "outbound_audit_logs", "norm_watch_status"}.issubset(meta_tables))
            self.assertIn("idx_audit_proj_time", meta_indexes)

            pchk = sqlite3.connect(str(legacy_pdb))
            self.assertGreaterEqual(pchk.execute("PRAGMA user_version").fetchone()[0], 2)
            proj_tables = {r[0] for r in pchk.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            proj_indexes = {r[0] for r in pchk.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()}
            pchk.close()
            expected_new_proj_tables = {
                "project_schemes",
                "semantic_table_rows",
                "claim_bindings",
                "assertion_states",
                "requirements",
                "unmapped_notes",
                "export_snapshots",
                "soft_locks",
                "argument_spines",
                "excel_header_mappings",
            }
            expected_proj_indexes = {
                "idx_blocks_ch_seq",
                "idx_diffs_file_decision",
                "idx_lint_ch_status",
                "idx_ifc_status",
                "idx_claim_blk_status",
                "idx_req_ch_status",
                "idx_unmapped_ch",
                "idx_softlocks_exp",
            }
            self.assertTrue(expected_new_proj_tables.issubset(proj_tables), f"Missing tables: {expected_new_proj_tables - proj_tables}")
            self.assertTrue(expected_proj_indexes.issubset(proj_indexes), f"Missing indexes: {expected_proj_indexes - proj_indexes}")
        finally:
            shutil.rmtree(legacy_root, ignore_errors=True)

        # 3. Atomic single-tx create_project() yields user_version=2 and leaves zero .tmp_* dirs
        proj = self.db.create_project("v0916底座融合验证学校", pack_id="edu-school", location="北京市海淀区")
        pid = proj["id"]
        leftover_tmps = [p for p in self.cfg.projects_dir.iterdir() if p.name.startswith(".tmp_")]
        self.assertEqual(leftover_tmps, [])
        c_new = sqlite3.connect(str(self.db.project_db_path(pid)))
        self.assertGreaterEqual(c_new.execute("PRAGMA user_version").fetchone()[0], 2)
        c_new.close()

        # 4. HTTP tests: /api/health, optimistic lock 409, presence locks, long/traversal uploads, wave mutex, security floor, sanitized 500
        server = create_server(self.cfg, ai_engine=self.ai, auto_seed_demo=False)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def _req(method: str, path: str, payload: Optional[Dict[str, Any]] = None) -> Tuple[int, Dict[str, Any]]:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
            try:
                body_b = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else b""
                hdrs = {"Content-Type": "application/json"} if payload is not None else {}
                conn.request(method, path, body=body_b, headers=hdrs)
                resp = conn.getresponse()
                raw = resp.read().decode("utf-8", errors="replace")
                return resp.status, (json.loads(raw) if raw.strip() else {})
            finally:
                conn.close()

        try:
            # 4a. /api/health reports dynamic version & security_mode
            st_h, h_res = _req("GET", "/api/health")
            self.assertEqual(st_h, 200)
            self.assertEqual(h_res["version"], pkg_json["version"])
            self.assertEqual(h_res["security_mode"], "cloud_sanitized")

            # 4b. Optimistic lock 409 VERSION_CONFLICT on PATCH /blocks/:bid
            blk0 = self.db.get_block(pid, "blk_ch01_1")
            assert blk0 is not None
            self.assertEqual(blk0["version"], 1)

            st_b1, b1 = _req(
                "PATCH",
                f"/api/projects/{pid}/blocks/blk_ch01_1",
                {"html_content": "<p>同事A已保存第1版内容。</p>", "base_version": 1},
            )
            self.assertEqual(st_b1, 200)
            self.assertEqual(b1["block"]["version"], 2)

            st_b_conf, b_conf = _req(
                "PATCH",
                f"/api/projects/{pid}/blocks/blk_ch01_1",
                {"html_content": "<p>同事B基于旧版本提交的内容。</p>", "base_version": 1},
            )
            self.assertEqual(st_b_conf, 409)
            self.assertEqual(b_conf.get("code"), "VERSION_CONFLICT")
            self.assertEqual(b_conf.get("current_version"), 2)
            self.assertEqual(b_conf.get("base_version"), 1)
            self.assertEqual(b_conf["server_block"]["version"], 2)
            self.assertIn("同事A已保存第1版内容", b_conf["server_block"]["html_content"])
            self.assertTrue(isinstance(b_conf.get("diff_lines"), list) and len(b_conf["diff_lines"]) > 0)
            # Ensure server block was NOT overwritten
            self.assertIn("同事A已保存第1版内容", (self.db.get_block(pid, "blk_ch01_1") or {}).get("html_content", ""))

            # Retry with fresh base_version=2 -> 200 (v3), and omit base_version -> backwards-compatible 200 (v4)
            st_b2, b2 = _req(
                "PATCH",
                f"/api/projects/{pid}/blocks/blk_ch01_1",
                {"html_content": "<p>合并后第2版内容。</p>", "base_version": 2},
            )
            self.assertEqual(st_b2, 200)
            self.assertEqual(b2["block"]["version"], 3)

            st_b3, b3 = _req(
                "PATCH",
                f"/api/projects/{pid}/blocks/blk_ch01_1",
                {"html_content": "<p>旧客户端未传版本号兼容保存。</p>"},
            )
            self.assertEqual(st_b3, 200)
            self.assertEqual(b3["block"]["version"], 4)

            # 4c. Optimistic lock 409 VERSION_CONFLICT on PATCH /slots/:key
            s0 = self.db.get_slot(pid, "class_count")
            assert s0 is not None
            self.assertEqual(s0["version"], 1)

            st_s1, s1 = _req("PATCH", f"/api/projects/{pid}/slots/class_count", {"value": 36, "base_version": 1})
            self.assertEqual(st_s1, 200)
            self.assertEqual(s1["slot"]["version"], 2)

            st_s_conf, s_conf = _req("PATCH", f"/api/projects/{pid}/slots/class_count", {"value": 48, "base_version": 1})
            self.assertEqual(st_s_conf, 409)
            self.assertEqual(s_conf.get("code"), "VERSION_CONFLICT")
            self.assertEqual(s_conf.get("current_version"), 2)
            self.assertEqual(s_conf.get("base_version"), 1)
            self.assertEqual(s_conf["server_slot"]["value"], 36)
            self.assertTrue(isinstance(s_conf.get("diff_lines"), list) and len(s_conf["diff_lines"]) >= 2)

            st_s2, s2 = _req("PATCH", f"/api/projects/{pid}/slots/class_count", {"value": 48, "base_version": 2})
            self.assertEqual(st_s2, 200)
            self.assertEqual(s2["slot"]["version"], 3)
            self.assertEqual(s2["slot"]["value"], 48)

            # 4d. Soft presence locks (5-min TTL, other-holder visibility, chapter active_locks, TTL expiry, sendBeacon release)
            st_p1, p1 = _req(
                "POST",
                f"/api/projects/{pid}/blocks/blk_ch01_1/presence",
                {"holder_id": "u_alice", "holder_name": "李工"},
            )
            self.assertEqual(st_p1, 200)
            self.assertTrue(p1["acquired"])
            self.assertFalse(p1["held_by_other"])
            self.assertEqual(p1["lock"]["holder_name"], "李工")
            self.assertEqual(len(p1["active_locks"]), 1)

            # Second user sees Alice's active soft lock without overwriting it
            st_p2, p2 = _req(
                "POST",
                f"/api/projects/{pid}/blocks/blk_ch01_1/presence",
                {"holder_id": "u_bob", "holder_name": "王工"},
            )
            self.assertEqual(st_p2, 200)
            self.assertFalse(p2["acquired"])
            self.assertTrue(p2["held_by_other"])
            self.assertEqual(p2["lock"]["holder_id"], "u_alice")

            # GET /chapters/ch01 exposes active_locks
            st_ch, ch_res = _req("GET", f"/api/projects/{pid}/chapters/ch01")
            self.assertEqual(st_ch, 200)
            self.assertEqual(len(ch_res.get("active_locks") or []), 1)
            self.assertEqual(ch_res["active_locks"][0]["holder_id"], "u_alice")

            # DELETE releases Alice's lock
            st_del, del_res = _req("DELETE", f"/api/projects/{pid}/blocks/blk_ch01_1/presence?holder_id=u_alice")
            self.assertEqual(st_del, 200)
            self.assertTrue(del_res["released"])
            self.assertEqual(del_res["active_locks"], [])

            # Expired TTL soft lock is auto-pruned and can be re-acquired by another user
            st_p3, _ = _req(
                "POST",
                f"/api/projects/{pid}/blocks/blk_ch01_1/presence",
                {"holder_id": "u_bob", "holder_name": "王工", "ttl_seconds": 5},
            )
            self.assertEqual(st_p3, 200)
            with self.db._connect(self.db.project_db_path(pid)) as conn:
                conn.execute("UPDATE soft_locks SET expires_at = '2020-01-01T00:00:00Z' WHERE block_id = 'blk_ch01_1'")
            self.assertEqual(self.db.list_active_soft_locks(pid), [])
            st_p4, p4 = _req(
                "POST",
                f"/api/projects/{pid}/blocks/blk_ch01_1/presence",
                {"holder_id": "u_alice", "holder_name": "李工"},
            )
            self.assertEqual(st_p4, 200)
            self.assertTrue(p4["acquired"])

            # sendBeacon-compatible POST release
            st_pb, pb = _req(
                "POST",
                f"/api/projects/{pid}/blocks/blk_ch01_1/presence",
                {"holder_id": "u_alice", "action": "release"},
            )
            self.assertEqual(st_pb, 200)
            self.assertTrue(pb["released"])
            self.assertEqual(pb["active_locks"], [])

            # 4e. [R-Q-01]/[R-Q-04] 100+ Chinese-char filename upload 201 + ../../ traversal stripping
            long_cn_name = ("超长中文项目提资方案说明文档测试" * 7) + ".txt"  # 112 chars -> 340 UTF-8 bytes!
            self.assertGreater(len(long_cn_name.encode("utf-8")), 300)
            sample_txt = base64.b64encode("总用地面积 25000 平方米，办学规模 48 班。".encode("utf-8")).decode("ascii")
            st_u1, u1 = _req(
                "POST",
                f"/api/projects/{pid}/files/upload",
                {"filename": long_cn_name, "content_base64": sample_txt},
            )
            self.assertEqual(st_u1, 201)
            stored1 = Path(u1["file"]["stored_path"])
            self.assertTrue(stored1.is_file())
            self.assertLessEqual(len(stored1.name.encode("utf-8")), 220)

            st_u2, u2 = _req(
                "POST",
                f"/api/projects/{pid}/files/upload",
                {"filename": "../../etc/passwd.txt", "content_base64": sample_txt},
            )
            self.assertEqual(st_u2, 201)
            self.assertEqual(u2["file"]["filename"], "passwd.txt")
            stored2 = Path(u2["file"]["stored_path"]).resolve()
            self.assertEqual(stored2.parent, self.db.project_uploads_dir(pid).resolve())
            self.assertNotIn("..", stored2.name)

            # 4f. [D-08] Wave mutex 409 JOB_ALREADY_RUNNING + startup zombie wave recovery
            running_job = self.db.create_wave_job(pid, [{"chapter_id": "ch01", "wave": 1, "status": "running"}])
            self.assertEqual(running_job["status"], "running")
            st_w_dup, w_dup = _req("POST", f"/api/projects/{pid}/ai/waves/start", {"mode": "full"})
            self.assertEqual(st_w_dup, 409)
            self.assertEqual(w_dup.get("code"), "JOB_ALREADY_RUNNING")
            self.assertEqual(w_dup["job"]["id"], running_job["id"])

            # Restarting WorkbenchApp recovers zombie running wave -> interrupted
            WorkbenchApp(self.cfg, ai_engine=self.ai, auto_seed_demo=False)
            latest_after_boot = self.db.get_latest_wave_job(pid)
            self.assertIsNotNone(latest_after_boot)
            assert latest_after_boot is not None
            self.assertEqual(latest_after_boot["status"], "interrupted")

            # After recovery, starting a new wave succeeds (202)
            st_w_ok, _ = _req("POST", f"/api/projects/{pid}/ai/waves/start", {"mode": "full"})
            self.assertEqual(st_w_ok, 202)

            # 4g. Security mode floor enforcement (400 SECURITY_FLOOR_VIOLATION) + outbound audit logs
            st_sm0, sm0 = _req("GET", "/api/system/security-mode")
            self.assertEqual(st_sm0, 200)
            self.assertEqual(sm0["security_mode"], "cloud_sanitized")
            self.assertEqual(sm0["system_floor"], "cloud_sanitized")

            st_pm1, pm1 = _req("PATCH", f"/api/projects/{pid}/security-mode", {"security_mode": "private_vpc"})
            self.assertEqual(st_pm1, 200)
            self.assertEqual(pm1["security_mode"], "private_vpc")

            # Raise system floor to air_gapped -> project effective mode elevates & downgrade returns 400 SECURITY_FLOOR_VIOLATION
            st_sm1, sm1 = _req("PATCH", "/api/system/security-mode", {"security_mode": "air_gapped"})
            self.assertEqual(st_sm1, 200)
            self.assertEqual(sm1["system_floor"], "air_gapped")

            st_pm2, pm2 = _req("GET", f"/api/projects/{pid}/security-mode")
            self.assertEqual(st_pm2, 200)
            self.assertEqual(pm2["security_mode"], "air_gapped")
            self.assertEqual(pm2["system_floor"], "air_gapped")

            st_pm_bad, pm_bad = _req("PATCH", f"/api/projects/{pid}/security-mode", {"security_mode": "cloud_sanitized"})
            self.assertEqual(st_pm_bad, 400)
            self.assertEqual(pm_bad.get("code"), "SECURITY_FLOOR_VIOLATION")
            self.assertEqual(pm_bad.get("system_floor"), "air_gapped")

            # Record outbound audit log using query_sanitizer.py field contract & verify GET returns it
            self.db.record_outbound_audit(
                {
                    "project_id": pid,
                    "actor": "system",
                    "security_mode": "air_gapped",
                    "target_service": "tavily",
                    "raw_query_hash": "a" * 64,
                    "sanitized_query": "北京 中小学 绿建三星 政策",
                    "stripped_count": 2,
                    "stripped_categories": ["project_name", "exact_amount"],
                    "allowed": False,
                    "reason": "AIR_GAPPED_BLOCKED",
                }
            )
            st_pm3, pm3 = _req("GET", f"/api/projects/{pid}/security-mode")
            self.assertEqual(st_pm3, 200)
            self.assertGreaterEqual(pm3["audit_logs_count"], 1)
            self.assertEqual(pm3["recent_audits"][0]["sanitized_query"], "北京 中小学 绿建三星 政策")
            self.assertTrue(pm3["recent_audits"][0]["blocked"])
            self.assertFalse(pm3["recent_audits"][0]["allowed"])
            self.assertEqual(pm3["recent_audits"][0]["stripped_count"], 2)

            # 4h. [D-09] Unexpected server exception returns sanitized 500 with request_id (zero internal path leak)
            orig_list_packs = server.app.db.list_packs

            def _boom() -> List[Dict[str, Any]]:
                raise RuntimeError("/internal/secret/stack/boom_token_999")

            server.app.db.list_packs = _boom  # type: ignore[method-assign]
            try:
                st_500, res_500 = _req("GET", "/api/packs")
            finally:
                server.app.db.list_packs = orig_list_packs  # type: ignore[method-assign]
            self.assertEqual(st_500, 500)
            self.assertEqual(res_500.get("code"), "INTERNAL_ERROR")
            self.assertTrue(str(res_500.get("request_id") or "").startswith("req_"))
            self.assertNotIn("boom_token_999", json.dumps(res_500, ensure_ascii=False))
            self.assertNotIn("/internal/secret", json.dumps(res_500, ensure_ascii=False))
        finally:
            server.shutdown()
            server.server_close()

        # 5. #4 SIGTERM non-deadlock test: real backend.server subprocess exits cleanly < 2.0s on SIGTERM
        sig_root = Path(tempfile.mkdtemp(prefix="w1212_sigterm_"))
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.bind(("127.0.0.1", 0))
                free_port = s.getsockname()[1]
            env = dict(os.environ)
            env.update(
                {
                    "W1212_HOST": "127.0.0.1",
                    "W1212_PORT": str(free_port),
                    "W1212_DATA_DIR": str(sig_root / "workbench"),
                    "W1212_PROJECTS_DIR": str(sig_root / "projects"),
                    "W1212_PACKS_DIR": str(_REPO_ROOT / "packs"),
                    "W1212_STATIC_DIR": str(_REPO_ROOT / "frontend"),
                }
            )
            proc = subprocess.Popen(
                [sys.executable, "-m", "backend.server"],
                cwd=str(_REPO_ROOT),
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            try:
                ready = False
                deadline = time.monotonic() + 10.0
                while time.monotonic() < deadline:
                    if proc.poll() is not None:
                        break
                    try:
                        with urllib.request.urlopen(f"http://127.0.0.1:{free_port}/api/health", timeout=1.0) as r:
                            if r.status == 200:
                                ready = True
                                break
                    except Exception:
                        time.sleep(0.1)
                self.assertTrue(ready, "Subprocess backend.server did not become healthy in time")
                t0 = time.monotonic()
                proc.terminate()
                rc = proc.wait(timeout=3.0)
                elapsed = time.monotonic() - t0
                self.assertEqual(rc, 0, f"Expected clean exit 0 on SIGTERM, got {rc}")
                self.assertLess(elapsed, 2.0, f"SIGTERM shutdown took too long ({elapsed:.2f}s)")
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=2.0)
                if proc.stdout:
                    proc.stdout.close()
                if proc.stderr:
                    proc.stderr.close()
        finally:
            shutil.rmtree(sig_root, ignore_errors=True)

    # ---- 35. v0.9.17 M2: DAG (T1-T5), pack_registry Hot-Plug Thin Plugin (v2.3) & Norm Watcher C21 ----
    def test_v0917_m2_dag_t1_to_t5_hotplug_thin_plugin_and_norm_watcher(self) -> None:
        from backend import dag_engine, norm_watcher, pack_registry

        # T1: Kahn cycle detection + AST whitelist injection guard
        with self.assertRaises(dag_engine.CyclicFormulaError) as cyc_ctx:
            dag_engine.topological_order(
                {
                    "a": {"expr": "b + 1"},
                    "b": {"expr": "c * 2"},
                    "c": {"expr": "a - 3"},
                }
            )
        self.assertGreaterEqual(len(cyc_ctx.exception.cycle_path), 3)

        for evil in (
            "__import__('os').system('echo pwn')",
            "(1).__class__.__mro__",
            "[x for x in [1, 2]]",
            "eval('1+1')",
            "(lambda x: x)(1)",
        ):
            with self.assertRaises(dag_engine.UnsafeExpressionError):
                dag_engine._SafeASTEvaluator({}).eval_expr(evil)

        # T2: Decimal zero floating-point drift, strict MISSING propagation, subtotal exclusion & enum/chained assertions
        ev_dec = dag_engine._SafeASTEvaluator(
            env={
                "heating_type": "地源热泵",
                "reserve_rate": dag_engine._to_decimal("0.05"),
                "missing_val": None,
            },
            tables={
                "buildings": [
                    {"row_pk": "b1", "is_subtotal": False, "row": {"area": "1000.1"}},
                    {"row_pk": "b2", "is_subtotal": False, "row": {"area": "2000.2"}},
                    {"row_pk": "sub", "is_subtotal": True, "row": {"area": "3000.3"}},
                ]
            },
        )
        self.assertIs(ev_dec.eval_expr("0.1 + 0.2 == 0.3"), True)
        self.assertIsNone(ev_dec.eval_expr("missing_val + 10"))
        self.assertIsNone(ev_dec.eval_expr("10 / 0"))
        self.assertEqual(str(ev_dec.eval_expr("sum(col('buildings', 'area'))")), "3000.3")
        self.assertIs(ev_dec.eval_expr("heating_type != '独立燃气锅炉'"), True)
        self.assertIs(ev_dec.eval_expr("0.03 <= reserve_rate <= 0.10"), True)

        # Verify packs/industrial-park/pack.yaml cleaned redundant chapter_specs while pack_registry derives it cleanly
        park_pack = pack_registry.get_pack("industrial-park", config=self.cfg)
        self.assertNotIn("chapter_specs", park_pack.raw_pack)
        self.assertIn("ch01", park_pack.chapter_specs)
        self.assertIn("assert_admin_land_7pct", park_pack.assertions)

        # Prepare isolated packs_dir inside test temp root so hot-plugging never pollutes repo packs/
        iso_root = Path(tempfile.mkdtemp(prefix="w1212_m2_hotplug_"))
        try:
            iso_packs = iso_root / "packs"
            iso_packs.mkdir(parents=True, exist_ok=True)
            iso_cfg = load_config(
                {
                    "host": "127.0.0.1",
                    "port": 0,
                    "data_dir": iso_root / "workbench",
                    "projects_dir": iso_root / "projects",
                    "packs_dir": iso_packs,
                    "static_dir": _REPO_ROOT / "frontend",
                }
            )
            iso_db = WorkbenchDB(iso_cfg)
            iso_ai = MockAIEngine(iso_db, iso_cfg)
            server = create_server(iso_cfg, ai_engine=iso_ai, auto_seed_demo=False)
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()

            def _req(method: str, path: str, payload: Optional[Dict[str, Any]] = None) -> Tuple[int, Dict[str, Any]]:
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
                try:
                    body_b = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else b""
                    hdrs = {"Content-Type": "application/json"} if payload is not None else {}
                    conn.request(method, path, body=body_b, headers=hdrs)
                    resp = conn.getresponse()
                    raw = resp.read().decode("utf-8", errors="replace")
                    return resp.status, (json.loads(raw) if raw.strip() else {})
                finally:
                    conn.close()

            try:
                # T3 + T4 + T5: edu-school assertion flip -> BlastRadius -> commit 409/200 -> claim_invalidated blocks export -> reverify clears
                edu = iso_db.create_project("M2断言翻红闭环验证学校", pack_id="edu-school", location="北京市朝阳区")
                epid = edu["id"]
                for k, v in (
                    ("class_count", 24),
                    ("students_per_class", 45),
                    ("site_area", 24000),
                    ("above_ground_area", 19200),
                    ("underground_area", 8000),
                    ("building_height", 18),
                    ("eng_cost", 18000),
                    ("other_cost", 2500),
                    ("renewable_energy_cost", 1200),
                    ("renewable_ratio", 1.0),
                    ("heating_type", "地源热泵+空气源热泵"),
                ):
                    iso_db.upsert_slot(epid, k, value=v, status="confirmed", owner="human", _touch=False)
                calc_mod.recalc_project(iso_db, epid, create_suggestions_for_locked=False)

                # Seed unlocked ready block referencing far & renewable_ratio, plus locked block referencing above_ground_area
                iso_db.upsert_block(
                    epid,
                    {
                        "id": "blk_ch05_1",
                        "chapter_id": "ch05",
                        "seq": 1,
                        "title": "5.1 校园容积率与可再生能源供热论证",
                        "stage": "ready",
                        "owner": "ai",
                        "locked": 0,
                        "html_content": '<p>项目容积率 <span class="slot-chip" data-slot-key="far">0.8</span>，可再生能源供热占比 <span class="slot-chip" data-slot-key="renewable_ratio">1</span>，满足补助口径。</p>',
                        "slot_keys": ["far", "renewable_ratio"],
                    },
                )
                locked_orig = '<p>人工定稿锁段：地上面积 <span class="slot-chip" data-slot-key="above_ground_area">19,200 m²</span>。</p>'
                iso_db.upsert_block(
                    epid,
                    {
                        "id": "blk_ch05_2",
                        "chapter_id": "ch05",
                        "seq": 2,
                        "title": "5.2 人工定稿锁定段",
                        "stage": "ready",
                        "owner": "human",
                        "locked": 1,
                        "html_content": locked_orig,
                        "slot_keys": ["above_ground_area"],
                    },
                )

                # T3: POST /dag/simulate (pure in-memory, <50ms, flips assert_far_limit & assert_renewable_60)
                st_sim, sim_res = _req(
                    "POST",
                    f"/api/projects/{epid}/dag/simulate",
                    {"patch": {"scalars": {"above_ground_area": 36000, "renewable_ratio": 0.45}}},
                )
                self.assertEqual(st_sim, 200)
                br = sim_res["blast_radius"]
                self.assertLess(br["eval_time_ms"], 100.0)
                self.assertFalse(br["silent_ok"])
                flipped_ids = {a["id"] for a in br["flipped_assertions"] if a.get("flipped_to_fail")}
                self.assertIn("assert_far_limit", flipped_ids)
                self.assertIn("assert_renewable_60", flipped_ids)
                inv_bids = {c["block_id"] for c in br["invalidated_claims"]}
                self.assertIn("blk_ch05_1", inv_bids)
                lock_bids = {c["block_id"] for c in br["locked_block_suggestions"]}
                self.assertIn("blk_ch05_2", lock_bids)
                # Confirm ZERO DB mutation during simulate
                self.assertEqual((iso_db.get_slot(epid, "above_ground_area") or {}).get("value"), 19200)
                self.assertEqual((iso_db.get_block(epid, "blk_ch05_1") or {}).get("claim_status"), "clean")

                # T4: POST /dag/commit rejects stale base_versions with 409 VERSION_CONFLICT
                st_c409, c409 = _req(
                    "POST",
                    f"/api/projects/{epid}/dag/commit",
                    {
                        "patch": {"scalars": {"above_ground_area": 36000, "renewable_ratio": 0.45}},
                        "base_versions": {"above_ground_area": 999},
                    },
                )
                self.assertEqual(st_c409, 409)
                self.assertEqual(c409.get("code"), "VERSION_CONFLICT")

                cur_ag_ver = (iso_db.get_slot(epid, "above_ground_area") or {}).get("version", 1)
                st_com, com_res = _req(
                    "POST",
                    f"/api/projects/{epid}/dag/commit",
                    {
                        "patch": {"scalars": {"above_ground_area": 36000, "renewable_ratio": 0.45}},
                        "base_versions": {"above_ground_area": cur_ag_ver},
                        "reason": "方案扩容试算提交",
                    },
                )
                self.assertEqual(st_com, 200)
                self.assertTrue(bool(com_res.get("snapshot_id")))
                # Unlocked invalidated block marked claim_invalidated; locked block untouched + red-green suggestion attached
                b1_after = iso_db.get_block(epid, "blk_ch05_1")
                b2_after = iso_db.get_block(epid, "blk_ch05_2")
                assert b1_after is not None and b2_after is not None
                self.assertEqual(b1_after["claim_status"], "claim_invalidated")
                self.assertEqual(b2_after["html_content"], locked_orig)
                self.assertIsNotNone(b2_after.get("suggestion"))

                # GET /chapters/ch05 returns claim_binding details; GET /export-readiness blocks clean export
                st_ch5, ch5_res = _req("GET", f"/api/projects/{epid}/chapters/ch05")
                self.assertEqual(st_ch5, 200)
                ch5_b1 = next(b for b in ch5_res["blocks"] if b["id"] == "blk_ch05_1")
                self.assertEqual(ch5_b1["claim_status"], "claim_invalidated")
                self.assertIn("claim_binding", ch5_b1)

                # Seed 1 open blocker requirement to verify open_blocker_requirements in export-readiness
                with iso_db._connect(iso_db.project_db_path(epid)) as conn:
                    conn.execute(
                        """
                        INSERT INTO requirements (id, source_type, chapter_id, block_id, content, priority, status, created_at, updated_at)
                        VALUES ('req_blk_1', 'manual', 'ch05', 'blk_ch05_1', '必须补充日照复核说明', 'blocker', 'open', '2026-12-17T00:00:00Z', '2026-12-17T00:00:00Z')
                        """
                    )
                st_er1, er1 = _req("GET", f"/api/projects/{epid}/export-readiness")
                self.assertEqual(st_er1, 200)
                self.assertFalse(er1["ready"])
                self.assertEqual(len(er1["invalidated_claims"]), 1)
                self.assertEqual(er1["invalidated_claims"][0]["block_id"], "blk_ch05_1")
                self.assertEqual(er1["open_blocker_requirements"], 1)

                # T5: POST /blocks/blk_ch05_1/reverify clears claim_invalidated and removes blocker from export-readiness
                st_rv, rv_res = _req("POST", f"/api/projects/{epid}/blocks/blk_ch05_1/reverify", {})
                self.assertEqual(st_rv, 200)
                self.assertEqual(rv_res["block"]["claim_status"], "clean")
                st_er2, er2 = _req("GET", f"/api/projects/{epid}/export-readiness")
                self.assertEqual(st_er2, 200)
                self.assertEqual(er2["invalidated_claims"], [])

                # 4th Vertical Zero-Restart Hot-Plug: drop v2.3 thin plugin `feasibility-edu-research` into W1212_PACKS_DIR + cyclic bad pack
                hot_dir = iso_packs / "feasibility-edu-research"
                hot_dir.mkdir(parents=True, exist_ok=True)
                (hot_dir / "plugin.json").write_text(
                    json.dumps(
                        {
                            "vertical_id": "feasibility-edu-research",
                            "name": "高校科研用房可行性研究报告垂类插件",
                            "version": "2.2.0",
                            "architecture": "thin-vertical-plugin",
                            "entry_pack": "pack.yaml",
                            "norms_registry": "norms.yaml",
                        },
                        ensure_ascii=False,
                    ),
                    encoding="utf-8",
                )
                (hot_dir / "pack.yaml").write_text(
                    """
meta:
  pack_id: feasibility-edu-research
  version: 2.2.0
  precision: 2
scalars:
  site_area: {label: 总用地面积, unit: m², type: number, min: 0}
  above_ground_area: {label: 地上建筑面积, unit: m², type: number, min: 0}
  underground_area: {label: 地下建筑面积, unit: m², type: number, min: 0}
  researcher_count: {label: 服务科研人员规模, unit: 人, type: int, min: 1}
  eng_cost: {label: 工程费用, unit: 万元, type: number, min: 0}
  other_cost: {label: 工程建设其他费, unit: 万元, type: number, min: 0}
  reserve_rate: {label: 基本预备费率, unit: "%", type: number, default: 0.05}
formulas:
  total_area: {expr: "round(above_ground_area + underground_area, 2)", unit: m², std_refs: ["JB191-2018"]}
  far: {expr: "round(above_ground_area / site_area, 2)", unit: "", std_refs: ["NDRC-2023-304"]}
  area_per_researcher: {expr: "round(total_area / researcher_count, 2)", unit: "m²/人", std_refs: ["JB191-2018"]}
  reserve_cost: {expr: "round((eng_cost + other_cost) * reserve_rate, 2)", unit: 万元, std_refs: ["NDRC-2023-304"]}
  total_inv: {expr: "round(eng_cost + other_cost + reserve_cost, 2)", unit: 万元, std_refs: ["NDRC-2023-304"]}
assertions:
  assert_far_cap:
    expr: "far <= 2.5"
    severity: error
    std_ref: NDRC-2023-304
    message: "高校科研用地容积率超出 2.5 控制上限"
  assert_jb191_area_cap:
    expr: "area_per_researcher <= 45.0"
    severity: error
    std_ref: JB191-2018
    message: "人均科研用房面积超出建标191-2018上限"
norm_refs: [NDRC-2023-304, JB191-2018]
""",
                    encoding="utf-8",
                )
                (hot_dir / "outline.yaml").write_text(
                    """
meta: {id: outline-edu-research, version: 0.1.0}
sections:
  - {id: CH1, order: 1, title: 概述}
  - {id: CH2, order: 2, title: 项目建设背景和必要性}
  - {id: CH3, order: 3, title: 项目需求分析与产出方案}
  - {id: CH4, order: 4, title: 项目选址与要素保障}
  - {id: CH5, order: 5, title: 项目建设方案}
  - {id: CH6, order: 6, title: 项目运营方案}
  - {id: CH7, order: 7, title: 项目投融资与财务方案}
  - {id: CH8, order: 8, title: 项目影响效果分析}
  - {id: CH9, order: 9, title: 项目风险管控方案}
  - {id: CH10, order: 10, title: 研究结论与建议}
""",
                    encoding="utf-8",
                )
                (hot_dir / "norms.yaml").write_text(
                    """
meta: {id: fsr-norms, staleness_window_days: 90}
norms:
  NDRC-2023-304:
    code: 发改投资规〔2023〕304号
    title: 政府投资项目可行性研究报告编写通用大纲
    status: verified_current
    verified_at: "2020-01-01"
  JB191-2018:
    code: 建标191-2018
    title: 普通高等学校建筑面积指标
    status: in_use_unverified
  OLD-STD-2000:
    code: GB 50000-2000
    title: 废止测试旧标准
    status: superseded
    superseded_by: GB 55099-2024
""",
                    encoding="utf-8",
                )
                # Also drop a broken cyclic pack to confirm reload_packs isolates errors without crashing
                cyc_dir = iso_packs / "broken-cyclic-pack"
                cyc_dir.mkdir(parents=True, exist_ok=True)
                (cyc_dir / "pack.yaml").write_text(
                    "pack_id: broken-cyclic-pack\nformulas:\n  x: {expr: 'y + 1'}\n  y: {expr: 'x + 1'}\n",
                    encoding="utf-8",
                )

                # Zero-restart hot discovery via POST /api/packs/reload
                st_rel, rel_res = _req("POST", "/api/packs/reload", {})
                self.assertEqual(st_rel, 200)
                pack_ids_found = [p["pack_id"] for p in rel_res["packs"]]
                self.assertIn("feasibility-edu-research", pack_ids_found)
                self.assertTrue(any(e["pack_id"] == "broken-cyclic-pack" for e in rel_res["errors"]))

                # Create project on hot-plugged 4th vertical, commit inputs & verify zero-Python calculation + tables + schemes
                st_np, np_res = _req(
                    "POST",
                    "/api/projects",
                    {"name": "高校交叉科研实验楼示范项目", "pack_id": "feasibility-edu-research", "location": "北京市海淀区"},
                )
                self.assertEqual(st_np, 201)
                rpid = np_res["project"]["id"]
                self.assertEqual((iso_db.get_slot(rpid, "reserve_rate") or {}).get("value"), 0.05)

                st_rc, rc_res = _req(
                    "POST",
                    f"/api/projects/{rpid}/dag/commit",
                    {
                        "patch": {
                            "scalars": {
                                "site_area": 10000,
                                "above_ground_area": 18000,
                                "underground_area": 6000,
                                "researcher_count": 600,
                                "eng_cost": 12000,
                                "other_cost": 2000,
                            }
                        }
                    },
                )
                self.assertEqual(st_rc, 200)
                self.assertEqual((iso_db.get_slot(rpid, "total_area") or {}).get("value"), 24000)
                self.assertEqual((iso_db.get_slot(rpid, "far") or {}).get("value"), 1.8)
                self.assertEqual((iso_db.get_slot(rpid, "area_per_researcher") or {}).get("value"), 40)
                self.assertEqual((iso_db.get_slot(rpid, "reserve_cost") or {}).get("value"), 700)
                self.assertEqual((iso_db.get_slot(rpid, "total_inv") or {}).get("value"), 14700)
                self.assertEqual(rc_res["vitals"]["primary_scale_label"], "600 人")

                st_tb, tb_res = _req("GET", f"/api/projects/{rpid}/tables")
                self.assertEqual(st_tb, 200)
                self.assertEqual(len(tb_res["tables"]), 2)
                self.assertEqual(tb_res["tables"][0]["table_no"], "表 1-1")
                self.assertEqual(tb_res["tables"][1]["table_no"], "表 1-2")

                # Norm Watcher GET/POST + C21 cited-only lint + air_gapped hard block
                st_nw, nw_res = _req("GET", f"/api/norms/watch?pack_id=feasibility-edu-research&project_id={rpid}")
                self.assertEqual(st_nw, 200)
                self.assertEqual(nw_res["staleness_window_days"], 90)
                self.assertEqual(len(nw_res["volatile_classes"]), 7)
                by_nid = {it["norm_id"]: it for it in nw_res["items"]}
                self.assertEqual(by_nid["NDRC-2023-304"]["status"], "stale")
                self.assertEqual(by_nid["JB191-2018"]["status"], "in_use_unverified")
                self.assertEqual(by_nid["OLD-STD-2000"]["status"], "superseded")
                self.assertIn("GB 55099-2024", by_nid["OLD-STD-2000"]["soft_replace_trace"])

                # C21 only flags cited expired/superseded norms (cite NDRC-2023-304, do NOT cite OLD-STD-2000)
                iso_db.upsert_block(
                    rpid,
                    {
                        "id": "blk_ch01_1",
                        "chapter_id": "ch01",
                        "seq": 1,
                        "title": "1.1 科研用房概述",
                        "stage": "ready",
                        "owner": "ai",
                        "html_content": '<p>依据 <span class="cite-pill" data-ref-id="NDRC-2023-304">发改投资规〔2023〕304号</span> 编制本报告。</p>',
                        "ref_ids": ["NDRC-2023-304"],
                    },
                )
                lint_r = verify_mod.run_lint(iso_db, rpid, persist=False)
                c21_hits = [f for f in lint_r["findings"] if f["rule_id"] == "C21"]
                self.assertTrue(any("304" in f["matched_text"] for f in c21_hits), c21_hits)
                self.assertFalse(any("50000-2000" in f["matched_text"] for f in c21_hits), c21_hits)

                # Switch system to air_gapped -> POST /api/norms/watch blocks outbound and records audit
                iso_db.set_system_security_mode("air_gapped")
                st_nwp, nwp_res = _req(
                    "POST",
                    "/api/norms/watch",
                    {"pack_id": "feasibility-edu-research", "project_id": rpid},
                )
                self.assertEqual(st_nwp, 200)
                self.assertFalse(nwp_res["web_check_allowed"])
                self.assertEqual(nwp_res["online_checked"], 0)
                self.assertEqual(nwp_res["blocked_reason"], "AIR_GAPPED_BLOCKED")
                self.assertGreaterEqual(iso_db.count_outbound_audits(rpid), 1)
            finally:
                server.shutdown()
                server.server_close()
        finally:
            shutil.rmtree(iso_root, ignore_errors=True)
            pack_registry.reload_packs(self.cfg)

    def test_v100_m3_m4_roundtrip_excel_ingest_v11_spine_and_governance(self) -> None:
        """M3 + M4 (v1.0.0) end-to-end verification covering T6-T11, T14, V11, ratio % chip,
        argument-spine, requirements/export-readiness blocker, unmapped-notes, anti-WPS docx_roundtrip,
        universal excel_ingest + hidden _semantic_key, and 30 gold_snippets CI guard."""
        import base64
        import re
        import openpyxl

        from backend import docx_roundtrip, excel_exporter, excel_ingest

        # 1. Ratio % chip display fix (Gate 1 UX fix: 0.05 -> '5 %', while *_pct preserves percentage points)
        self.assertEqual(
            calc_mod.format_slot_display({"value": 0.05, "unit": "%", "status": "confirmed"}, "reserve_rate"),
            "5 %",
        )
        self.assertEqual(
            calc_mod.format_slot_display({"value": 0.60, "unit": "%", "status": "confirmed"}, "renewable_ratio"),
            "60 %",
        )
        self.assertEqual(
            calc_mod.format_slot_display({"value": 6.2, "unit": "%", "status": "confirmed"}, "admin_land_ratio_pct"),
            "6.2 %",
        )
        self.assertEqual(
            calc_mod.format_slot_display({"value": 0.8, "unit": "%", "status": "confirmed"}, "admin_land_ratio_pct"),
            "0.8 %",
        )

        # 2. V11 cliché rules & HTML text-node-safe cleaner (honoring allow_context & chip protection)
        self.assertGreaterEqual(len(verify_mod.V11_CLICHE_RULES), 20)
        sample_html = (
            '<p>综上所述，本项目总建筑面积 <span class="slot-chip" data-slot-key="total_area">27,428 m²</span> '
            '全方位赋能区域教育，完美解决学位缺口；经实测验证达到国际领先标准，'
            '但未经验证声称世界一流须改写。<span class="cite-pill" data-ref-id="304-2023">发改投资规〔2023〕304号</span></p>'
        )
        cleaned_html, v11_hits = verify_mod.clean_v11_cliches_in_html(sample_html)
        hit_terms = {h["term"] for h in v11_hits}
        self.assertIn("综上所述", hit_terms)
        self.assertIn("全方位赋能", hit_terms)
        self.assertIn("完美解决", hit_terms)
        self.assertIn("世界一流", hit_terms)
        self.assertNotIn("国际领先", hit_terms)  # protected by allow_context ("实测")
        self.assertIn('<span class="slot-chip" data-slot-key="total_area">27,428 m²</span>', cleaned_html)
        self.assertIn('<span class="cite-pill" data-ref-id="304-2023">发改投资规〔2023〕304号</span>', cleaned_html)
        self.assertIn("国际领先", cleaned_html)
        self.assertNotIn("综上所述", cleaned_html)
        self.assertNotIn("完美解决", cleaned_html)

        # 3. CI Guard: 30 desensitized gold_snippets across 3 packs (zero residual 4+ digit numbers)
        packs_root = Path(self.cfg.packs_dir)
        snippet_files: List[Path] = []
        for pk in ("edu-school", "hospital", "industrial-park"):
            gdir = packs_root / pk / "gold_snippets"
            self.assertTrue(gdir.exists(), f"Missing gold_snippets dir for {pk}")
            for ch_i in range(1, 11):
                sf = gdir / f"ch{ch_i:02d}.md"
                self.assertTrue(sf.exists(), f"Missing {sf}")
                txt = sf.read_text(encoding="utf-8")
                self.assertGreater(len(txt.strip()), 80, f"Empty gold snippet: {sf}")
                cleaned_txt = re.sub(r"(?:GB/T|GB|DB\d+|JGJ/T|JGJ|CJJ|CECA/GC|建标)\s*[0-9A-Za-z/\-\.]+", "", txt)
                cleaned_txt = re.sub(r"[〔\[（(]?(?:19|20)\d{2}[〕\]）)]?年?", "", cleaned_txt)
                residual_4digit = re.findall(r"\d{4,}(?:\.\d+)?", cleaned_txt)
                self.assertEqual(residual_4digit, [], f"Residual 4-digit numbers in {sf}: {residual_4digit}")
                snippet_files.append(sf)
        self.assertEqual(len(snippet_files), 30)

        # 4. T14 proof_ledger zero-anchor-leak check (if proof_ledger module is present)
        try:
            from backend import proof_ledger

            raw_p = "<p>本项目按核定规模推进〔T1〕，地勘承载力暂缺〔GAP-geotech_bearing〕。</p>"
            stripped_p, meta_p = proof_ledger.extract_and_strip_anchors(raw_p)
            self.assertEqual(proof_ledger.check_zero_proof_anchor_leak(stripped_p), [])
            self.assertIn("T1", meta_p.get("thesis_ids", []))
            self.assertIn("geotech_bearing", meta_p.get("gap_keys", []))
        except ImportError:
            pass

        # Spin up isolated HTTP server on demo project for full M3 + M4 API roundtrip
        iso_root = Path(tempfile.mkdtemp(prefix="w1212_v100_"))
        try:
            iso_cfg = load_config(
                {
                    "data_dir": str(iso_root / "data"),
                    "projects_dir": str(iso_root / "projects"),
                    "packs_dir": str(self.cfg.packs_dir),
                    "mock_dir": str(self.cfg.mock_dir),
                    "static_dir": str(self.cfg.static_dir),
                    "host": "127.0.0.1",
                    "port": 0,
                }
            )
            server = create_server(iso_cfg, ai_engine=self.ai, auto_seed_demo=True)
            iso_db = server.app.db  # type: ignore[attr-defined]
            port = server.server_address[1]
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            base = f"http://127.0.0.1:{port}"

            def _req(method: str, path: str, payload: Any = None) -> Tuple[int, Dict[str, Any]]:
                data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
                hdrs = {"Content-Type": "application/json"} if payload is not None else {}
                rq = urllib.request.Request(f"{base}{path}", data=data, headers=hdrs, method=method)
                try:
                    with urllib.request.urlopen(rq, timeout=20) as resp:
                        return resp.status, json.loads(resp.read().decode("utf-8"))
                except urllib.error.HTTPError as e:
                    return e.code, json.loads(e.read().decode("utf-8"))

            try:
                pid = "liangma-demo"

                # 5. V11 Lint + V7 Lock-safe Auto-fix via live blocks
                iso_db.upsert_block(
                    pid,
                    {
                        "id": "blk_v11_unlocked",
                        "chapter_id": "ch02",
                        "seq": 90,
                        "title": "2.9 去AI味测试未锁段",
                        "stage": "ready",
                        "owner": "ai",
                        "locked": False,
                        "html_content": "<p>综上所述，本项目全方位赋能区域发展。</p>",
                    },
                )
                locked_v11_html = "<p>总而言之，本方案完美解决交通组织问题。</p>"
                iso_db.upsert_block(
                    pid,
                    {
                        "id": "blk_v11_locked",
                        "chapter_id": "ch02",
                        "seq": 91,
                        "title": "2.10 去AI味测试锁定段",
                        "stage": "ready",
                        "owner": "human",
                        "locked": True,
                        "html_content": locked_v11_html,
                    },
                )
                lint_res = verify_mod.run_lint(iso_db, pid, persist=True)
                v11_findings = [f for f in lint_res["findings"] if f["rule_id"] == "V11"]
                self.assertGreaterEqual(len(v11_findings), 4)
                fix_res = verify_mod.fix_lint_issues(iso_db, pid, respect_lock=True)
                self.assertGreater(fix_res["fixed_count"], 0)
                self.assertNotIn("综上所述", iso_db.get_block(pid, "blk_v11_unlocked")["html_content"])
                self.assertNotIn("全方位赋能", iso_db.get_block(pid, "blk_v11_unlocked")["html_content"])
                # V7 protection: locked block NOT overwritten, red-green suggestion attached instead!
                blk_l = iso_db.get_block(pid, "blk_v11_locked")
                self.assertEqual(blk_l["html_content"], locked_v11_html)
                self.assertIsNotNone(blk_l["suggestion"])
                self.assertEqual(blk_l["suggestion"]["source"], "lint_fix")
                # Clean up synthetic test blocks so roundtrip stays crisp
                iso_db.delete_block(pid, "blk_v11_unlocked")
                iso_db.upsert_block(pid, {"id": "blk_v11_locked", "locked": False})
                iso_db.delete_block(pid, "blk_v11_locked")

                # 6. Argument Spine API (GET / POST / PATCH human protection + chapter takeaways)
                st_g0, sp_g0 = _req("GET", f"/api/projects/{pid}/argument-spine")
                self.assertEqual(st_g0, 200)
                self.assertIsNone(sp_g0["spine"])

                st_p1, sp_p1 = _req("POST", f"/api/projects/{pid}/argument-spine", {"force": False})
                self.assertEqual(st_p1, 200)
                self.assertTrue(sp_p1["spine"]["core_theses"])
                self.assertEqual(sp_p1["argument_spine"]["edited_by"], "ai")

                human_spine = dict(sp_p1["spine"])
                human_spine["core_theses"] = [{"id": "T1", "thesis": "人工锁定核心主线：严格控制造价与绿建三星双达标。"}]
                st_pa, sp_pa = _req("PATCH", f"/api/projects/{pid}/argument-spine", {"spine": human_spine})
                self.assertEqual(st_pa, 200)
                self.assertEqual(sp_pa["argument_spine"]["edited_by"], "human")

                # Subsequent non-forced POST must preserve human-edited spine!
                st_p2, sp_p2 = _req("POST", f"/api/projects/{pid}/argument-spine", {"force": False})
                self.assertEqual(st_p2, 200)
                self.assertTrue(sp_p2["preserved_human_edit"])
                self.assertIn("人工锁定核心主线", sp_p2["spine"]["core_theses"][0]["thesis"])

                iso_db.update_chapter_takeaways(pid, "ch01", ["建设24班中学满足片区学位需求。"])
                sp_after_tk = iso_db.get_argument_spine(pid)
                self.assertEqual(sp_after_tk["edited_by"], "human")
                self.assertIn("ch01", sp_after_tk["takeaways"])

                # 7. Requirements CRUD + 409 conflict + export-readiness blocker gate + Unmapped Notes CRUD
                st_er0, er0 = _req("GET", f"/api/projects/{pid}/export-readiness")
                self.assertEqual(st_er0, 200)
                base_req_blockers = er0["open_blocker_requirements"]

                st_rc, rc = _req(
                    "POST",
                    f"/api/projects/{pid}/requirements",
                    {
                        "content": "必须补充古树避让保护专项措施及费用来源",
                        "chapter_id": "ch04",
                        "priority": "blocker",
                        "source_type": "manual",
                        "author": "发改评审组",
                    },
                )
                self.assertEqual(st_rc, 200)
                req_id = rc["requirement"]["id"]
                self.assertEqual(rc["requirement"]["version"], 1)

                st_er1, er1 = _req("GET", f"/api/projects/{pid}/export-readiness")
                self.assertEqual(st_er1, 200)
                self.assertEqual(er1["open_blocker_requirements"], base_req_blockers + 1)

                # Stale base_version -> 409 VERSION_CONFLICT
                st_r409, r409 = _req(
                    "PATCH",
                    f"/api/projects/{pid}/requirements/{req_id}",
                    {"status": "resolved", "base_version": 99},
                )
                self.assertEqual(st_r409, 409)
                self.assertEqual(r409["code"], "VERSION_CONFLICT")

                # Valid base_version -> resolved clears export blocker
                st_ru, ru = _req(
                    "PATCH",
                    f"/api/projects/{pid}/requirements/{req_id}",
                    {"status": "resolved", "resolution_note": "已在第4章4.2节补充古树避让方案", "base_version": 1},
                )
                self.assertEqual(st_ru, 200)
                self.assertEqual(ru["requirement"]["status"], "resolved")
                self.assertEqual(ru["requirement"]["version"], 2)

                st_er2, er2 = _req("GET", f"/api/projects/{pid}/export-readiness")
                self.assertEqual(st_er2, 200)
                self.assertEqual(er2["open_blocker_requirements"], base_req_blockers)

                st_rd, rd = _req("DELETE", f"/api/projects/{pid}/requirements/{req_id}")
                self.assertEqual(st_rd, 200)
                self.assertTrue(rd["deleted"])

                # Unmapped notes CRUD
                st_nc, nc = _req(
                    "POST",
                    f"/api/projects/{pid}/unmapped-notes",
                    {
                        "summary": "用地东南角存在2株二级古槐需避让5米",
                        "raw_quote": "园林局踏勘纪要第2条",
                        "chapter_id": "ch04",
                        "source_file": "踏勘纪要.pdf",
                        "tags": ["古树", "踏勘"],
                        "promote_candidate": True,
                    },
                )
                self.assertEqual(st_nc, 200)
                note_id = nc["note"]["id"]
                self.assertTrue(nc["note"]["promote_candidate"])

                st_nl, nl = _req("GET", f"/api/projects/{pid}/unmapped-notes")
                self.assertEqual(st_nl, 200)
                self.assertTrue(any(n["id"] == note_id for n in nl["notes"]))

                st_nu, nu = _req("PATCH", f"/api/projects/{pid}/unmapped-notes/{note_id}", {"status": "archived"})
                self.assertEqual(st_nu, 200)
                self.assertEqual(nu["note"]["status"], "archived")

                st_nd, nd = _req("DELETE", f"/api/projects/{pid}/unmapped-notes/{note_id}")
                self.assertEqual(st_nd, 200)
                self.assertTrue(nd["deleted"])

                # 8. T9 + T10: External Word Roundtrip (Export Snapshot + WPS Tracking-OFF + Keywords Stripped!)
                # Ensure 1 locked block (blk_ch01_1) and 1 unlocked block (blk_ch02_1)
                iso_db.upsert_block(pid, {"id": "blk_ch01_1", "locked": True, "locked_by": "human"})
                iso_db.upsert_block(pid, {"id": "blk_ch02_1", "locked": False})
                orig_locked_html = iso_db.get_block(pid, "blk_ch01_1")["html_content"]

                exp_fname, exp_bytes = exporter.build_report_docx(iso_db, pid, export_mode="clean")
                self.assertTrue(exp_fname.endswith(".docx"))
                latest_snap = iso_db.get_latest_export_snapshot(pid)
                self.assertIsNotNone(latest_snap)
                self.assertGreater(len(latest_snap["blocks"]), 3)
                self.assertGreater(len(latest_snap["tables"]), 1)

                # Verify core_properties.keywords has lightweight export_id hint before simulating WPS strip
                doc_check = docx.Document(io.BytesIO(exp_bytes))
                self.assertIn(f"w1212_export_id={latest_snap['export_id']}", doc_check.core_properties.keywords or "")

                # Simulate harsh WPS edit WITHOUT tracked changes & WITH keywords stripped:
                # - Edit 2 prose sections (locked blk_ch01_1 + unlocked blk_ch02_1)
                # - Change eng_cost numeric value in appendix slot table (19,669.96 -> 21,500.00)
                # - Attach 3 external Word comments (1 blocker + 2 normal/high)
                doc_edit = docx.Document(io.BytesIO(exp_bytes))
                doc_edit.core_properties.keywords = ""  # simulate WPS stripping keywords!
                ch01_edited_p = None
                ch02_edited_p = None
                ch03_anchor_p = None
                cur_h2 = ""
                for p in doc_edit.paragraphs:
                    st_name = (p.style.name or "").lower() if p.style else ""
                    txt = p.text.strip()
                    if not txt:
                        continue
                    if "heading 2" in st_name:
                        cur_h2 = txt
                        continue
                    if cur_h2.startswith("1.1") and ch01_edited_p is None:
                        p.text = txt + "（专家WPS外改补充：明确本项目纳入朝阳区2026年重点民生工程清单。）"
                        ch01_edited_p = p
                    elif cur_h2.startswith("2.1") and ch02_edited_p is None:
                        p.text = txt + "（专家WPS外改补充：核增片区学位缺口动态预测说明。）"
                        ch02_edited_p = p
                    elif cur_h2.startswith("3.1") and ch03_anchor_p is None:
                        ch03_anchor_p = p
                self.assertIsNotNone(ch01_edited_p)
                self.assertIsNotNone(ch02_edited_p)

                # Modify eng_cost inside Appendix Table 1 ("指标名称" == "工程费用")
                tbl_modified = False
                for tbl in doc_edit.tables:
                    if not tbl.rows:
                        continue
                    hdrs = [c.text.strip() for c in tbl.rows[0].cells]
                    if "指标名称" in hdrs and "当前值" in hdrs:
                        lbl_i = hdrs.index("指标名称")
                        val_i = hdrs.index("当前值")
                        for row in tbl.rows[1:]:
                            if row.cells[lbl_i].text.strip() in {"工程费用", "建安工程费"}:
                                row.cells[val_i].text = "21,500"
                                tbl_modified = True
                                break
                self.assertTrue(tbl_modified, "Failed to locate eng_cost row in exported Word appendix table")

                # Anchor 3 external comments
                exporter._anchor_ooxml_comment_to_paragraph(ch01_edited_p, "0", anchor_text=ch01_edited_p.text[:15])
                exporter._anchor_ooxml_comment_to_paragraph(ch02_edited_p, "1", anchor_text=ch02_edited_p.text[:15])
                if ch03_anchor_p is not None:
                    exporter._anchor_ooxml_comment_to_paragraph(ch03_anchor_p, "2", anchor_text=ch03_anchor_p.text[:15])
                else:
                    exporter._anchor_ooxml_comment_to_paragraph(ch02_edited_p, "2", anchor_text=ch02_edited_p.text[-15:])
                buf_rt = io.BytesIO()
                doc_edit.save(buf_rt)
                revised_docx_bytes = exporter._inject_word_comments_part(
                    buf_rt.getvalue(),
                    [
                        {"id": "0", "author": "王总工", "initials": "王", "date": "2026-12-17T08:00:00Z", "lines": ["必须核实古树保护范围红线并补充造价说明"]},
                        {"id": "1", "author": "李教授", "initials": "李", "date": "2026-12-17T08:05:00Z", "lines": ["建议补充周边三所小学毕业生分流预测数据"]},
                        {"id": "2", "author": "张造价", "initials": "张", "date": "2026-12-17T08:10:00Z", "lines": ["请核对建安工程费调增至21500万元后的预备费与总投资"]},
                    ],
                )

                # Call POST /docx/roundtrip-diff
                st_rtd, rtd = _req(
                    "POST",
                    f"/api/projects/{pid}/docx/roundtrip-diff",
                    {
                        "filename": "亮马J学校_WPS修订稿.docx",
                        "content_base64": base64.b64encode(revised_docx_bytes).decode("ascii"),
                    },
                )
                self.assertEqual(st_rtd, 200)
                self.assertEqual(rtd["snapshot_source"], "latest_export_snapshot")
                edited_bids = {e["block_id"]: e for e in rtd["text_edits"]}
                self.assertIn("blk_ch01_1", edited_bids)
                self.assertIn("blk_ch02_1", edited_bids)
                self.assertTrue(edited_bids["blk_ch01_1"]["locked"])
                self.assertFalse(edited_bids["blk_ch02_1"]["locked"])
                self.assertIn("<ins", edited_bids["blk_ch02_1"]["diff_html"])

                drift_by_key = {d["slot_key"]: d for d in rtd["numeric_drifts"]}
                self.assertIn("eng_cost", drift_by_key)
                self.assertAlmostEqual(float(drift_by_key["eng_cost"]["new_value"]), 21500.0, places=2)
                self.assertIsNotNone(rtd["blast_radius"])
                br_keys = {c["key"] for c in rtd["blast_radius"]["changed_scalars"]}
                self.assertIn("total_investment", br_keys)
                self.assertIn("contingency_cost", br_keys)
                self.assertEqual(len(rtd["word_comments"]), 3)
                self.assertGreaterEqual(rtd["summary"]["blocker_comments_count"], 1)

                # Test optimistic lock 409 on roundtrip-apply
                st_rta409, rta409 = _req(
                    "POST",
                    f"/api/projects/{pid}/docx/roundtrip-apply",
                    {
                        "filename": "亮马J学校_WPS修订稿.docx",
                        "accepted_texts": [edited_bids["blk_ch02_1"]],
                        "base_versions": {"blk_ch02_1": 999},
                    },
                )
                self.assertEqual(st_rta409, 409)
                self.assertEqual(rta409["code"], "VERSION_CONFLICT")

                # Apply roundtrip using frontend-aligned payload keys
                st_rta, rta = _req(
                    "POST",
                    f"/api/projects/{pid}/docx/roundtrip-apply",
                    {
                        "filename": "亮马J学校_WPS修订稿.docx",
                        "accepted_texts": [edited_bids["blk_ch01_1"], edited_bids["blk_ch02_1"]],
                        "accepted_numerics": [drift_by_key["eng_cost"]],
                        "accepted_comments": rtd["word_comments"],
                        "lock_accepted": True,
                        "import_comments_to_requirements": True,
                    },
                )
                self.assertEqual(st_rta, 200)
                # Unlocked block updated AND auto-locked!
                blk2_after = iso_db.get_block(pid, "blk_ch02_1")
                self.assertTrue(blk2_after["locked"])
                self.assertIn("学位缺口动态预测说明", blk2_after["html_content"])
                # Locked block NOT overwritten (V7) — red-green suggestion attached!
                blk1_after = iso_db.get_block(pid, "blk_ch01_1")
                self.assertEqual(blk1_after["html_content"], orig_locked_html)
                self.assertIsNotNone(blk1_after["suggestion"])
                self.assertEqual(blk1_after["suggestion"]["source"], "docx_roundtrip")
                # Numeric drift committed through DAG!
                self.assertAlmostEqual(float(iso_db.get_slot(pid, "eng_cost")["value"]), 21500.0, places=2)
                self.assertEqual(rta["summary"]["requirements_created_count"], 3)
                self.assertGreaterEqual(rta["summary"]["discussions_created_count"], 1)

                # Idempotency check: re-applying same 3 comments creates 0 duplicates!
                st_rta2, rta2 = _req(
                    "POST",
                    f"/api/projects/{pid}/docx/roundtrip-apply",
                    {
                        "filename": "亮马J学校_WPS修订稿.docx",
                        "accepted_comments": rtd["word_comments"],
                    },
                )
                self.assertEqual(st_rta2, 200)
                self.assertEqual(rta2["summary"]["requirements_created_count"], 0)
                self.assertEqual(rta2["summary"]["requirements_deduped_count"], 3)

                # 9. T6 + T7 + T8: Universal Excel Semantic Ingest + Hidden _semantic_key Roundtrip
                # Part A: Exported live-formula workbook carries hidden _semantic_key column -> 0ms re-import
                xl_fname, xl_bytes = excel_exporter.build_financial_xlsx(iso_db, pid)
                self.assertTrue(xl_fname.endswith(".xlsx"))
                wb_exp = openpyxl.load_workbook(io.BytesIO(xl_bytes), data_only=False)
                ws1_exp = wb_exp["01_项目参数总览"]
                ws4_exp = wb_exp["04_T3_投资估算表"]
                self.assertEqual(ws1_exp.cell(row=4, column=7).value, "_semantic_key")
                self.assertTrue(ws1_exp.column_dimensions["G"].hidden)
                self.assertEqual(ws4_exp.cell(row=4, column=8).value, "_semantic_key")
                self.assertTrue(ws4_exp.column_dimensions["H"].hidden)
                # Mutate other_cost directly on Sheet 1 (1904.13 -> 2200.0)
                for rr in range(5, ws1_exp.max_row + 1):
                    if ws1_exp.cell(row=rr, column=7).value == "other_cost":
                        ws1_exp.cell(row=rr, column=3).value = 2200.0
                        break
                xl_buf = io.BytesIO()
                wb_exp.save(xl_buf)
                st_xp0, xp0 = _req(
                    "POST",
                    f"/api/projects/{pid}/excel/preview-diff",
                    {
                        "filename": xl_fname,
                        "sheet_name": "01_项目参数总览",
                        "content_base64": base64.b64encode(xl_buf.getvalue()).decode("ascii"),
                    },
                )
                self.assertEqual(st_xp0, 200)
                self.assertTrue(xp0["has_hidden_semantic_key"])
                su_map = {u["slot_key"]: u for u in xp0["scalar_updates"]}
                self.assertIn("other_cost", su_map)
                self.assertAlmostEqual(float(su_map["other_cost"]["new_value"]), 2200.0, places=2)
                self.assertIsNotNone(xp0["blast_radius"])

                # Part B: Arbitrary customer Excel with merged cells + 小计/合计 rows (ZERO double counting!)
                def _build_customer_capex_xlsx(v2: bool = False) -> bytes:
                    wb = openpyxl.Workbook()
                    ws = wb.active
                    ws.title = "甲方投资估算明细"
                    ws.merge_cells("A1:E1")
                    ws["A1"] = "某学校建设项目投资估算客户底稿"
                    ws.append(["", "", "", "", ""])
                    ws.append(["费用类别", "工程或费用名称", "估算金额（万元）", "单位", "备注"])
                    if not v2:
                        ws.append(["建筑工程", "土建主体工程", 1000, "万元", "框架结构"])
                        ws.append([None, "精装工程", 500, "万元", "教学楼内装"])
                        ws.merge_cells("A4:A5")
                        ws.append(["建筑工程", "小计", 1500, "万元", "建筑分项小计"])
                        ws.append(["安装工程", "机电安装工程", "=150+150", "万元", "强弱电暖通"])
                        ws.append(["总计", "投资合计", "=SUM(C4:C5)+C7", "万元", "全口径合计"])
                        # Populate cached values? Wait: openpyxl saves formula strings without cached values;
                        # test also with static reported subtotal/total to verify reconciliation!
                        ws["C7"] = "=150+150"
                        ws["C8"] = 1800
                    else:
                        # v2: MODIFIED (精装 500->620), FORMULA_CHANGED (机电安装 =200+150), REMOVED (土建主体), ADDED (室外配套)
                        ws.append(["建筑工程", "精装工程", 620, "万元", "教学楼精装升级"])
                        ws.append(["安装工程", "机电安装工程", "=200+150", "万元", "新增光伏接入"])
                        ws.append(["室外工程", "室外配套工程", 250, "万元", "操场及管网"])
                        ws.append(["总计", "投资合计", 870, "万元", "更新后合计"])
                    bio = io.BytesIO()
                    wb.save(bio)
                    return bio.getvalue()

                # Note: for formula cells without Excel cached evaluation, let's also add a static leaf row with value=300
                # OR verify formula preservation cleanly! Let's build v1 with numeric leaves + formula row.
                wb_c1 = openpyxl.Workbook()
                ws_c1 = wb_c1.active
                ws_c1.title = "甲方投资估算明细"
                ws_c1.merge_cells("A1:E1")
                ws_c1["A1"] = "某学校建设项目投资估算客户底稿"
                ws_c1.append(["", "", "", "", ""])
                ws_c1.append(["费用类别", "工程或费用名称", "估算金额（万元）", "单位", "备注"])
                ws_c1.append(["建筑工程", "土建主体工程", 1000, "万元", "框架结构"])
                ws_c1.append([None, "精装工程", 500, "万元", "教学楼内装"])
                ws_c1.merge_cells("A4:A5")
                ws_c1.append(["建筑工程", "小计", 1500, "万元", "建筑分项小计"])
                ws_c1.append(["安装工程", "机电安装工程", 300, "万元", "强弱电暖通"])
                ws_c1.append(["总计", "投资合计", 1800, "万元", "全口径合计"])
                bio_c1 = io.BytesIO()
                wb_c1.save(bio_c1)

                st_xp1, xp1 = _req(
                    "POST",
                    f"/api/projects/{pid}/excel/preview-diff",
                    {
                        "filename": "甲方造价表_v1.xlsx",
                        "content_base64": base64.b64encode(bio_c1.getvalue()).decode("ascii"),
                    },
                )
                self.assertEqual(st_xp1, 200)
                self.assertGreaterEqual(xp1["summary"]["merged_cells_unrolled"], 2)
                self.assertEqual(xp1["summary"]["leaf_rows_count"], 3)
                self.assertEqual(xp1["summary"]["subtotal_rows_isolated"], 2)
                # ZERO double counting: leaf_sums["amount"] MUST equal 1000+500+300 = 1800, NEVER 5100!
                self.assertAlmostEqual(xp1["leaf_sums"]["amount"], 1800.0, places=2)
                # Merged category cell unrolled onto 精装工程!
                leaf_by_name = {r["row"]["item_name"]: r for r in xp1["leaf_rows"]}
                self.assertEqual(leaf_by_name["精装工程"]["row"]["group_name"], "建筑工程")
                self.assertEqual(len(xp1["subtotal_checks"]), 2)
                self.assertTrue(all(sc["ok"] for sc in xp1["subtotal_checks"]))
                self.assertEqual(xp1["summary"]["added_count"], 3)

                # Commit v1 (persists header mapping cache + strictly 3 non-subtotal leaf rows)
                st_xc1, xc1 = _req(
                    "POST",
                    f"/api/projects/{pid}/excel/commit-diff",
                    {
                        "filename": "甲方造价表_v1.xlsx",
                        "table_name": xp1["table_name"],
                        "header_fingerprint": xp1["header_fingerprint"],
                        "header_mapping": xp1["header_mapping"],
                        "accepted_diffs": xp1["semantic_diffs"],
                    },
                )
                self.assertEqual(st_xc1, 200)
                self.assertTrue(xc1["header_mapping_cached"])
                self.assertEqual(xc1["persisted_leaf_rows_count"], 3)
                self.assertAlmostEqual(xc1["leaf_sums"]["amount"], 1800.0, places=2)

                # Upload v2 with same headers -> Tier-1 cache hit + ADDED/MODIFIED/REMOVED/FORMULA_CHANGED!
                st_xp2, xp2 = _req(
                    "POST",
                    f"/api/projects/{pid}/excel/preview-diff",
                    {
                        "filename": "甲方造价表_v2.xlsx",
                        "content_base64": base64.b64encode(_build_customer_capex_xlsx(v2=True)).decode("ascii"),
                    },
                )
                self.assertEqual(st_xp2, 200)
                self.assertTrue(xp2["header_mapping_cache_hit"])
                self.assertGreater(len(xp2["cached_headers"]), 0)
                diff_types_by_lbl = {d["row_label"]: d["change_type"] for d in xp2["semantic_diffs"]}
                self.assertEqual(diff_types_by_lbl.get("精装工程"), "MODIFIED")
                self.assertEqual(diff_types_by_lbl.get("机电安装工程"), "FORMULA_CHANGED")
                self.assertEqual(diff_types_by_lbl.get("土建主体工程"), "REMOVED")
                self.assertEqual(diff_types_by_lbl.get("室外配套工程"), "ADDED")

                # Test 409 conflict on excel/commit-diff when base_versions is stale
                st_xc409, xc409 = _req(
                    "POST",
                    f"/api/projects/{pid}/excel/commit-diff",
                    {
                        "filename": "stale.xlsx",
                        "table_name": "project_parameters",
                        "scalar_updates": {"other_cost": 2250.0},
                        "base_versions": {"other_cost": 999},
                    },
                )
                self.assertEqual(st_xc409, 409)
                self.assertEqual(xc409["code"], "VERSION_CONFLICT")
            finally:
                server.shutdown()
                server.server_close()
        finally:
            shutil.rmtree(iso_root, ignore_errors=True)

    def test_v104_list_chapters_lightweight_sections(self) -> None:
        """v1.0.4: list_chapters() returns ordered lightweight `sections` without heavy html_content,
        accurately reflecting stage, locked, and claim invalidation from both claim_status and claim_bindings."""
        proj = self.db.create_project("二级目录测试项目", pack_id="edu-school")
        pid = proj["id"]
        # Insert 3 blocks in ch05 out of seq order to verify seq ASC, id ASC ordering
        self.db.upsert_block(
            pid,
            {
                "id": "blk_sec_c",
                "chapter_id": "ch05",
                "seq": 3,
                "title": "5.3 绿色建筑与节能",
                "stage": "pending",
                "locked": False,
                "html_content": "<p>" + ("重型正文" * 200) + "</p>",
            },
        )
        self.db.upsert_block(
            pid,
            {
                "id": "blk_sec_a",
                "chapter_id": "ch05",
                "seq": 1,
                "title": "5.1 总平面与建筑布局",
                "stage": "ready",
                "locked": True,
                "html_content": "<p>重型正文 A</p>",
            },
        )
        self.db.upsert_block(
            pid,
            {
                "id": "blk_sec_b",
                "chapter_id": "ch05",
                "seq": 2,
                "title": "5.2 教学与辅助用房指标",
                "stage": "ready",
                "locked": False,
                "claim_status": "clean",
                "html_content": "<p>重型正文 B</p>",
            },
        )
        # Mark blk_sec_b invalid via claim_bindings only, and blk_sec_c via claim_status
        self.db.upsert_claim_binding(
            pid,
            {
                "id": "cb_blk_sec_b",
                "block_id": "blk_sec_b",
                "chapter_id": "ch05",
                "assertion_ids": ["assert_far"],
                "watched_keys": ["far"],
                "status": "claim_invalidated",
            },
        )
        self.db.set_block_claim_status(pid, "blk_sec_c", "claim_invalidated")

        chapters = self.db.list_chapters(pid)
        ch5 = next((c for c in chapters if c["id"] == "ch05"), None)
        self.assertIsNotNone(ch5)
        self.assertIn("sections", ch5)
        secs = ch5["sections"]
        # Filter to our 3 newly inserted blocks (blank edu-school project may also seed skeleton blocks)
        by_id = {s["id"]: s for s in secs}
        self.assertIn("blk_sec_a", by_id)
        self.assertIn("blk_sec_b", by_id)
        self.assertIn("blk_sec_c", by_id)

        # Verify lightweight exact keys (zero html_content!)
        allowed_keys = {"id", "title", "stage", "locked", "is_claim_invalid"}
        for s in secs:
            self.assertEqual(set(s.keys()), allowed_keys)
            self.assertNotIn("html_content", s)
            self.assertIsInstance(s["locked"], bool)
            self.assertIsInstance(s["is_claim_invalid"], bool)

        # Verify ordering among our 3 blocks: seq 1 -> seq 2 -> seq 3
        ids_order = [s["id"] for s in secs if s["id"] in {"blk_sec_a", "blk_sec_b", "blk_sec_c"}]
        self.assertEqual(ids_order, ["blk_sec_a", "blk_sec_b", "blk_sec_c"])

        # Verify flags
        self.assertTrue(by_id["blk_sec_a"]["locked"])
        self.assertEqual(by_id["blk_sec_a"]["stage"], "ready")
        self.assertFalse(by_id["blk_sec_a"]["is_claim_invalid"])

        self.assertFalse(by_id["blk_sec_b"]["locked"])
        self.assertTrue(by_id["blk_sec_b"]["is_claim_invalid"])

        self.assertEqual(by_id["blk_sec_c"]["stage"], "pending")
        self.assertTrue(by_id["blk_sec_c"]["is_claim_invalid"])

        # Liangma demo also exposes rich sections across chapters
        self.db.ensure_demo_seeded()
        demo_chs = self.db.list_chapters("liangma-demo")
        demo_ch5 = next((c for c in demo_chs if c["id"] == "ch05"), None)
        self.assertIsNotNone(demo_ch5)
        self.assertGreaterEqual(len(demo_ch5["sections"]), 3)
        self.assertEqual(len(demo_ch5["sections"]), demo_ch5["total_blocks"])

    @staticmethod
    def _make_commented_docx(
        chapter_heading: str,
        section_heading: str,
        body_text: str,
        comment_text: str,
        author: str = "评审专家",
    ) -> bytes:
        doc = docx.Document()
        doc.add_heading(chapter_heading, level=1)
        doc.add_heading(section_heading, level=2)
        p = doc.add_paragraph(body_text)
        exporter._anchor_ooxml_comment_to_paragraph(p, "0", anchor_text=body_text[:12])
        buf = io.BytesIO()
        doc.save(buf)
        return exporter._inject_word_comments_part(
            buf.getvalue(),
            [
                {
                    "id": "0",
                    "author": author,
                    "initials": author[:2],
                    "date": "2026-12-16T05:00:00Z",
                    "lines": [comment_text],
                }
            ],
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)

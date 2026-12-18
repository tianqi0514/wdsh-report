"""Integration tests for v1.1.0 WO-3 Writing Quality Fusion (backend/ai_engine.py, server.py, doc_parser.py)."""
from __future__ import annotations

import base64
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Tuple
from xml.sax.saxutils import escape

from backend.config import WorkbenchConfig
from backend.server import WorkbenchApp


STYLES_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/><w:pPr><w:outlineLvl w:val="0"/></w:pPr></w:style>
  <w:style w:type="paragraph" w:styleId="Heading2"><w:name w:val="heading 2"/><w:pPr><w:outlineLvl w:val="1"/></w:pPr></w:style>
  <w:style w:type="paragraph" w:styleId="Heading3"><w:name w:val="heading 3"/><w:pPr><w:outlineLvl w:val="2"/></w:pPr></w:style>
</w:styles>
"""


def _make_docx_bytes(blocks: List[Tuple[str, str]]) -> bytes:
    body_parts: List[str] = []
    for style, txt in blocks:
        sp = f'<w:pPr><w:pStyle w:val="{style}"/></w:pPr>' if style != "Normal" else ""
        body_parts.append(f"<w:p>{sp}<w:r><w:t>{escape(txt)}</w:t></w:r></w:p>")
    doc_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{''.join(body_parts)}</w:body></w:document>"
    )
    with tempfile.NamedTemporaryFile(suffix=".docx") as tf:
        with zipfile.ZipFile(tf.name, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("word/document.xml", doc_xml.encode("utf-8"))
            zf.writestr("word/styles.xml", STYLES_XML.encode("utf-8"))
        return Path(tf.name).read_bytes()


class TestV110WritingFusion(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        repo_root = Path(__file__).resolve().parent.parent
        self.config = WorkbenchConfig(
            host="127.0.0.1",
            port=0,
            data_dir=self.tmp_dir / "data",
            projects_dir=self.tmp_dir / "data" / "projects",
            packs_dir=repo_root / "packs",
            mock_dir=self.tmp_dir / "mock",
            static_dir=repo_root / "frontend",
            credentials_path=self.tmp_dir / "creds.yaml",
            experts_dir=self.tmp_dir / "experts",
            skills_dir=self.tmp_dir / "skills",
        )
        self.config.ensure_dirs()
        self.app = WorkbenchApp(self.config, auto_seed_demo=False)
        self.ai = self.app.ai
        self.ai._deepseek_key = "test-mock-key-for-unit-only"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _api(
        self,
        method: str,
        path: str,
        payload: Any = None,
        raw_body: bytes = b"",
        content_type: str = "application/json",
    ) -> Tuple[int, Dict[str, Any]]:
        import urllib.parse

        parsed = urllib.parse.urlsplit(path)
        query = urllib.parse.parse_qs(parsed.query)
        body = raw_body if raw_body else (json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else b"")
        headers = {"Content-Type": content_type, "X-Requested-With": "XMLHttpRequest"}
        status, _ct, resp_bytes, _hdrs = self.app.handle_api(method, parsed.path, query, headers, body)
        return status, json.loads(resp_bytes.decode("utf-8"))

    def _create_project(self, name: str = "示范中学项目", construction_mode: str = "new", funding_mode: str = "gov_direct") -> Dict[str, Any]:
        st, resp = self._api(
            "POST",
            "/api/projects",
            {
                "name": name,
                "pack_id": "edu-school",
                "location": "示范区",
                "construction_mode": construction_mode,
                "funding_mode": funding_mode,
            },
        )
        self.assertEqual(st, 201)
        return resp["project"]

    def test_rest_api_precedents_project_modes_binding_and_norm_tables(self) -> None:
        # 1. Create project with construction_mode & funding_mode
        proj = self._create_project("星河中学", construction_mode="expansion", funding_mode="special_bond")
        pid = proj["id"]
        self.assertEqual(proj["construction_mode"], "expansion")
        self.assertEqual(proj["funding_mode"], "special_bond")

        # GET /api/projects & GET /api/projects/:pid return modes
        st, lst = self._api("GET", "/api/projects")
        self.assertEqual(st, 200)
        found = next(p for p in lst["projects"] if p["id"] == pid)
        self.assertEqual(found["construction_mode"], "expansion")
        self.assertEqual(found["funding_mode"], "special_bond")

        # PATCH /api/projects/:pid switches modes
        st, patched = self._api("PATCH", f"/api/projects/{pid}", {"construction_mode": "new", "funding_mode": "gov_direct"})
        self.assertEqual(st, 200)
        self.assertEqual(patched["project"]["construction_mode"], "new")
        self.assertEqual(patched["project"]["funding_mode"], "gov_direct")

        # 2. Import precedent .docx via base64 JSON
        docx_bytes = _make_docx_bytes(
            [
                ("Heading1", "概述"),
                ("Heading2", "项目概况"),
                ("Normal", "本项目规划办学规模36班，总用地面积24000平方米，总建筑面积32000平方米，采用集约立体校园布局。" * 4),
            ]
        )
        st, imp = self._api(
            "POST",
            "/api/precedents/import-docx",
            {
                "filename": "demo_school_202511.docx",
                "case_id": "case-api-demo",
                "title": "星河示范中学可研终稿",
                "report_date": "2025-11",
                "build_nature": "新建",
                "content_base64": base64.b64encode(docx_bytes).decode("ascii"),
            },
        )
        self.assertEqual(st, 201)
        self.assertEqual(imp["case"]["case_id"], "case-api-demo")

        # 3. GET /api/precedents
        st, precs = self._api("GET", "/api/precedents?build_nature=新建&enabled_only=1")
        self.assertEqual(st, 200)
        self.assertEqual(precs["total"], 1)

        # 4. PATCH /api/precedents/:case_id
        st, toggled = self._api("PATCH", "/api/precedents/case-api-demo", {"enabled_for_agent": False})
        self.assertEqual(st, 200)
        self.assertFalse(toggled["case"]["enabled_for_agent"])
        st, precs_en = self._api("GET", "/api/precedents?enabled_only=1")
        self.assertEqual(precs_en["total"], 0)
        self._api("PATCH", "/api/precedents/case-api-demo", {"enabled_for_agent": True})

        # 5. GET & PUT /api/projects/:pid/precedent-binding
        st, bind_get = self._api("GET", f"/api/projects/{pid}/precedent-binding")
        self.assertEqual(st, 200)
        self.assertTrue(bind_get["precedent_auto_pair"])
        self.assertIn("case-api-demo", bind_get["auto_selected_case_ids"])

        st, bind_put = self._api(
            "PUT",
            f"/api/projects/{pid}/precedent-binding",
            {"precedent_case_ids": ["case-api-demo"], "precedent_auto_pair": False},
        )
        self.assertEqual(st, 200)
        self.assertEqual(bind_put["precedent_case_ids"], ["case-api-demo"])
        self.assertFalse(bind_put["precedent_auto_pair"])

        # 6. GET /api/projects/:pid/norm-tables
        st, ntbl = self._api("GET", f"/api/projects/{pid}/norm-tables")
        self.assertEqual(st, 200)
        self.assertEqual(ntbl["construction_mode"], "new")
        self.assertIn("room_area_norms", ntbl["tables"])

    def test_extract_guard_integration_in_extract_file_to_diffs(self) -> None:
        proj = self._create_project("抽数防幻觉测试项目")
        pid = proj["id"]
        file_rec = self.app.db.insert_file(
            pid,
            {
                "filename": "design_brief.txt",
                "folder_cat": "方案设计提资",
                "ext": ".txt",
                "size_bytes": 200,
                "page_count": 1,
                "sha256": "abc123",
            },
        )
        source_pages = [
            {
                "page": "P1",
                "text": "本项目总建筑面积38500平方米，其中地上建筑面积28000平方米，地下建筑面积10500平方米。估算总投资24800万元。",
            }
        ]
        # Mock extract_file_slots to return: 1 valid, 1 anti-alias conflict, 1 hallucinated quote, 1 imbalanced under area
        orig_extract = self.ai.extract_file_slots

        def _fake_extract(*args: Any, **kwargs: Any) -> List[Dict[str, Any]]:
            return [
                {"slot_key": "total_area", "value": "38500", "unit": "m²", "page": "P1", "quote": "总建筑面积38500平方米"},
                # Anti-alias conflict: underground quote put into above_ground_area -> MUST be dropped
                {"slot_key": "above_ground_area", "value": "10500", "unit": "m²", "page": "P1", "quote": "地下建筑面积10500平方米"},
                # Hallucinated quote -> MUST trigger unverified_quote warning & downgrade annotation
                {"slot_key": "total_investment", "value": "99999", "unit": "万元", "page": "P1", "quote": "估算总投资99999万元"},
            ]

        self.ai.extract_file_slots = _fake_extract  # type: ignore[method-assign]
        try:
            res = self.ai.extract_file_to_diffs(pid, file_rec["id"], parsed_pages=source_pages)
        finally:
            self.ai.extract_file_slots = orig_extract  # type: ignore[method-assign]

        diff_keys = {d["slot_key"] for d in res["diffs"]}
        self.assertIn("total_area", diff_keys)
        self.assertNotIn("above_ground_area", diff_keys)  # anti_alias_conflict blocked!
        warn_codes = {w["code"] for w in res["guard_warnings"]}
        self.assertIn("anti_alias_conflict", warn_codes)
        self.assertIn("unverified_quote", warn_codes)
        inv_diff = next(d for d in res["diffs"] if d["slot_key"] == "total_investment")
        self.assertIn("引文未核验-降权", inv_diff["quote"])

    def test_ch05_four_passes_locked_protection_and_red_blue_defended_challenges(self) -> None:
        proj = self._create_project("第五章四批测试项目", construction_mode="new", funding_mode="gov_direct")
        pid = proj["id"]
        # Create a locked human block in ch05 to verify V7 hard lock protection
        self.app.db.upsert_block(
            pid,
            {
                "id": "ch05-locked-human",
                "chapter_id": "ch05",
                "seq": 1,
                "title": "5.1 人工锁定方案",
                "stage": "ready",
                "owner": "human",
                "locked": 1,
                "html_content": "<p>人工定稿内容，绝不可覆盖。</p>",
            },
        )
        # Import a precedent so PageIndex dynamic track is exercised too
        docx_bytes = _make_docx_bytes(
            [
                ("Heading1", "项目建设方案"),
                ("Heading2", "总图建筑设计方案"),
                ("Normal", "本项目总平面布置坚持动静分区与集约高效原则，教学楼坐北朝南满足日照要求。" * 6),
            ]
        )
        self._api(
            "POST",
            "/api/precedents/import-docx",
            {
                "filename": "ch05_case_202511.docx",
                "case_id": "case-ch05-dyn",
                "title": "第五章判例",
                "report_date": "2025-11",
                "build_nature": "新建",
                "content_base64": base64.b64encode(docx_bytes).decode("ascii"),
            },
        )

        called_models: List[str] = []
        pass_counter = [0]

        def _mock_deepseek(messages: List[Dict[str, str]], model: str = "", **kwargs: Any) -> Tuple[str, str]:
            called_models.append(model)
            user_txt = messages[-1]["content"]
            if "评审专家（蓝军）" in user_txt:
                return json.dumps({"challenges": ["蓝军拷问1：热泵占比？", "蓝军拷问2：冷热平衡？", "蓝军拷问3：热响应测试？"]}, ensure_ascii=False), model
            pass_counter[0] += 1
            idx = pass_counter[0]
            return json.dumps(
                {
                    "chapter_takeaways": [f"批次{idx}完成要点。"],
                    "defended_challenges": [
                        {"challenge": "蓝军拷问1：热泵占比？", "response": "可再生能源供热占比达到65%，满足要求。"},
                        {"challenge": "蓝军拷问2：冷热平衡？", "response": "配置空气源热泵调峰，确保全年土壤热平衡。"},
                        {"challenge": "蓝军拷问3：热响应测试？", "response": "已将岩土热响应测试列为初设前置条件。"},
                    ],
                    "blocks": [
                        {
                            "id": f"ch05-pass-{idx}-1",
                            "title": f"5.2.{idx} 专业方案批次{idx}",
                            "stage": "ready",
                            "html_content": f"<p>第{idx}批专业工程方案正文，严格遵循现行强制规范要求。</p>",
                            "raw_summary_html": f"<p>第{idx}批专业方案摘要。</p>",
                            "slot_keys": [],
                            "ref_ids": [],
                        }
                    ],
                },
                ensure_ascii=False,
            ), model

        orig_call = self.ai._call_deepseek
        self.ai._call_deepseek = _mock_deepseek  # type: ignore[method-assign]
        try:
            res = self.ai.write_chapter(pid, "ch05", mode="full")
        finally:
            self.ai._call_deepseek = orig_call  # type: ignore[method-assign]

        self.assertEqual(res["ch05_passes_executed"], ["A", "B", "C", "D"])
        self.assertEqual(res["precedent_source_mode"], "dynamic_precedent_vault")
        # Strong model routed for core passes (Pass B / Pass C)
        self.assertIn(self.ai.strong_model, called_models)
        # Defended challenges persisted on blocks
        self.assertGreaterEqual(len(res["defended_challenges"]), 3)
        self.assertTrue(any(b.get("defended_challenges") for b in res["blocks"]))
        # Deterministic school norm tables mounted for ch05
        self.assertTrue(len(res["mounted_norm_tables"]) >= 1)
        # Locked human block preserved intact
        locked_blk = self.app.db.get_block(pid, "ch05-locked-human")
        self.assertIsNotNone(locked_blk)
        self.assertEqual(locked_blk["html_content"], "<p>人工定稿内容，绝不可覆盖。</p>")

    def test_ch10_overlength_auto_compression_and_static_fallback(self) -> None:
        proj = self._create_project("第十章压缩测试")
        pid = proj["id"]
        long_prose = "本项目建设条件成熟、功能布局合理、技术路线可行、资金来源落实。" * 80  # ~2400 chars > 1650

        calls = [0]

        def _mock_deepseek(messages: List[Dict[str, str]], model: str = "", **kwargs: Any) -> Tuple[str, str]:
            calls[0] += 1
            if calls[0] == 1:
                return json.dumps(
                    {
                        "blocks": [
                            {"id": "ch10-1", "title": "10.1 主要结论", "stage": "ready", "html_content": f"<p>{long_prose}</p>"},
                            {"id": "ch10-2", "title": "10.2 建议", "stage": "ready", "html_content": "<p>建议尽快推进前期审批。</p>"},
                        ]
                    },
                    ensure_ascii=False,
                ), model
            return json.dumps(
                {
                    "blocks": [
                        {"id": "ch10-1", "title": "10.1 主要结论", "stage": "ready", "html_content": "<p>本项目选址合规、规模合理、方案可行、资金落实，具备实施条件。</p>"},
                        {"id": "ch10-2", "title": "10.2 建议", "stage": "ready", "html_content": "<p>建议加快落实前期审批与地勘前置工作，严格执行限额设计。</p>"},
                    ]
                },
                ensure_ascii=False,
            ), model

        orig_call = self.ai._call_deepseek
        self.ai._call_deepseek = _mock_deepseek  # type: ignore[method-assign]
        try:
            res = self.ai.write_chapter(pid, "ch10", mode="full")
        finally:
            self.ai._call_deepseek = orig_call  # type: ignore[method-assign]

        self.assertEqual(res["precedent_source_mode"], "static_builtin_fallback")
        total_chars = sum(len(b.get("html_content") or "") for b in res["blocks"])
        self.assertLessEqual(total_chars, 1300)

    def test_ch07_gov_direct_vs_special_bond_and_strong_model_fallback(self) -> None:
        # 1. gov_direct mode + strong_model failure -> graceful fallback to fast_model
        proj_gov = self._create_project("政府直投测试", construction_mode="new", funding_mode="gov_direct")
        captured_prompts: List[str] = []

        def _mock_gov(messages: List[Dict[str, str]], model: str = "", **kwargs: Any) -> Tuple[str, str]:
            user_txt = messages[-1]["content"]
            if "评审专家（蓝军）" in user_txt:
                return json.dumps({"challenges": ["估算守恒？", "二类费依据？", "财政资金拼盘？"]}, ensure_ascii=False), model
            captured_prompts.append(user_txt)
            if model == self.ai.strong_model:
                raise RuntimeError("simulated strong model timeout")
            return json.dumps(
                {
                    "blocks": [
                        {"id": "ch07-1", "title": "7.1 投资估算与资金筹措", "stage": "ready", "html_content": "<p>本项目为政府财政直接投资公益项目，估算口径严密。</p>"}
                    ]
                },
                ensure_ascii=False,
            ), model

        orig_call = self.ai._call_deepseek
        self.ai._call_deepseek = _mock_gov  # type: ignore[method-assign]
        try:
            res_gov = self.ai.write_chapter(proj_gov["id"], "ch07", mode="full")
        finally:
            self.ai._call_deepseek = orig_call  # type: ignore[method-assign]

        self.assertEqual(res_gov["funding_mode"], "gov_direct")
        self.assertEqual(res_gov["model"], self.ai.fast_model)  # Fell back cleanly from strong_model
        self.assertTrue(any("严禁编造商业盈利性" in p for p in captured_prompts))
        self.assertTrue(any("严禁出现任何“拆除”" in p for p in captured_prompts))
        self.assertIn("other_cost_fees", res_gov["mounted_norm_tables"])

        # 2. special_bond + expansion mode
        proj_sb = self._create_project("专项债改扩建测试", construction_mode="expansion", funding_mode="special_bond")
        sb_prompts: List[str] = []

        def _mock_sb(messages: List[Dict[str, str]], model: str = "", **kwargs: Any) -> Tuple[str, str]:
            user_txt = messages[-1]["content"]
            if "评审专家（蓝军）" in user_txt:
                return json.dumps({"challenges": ["DSCR覆盖倍数？", "现金流测算？", "改扩建拆除口径？"]}, ensure_ascii=False), model
            sb_prompts.append(user_txt)
            return json.dumps(
                {
                    "blocks": [
                        {"id": "ch07-sb-1", "title": "7.1 专项债投资与平衡分析", "stage": "ready", "html_content": "<p>按财预〔2020〕94号完成DSCR测算。</p>"}
                    ]
                },
                ensure_ascii=False,
            ), model

        self.ai._call_deepseek = _mock_sb  # type: ignore[method-assign]
        try:
            res_sb = self.ai.write_chapter(proj_sb["id"], "ch07", mode="full")
        finally:
            self.ai._call_deepseek = orig_call  # type: ignore[method-assign]

        self.assertEqual(res_sb["funding_mode"], "special_bond")
        self.assertEqual(res_sb["construction_mode"], "expansion")
        self.assertTrue(any("财预〔2020〕94号" in p and "DSCR" in p for p in sb_prompts))
        self.assertTrue(any("改扩建模式要求" in p for p in sb_prompts))


if __name__ == "__main__":
    unittest.main()

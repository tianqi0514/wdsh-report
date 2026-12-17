"""v1.0.3 P0/P1 backend tests: Plate AI chip/table fidelity, Copilot 6-turn memory & writeback,
lossless /精简 & /展开 + /扩写 (14 slash commands), and V7-safe suggest-citation."""
from __future__ import annotations

import copy
import json
import re
import shutil
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Tuple
from unittest import mock

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from backend.ai_engine import AIEngine  # noqa: E402
from backend.config import load_config  # noqa: E402
from backend.db import WorkbenchDB  # noqa: E402
from backend.server import create_server  # noqa: E402


RICH_BLOCK_HTML = (
    '<p><strong>1.1 项目概况与规模投资：</strong>本项目规划办学规模 '
    '<span class="slot-chip" data-slot-key="class_count">24 班</span>，在校生 '
    '<span class="slot-chip" data-slot-key="total_students">1,080 人</span>，总建筑面积 '
    '<span class="slot-chip" data-slot-key="total_area">27,428 m²</span>，抗震设防类别为 '
    '<span class="slot-chip" data-slot-key="seismic_category">重点设防类（乙类）</span>，'
    '估算总投资 <span class="slot-chip" data-slot-key="total_investment">22,652.79 万元</span>。'
    '严格遵循 <span class="cite-pill" data-ref-id="304-2023">发改投资规〔2023〕304号</span> 执行。</p>'
    '<table><thead><tr><th>指标</th><th>核定口径</th></tr></thead>'
    '<tbody><tr><td>总建筑面积</td><td><span class="slot-chip" data-slot-key="total_area">27,428 m²</span></td></tr>'
    '<tr><td>估算总投资</td><td><span class="slot-chip" data-slot-key="total_investment">22,652.79 万元</span></td></tr></tbody></table>'
)


class AIWorkbenchP0P1Tests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = Path(tempfile.mkdtemp(prefix="w1212_v103_"))
        packs_src = _REPO_ROOT / "packs"
        packs_dir = self.tmpdir / "packs"
        if packs_src.exists():
            shutil.copytree(packs_src, packs_dir)
        self.cfg = load_config(
            {
                "host": "127.0.0.1",
                "port": 0,
                "data_dir": self.tmpdir / "workbench",
                "projects_dir": self.tmpdir / "projects",
                "packs_dir": packs_dir,
                "mock_dir": self.tmpdir / "mock_materials",
                "static_dir": _REPO_ROOT / "frontend",
            }
        )
        self.db = WorkbenchDB(self.cfg)
        self.db.ensure_demo_seeded()
        self.pid = "liangma-demo"
        self.ai = AIEngine(self.db, self.cfg)
        self.ai._deepseek_key = "test-placeholder-token"
        self.ai._maybe_reload_credentials = lambda: None  # type: ignore[assignment]
        self.ai._check_outbound_llm_allowed = lambda *a, **k: {"allowed": True}  # type: ignore[assignment]

        self.db.upsert_block(
            self.pid,
            {
                "id": "blk_ch01_rich",
                "chapter_id": "ch01",
                "seq": 9,
                "title": "1.9 项目概况与综合指标表",
                "stage": "ready",
                "owner": "ai",
                "locked": False,
                "html_content": RICH_BLOCK_HTML,
                "raw_summary_html": "",
                "is_collapsed": False,
            },
        )

    def tearDown(self) -> None:
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    # ------------------------------------------------------------------
    # 1. [P0] Plate AI (Cmd+J) edit / generate / table chip & table fidelity
    # ------------------------------------------------------------------
    def test_plate_command_edit_restores_chips_cites_and_table_plus_normalized_event(self) -> None:
        captured_messages: List[List[Dict[str, str]]] = []

        def fake_stream(messages, **kwargs):
            captured_messages.append(copy.deepcopy(messages))
            # Simulate degraded model output: strips chips, drops <table>, uses Markdown ** and wrong data-ref-id
            yield {
                "kind": "delta",
                "text": (
                    "**1.1 项目概况与规模投资（润色版）：**本项目规划 24 班、在校生 1,080 人，"
                    "总建筑面积 27,428 m²，抗震设防类别为重点设防类（乙类），估算总投资 22,652.79 万元，"
                    '依据 <span class="cite-pill" data-ref-id="发改投资规〔2023〕304号">发改投资规〔2023〕304号</span> 编制。'
                ),
            }

        with mock.patch.object(self.ai, "_stream_deepseek_chunks", side_effect=fake_stream):
            events = list(
                self.ai.stream_plate_command(
                    self.pid,
                    {
                        "ctx": {
                            "blockId": "blk_ch01_rich",
                            "chapterId": "ch01",
                            "blockHtml": RICH_BLOCK_HTML,
                            "blockMarkdown": "plain stripped markdown should NOT override html",
                            "selectedText": "本项目规划办学规模 24 班",
                            "toolName": "edit",
                        },
                        "prompt": "专业润色选中片段",
                    },
                )
            )

        # Prompt must use full block_html (not block_md) and include partial-edit preservation rule
        self.assertEqual(len(captured_messages), 1)
        user_msg = captured_messages[0][-1]["content"]
        sys_msg = captured_messages[0][0]["content"]
        self.assertIn('class="slot-chip"', user_msg)
        self.assertIn("<table", user_msg)
        self.assertIn("仅改写该选定片段", sys_msg)

        # Verify data-normalizedHtml arrives BEFORE finish
        types = [e.get("type") for e in events]
        self.assertIn("data-normalizedHtml", types)
        self.assertIn("finish", types)
        self.assertLess(types.index("data-normalizedHtml"), types.index("finish"))

        norm_evt = next(e for e in events if e.get("type") == "data-normalizedHtml")["data"]
        final_html = norm_evt["html"]
        self.assertGreaterEqual(norm_evt["slot_chips"], 5)
        self.assertGreaterEqual(norm_evt["cite_pills"], 1)
        self.assertEqual(norm_evt["tables"], 1)
        self.assertIn('data-slot-key="class_count"', final_html)
        self.assertIn('data-slot-key="total_students"', final_html)
        self.assertIn('data-slot-key="total_area"', final_html)
        self.assertIn('data-slot-key="seismic_category"', final_html)
        self.assertIn('data-slot-key="total_investment"', final_html)
        self.assertIn('data-ref-id="304-2023"', final_html)
        self.assertIn("<table", final_html.lower())
        self.assertNotIn("**", final_html)

    def test_plate_command_edit_locked_uses_restored_html_and_blocks_cot_leak(self) -> None:
        self.db.upsert_block(self.pid, {"id": "blk_ch01_rich", "locked": True})
        orig_before = self.db.get_block(self.pid, "blk_ch01_rich")["html_content"]

        def fake_stream(messages, **kwargs):
            yield {
                "kind": "delta",
                "text": "<p>润色后总建筑面积 27,428 m²，总投资 22,652.79 万元，执行发改投资规〔2023〕304号。</p>",
            }

        with mock.patch.object(self.ai, "_stream_deepseek_chunks", side_effect=fake_stream):
            events = list(
                self.ai.stream_plate_command(
                    self.pid,
                    {
                        "ctx": {"blockId": "blk_ch01_rich", "chapterId": "ch01", "blockHtml": RICH_BLOCK_HTML, "toolName": "edit"},
                        "prompt": "润色",
                    },
                )
            )

        # Original html_content untouched (V7), lockedSuggestion uses fidelity-restored HTML
        blk_after = self.db.get_block(self.pid, "blk_ch01_rich")
        self.assertEqual(blk_after["html_content"], orig_before)
        locked_evt = next(e for e in events if e.get("type") == "data-lockedSuggestion")["data"]
        prop = locked_evt["suggestion"]["proposed_html"]
        self.assertIn('data-slot-key="total_area"', prop)
        self.assertIn('data-ref-id="304-2023"', prop)
        self.assertIn("<table", prop.lower())

        # CoT leak must be blocked cleanly before data-normalizedHtml / finish
        def fake_cot_stream(messages, **kwargs):
            yield {
                "kind": "delta",
                "text": "Let me understand the task. Wait — constraints: keep slot chips and tables intact. So I need to rewrite.",
            }

        with mock.patch.object(self.ai, "_stream_deepseek_chunks", side_effect=fake_cot_stream):
            cot_events = list(
                self.ai.stream_plate_command(
                    self.pid,
                    {
                        "ctx": {"blockId": "blk_ch01_rich", "chapterId": "ch01", "blockHtml": RICH_BLOCK_HTML, "toolName": "edit"},
                        "prompt": "润色",
                    },
                )
            )
        cot_types = [e.get("type") for e in cot_events]
        self.assertIn("error", cot_types)
        self.assertNotIn("data-normalizedHtml", cot_types)
        self.assertNotIn("finish", cot_types)

    def test_plate_command_table_mode_preserves_slot_chips(self) -> None:
        fake_json = json.dumps(
            {
                "cellUpdates": [{"id": "cell-1-1", "row": 1, "col": 1, "content": "27,428 m²"}],
                "tableHtml": "<table><thead><tr><th>指标</th><th>核定口径</th></tr></thead>"
                "<tbody><tr><td>总建筑面积</td><td>27,428 m²</td></tr>"
                "<tr><td>估算总投资</td><td>22,652.79 万元</td></tr></tbody></table>",
            },
            ensure_ascii=False,
        )
        with mock.patch.object(self.ai, "_call_deepseek", return_value=(fake_json, "deepseek-flash")):
            events = list(
                self.ai.stream_plate_command(
                    self.pid,
                    {
                        "ctx": {"blockId": "blk_ch01_rich", "chapterId": "ch01", "blockHtml": RICH_BLOCK_HTML, "toolName": "table"},
                        "prompt": "核校表格指标",
                    },
                )
            )
        tbl_evts = [e["data"] for e in events if e.get("type") == "data-table"]
        self.assertTrue(tbl_evts)
        tbl_html = tbl_evts[-1].get("tableHtml", "")
        self.assertIn('data-slot-key="total_area"', tbl_html)
        self.assertIn('data-slot-key="total_investment"', tbl_html)

    # ------------------------------------------------------------------
    # 2. [P1] Copilot zero raw ID leak + 6-turn memory + apply-suggestion API
    # ------------------------------------------------------------------
    def test_copilot_context_no_raw_id_and_6_turn_history_memory(self) -> None:
        cctx = self.ai._build_copilot_context(
            self.pid, chapter_id="ch01", selected_block_id="blk_ch01_rich", user_query="分析投资指标"
        )
        self.assertNotRegex(cctx["context_str"], r"\bblk_ch\d+_[A-Za-z0-9_]+\b")
        self.assertIn("1.9 项目概况与综合指标表", cctx["context_str"])

        # System prompt must guard against fake writeback & raw IDs for both K-12 and non-K12 packs
        for pk in ("edu-school", "hospital"):
            sp = self.ai._get_pack_system_prompt("copilot", pk, self.db.load_pack(pk))
            self.assertIn("严禁在回复中出现", sp)
            self.assertIn("＋ 转为段顶修订建议卡", sp)

        # Seed 8 historical messages (4 rounds) + 1 trailing duplicate current user message (as server.py does)
        for i in range(1, 5):
            self.db.append_chat_message(self.pid, "user", f"历史提问第{i}轮（旧ID blk_ch01_1 需清理）", chapter_id="ch01")
            self.db.append_chat_message(self.pid, "assistant", f"历史回复第{i}轮：" + ("详情" * 500), chapter_id="ch01")
        cur_q = "请基于上一轮给出改写草稿"
        self.db.append_chat_message(self.pid, "user", cur_q, chapter_id="ch01", block_id="blk_ch01_rich")

        captured_chat_msgs: List[List[Dict[str, str]]] = []

        def fake_call(messages, **kwargs):
            captured_chat_msgs.append(copy.deepcopy(messages))
            return ("建议将首句改写为更严谨的公文表述，请点击下方「＋ 转为段顶修订建议卡」审阅采纳。", "deepseek-flash")

        with mock.patch.object(self.ai, "_call_deepseek", side_effect=fake_call):
            res = self.ai.chat(self.pid, cur_q, chapter_id="ch01", selected_block_id="blk_ch01_rich")

        self.assertEqual(len(captured_chat_msgs), 1)
        sent = captured_chat_msgs[0]
        # 1 system + 6 history + 1 current user = 8 messages total
        self.assertEqual(len(sent), 8)
        hist_slice = sent[1:-1]
        self.assertEqual(len(hist_slice), 6)
        self.assertIn("历史提问第2轮", hist_slice[0]["content"])
        self.assertIn("历史回复第4轮", hist_slice[-1]["content"])
        # No raw blk_ch01_1 leaked in history & length capped <= 800
        for hm in hist_slice:
            self.assertLessEqual(len(hm["content"]), 800)
            self.assertNotIn("blk_ch01_1", hm["content"])
        # Action includes real writeback bridge
        self.assertTrue(
            any(
                a.get("type") == "apply_copilot_suggestion" and a.get("block_id") == "blk_ch01_rich"
                for a in res["actions"]
            )
        )

    def test_http_copilot_apply_suggestion_and_suggest_citation_v7_lock(self) -> None:
        server = create_server(self.cfg, ai_engine=self.ai, auto_seed_demo=False)
        port = server.server_address[1]
        th = threading.Thread(target=server.serve_forever, daemon=True)
        th.start()
        base = f"http://127.0.0.1:{port}"

        def req(method: str, path: str, payload: Any = None) -> Tuple[int, Dict[str, Any]]:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
            hdrs = {"Content-Type": "application/json"} if payload is not None else {}
            r = urllib.request.Request(f"{base}{path}", data=data, headers=hdrs, method=method)
            try:
                with urllib.request.urlopen(r, timeout=15) as resp:
                    return resp.status, json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                return e.code, json.loads(e.read().decode("utf-8"))

        try:
            # Lock the block to verify V7 protection on BOTH apply-suggestion and suggest-citation!
            self.db.upsert_block(self.pid, {"id": "blk_ch01_rich", "locked": True, "locked_by": "human"})
            orig_html = self.db.get_block(self.pid, "blk_ch01_rich")["html_content"]

            # Seed an assistant draft message to verify message_id lookup too
            self.db.append_chat_message(
                self.pid,
                "assistant",
                "修订建议：本项目规划 24 班、在校生 1,080 人、总建筑面积 27,428 m²、总投资 22,652.79 万元，严格执行发改投资规〔2023〕304号。",
                chapter_id="ch01",
                block_id="blk_ch01_rich",
            )
            msg_id = self.db.list_chat_messages(self.pid)[-1]["id"]

            fake_synth = (
                "<p><strong>1.1 项目概况与规模投资：</strong>本项目规划 24 班、在校生 1,080 人，"
                "总建筑面积 27,428 m²，估算总投资 22,652.79 万元，依据发改投资规〔2023〕304号执行。</p>"
            )
            with mock.patch.object(self.ai, "_call_deepseek", return_value=(fake_synth, "deepseek-flash")):
                st, body = req(
                    "POST",
                    f"/api/projects/{self.pid}/ai/chat/apply-suggestion",
                    {"block_id": "blk_ch01_rich", "chapter_id": "ch01", "message_id": msg_id},
                )
            self.assertEqual(st, 200)
            self.assertTrue(body["ok"])
            self.assertEqual(body["block_id"], "blk_ch01_rich")
            self.assertEqual(body["suggestion"]["source"], "copilot_chat")
            self.assertEqual(body["suggestion"]["verdict"], "copilot_patch")
            # Original locked html_content untouched; suggestion restores chips & original table
            blk_now = self.db.get_block(self.pid, "blk_ch01_rich")
            self.assertEqual(blk_now["html_content"], orig_html)
            prop_html = blk_now["suggestion"]["proposed_html"]
            self.assertIn('data-slot-key="total_area"', prop_html)
            self.assertIn('data-ref-id="304-2023"', prop_html)
            self.assertIn("<table", prop_html.lower())

            # Test POST /blocks/:bid/suggest-citation on locked=1 block
            st_c, body_c = req(
                "POST",
                f"/api/projects/{self.pid}/blocks/blk_ch01_rich/suggest-citation",
                {"ref_id": "GB55037", "label": "GB 55037-2022", "clause_id": "4.1.2"},
            )
            self.assertEqual(st_c, 200)
            self.assertTrue(body_c["ok"])
            self.assertTrue(body_c["locked_protected"])
            self.assertEqual(body_c["suggestion"]["source"], "citation_insert")
            self.assertEqual(body_c["suggestion"]["verdict"], "citation_patch")
            self.assertIn('data-ref-id="GB55037"', body_c["suggestion"]["proposed_html"])
            self.assertIn("GB 55037-2022 §4.1.2", body_c["suggestion"]["proposed_html"])
            # V7 check: locked html_content still byte-for-byte unchanged!
            self.assertEqual(self.db.get_block(self.pid, "blk_ch01_rich")["html_content"], orig_html)

            # Accepting suggestion commits citation cleanly
            st_acc, body_acc = req("POST", f"/api/projects/{self.pid}/blocks/blk_ch01_rich/suggestion/accept", {})
            self.assertEqual(st_acc, 200)
            self.assertIn('data-ref-id="GB55037"', body_acc["block"]["html_content"])
        finally:
            server.shutdown()
            server.server_close()

    # ------------------------------------------------------------------
    # 3. [P1] Lossless /精简 & /展开 + dedicated /扩写 (14 slash commands)
    # ------------------------------------------------------------------
    def test_slash_condense_expand_lossless_and_elaborate_preserves_tables_and_chips(self) -> None:
        # Unknown command should report 14 supported commands including /扩写
        unk = self.ai.run_slash_command(self.pid, "/未知命令")
        self.assertFalse(unk["ok"])
        self.assertEqual(len(unk["data"]["supported_commands"]), 14)
        self.assertIn("/扩写", unk["data"]["supported_commands"])

        orig_html = self.db.get_block(self.pid, "blk_ch01_rich")["html_content"]

        # Step A: First /精简 generates raw_summary_html ONLY (does NOT touch html_content, mounts NO suggestion card!)
        with mock.patch.object(
            self.ai,
            "_call_deepseek",
            return_value=("<p>核心摘要：24 班，总建筑面积 27,428 m²，总投资 22,652.79 万元。</p>", "deepseek-flash"),
        ) as mock_llm:
            res_c1 = self.ai.run_slash_command(self.pid, "/精简", "", chapter_id="ch01", block_id="blk_ch01_rich")
            self.assertEqual(mock_llm.call_count, 1)

        self.assertTrue(res_c1["ok"])
        self.assertIsNone(res_c1["data"]["suggestion"])
        blk_c1 = self.db.get_block(self.pid, "blk_ch01_rich")
        self.assertTrue(blk_c1["is_collapsed"])
        self.assertEqual(blk_c1["html_content"], orig_html)  # 100% lossless!
        self.assertIsNone(blk_c1["suggestion"])  # NO table-destroying suggestion!
        self.assertIn("<table", blk_c1["html_content"].lower())
        self.assertIn("核心摘要", blk_c1["raw_summary_html"])

        # Step B: /展开 is millisecond lossless toggle — ZERO LLM calls, html_content & table 100% intact!
        with mock.patch.object(self.ai, "_call_deepseek", side_effect=AssertionError("LLM must NOT be called on /展开")):
            t0 = time.monotonic()
            res_e = self.ai.run_slash_command(self.pid, "/展开", "", chapter_id="ch01", block_id="blk_ch01_rich")
            elapsed_ms = (time.monotonic() - t0) * 1000.0
        self.assertTrue(res_e["ok"])
        self.assertLess(elapsed_ms, 500.0)
        blk_e = self.db.get_block(self.pid, "blk_ch01_rich")
        self.assertFalse(blk_e["is_collapsed"])
        self.assertEqual(blk_e["html_content"], orig_html)
        self.assertIsNone(blk_e["suggestion"])

        # Step C: Second /精简 reuses existing raw_summary_html — ZERO LLM calls!
        with mock.patch.object(self.ai, "_call_deepseek", side_effect=AssertionError("LLM must NOT be called when summary exists")):
            res_c2 = self.ai.run_slash_command(self.pid, "/精简", "", chapter_id="ch01", block_id="blk_ch01_rich")
        self.assertTrue(res_c2["ok"])
        self.assertTrue(res_c2["data"]["reused_summary"])
        self.assertTrue(self.db.get_block(self.pid, "blk_ch01_rich")["is_collapsed"])

        # Step D: /扩写 invokes fast_model, preserves chips & <table>, mounts safe verdict="expand" suggestion even on locked=1
        self.db.upsert_block(self.pid, {"id": "blk_ch01_rich", "locked": True})
        with mock.patch.object(
            self.ai,
            "_call_deepseek",
            return_value=(
                "<p>扩写论证：本项目规划 24 班、在校生 1,080 人、总建筑面积 27,428 m²，"
                "总投资 22,652.79 万元，全面符合发改投资规〔2023〕304号立项评估要求。</p>",
                "deepseek-flash",
            ),
        ):
            res_elab = self.ai.run_slash_command(self.pid, "/扩写", "补充技术对标论证", chapter_id="ch01", block_id="blk_ch01_rich")
        self.assertTrue(res_elab["ok"])
        self.assertTrue(res_elab["data"]["locked_protected"])
        blk_elab = self.db.get_block(self.pid, "blk_ch01_rich")
        # Locked html_content untouched; suggestion card preserves chips, cites & <table>
        self.assertEqual(blk_elab["html_content"], orig_html)
        self.assertIsNotNone(blk_elab["suggestion"])
        self.assertEqual(blk_elab["suggestion"]["verdict"], "expand")
        self.assertEqual(blk_elab["suggestion"]["source"], "slash_elaborate")
        elab_prop = blk_elab["suggestion"]["proposed_html"]
        self.assertIn('data-slot-key="total_area"', elab_prop)
        self.assertIn('data-ref-id="304-2023"', elab_prop)
        self.assertIn("<table", elab_prop.lower())


if __name__ == "__main__":
    unittest.main(verbosity=2)

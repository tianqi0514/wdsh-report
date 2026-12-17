"""v1.0.2 hotfix tests: reasoning_content must never leak into body text (CoT leak guard)."""
from __future__ import annotations

import copy
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List
from unittest import mock

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from backend import ai_engine as ae  # noqa: E402
from backend.ai_engine import AIEngine, LLMContentError, _detect_cot_leak  # noqa: E402
from backend.config import load_config  # noqa: E402
from backend.db import WorkbenchDB  # noqa: E402

COT_REASONING = (
    "Let me understand the task. I'm the chapter-writer for a feasibility report and I need to write the "
    "section. Wait — the missing params: total_area. Constraints: keep slot chips. So I need to write carefully."
)

COT_TEXT = (
    "Let me understand the task: I'm the chapter-writer for the school feasibility study. "
    "The user wants me to fill in the blank paragraph about the heat pump system. "
    "Wait — let me check the confirmed parameters first. Missing params: none. "
    "Constraints: keep slot-chip and cite-pill tags intact. So I need to write a concise paragraph."
)

GOOD_ZH = (
    '<p>本项目空调系统采用空气源热泵，设计供水压力为<span class="slot-chip" data-slot-key="water_press">195 kPa</span>，'
    '机组能效比 COP&gt;2.5，总装机容量 1200 kW，建筑面积 12000 m²，依据'
    '<span class="cite-pill" data-ref-id="GB50099-2011">GB 50099-2011 §4.2</span>及'
    '<span class="cite-pill" data-ref-id="DB11/685-2021">DB11/685-2021</span>执行；'
    '项目全生命周期采用 BIM 协同设计，财务内部收益率 IRR 为 6.8%，满足政府投资可研要求。</p>'
)


def _resp(content: str, reasoning: str = "", finish: str = "stop") -> Dict[str, Any]:
    return {"choices": [{"finish_reason": finish, "message": {"content": content, "reasoning_content": reasoning}}]}


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = Path(tempfile.mkdtemp(prefix="w1212_cot_"))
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
        self.ai = AIEngine(self.db, self.cfg)
        self.ai._deepseek_key = "sk-test-key"
        self.ai._maybe_reload_credentials = lambda: None  # type: ignore[assignment]
        self.ai._check_outbound_llm_allowed = lambda *a, **k: {"allowed": True}  # type: ignore[assignment]

    def tearDown(self) -> None:
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _patch_http(self, responses: List[Dict[str, Any]]):
        payloads: List[Dict[str, Any]] = []

        def fake_post(url, headers, payload, **kwargs):
            payloads.append(copy.deepcopy(payload))
            return responses[min(len(payloads) - 1, len(responses) - 1)]

        patcher = mock.patch.object(self.ai, "_http_post_json", side_effect=fake_post)
        patcher.start()
        self.addCleanup(patcher.stop)
        return payloads


class CallDeepseekCotGuardTests(_Base):
    def test_a_empty_content_length_autoexpands_and_retries(self) -> None:
        payloads = self._patch_http(
            [
                _resp("", reasoning=COT_REASONING, finish="length"),
                _resp(GOOD_ZH),
            ]
        )
        out, model = self.ai._call_deepseek(
            [{"role": "user", "content": "写"}], model="deepseek-flash", max_tokens=3072, expect_json=False
        )
        self.assertEqual(out, GOOD_ZH)
        self.assertEqual(len(payloads), 2)
        self.assertGreaterEqual(payloads[1]["max_tokens"], 6144)
        self.assertEqual(payloads[1]["max_tokens"], max(3072 * 2, 6144))
        self.assertEqual(payloads[1]["reasoning_effort"], "low")
        self.assertIn("精简内部思考", payloads[1]["messages"][-1]["content"])
        self.assertNotIn("Let me understand", out)

    def test_b_retry_still_empty_raises_without_leaking_reasoning(self) -> None:
        payloads = self._patch_http([_resp("", reasoning=COT_REASONING, finish="length")])
        with self.assertRaises(RuntimeError) as cm:
            self.ai._call_deepseek([{"role": "user", "content": "写"}], model="deepseek-flash", expect_json=False)
        self.assertEqual(len(payloads), 2)
        msg = str(cm.exception)
        self.assertNotIn("chapter-writer", msg)
        self.assertNotIn("Let me understand", msg)
        self.assertEqual(self.ai._last_llm_status, "error")

    def test_b2_short_truncated_content_retries(self) -> None:
        payloads = self._patch_http([_resp("本项目", reasoning="thinking...", finish="length"), _resp(GOOD_ZH)])
        out, _ = self.ai._call_deepseek([{"role": "user", "content": "写"}], model="deepseek-flash")
        self.assertEqual(out, GOOD_ZH)
        self.assertEqual(len(payloads), 2)

    def test_b3_cot_in_content_retries_then_raises(self) -> None:
        payloads = self._patch_http([_resp(COT_TEXT)])
        with self.assertRaises(RuntimeError):
            self.ai._call_deepseek([{"role": "user", "content": "写"}], model="deepseek-flash")
        self.assertEqual(len(payloads), 2)

    def test_b4_cot_in_content_then_clean_retry(self) -> None:
        self._patch_http([_resp(COT_TEXT), _resp(GOOD_ZH)])
        out, _ = self.ai._call_deepseek([{"role": "user", "content": "写"}], model="deepseek-flash")
        self.assertEqual(out, GOOD_ZH)

    def test_b5_normal_chinese_single_call(self) -> None:
        payloads = self._patch_http([_resp(GOOD_ZH, reasoning="some english thinking " * 20)])
        out, _ = self.ai._call_deepseek([{"role": "user", "content": "写"}], model="deepseek-flash")
        self.assertEqual(out, GOOD_ZH)
        self.assertEqual(len(payloads), 1)

    def test_b6_legacy_reasoner_no_reasoning_effort(self) -> None:
        payloads = self._patch_http([_resp("", reasoning=COT_REASONING, finish="length"), _resp(GOOD_ZH)])
        out, _ = self.ai._call_deepseek([{"role": "user", "content": "写"}], model="deepseek-reasoner")
        self.assertEqual(out, GOOD_ZH)
        self.assertNotIn("reasoning_effort", payloads[1])
        self.assertGreaterEqual(payloads[1]["max_tokens"], 6144)


class DetectCotLeakTests(unittest.TestCase):
    def test_c_blocks_typical_english_cot(self) -> None:
        self.assertIsNotNone(_detect_cot_leak(COT_TEXT))
        self.assertIsNotNone(_detect_cot_leak(COT_REASONING))
        self.assertIsNotNone(
            _detect_cot_leak(
                "<p>The heat pump system should be designed according to the standard, and the total capacity "
                "needs to be calculated based on the building area and the climate zone of the project site.</p>"
            )
        )
        self.assertIsNotNone(_detect_cot_leak("Let's analyze the request. Let me check the slots. " + "好的"))

    def test_c_zero_false_positive_on_normal_chinese(self) -> None:
        samples = [
            GOOD_ZH,
            "<p>依据 GB 50099-2011、GB 50016-2014（2018年版）及 DB11/685-2021，本项目新建教学楼 12000 m²，"
            "地源热泵系统 COP&gt;2.5，装机 800 kW，供回水压差 195 kPa，采用 BIM 正向设计，IRR 6.5%，NPV 为正。</p>",
            '<p><span class="slot-chip" data-slot-key="a">195 kPa</span><span class="cite-pill" data-ref-id="x">GB 55015-2021 §3.1.2</span></p>',
            "<p>JGJ 26-2018 及 GB/T 50378-2019 要求；CJJ/T 109-2021；DBJ/T 01-26-2003；COP≥3.2；PM2.5 年均浓度 35 μg/m³。</p>",
            "<ul><li>EPC 总承包 + BIM + IoT 平台</li><li>UPS 容量 200 kVA，LED 照度 300 lx</li></ul>",
            "",
            "OK",
        ]
        for s in samples:
            self.assertIsNone(_detect_cot_leak(s), msg=s[:60])

    def test_c_postprocess_block_html_raises_on_cot(self) -> None:
        ctx = {
            "forbidden_terms": [],
            "superseded_map": {},
            "pack_id": "edu-school",
            "forbidden_replacements": {},
            "ref_lookup": {},
        }
        eng = AIEngine.__new__(AIEngine)
        with self.assertRaises(RuntimeError):
            AIEngine._postprocess_block_html(eng, "<p>" + COT_TEXT + "</p>", ctx)


class RewriteBlockCotGuardTests(_Base):
    def setUp(self) -> None:
        super().setUp()
        self.db.ensure_demo_seeded()
        self.pid = "liangma-demo"
        blocks = [b for b in self.db.get_all_blocks(self.pid) if not b.get("locked") and (b.get("html_content") or "").strip()]
        self.assertTrue(blocks)
        self.blk = blocks[0]

    def _snapshot(self) -> Dict[str, Any]:
        b = self.db.get_block(self.pid, self.blk["id"])
        return {k: b.get(k) for k in ("html_content", "stage", "raw_summary_html", "is_collapsed", "suggestion")}

    def test_d_rewrite_block_fill_blank_blocks_cot_and_keeps_db(self) -> None:
        before = self._snapshot()
        payloads = self._patch_http([_resp("<p>" + COT_TEXT + "</p>")])
        res = self.ai.rewrite_block(self.pid, self.blk["id"], action="fill_blank", apply_mode="commit")
        self.assertFalse(res["ok"])
        self.assertEqual(res["model"], "error")
        self.assertNotIn("chapter-writer", res["reply"])
        self.assertEqual(self._snapshot(), before)
        self.assertEqual(payloads[0]["reasoning_effort"], "low")
        self.assertEqual(payloads[0]["max_tokens"], 4096)

    def test_d_rewrite_block_empty_with_reasoning_never_persists(self) -> None:
        before = self._snapshot()
        self._patch_http([_resp("", reasoning=COT_REASONING, finish="length")])
        res = self.ai.rewrite_block(self.pid, self.blk["id"], action="fill_blank", apply_mode="commit")
        self.assertFalse(res["ok"])
        self.assertNotIn("chapter-writer", str(res))
        self.assertEqual(self._snapshot(), before)

    def test_simplify_and_other_actions_max_tokens(self) -> None:
        for act, expect in (("simplify", 2048), ("expand", 4096), ("polish", 4096), ("custom", 4096)):
            ctx, err = self.ai._prepare_block_rewrite_ctx(self.pid, self.blk["id"], action=act)
            self.assertIsNone(err, msg=act)
            self.assertEqual(ctx["max_tokens"], expect, msg=act)

    def test_stream_rewrite_block_cot_emits_error_and_keeps_db(self) -> None:
        before = self._snapshot()

        def fake_stream(*a, **k):
            yield {"kind": "thinking", "text": "internal"}
            yield {"kind": "delta", "text": "<p>" + COT_TEXT + "</p>"}

        with mock.patch.object(self.ai, "_stream_deepseek_chunks", side_effect=fake_stream):
            self._patch_http([_resp("<p>" + COT_TEXT + "</p>")])
            events = list(self.ai.stream_rewrite_block(self.pid, self.blk["id"], action="expand", apply_mode="commit"))
        self.assertEqual(events[-1]["type"], "error")
        self.assertFalse(any(e["type"] == "done" for e in events))
        self.assertEqual(self._snapshot(), before)

    def test_stream_rewrite_block_cot_then_recovery_succeeds(self) -> None:
        def fake_stream(*a, **k):
            yield {"kind": "delta", "text": "<p>" + COT_TEXT + "</p>"}

        with mock.patch.object(self.ai, "_stream_deepseek_chunks", side_effect=fake_stream):
            self._patch_http([_resp(GOOD_ZH)])
            events = list(self.ai.stream_rewrite_block(self.pid, self.blk["id"], action="expand", apply_mode="preview"))
        self.assertNotEqual(events[-1]["type"], "error")
        reset = [e for e in events if e.get("reset")]
        self.assertEqual(len(reset), 1)


if __name__ == "__main__":
    unittest.main()

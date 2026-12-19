"""Unit & integration tests for v1.2.1 callout preservation and v1.3.0 regional reusable vault + four-color source lens."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from backend import pack_registry
from backend.config import WorkbenchConfig
from backend.server import WorkbenchApp

ROOT = Path(__file__).resolve().parent.parent


class TestV130ReusableAndLens(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        tmp_path = Path(self._tmp.name)
        self.cfg = WorkbenchConfig(
            host="127.0.0.1",
            port=0,
            data_dir=tmp_path / "data",
            projects_dir=tmp_path / "data" / "projects",
            packs_dir=ROOT / "packs",
            mock_dir=tmp_path / "mock",
            static_dir=ROOT / "frontend",
            credentials_path=tmp_path / "creds.yaml",
            experts_dir=ROOT / "experts",
            skills_dir=ROOT / "skills",
        )
        self.app = WorkbenchApp(self.cfg)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _call(self, method: str, path: str, body=None, query=None):
        raw = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else b""
        hdrs = {"Content-Type": "application/json"} if body is not None else {}
        status, _, payload, _ = self.app.handle_api(method, path, query or {}, hdrs, raw)
        return status, json.loads(payload.decode("utf-8"))

    def test_regions_hidden_from_pack_registry(self) -> None:
        packs = pack_registry.list_packs(self.cfg)
        ids = {p.get("pack_id") or p.get("id") for p in packs}
        self.assertNotIn("_regions", ids)
        self.assertIn("edu-school", ids)

    def test_reusable_modules_freshness_insert_and_lock_guard(self) -> None:
        status, data = self._call("GET", "/api/reusable-modules", query={"region": ["beijing-chaoyang"]})
        self.assertEqual(status, 200)
        self.assertEqual(data["total"], 8)
        self.assertGreaterEqual(data["stale_count"], 2)
        by_id = {m["id"]: m for m in data["modules"]}
        self.assertEqual(by_id["cy_population_trend_tpl"]["freshness"], "stale_warn")
        self.assertEqual(by_id["cy_bim_digital"]["freshness"], "fresh")

        proj = self.app.db.create_project("v130测试学校", pack_id="edu-school")
        pid = proj["id"]

        st_i, ins = self._call(
            "POST",
            f"/api/projects/{pid}/reusable-modules/cy_population_trend_tpl/insert",
            {"chapter_id": "ch03"},
        )
        self.assertEqual(st_i, 200)
        self.assertFalse(ins["locked_protected"])
        blk = ins["block"]
        self.assertEqual(blk["source_kind"], "reusable")
        self.assertEqual(blk["source_file_id"], "cy_population_trend_tpl")
        self.assertEqual(blk["stage"], "pending")
        self.assertIn("时效复核提醒", blk["html_content"])

        st_l, pmods = self._call("GET", f"/api/projects/{pid}/reusable-modules")
        self.assertEqual(st_l, 200)
        p_by_id = {m["id"]: m for m in pmods["modules"]}
        self.assertTrue(p_by_id["cy_population_trend_tpl"]["already_inserted"])
        self.assertFalse(p_by_id["cy_bim_digital"]["already_inserted"])

        # V7 lock protection: locked block receives suggestion card instead of silent overwrite
        self.app.db.upsert_block(pid, {**blk, "locked": True, "lock_reason": "人工定稿"})
        st_lk, ins_lk = self._call(
            "POST",
            f"/api/projects/{pid}/reusable-modules/cy_population_trend_tpl/insert",
            {"chapter_id": "ch03"},
        )
        self.assertEqual(st_lk, 200)
        self.assertTrue(ins_lk["locked_protected"])
        self.assertEqual(ins_lk["suggestion"]["source"], "reusable_insert")

    def test_v121_codec_and_v130_version_and_css(self) -> None:
        codec = (ROOT / "frontend" / "editor-plate" / "src" / "htmlCodec.ts").read_text(encoding="utf-8")
        self.assertIn("table-conflict-banner", codec)
        self.assertIn("verbatim-gap-note", codec)
        self.assertIn("data-asset-id", codec)
        self.assertNotIn("/^(?:https?:\\/\\/|\\/(?!\\/)|data:image", codec)
        bundle = (ROOT / "frontend" / "assets" / "plate-editor.bundle.js").read_text(encoding="utf-8")
        self.assertIn("table-conflict-banner", bundle)
        self.assertIn("plate-figcaption", bundle)

        pkg = json.loads((ROOT / "plugin" / "package.json").read_text(encoding="utf-8"))
        self.assertTrue(pkg["version"].startswith("1.3."))
        cb = (ROOT / "plugin" / "dist" / "client.browser.js").read_text(encoding="utf-8")
        self.assertIn(f"'{pkg['version']}'", cb)

        css = (ROOT / "frontend" / "assets" / "app.css").read_text(encoding="utf-8")
        self.assertEqual(css.count("{"), css.count("}"))
        self.assertIn(".source-tint-input", css)
        self.assertIn(".source-tint-reusable", css)
        self.assertNotIn("--bg-soft", css)

        app_js = (ROOT / "frontend" / "assets" / "app.js").read_text(encoding="utf-8")
        self.assertIn("toggleSourceLens", app_js)
        self.assertIn("openReusableModulesModal", app_js)


if __name__ == "__main__":
    unittest.main()

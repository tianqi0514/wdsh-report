"""Unit tests for backend.precedent_vault and backend.extract_guard."""
from __future__ import annotations

import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from typing import List, Tuple, Union
from xml.sax.saxutils import escape

from backend.extract_guard import (
    ANTI_ALIASES,
    check_anti_alias_conflict,
    check_table_conservation,
    guard_extracted_candidates,
    verify_quote_in_source,
)
from backend.precedent_vault import PrecedentVault


STYLES_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:style w:type="paragraph" w:styleId="Heading1">
    <w:name w:val="heading 1"/>
    <w:pPr><w:outlineLvl w:val="0"/></w:pPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="Heading2">
    <w:name w:val="heading 2"/>
    <w:pPr><w:outlineLvl w:val="1"/></w:pPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="Heading3">
    <w:name w:val="heading 3"/>
    <w:pPr><w:outlineLvl w:val="2"/></w:pPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="Heading4">
    <w:name w:val="heading 4"/>
    <w:pPr><w:outlineLvl w:val="3"/></w:pPr>
  </w:style>
</w:styles>
"""


def _build_synthetic_docx(
    path: Path,
    blocks: List[Union[Tuple[str, str], Tuple[str, List[List[str]]]]],
    include_styles: bool = True,
) -> Path:
    """Create a minimal valid .docx archive using only stdlib zipfile."""
    body_parts: List[str] = []
    for kind, payload in blocks:
        if kind == "tbl":
            rows = payload  # type: ignore[assignment]
            tr_xml = []
            for row in rows:
                tcs = "".join(
                    f"<w:tc><w:p><w:r><w:t>{escape(str(cell))}</w:t></w:r></w:p></w:tc>"
                    for cell in row
                )
                tr_xml.append(f"<w:tr>{tcs}</w:tr>")
            body_parts.append(f"<w:tbl>{''.join(tr_xml)}</w:tbl>")
        else:
            style_xml = f'<w:pPr><w:pStyle w:val="{kind}"/></w:pPr>' if kind != "Normal" else ""
            body_parts.append(f"<w:p>{style_xml}<w:r><w:t>{escape(str(payload))}</w:t></w:r></w:p>")

    doc_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{''.join(body_parts)}</w:body>"
        "</w:document>"
    )
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", doc_xml.encode("utf-8"))
        if include_styles:
            zf.writestr("word/styles.xml", STYLES_XML.encode("utf-8"))
    return path


def _make_rich_case_docx(path: Path) -> Path:
    long_energy_para = (
        "本项目采用复合式地源热泵与空气源热泵耦合系统，满足GB 55015-2021节能强制要求。"
        "根据地质勘察及土壤热平衡测算，全年累计吸热量与排热量偏差控制在5%以内，避免地下岩土体冷热堆积。"
        "机房配置分项计量装置，冷水机组与循环水泵采用变频调节与两用一备策略，系统综合能效比达标。"
    ) * 14  # > 1800 chars per L4 node so L2 > 2200 & > 3500 drill threshold

    blocks: List[Union[Tuple[str, str], Tuple[str, List[List[str]]]]] = [
        ("Heading1", "概述"),
        ("Heading2", "项目概况"),
        ("Heading3", "建设地点与四至"),
        (
            "Normal",
            "本项目位于星云区青松街道A1-02地块，东至银杏大道，拟建青松实验中学，规划办学规模48班，"
            "总用地面积28500平方米，总建筑面积38500平方米，其中地下面积10500平方米，容积率1.2。",
        ),
        ("Heading3", "主要经济技术指标"),
        (
            "Normal",
            "经测算，项目估算总投资24800万元，其中工程费用19500万元，工程建设其他费用3600万元，预备费1700万元，资金来源为财政拨款。",
        ),
        (
            "tbl",
            [
                ["序号", "指标名称", "单位", "数值"],
                ["1", "总用地面积", "m2", "28500"],
                ["2", "总建筑面积", "m2", "38500"],
                ["3", "地下面积", "m2", "10500"],
            ],
        ),
        ("Heading2", "简略占位节"),
        ("Normal", "本节略写仅二十余字用于测试过简降级。"),
        ("Heading1", "项目建设方案"),
        ("Heading2", "能源与暖通专项方案"),
        (
            "Normal",
            "本项目统筹配置高效冷热源与绿色建筑三星级措施，全面落实海绵城市与雨水调蓄要求。",
        ),
        ("Heading3", "初步能源系统方案"),
        ("Normal", "初步能源系统综合比选市政热力、地源热泵与空气源热泵三种技术路线。"),
        ("Heading4", "冷热平衡计算与热泵选型"),
        ("Normal", long_energy_para),
        ("Heading4", "管网保温与分项计量"),
        ("Normal", long_energy_para),
        ("Heading1", "风险分析与防控"),
        ("Heading2", "风险识别与对策"),
        ("Heading3", "施工噪声与扬尘风险"),
        (
            "Normal",
            "为保障周边居民正常生活，施工期落实围挡喷淋、低噪设备选型及错峰作业措施，风险可控。" * 3,
        ),
        ("Heading3", "资金筹措与造价波动风险"),
        (
            "Normal",
            "通过限额设计、公开招标及财政预算刚性约束，有效控制工程造价波动风险，确保投资不超概算。" * 3,
        ),
    ]
    return _build_synthetic_docx(path, blocks, include_styles=True)


class TestPrecedentVault(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.cases_dir = self.root / "precedent_vault"
        self.packs_dir = self.root / "packs"
        # Create static fallback pack fixture
        snip_dir = self.packs_dir / "edu-school" / "gold_snippets"
        snip_dir.mkdir(parents=True, exist_ok=True)
        (snip_dir / "ch01.md").write_text(
            "静态兜底模板：本项目选址位于[PROJECT_SLOT]，总建筑面积[NUM_SLOT]，各项指标闭环。",
            encoding="utf-8",
        )
        (self.packs_dir / "edu-school" / "ref_tree.json").write_text(
            json.dumps(
                {
                    "nodes": [
                        {
                            "section_id": "ch01.2",
                            "title": "简略占位节",
                            "coverage_topics": ["静态补充要点A", "静态补充要点B"],
                            "table_schemas": [{"columns": ["指标", "数值"], "rows": 4}],
                        }
                    ]
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        self.vault = PrecedentVault(cases_dir=self.cases_dir, packs_dir=self.packs_dir)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_build_case_tree_thinning_contracts_and_deidentification(self) -> None:
        docx_path = _make_rich_case_docx(self.root / "sample_case_202510.docx")
        manifest = self.vault.build_case_from_docx(
            docx_path=docx_path,
            case_id="case-202510-demo",
            title="青松实验中学新建工程可研报告",
            report_date="2025-10",
            build_nature="新建",
            sector_path="教育 / 基础教育 / 完全中学",
            region_scope="示范区",
            min_sub_chars=2200,
        )

        self.assertTrue(manifest["enabled_for_agent"])
        self.assertEqual(manifest["case_id"], "case-202510-demo")
        self.assertEqual(manifest["scale_metrics"]["total_area_m2"], 38500.0)
        self.assertGreater(manifest["cost_benchmark"].get("eng_unit_cost_yuan_m2", 0), 0)

        out_dir = self.cases_dir / "case-202510-demo"
        self.assertTrue((out_dir / "case_manifest.json").is_file())
        self.assertTrue((out_dir / "case_tree.json").is_file())
        self.assertTrue((out_dir / "case_chunks.jsonl").is_file())

        tree = json.loads((out_dir / "case_tree.json").read_text(encoding="utf-8"))
        nodes_by_title = {n["title"]: n for n in tree["nodes"]}

        # L2 "项目概况" (< 2200 chars) should fold its L3 children into key_items
        overview = nodes_by_title["项目概况"]
        self.assertEqual(overview["level"], 2)
        self.assertFalse(overview["has_children"])
        self.assertIn("建设地点与四至", overview["key_items"])
        self.assertIn("主要经济技术指标", overview["key_items"])
        self.assertGreaterEqual(overview["tables_count"], 1)

        # L2 "能源与暖通专项方案" (>= 2200 chars) should retain L3 & L4
        energy = nodes_by_title["能源与暖通专项方案"]
        self.assertTrue(energy["has_children"])
        self.assertIn("初步能源系统方案", nodes_by_title)
        self.assertIn("冷热平衡计算与热泵选型", nodes_by_title)
        self.assertEqual(nodes_by_title["冷热平衡计算与热泵选型"]["level"], 4)

        # Verify agent_reference_contract & physical de-identification (zero old numbers/names)
        sec = self.vault.read_section("case-202510-demo", overview["section_id"])
        contract = sec["agent_reference_contract"]
        self.assertIn("1_key_content_points", contract)
        self.assertIn("table_schemas", contract)
        self.assertIn("2_length_guide", contract)
        self.assertIn("3_style_and_diction", contract)
        self.assertIn("actual_chars", contract["2_length_guide"])
        self.assertIn("recommended_char_range", contract["2_length_guide"])
        self.assertIn("share_pct", contract["2_length_guide"])

        skel = sec["skeleton_text"]
        self.assertIn("[项目/区域]", skel)
        self.assertIn("[数值]", skel)
        for forbidden in ("星云区", "青松实验中学", "A1-02地块", "银杏大道", "38500", "28500", "24800", "48班"):
            self.assertNotIn(forbidden, skel)

    def test_chinese_heading_fallback_without_styles(self) -> None:
        docx_path = _build_synthetic_docx(
            self.root / "plain_headings.docx",
            [
                ("Normal", "第一章 概述"),
                ("Normal", "1.1 项目背景"),
                ("Normal", "本项目为示范性基础教育设施建设工程，旨在缓解区域学位缺口。" * 6),
            ],
            include_styles=False,
        )
        manifest = self.vault.build_case_from_docx(
            docx_path=docx_path,
            case_id="case-plain-cn",
            title="纯文本章节号测试",
            report_date="2025-05",
        )
        self.assertGreaterEqual(manifest["stats"]["tree_nodes"], 2)

    def test_list_enable_and_auto_select(self) -> None:
        docx_a = _make_rich_case_docx(self.root / "a.docx")
        self.vault.build_case_from_docx(docx_a, "case-old-new", "旧新建学校", report_date="2024-03", build_nature="新建", sector_path="教育/中学")
        self.vault.build_case_from_docx(docx_a, "case-latest-new", "新新建学校", report_date="2025-11", build_nature="新建", sector_path="教育/中学")
        self.vault.build_case_from_docx(docx_a, "case-reno", "改扩建学校", report_date="2025-12", build_nature="改扩建", sector_path="教育/中学")

        self.assertEqual(len(self.vault.list_cases()), 3)
        self.assertEqual(len(self.vault.list_cases(build_nature="新建")), 2)

        selected = self.vault.auto_select_case_ids("edu-school", build_nature="新建")
        self.assertEqual(selected[0], "case-latest-new")
        self.assertEqual(selected[1], "case-old-new")

        # Disable latest -> should pick second newest
        updated = self.vault.set_case_enabled("case-latest-new", False)
        self.assertIsNotNone(updated)
        self.assertFalse(updated["enabled_for_agent"])
        self.assertEqual(len(self.vault.list_cases(enabled_only=True)), 2)
        selected_after = self.vault.auto_select_case_ids("edu-school", build_nature="新建")
        self.assertNotIn("case-latest-new", selected_after)
        self.assertEqual(selected_after[0], "case-old-new")
        self.assertIsNone(self.vault.set_case_enabled("non-existent", True))

    def test_react_drill_down_vertical_and_horizontal_backtrack_and_sparse(self) -> None:
        docx_path = _make_rich_case_docx(self.root / "react_case.docx")
        self.vault.build_case_from_docx(docx_path, "case-react", "ReAct测试判例", report_date="2025-11")

        # 1. Deep drill-down L1 -> L2 -> L3 -> L4
        r_deep = self.vault.react_tree_retrieve("case-react", "项目建设方案", "冷热平衡计算", max_hops=4)
        self.assertEqual(r_deep["status"], "hit_dynamic_precedent")
        self.assertEqual(r_deep["selected_title"], "冷热平衡计算与热泵选型")
        actions = [step["action"] for step in r_deep["react_trace"]]
        self.assertTrue(any(a.startswith("drill_down(") for a in actions))

        # 2. Vertical backtrack: hits L2 "能源与暖通专项方案" via "暖通", L3 has no "暖通" -> backtracks to L2
        r_vback = self.vault.react_tree_retrieve("case-react", "项目建设方案", "暖通", max_hops=4)
        self.assertEqual(r_vback["status"], "hit_dynamic_precedent")
        self.assertEqual(r_vback["selected_title"], "能源与暖通专项方案")
        self.assertTrue(any(step["action"].startswith("backtrack_up(") for step in r_vback["react_trace"]))

        # 3. Horizontal cross-chapter backtrack: asks in "概述" for "施工噪声" which lives in ch03 key_items
        r_hback = self.vault.react_tree_retrieve("case-react", "概述", "施工噪声", max_hops=4)
        self.assertEqual(r_hback["status"], "hit_dynamic_precedent")
        self.assertEqual(r_hback["selected_title"], "风险识别与对策")
        self.assertTrue(
            any(step["action"].startswith("backtrack_root_and_reroute(") for step in r_hback["react_trace"])
        )

        # 4. Sparse section (<100 chars) -> hit_sparse_need_secondary_fallback
        r_sparse = self.vault.react_tree_retrieve("case-react", "概述", "简略占位节", max_hops=4)
        self.assertEqual(r_sparse["status"], "hit_sparse_need_secondary_fallback")
        self.assertTrue(r_sparse["reference"]["is_sparse_fallback_needed"])

    def test_resolve_subsection_reference_dual_track(self) -> None:
        docx_path = _make_rich_case_docx(self.root / "dual.docx")
        self.vault.build_case_from_docx(docx_path, "case-dual", "双轨解析判例", report_date="2025-11")

        # Track A: dynamic precedent hit
        dyn = self.vault.resolve_subsection_reference(
            pack_id="edu-school",
            chapter_id="ch01",
            chapter_title="概述",
            sub_sec_id="ch01.1",
            sub_title="项目概况",
            build_nature="新建",
        )
        self.assertEqual(dyn["source_mode"], "dynamic_precedent_vault")
        self.assertEqual(dyn["case_id"], "case-dual")
        self.assertIn("1_key_content_points", dyn["agent_reference_contract"])

        # Track B: sparse (<100 chars) -> automatic 0ms fallback to static gold_snippets + ref_tree.json
        fb_sparse = self.vault.resolve_subsection_reference(
            pack_id="edu-school",
            chapter_id="ch01",
            chapter_title="概述",
            sub_sec_id="ch01.2",
            sub_title="简略占位节",
            build_nature="新建",
        )
        self.assertEqual(fb_sparse["source_mode"], "static_builtin_fallback")
        self.assertIn("静态兜底模板", fb_sparse["skeleton_text"])
        self.assertIsNotNone(fb_sparse["ref_tree_entry"])
        self.assertTrue(any("hit_sparse_need_secondary_fallback" in r for r in fb_sparse["fallback_reasons"]))

        # Track C: no cases enabled -> static fallback
        self.vault.set_case_enabled("case-dual", False)
        fb_empty = self.vault.resolve_subsection_reference(
            pack_id="edu-school",
            chapter_id="ch01",
            chapter_title="概述",
            sub_title="项目概况",
        )
        self.assertEqual(fb_empty["source_mode"], "static_builtin_fallback")
        self.assertIn("no_enabled_cases", fb_empty["fallback_reasons"])


class TestExtractGuard(unittest.TestCase):
    def test_anti_alias_conflict_and_extra_aliases(self) -> None:
        self.assertIn("above_ground_area", ANTI_ALIASES)
        self.assertIsNotNone(check_anti_alias_conflict("above_ground_area", "地下建筑面积10500平方米（不计容）"))
        self.assertIsNotNone(check_anti_alias_conflict("underground_area", "地上计容建筑面积28000平方米"))
        self.assertIsNotNone(check_anti_alias_conflict("site_area", "含代征道路用地3200平方米"))
        self.assertIsNotNone(check_anti_alias_conflict("total_investment", "建安工程费用19500万元（不含土地费）"))
        self.assertIsNotNone(check_anti_alias_conflict("class_count", "原规划为24班小学"))
        self.assertIsNone(check_anti_alias_conflict("above_ground_area", "地上建筑面积28000平方米"))

        # Custom extra_anti_aliases
        self.assertIsNotNone(
            check_anti_alias_conflict(
                "custom_slot",
                "本数值为远期预留指标",
                extra_anti_aliases={"custom_slot": ["远期预留"]},
            )
        )

    def test_verify_quote_in_source(self) -> None:
        source = (
            "本项目总用地面积28,500平方米，总建筑面积38,500平方米，"
            "其中地上建筑面积28,000平方米，地下建筑面积10,500平方米。"
            "估算总投资24,800万元，包含工程费用19,500万元、其他费用3,600万元、预备费1,700万元。"
        )
        # Exact normalized match (different punctuation/spaces/commas)
        self.assertTrue(verify_quote_in_source("总用地面积 28500 平方米，总建筑面积 38500 平方米", source))
        # Long quote with minor OCR/line-break drop -> sliding window passes
        self.assertTrue(
            verify_quote_in_source(
                "本项目总用地面积28500平方米总建筑面积38500平方米其中地上建筑面积28000平方米",
                source,
            )
        )
        # Fabricated number inside an otherwise real sentence -> MUST FAIL
        self.assertFalse(
            verify_quote_in_source(
                "本项目总用地面积28500平方米，总建筑面积99999平方米，其中地上建筑面积28000平方米",
                source,
            )
        )
        # Completely fabricated quote -> MUST FAIL
        self.assertFalse(verify_quote_in_source("拟建床位数500张", source))
        self.assertFalse(verify_quote_in_source("", source))

    def test_check_table_conservation(self) -> None:
        # Balanced within default 0.5% tolerance
        ok_slots = {
            "above_ground_area": 28000,
            "underground_area": 10500,
            "total_area": 38500,
            "eng_cost": 19500,
            "other_cost": 3600,
            "reserve_cost": 1700,
            "total_investment": 24800,
        }
        self.assertEqual(check_table_conservation(ok_slots), [])

        # Within tolerance (0.2% rounding error <= 0.5%)
        tol_ok = dict(ok_slots, total_area=38550)
        self.assertEqual(check_table_conservation(tol_ok, tol_pct=0.005), [])

        # Imbalanced area & investment -> both flagged with diff & reextract_hint
        bad_slots = {
            "above_ground_area": 28000,
            "underground_area": 12000,
            "total_area": 38500,
            "eng_cost": 19500,
            "other_cost": 3600,
            "reserve_cost": 1700,
            "total_investment": 22000,
        }
        viols = check_table_conservation(bad_slots, tol_pct=0.005)
        self.assertEqual(len(viols), 2)
        rules = {v["rule"]: v for v in viols}
        self.assertEqual(rules["area_conservation"]["diff"], 1500.0)
        self.assertIn("重抽", rules["area_conservation"]["reextract_hint"])
        self.assertEqual(rules["investment_conservation"]["diff"], 2800.0)
        self.assertIn("重抽", rules["investment_conservation"]["reextract_hint"])

    def test_guard_extracted_candidates(self) -> None:
        source = (
            "总建筑面积38500平方米，其中地上建筑面积28000平方米，地下建筑面积10500平方米。"
            "估算总投资24800万元，工程费用19500万元。"
        )
        candidates = [
            {"slot_key": "total_area", "value": 38500, "raw_quote": "总建筑面积38500平方米"},
            {"slot_key": "above_ground_area", "value": 28000, "raw_quote": "地上建筑面积28000平方米"},
            # Anti-alias conflict: underground text extracted into above_ground_area
            {"slot_key": "above_ground_area", "value": 10500, "raw_quote": "地下建筑面积10500平方米"},
            # Unverified hallucinated quote
            {"slot_key": "total_investment", "value": 99999, "raw_quote": "估算总投资99999万元"},
        ]
        filtered, warnings = guard_extracted_candidates(candidates, source)
        self.assertEqual(len(filtered), 2)
        self.assertTrue(all(item["quote_verified"] for item in filtered))
        codes = {w["code"] for w in warnings}
        self.assertEqual(codes, {"anti_alias_conflict", "unverified_quote"})


if __name__ == "__main__":
    unittest.main()

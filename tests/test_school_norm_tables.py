"""Unit tests for v1.1.0 WO-2: edu-school pack.yaml extensions, norm_tables.json, and calc.build_school_norm_tables."""
from __future__ import annotations

import unittest
from html.parser import HTMLParser
from typing import Dict, List, Tuple

from backend import calc, pack_registry


class _StrictTagBalanceParser(HTMLParser):
    """Verify every HTML tag is strictly balanced and closed."""

    VOID_TAGS = {"br", "hr", "img", "input", "meta", "link", "col"}

    def __init__(self) -> None:
        super().__init__()
        self.stack: List[str] = []
        self.errors: List[str] = []
        self.tag_counts: Dict[str, int] = {}

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, str | None]]) -> None:
        t = tag.lower()
        self.tag_counts[t] = self.tag_counts.get(t, 0) + 1
        if t not in self.VOID_TAGS:
            self.stack.append(t)

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in self.VOID_TAGS:
            return
        if not self.stack:
            self.errors.append(f"Unexpected closing tag </{t}>")
            return
        top = self.stack.pop()
        if top != t:
            self.errors.append(f"Mismatched tag: expected </{top}>, got </{t}>")

    def verify(self, html_str: str) -> None:
        self.feed(html_str)
        self.close()
        if self.stack:
            self.errors.append(f"Unclosed tags: {self.stack}")


def _sample_slots(
    class_count: int = 36,
    school_type: str = "complete",
    students_per_class: int = 45,
    site_area: float = 28000.0,
    above_ground_area: float = 24000.0,
    underground_area: float = 8000.0,
    building_height: float = 22.5,
    eng_cost: float = 22000.0,
    other_cost: float = 2800.0,
    renewable_energy_cost: float = 1800.0,
    duration_months: int = 24,
) -> Dict[str, object]:
    return {
        "school_type": school_type,
        "class_count": class_count,
        "students_per_class": students_per_class,
        "site_area": site_area,
        "above_ground_area": above_ground_area,
        "underground_area": underground_area,
        "building_height": building_height,
        "eng_cost": eng_cost,
        "other_cost": other_cost,
        "renewable_energy_cost": renewable_energy_cost,
        "duration_months": duration_months,
    }


class TestSchoolNormTables(unittest.TestCase):
    REQUIRED_KEYS = {
        "table_id",
        "chapter_id",
        "table_no",
        "title",
        "basis",
        "rows_count",
        "html",
        "summary",
    }

    CORE_TABLE_IDS = {
        "room_area_norms",
        "land_building_benchmark",
        "prefab_scoring",
        "lighting_lpd",
        "bidding_approval",
        "other_cost_fees",
        "risk_classification",
        "risk_matrix",
    }

    EXPANSION_TABLE_IDS = {
        "exp_existing_buildings",
        "exp_facility_gap",
        "exp_demolition_list",
        "exp_water_comparison",
    }

    def _assert_valid_tables_structure(self, tables: Dict[str, Dict]) -> None:
        for tid, tbl in tables.items():
            self.assertEqual(tbl["table_id"], tid)
            for req_k in self.REQUIRED_KEYS:
                self.assertIn(req_k, tbl, f"Missing key {req_k} in {tid}")
            self.assertGreater(tbl["rows_count"], 0, f"Empty rows_count in {tid}")
            self.assertTrue(tbl["basis"].strip(), f"Empty basis in {tid}")
            self.assertTrue(tbl["summary"].strip(), f"Empty summary in {tid}")

            parser = _StrictTagBalanceParser()
            parser.verify(tbl["html"])
            self.assertEqual(parser.errors, [], f"Invalid HTML in {tid}: {parser.errors}")
            self.assertGreaterEqual(parser.tag_counts.get("table", 0), 1)
            self.assertGreaterEqual(parser.tag_counts.get("thead", 0), 1)
            self.assertGreaterEqual(parser.tag_counts.get("tbody", 0), 1)
            self.assertGreaterEqual(parser.tag_counts.get("tr", 0), 2)

    def test_pack_registry_loads_upgraded_pack_yaml(self) -> None:
        pack_registry.reload_packs()
        pack = pack_registry.get_pack("edu-school")
        self.assertEqual(pack.pack_id, "edu-school")
        self.assertGreaterEqual(len(pack.chapters), 10)
        self.assertGreaterEqual(len(pack.default_slots), 20)

        raw = pack.raw_pack
        # 1. core_decision_sections (8 sections)
        core_secs = raw.get("core_decision_sections")
        self.assertIsInstance(core_secs, list)
        self.assertEqual(len(core_secs), 8)
        expected_sec_ids = [
            "ch02.2",
            "ch03.2",
            "ch04.1.4",
            "ch05.2.5",
            "ch05.2.7",
            "ch07.1",
            "ch07.2",
            "ch08.3",
        ]
        self.assertEqual([s["section_id"] for s in core_secs], expected_sec_ids)

        # 2. chapter_length_contracts (11 entries)
        contracts = raw.get("chapter_length_contracts")
        self.assertIsInstance(contracts, dict)
        self.assertEqual(contracts["ch01"], [3200, 4500])
        self.assertEqual(contracts["ch05"], [18000, 26000])
        self.assertEqual(contracts["ch07_gov_direct"], [1600, 2600])
        self.assertEqual(contracts["ch07_special_bond"], [3500, 5500])
        self.assertEqual(contracts["ch10"], [750, 1200])
        self.assertEqual(len(contracts), 11)

        # 3. ch05_sub_passes (4 passes A/B/C/D)
        passes = raw.get("ch05_sub_passes")
        self.assertIsInstance(passes, list)
        self.assertEqual([p["pass_id"] for p in passes], ["A", "B", "C", "D"])

        # 4. rejection_challenges (all 8 core sections, 3-5 items each)
        challenges = raw.get("rejection_challenges")
        self.assertIsInstance(challenges, dict)
        for sid in expected_sec_ids:
            self.assertIn(sid, challenges)
            self.assertGreaterEqual(len(challenges[sid]), 3)
            self.assertLessEqual(len(challenges[sid]), 5)

        # Legacy dict compatibility
        legacy = pack.to_legacy_pack_dict()
        self.assertIn("core_decision_sections", legacy["pack"])
        self.assertEqual(legacy["pack_id"], "edu-school")

    def test_scales_and_school_types_zero_arithmetic_error(self) -> None:
        cases = [
            (24, "primary", 40, 14500.0, 10200.0, 3500.0, 16.5, 11500.0, 1450.0),
            (36, "nine_year", 40, 26000.0, 18500.0, 6200.0, 21.0, 19800.0, 2400.0),
            (48, "complete", 45, 39000.0, 28500.0, 9500.0, 23.5, 31200.0, 3850.0),
            (54, "complete", 45, 42000.0, 32400.0, 10800.0, 23.8, 36800.0, 4420.0),
        ]
        for cls_cnt, stype, spc, site, above, under, h, eng, oth in cases:
            with self.subTest(class_count=cls_cnt, school_type=stype):
                slots = _sample_slots(
                    class_count=cls_cnt,
                    school_type=stype,
                    students_per_class=spc,
                    site_area=site,
                    above_ground_area=above,
                    underground_area=under,
                    building_height=h,
                    eng_cost=eng,
                    other_cost=oth,
                )
                tables = calc.build_school_norm_tables(slots, construction_mode="new", funding_mode="gov_direct")
                self.assertEqual(set(tables.keys()), self.CORE_TABLE_IDS)
                self._assert_valid_tables_structure(tables)

                # Room area norms exact 0.00 error
                rn_tot = tables["room_area_norms"]["totals"]
                self.assertAlmostEqual(rn_tot["usable_area"], rn_tot["item_usable_sum"], places=2)
                self.assertAlmostEqual(rn_tot["gross_area"], rn_tot["item_gross_sum"], places=2)
                self.assertEqual(
                    round(sum(rn_tot["by_category_gross"].values()) - rn_tot["gross_area"], 2),
                    0.00,
                )
                # Primary school has science rooms, no physics/chemistry/biology labs
                if stype == "primary":
                    self.assertIn("科学教室", tables["room_area_norms"]["html"])
                    self.assertNotIn("物理实验室", tables["room_area_norms"]["html"])
                else:
                    self.assertIn("物理实验室", tables["room_area_norms"]["html"])

                # Prefab scoring: exactly 21 items, score >= 60
                pf = tables["prefab_scoring"]
                self.assertEqual(pf["rows_count"], 21)
                self.assertGreaterEqual(pf["totals"]["score_sum"], 60.0)

                # Bidding approval: exactly 10 items, exact sum == eng + other
                bd = tables["bidding_approval"]
                self.assertEqual(bd["rows_count"], 10)
                self.assertEqual(round(bd["totals"]["amount_sum"] - (eng + oth), 2), 0.00)

                # Other cost fees: exactly 16 items, exact sum == other_cost
                oc = tables["other_cost_fees"]
                self.assertEqual(oc["rows_count"], 16)
                self.assertEqual(round(oc["totals"]["other_cost_sum"] - oth, 2), 0.00)
                for obsolete in ("计价格〔1999〕1283", "计价格〔2002〕10", "计价格〔2002〕1980", "发改价格〔2007〕670"):
                    self.assertNotIn(obsolete, oc["html"])

                # Land/building benchmark deviation check
                bm_devs = tables["land_building_benchmark"]["deviations"]
                expected_land_per_stu = round(site / (cls_cnt * spc), 2)
                std_land = {"primary": 15.0, "nine_year": 19.0, "complete": 23.0, "middle": 23.0}[stype]
                self.assertEqual(bm_devs["land_per_student"], round(expected_land_per_stu - std_land, 2))

                # Slot chips present
                self.assertIn('class="slot-chip" data-slot-key="class_count"', tables["room_area_norms"]["html"])
                self.assertIn('class="slot-chip" data-slot-key="other_cost"', tables["other_cost_fees"]["html"])

    def test_accepts_nested_slot_dict_format(self) -> None:
        nested_slots = {
            k: {"value": v, "status": "confirmed"}
            for k, v in _sample_slots(class_count=36, school_type="complete").items()
        }
        flat_tables = calc.build_school_norm_tables(_sample_slots(class_count=36, school_type="complete"))
        nested_tables = calc.build_school_norm_tables(nested_slots)
        self.assertEqual(
            flat_tables["room_area_norms"]["totals"],
            nested_tables["room_area_norms"]["totals"],
        )
        self.assertEqual(
            flat_tables["other_cost_fees"]["totals"],
            nested_tables["other_cost_fees"]["totals"],
        )

    def test_new_mode_has_zero_demolition_text(self) -> None:
        tables = calc.build_school_norm_tables(
            _sample_slots(class_count=48, school_type="complete"),
            construction_mode="new",
            funding_mode="gov_direct",
        )
        self.assertEqual(set(tables.keys()), self.CORE_TABLE_IDS)
        for tid, tbl in tables.items():
            combined = f"{tbl['title']} {tbl['basis']} {tbl['html']} {tbl['summary']}"
            self.assertNotIn("拆除", combined, f"'拆除' leaked into new-mode table {tid}")

    def test_expansion_mode_includes_four_exclusive_tables(self) -> None:
        tables = calc.build_school_norm_tables(
            _sample_slots(class_count=36, school_type="nine_year"),
            construction_mode="expansion",
            funding_mode="gov_direct",
        )
        self.assertEqual(set(tables.keys()), self.CORE_TABLE_IDS | self.EXPANSION_TABLE_IDS)
        self._assert_valid_tables_structure(tables)

        # Verify expansion arithmetic sums (0.00 error)
        fg_tot = tables["exp_facility_gap"]["totals"]
        self.assertEqual(round((fg_tot["standard_sum"] - fg_tot["existing_sum"]) - fg_tot["gap_sum"], 2), 0.00)

        wc_tot = tables["exp_water_comparison"]["totals"]
        self.assertEqual(round((wc_tot["after_sum"] - wc_tot["before_sum"]) - wc_tot["delta_sum"], 2), 0.00)
        self.assertIn("拆除", tables["exp_demolition_list"]["title"])

    def test_bidding_threshold_judgment_ndrc_order_16(self) -> None:
        # Small project: eng_cost=3000万, other_cost=500万
        # construction weights: 0.62(1860>=400), 0.18(540>=400), 0.08(240<400)
        # goods weights: 0.07(210>=200), 0.05(150<200)
        # service weights: 0.10(50<100), 0.28(140>=100), 0.16(80<100), 0.12(60<100), 0.34(170>=100)
        slots = _sample_slots(class_count=24, school_type="primary", eng_cost=3000.0, other_cost=500.0)
        tables = calc.build_school_norm_tables(slots, construction_mode="new", funding_mode="gov_direct")
        bd = tables["bidding_approval"]
        self.assertEqual(round(bd["totals"]["amount_sum"] - 3500.0, 2), 0.00)

        by_name = {it["name"]: it for it in bd["items"]}
        self.assertTrue(by_name["建筑工程（土建及装饰）"]["must_bid"])
        self.assertTrue(by_name["安装工程（机电及消防）"]["must_bid"])
        self.assertFalse(by_name["室外及红线内市政工程"]["must_bid"])  # 240 < 400
        self.assertTrue(by_name["重要设备采购"]["must_bid"])            # 210 >= 200
        self.assertFalse(by_name["重要材料采购"]["must_bid"])           # 150 < 200
        self.assertFalse(by_name["勘察"]["must_bid"])                   # 50 < 100
        self.assertTrue(by_name["设计"]["must_bid"])                    # 140 >= 100
        self.assertFalse(by_name["监理"]["must_bid"])                   # 80 < 100
        self.assertEqual(by_name["勘察"]["bidding_scope"], "不招标（未达法定阈值）")
        self.assertEqual(by_name["设计"]["bidding_method"], "公开招标")

    def test_funding_mode_gov_direct_vs_special_bond(self) -> None:
        slots = _sample_slots(class_count=48, school_type="complete")
        gov_tables = calc.build_school_norm_tables(slots, funding_mode="gov_direct")
        bond_tables = calc.build_school_norm_tables(slots, funding_mode="special_bond")

        self.assertEqual(gov_tables["risk_classification"]["rows_count"], 8)
        self.assertEqual(bond_tables["risk_classification"]["rows_count"], 9)
        self.assertIn("DSCR", bond_tables["risk_classification"]["html"])
        self.assertIn("财预〔2020〕94号", bond_tables["other_cost_fees"]["basis"])
        self.assertNotIn("财预〔2020〕94号", gov_tables["other_cost_fees"]["basis"])


if __name__ == "__main__":
    unittest.main()

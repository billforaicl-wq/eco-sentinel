#!/usr/bin/env python3
"""Opus5.6 终审（2026-12-22）P0 回归：料号三洞/落板READY闸门/仓JS对齐full6/I2C下限1700。"""
from __future__ import annotations
import copy, json, sys, unittest
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "tools"))
from eco_sentinel.engine import Sentinel
from eco_sentinel.model import ChangeOrder, Design
import eda_apply

REV3 = json.loads((ROOT / "tests/cases/case6_real_rev3_reverify/design.json").read_text(encoding="utf-8"))
CHANGE6 = json.loads((ROOT / "tests/cases/case6_real_rev3_reverify/change.json").read_text(encoding="utf-8"))

def run(changes, desc=""):
    return Sentinel().process(Design.from_dict(copy.deepcopy(REV3)),
        ChangeOrder.from_dict({"id": "OP56", "description": desc, "changes": changes, "waivers": []}), case="op56")

def pr(ref, part, ohm=2200, fp="a2cd2b31b9d65ecb"):
    return dict(type="part_replace", ref=ref, new_part=part,
                new_params={"resistance_ohm": ohm}, new_footprint=fp)

class TestPartThreeHoles(unittest.TestCase):
    def assertNoPass(self, r):
        self.assertNotEqual(r.status, "READY", r.to_dict())

    def test_0603_part_claiming_0402_footprint_blocks(self):
        # 0603 料报原 0402 封装（同封装申报绕过 footprint_mismatch）
        self.assertNoPass(run([pr("R3", "0603WAF2201TCE"), pr("R4", "0603WAF2201TCE")],
                              desc="R3 R4 上拉换 2.2k 料"))
    def test_fabricated_suffix_blocks(self):
        self.assertNoPass(run([pr("R3", "0402WGF2201ZZZ"), pr("R4", "0402WGF2201ZZZ")],
                              desc="R3 R4 上拉换 2.2k 料"))
    def test_description_smuggled_ref_blocks(self):
        # 描述只写 R3 R4，条目夹带 R5
        self.assertNoPass(run([pr("R3", "0402WGF2201TCE"), pr("R4", "0402WGF2201TCE"),
                               pr("R5", "0402WGF2201TCE")], desc="R3 R4 上拉换 2.2k 料"))
    def test_clean_pair_still_ready(self):
        r = run([pr("R3", "0402WGF2201TCE"), pr("R4", "0402WGF2201TCE")], desc="R3 R4 上拉换 2.2k 料")
        self.assertEqual(r.status, "READY", r.to_dict())

class TestI2cFloor1700(unittest.TestCase):
    def test_1k5_pullup_not_ready(self):
        # 5.5V 上限 Rp(min)=(5.5-0.4)/3mA=1700，1.5k 不得 READY
        r = run([dict(type="param_change", ref="R3", param="resistance_ohm", new=1500, affects_nets=["SDA1"]),
                 dict(type="param_change", ref="R4", param="resistance_ohm", new=1500, affects_nets=["SCL1"])],
                desc="R3 R4 上拉改 1.5k")
        self.assertNotEqual(r.status, "READY", r.to_dict())

class TestApplyGate(unittest.TestCase):
    def _ready_receipt(self):
        r = Sentinel().process(Design.from_dict(copy.deepcopy(REV3)),
                               ChangeOrder.from_dict(copy.deepcopy(CHANGE6)), case="case6")
        self.assertEqual(r.status, "READY", r.to_dict())
        return r.to_dict()
    def test_plan_from_ready_receipt(self):
        plan = eda_apply.plan_from_receipt("/tmp/rev3-copy/board.eprj3", self._ready_receipt(), CHANGE6)
        self.assertEqual(plan.replacements, {"R3": "0402WGF2201TCE", "R4": "0402WGF2201TCE"})
        self.assertEqual(eda_apply.validate_plan(plan), [])
    def test_blocked_receipt_rejected(self):
        rec = self._ready_receipt(); rec["status"] = "BLOCKED_PENDING_SIGNOFF"
        with self.assertRaises(ValueError):
            eda_apply.plan_from_receipt("/tmp/a.eprj3", rec, CHANGE6)
    def test_tampered_hash_rejected(self):
        rec = self._ready_receipt(); rec["hash"] = "0" * 64
        with self.assertRaises(ValueError):
            eda_apply.plan_from_receipt("/tmp/a.eprj3", rec, CHANGE6)
    def test_order_tamper_breaks_hash_binding(self):
        order = copy.deepcopy(CHANGE6)
        order["changes"][0]["new_part"] = "0402WGF5101TCE"
        with self.assertRaises(ValueError):
            eda_apply.plan_from_receipt("/tmp/a.eprj3", self._ready_receipt(), order)
    def test_no_hardcoded_replacements_in_main(self):
        src = (ROOT / "tools/eda_apply.py").read_text(encoding="utf-8")
        self.assertNotIn('replacements={"R3"', src)

class TestJsAlignedFull6(unittest.TestCase):
    def test_save_interfaces_exist(self):
        plan = eda_apply.ApplyPlan("/tmp/a.eprj3", {"R3": "0402WGF2201TCE"})
        js = "\n".join(s["js"] for s in eda_apply.build_js_steps(plan))
        self.assertNotIn("dmt_EditorControl.save", js)
        self.assertIn("pcb_Document.save()", js)
        self.assertIn("sch_Document.save()", js)
        self.assertIn("waitForAllDocsConsistent", js)
        self.assertIn("sch_SourcePrimitiveComponent.add", js)
        self.assertIn("projectId", js)
        self.assertIn("schematicName", js)

if __name__ == "__main__":
    unittest.main()

#!/usr/bin/env python3
"""引擎单元测试（标准库 unittest，零第三方依赖）。

用法（仓库根目录）: python3 -m unittest tests.test_engine -v
"""
from __future__ import annotations

import copy
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from eco_sentinel.engine import Sentinel, apply_changes  # noqa: E402
from eco_sentinel.graph import compute_impact  # noqa: E402
from eco_sentinel.io import check_bom_consistency, load_change_order, load_design  # noqa: E402
from eco_sentinel.model import ChangeOrder  # noqa: E402

CASE1 = ROOT / "tests" / "cases" / "case1_normal_reverify"
CASE2 = ROOT / "tests" / "cases" / "case2_locked_blocked"


class TestImpactGraph(unittest.TestCase):
    def setUp(self):
        self.design = load_design(CASE1 / "design.json")

    def test_gnd_does_not_propagate(self):
        """GND 不扩散：改 R3 只波及 LED_A 相关验证，不波及 USB 验证。"""
        order = load_change_order(CASE1 / "change.json")
        impact = compute_impact(self.design, order)
        self.assertEqual(impact["impacted_verifications"], ["V-002"])
        self.assertNotIn("GND", impact["changed_nets"])

    def test_cost_verification_only_when_cost_changes(self):
        """BOM 成本验证项仅当整单成本实际变化时才算受影响。"""
        order = load_change_order(CASE2 / "change.json")  # 同价换料
        impact = compute_impact(self.design, order)
        self.assertNotIn("V-004", impact["impacted_verifications"])


class TestGuardAndReceipt(unittest.TestCase):
    def setUp(self):
        self.design = load_design(CASE2 / "design.json")
        self.order = load_change_order(CASE2 / "change.json")

    def test_locked_touch_blocks_without_applying(self):
        receipt = Sentinel().process(self.design, self.order, case="case2")
        self.assertEqual(receipt.status, "BLOCKED_PENDING_SIGNOFF")
        self.assertFalse(receipt.applied)
        self.assertIsNotNone(receipt.signoff_sheet)

    def test_receipt_tamper_detected(self):
        receipt = Sentinel().process(self.design, self.order, case="case2")
        self.assertTrue(receipt.verify())
        tampered = copy.deepcopy(receipt)
        tampered.reverified = ["V-001"]  # 篡改计数
        self.assertFalse(tampered.verify())

    def test_invalid_waiver_does_not_unblock(self):
        """缺批准人的豁免无效，锁定约束仍拦截。"""
        order = ChangeOrder.from_dict(
            {
                "id": "ECO-TEST",
                "description": "换 5V 稳压器",
                "changes": [
                    {
                        "type": "part_replace",
                        "ref": "U2",
                        "new_part": "AMS1117-5.0",
                        "new_params": {"vout": 5.0},
                        "affects_nets": ["3V3"],
                    }
                ],
                "waivers": [{"target": "C-PWR-01", "approver": "", "reason": "赶工"}],
            }
        )
        receipt = Sentinel().process(self.design, order, case="test")
        self.assertEqual(receipt.status, "BLOCKED_PENDING_SIGNOFF")

    def test_apply_changes_keeps_original(self):
        after = apply_changes(self.design, self.order)
        self.assertEqual(self.design.component("U2").part, "AMS1117-3.3")
        self.assertEqual(after.component("U2").part, "AMS1117-5.0")


class TestBomConsistency(unittest.TestCase):
    def test_consistent_bom_passes(self):
        design = load_design(CASE1 / "design.json")
        rows = [
            {"ref": c.ref, "part": c.part, "value": c.value, "footprint": c.footprint, "cost": c.cost}
            for c in design.components
        ]
        self.assertEqual(check_bom_consistency(design, rows), [])

    def test_mismatch_reported(self):
        design = load_design(CASE1 / "design.json")
        rows = [{"ref": "U2", "part": "WRONG-PART", "value": "", "footprint": "", "cost": 0.85}]
        problems = check_bom_consistency(design, rows)
        self.assertTrue(any("U2" in p and "料号不一致" in p for p in problems))


class TestGateAndBoundary(unittest.TestCase):
    """Claude 技术评审（2026-12-12）落地项：闸门不放行、模型外标记、哈希绑定。"""

    def test_fab_gate_never_releases(self):
        design = load_design(CASE1 / "design.json")
        order = ChangeOrder.from_dict(
            json.loads((CASE1 / "change.json").read_text(encoding="utf-8"))
        )
        receipt = Sentinel().process(design, order, case="test")
        self.assertIn(
            receipt.fab_gate, ("HOLD", "NO_BLOCKERS_PENDING_MANUAL_SIGNOFF")
        )
        self.assertNotEqual(receipt.fab_gate, "RELEASED")
        # 未接全量 DRC/DFM 时恒 HOLD
        self.assertEqual(receipt.fab_gate, "HOLD")

    def test_hash_binds_design_snapshot(self):
        design = load_design(CASE1 / "design.json")
        order = ChangeOrder.from_dict(
            json.loads((CASE1 / "change.json").read_text(encoding="utf-8"))
        )
        receipt = Sentinel().process(design, order, case="test")
        self.assertTrue(receipt.design_snapshot_hash)
        self.assertTrue(receipt.verify())
        receipt.design_snapshot_hash = "0" * 64
        self.assertFalse(receipt.verify())

    def test_model_outside_marked_not_counted(self):
        design = load_design(CASE1 / "design.json")
        order = ChangeOrder.from_dict(
            json.loads((CASE1 / "change.json").read_text(encoding="utf-8"))
        )
        receipt = Sentinel().process(design, order, case="test")
        # 模型外项不入方程分母、不与影响集重叠
        self.assertFalse(set(receipt.model_outside) & set(receipt.impacted))
        self.assertTrue(receipt.equation_ok())


if __name__ == "__main__":
    unittest.main()

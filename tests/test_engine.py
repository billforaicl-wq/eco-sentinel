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


class TestFailClosed(unittest.TestCase):
    """2026-12-16 Claude 复盘 P0 修复回归：误放行一律失败关闭。"""

    def setUp(self):
        self.design = load_design(CASE1 / "design.json")

    def _run(self, order_d, design=None):
        return Sentinel().process(design or self.design, ChangeOrder.from_dict(order_d), case="fc")

    def test_part_replace_without_critical_params_blocked(self):
        """换 5V 料不申报 vout：旧 3.3V 不得沿用判定，锁门待签核且不执行。"""
        r = self._run({"id": "FC-1", "description": "U2 缺货换同封装 AMS1117-5.0",
                       "changes": [{"type": "part_replace", "ref": "U2",
                                    "new_part": "AMS1117-5.0", "affects_nets": ["3V3"]}]})
        self.assertEqual(r.status, "BLOCKED_PENDING_SIGNOFF")
        self.assertFalse(r.applied)

    def test_led_current_uses_after_design_rail(self):
        """豁免电压锁改 5V 后 LED 复验按 5V 算：12mA 超限不得报合格。"""
        r = self._run({"id": "FC-2", "description": "U2 换成 AMS1117-5.0，R3 由 330Ω 改为 250Ω",
                       "changes": [
                           {"type": "part_replace", "ref": "U2", "new_part": "AMS1117-5.0",
                            "new_params": {"vout": 5.0}, "new_footprint": "SOT-223"},
                           {"type": "param_change", "ref": "R3", "field": "resistance_ohm",
                            "old": 330, "new": 250, "affects_nets": ["LED_A"]}],
                       "waivers": [{"target": "C-PWR-01", "approver": "Bill", "reason": "测试"}]})
        self.assertIn("V-002", r.pending_signoff)
        self.assertIn("12.00mA", r.reverify_details["V-002"])

    def test_hash_binds_critical_content(self):
        """篡改读数/路径/豁免/模型记录/签核单，verify 必须失败；改单改哈希。"""
        order = load_change_order(CASE1 / "change.json")
        r = Sentinel().process(self.design, order, case="fc")
        self.assertTrue(r.verify())
        for mutate in (
            lambda x: x.reverify_details.update({"V-002": "伪造读数"}),
            lambda x: x.impact_paths.update({"V-002": ["伪造路径"]}),
            lambda x: x.waivers_used.append({"target": "C-PWR-01", "approver": "李四", "reason": "x"}),
            lambda x: x.model_entry.update({"predicted": "power_change"}),
            lambda x: setattr(x, "signoff_sheet", {"status": "APPROVED"}),
        ):
            x = copy.deepcopy(r); mutate(x)
            self.assertFalse(x.verify())
        r900 = self._run({"id": "ECO-2026-001", "description": order.description,
                          "changes": [{"type": "param_change", "ref": "R3",
                                       "field": "resistance_ohm", "old": 330, "new": 900,
                                       "affects_nets": ["LED_A"]}]})
        self.assertNotEqual(r.hash, r900.hash)

    def test_empty_and_typo_orders_rejected(self):
        r = self._run({"id": "FC-4a", "description": "空", "changes": []})
        self.assertEqual(r.status, "BLOCKED_PENDING_SIGNOFF")
        self.assertFalse(r.applied)
        r = self._run({"id": "FC-4b", "description": "参数名写错",
                       "changes": [{"type": "param_change", "ref": "R3",
                                    "field": "resistnce_ohm", "old": 330, "new": 470,
                                    "affects_nets": ["LED_A"]}]})
        self.assertEqual(r.status, "BLOCKED_PENDING_SIGNOFF")
        self.assertFalse(r.applied)

    def test_unknown_locked_rule_type_blocks(self):
        """锁定规则类型写错：锁不得失效，改版不执行。"""
        design = copy.deepcopy(self.design)
        for con in design.constraints:
            if con.id == "C-PWR-01":
                con.rule["type"] = "param_equal"  # 少一个 s
        r = self._run({"id": "FC-5", "description": "改 5V",
                       "changes": [{"type": "part_replace", "ref": "U2",
                                    "new_part": "AMS1117-5.0", "new_params": {"vout": 5.0}}]},
                      design=design)
        self.assertEqual(r.status, "BLOCKED_PENDING_SIGNOFF")
        self.assertFalse(r.applied)


if __name__ == "__main__":
    unittest.main()


class TestTieringSpatialFootprint(unittest.TestCase):
    """2026-12-16 复盘 P0：电源/时钟分级特判 + 空间邻近边 + 封装锁门。"""

    def setUp(self):
        self.design = load_design(CASE1 / "design.json")

    def test_net_class(self):
        from eco_sentinel.graph import net_class
        self.assertEqual(net_class("3V3"), "power")
        self.assertEqual(net_class("VBUS"), "power")
        self.assertEqual(net_class("OSC_IN"), "clock")
        self.assertEqual(net_class("SDA1"), "signal")
        self.assertEqual(net_class("GND"), "ground")

    def test_affects_nets_only_expand(self):
        """AI 少报影响面：声明 LED_A 也挡不住图谱推导的波及。"""
        order = ChangeOrder.from_dict({"id": "T-1", "description": "换稳压器",
            "changes": [{"type": "part_replace", "ref": "U2", "new_part": "AMS1117-5.0",
                         "new_params": {"vout": 5.0}, "affects_nets": ["LED_A"]}]})
        impact = compute_impact(self.design, order)
        self.assertIn("3V3", impact["changed_nets"])
        self.assertIn("V-001", impact["impacted_verifications"])

    def test_power_tier2_reaches_downstream(self):
        """轨压真变：二跳波及 MCU 接口结论；等效替代不连坐。"""
        order = ChangeOrder.from_dict({"id": "T-2", "description": "改 5V",
            "changes": [{"type": "part_replace", "ref": "U2", "new_part": "AMS1117-5.0",
                         "new_params": {"vout": 5.0}, "affects_nets": ["3V3"]}]})
        self.assertIn("V-003", compute_impact(self.design, order)["impacted_verifications"])
        order2 = ChangeOrder.from_dict({"id": "T-3", "description": "等效替代",
            "changes": [{"type": "part_replace", "ref": "U2", "new_part": "TLV1117-3.3",
                         "new_params": {"vout": 3.3, "pin_compatible": True},
                         "affects_nets": ["3V3"]}]})
        self.assertNotIn("V-003", compute_impact(self.design, order2)["impacted_verifications"])

    def test_pullup_resistor_does_not_touch_rail(self):
        """上拉电阻改阻值不算改电源轨，防误报爆炸。"""
        order = ChangeOrder.from_dict({"id": "T-4", "description": "R3 改阻值",
            "changes": [{"type": "param_change", "ref": "R3", "field": "resistance_ohm",
                         "old": 330, "new": 470, "affects_nets": ["LED_A"]}]})
        impact = compute_impact(self.design, order)
        self.assertNotIn("3V3", impact["changed_nets"])
        self.assertEqual(impact["impacted_verifications"], ["V-002"])

    def test_spatial_neighbor_edge(self):
        design = copy.deepcopy(self.design)
        design.component("R3").position = {"x_mm": 10, "y_mm": 10, "layer": "top", "w_mm": 1, "h_mm": 0.5}
        design.component("J1").position = {"x_mm": 11.5, "y_mm": 10, "layer": "top", "w_mm": 9, "h_mm": 7}
        design.component("U2").position = {"x_mm": 40, "y_mm": 40, "layer": "top", "w_mm": 6, "h_mm": 3}
        order = ChangeOrder.from_dict({"id": "T-5", "description": "R3 挪位",
            "changes": [{"type": "param_change", "ref": "R3", "field": "resistance_ohm",
                         "old": 330, "new": 470, "affects_nets": ["LED_A"],
                         "new_position": {"x_mm": 10.5, "y_mm": 10, "layer": "top", "w_mm": 1, "h_mm": 0.5}}]})
        impact = compute_impact(design, order)
        self.assertIn("J1", impact["spatial_neighbors"])
        self.assertIn("V-003", impact["impacted_verifications"])

    def test_footprint_mismatch_locks(self):
        order = ChangeOrder.from_dict({"id": "T-6", "description": "U2 同值换封装",
            "changes": [{"type": "part_replace", "ref": "U2", "new_part": "AMS1117-3.3",
                         "new_params": {"vout": 3.3}, "new_footprint": "SOT-89",
                         "affects_nets": ["3V3"]}]})
        r = Sentinel().process(self.design, order, case="t6")
        self.assertEqual(r.status, "BLOCKED_PENDING_SIGNOFF")
        self.assertFalse(r.applied)
        blocked = [b["constraint_id"] for b in r.signoff_sheet["blocked_by"]]
        self.assertIn("C-FOOTPRINT-U2", blocked)

    def test_keepout_violation_locks(self):
        design = copy.deepcopy(self.design)
        design.component("J1").position = {"x_mm": 0, "y_mm": 0, "layer": "top", "w_mm": 9, "h_mm": 7}
        design.component("R3").position = {"x_mm": 20, "y_mm": 0, "layer": "top", "w_mm": 1, "h_mm": 0.5}
        from eco_sentinel.model import Constraint
        design.constraints.append(Constraint(
            id="C-KEEPOUT-J1", description="J1 连接器禁布区", level="locked",
            rule={"type": "keepout", "ref": "J1", "radius_mm": 3.0}, evidence="结构定版"))
        order = ChangeOrder.from_dict({"id": "T-7", "description": "R3 挪到连接器旁",
            "changes": [{"type": "param_change", "ref": "R3", "field": "resistance_ohm",
                         "old": 330, "new": 330, "affects_nets": ["LED_A"],
                         "new_position": {"x_mm": 6, "y_mm": 0, "layer": "top", "w_mm": 1, "h_mm": 0.5}}]})
        r = Sentinel().process(design, order, case="t7")
        self.assertEqual(r.status, "BLOCKED_PENDING_SIGNOFF")
        self.assertFalse(r.applied)

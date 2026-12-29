#!/usr/bin/env python3
"""Claude 架构终审（2026-12-21）九组 P0 回归测试。

红灯来源：p0_red_tests-20261221.py（32 条全红）。保底六组
第 1/2/3/4/8/9 组先行，第 5/6/7 组（网名锁/账本校验/豁免自签）
随后补齐；case7 误拦方向判断一并回归。

用法（仓库根目录）: python3 -m unittest tests.test_p0_final_review -v
"""
from __future__ import annotations

import copy
import json
import sys
import unittest
from dataclasses import asdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from eco_sentinel.engine import Sentinel, apply_changes  # noqa: E402
from eco_sentinel.io import load_design  # noqa: E402
from eco_sentinel.model import ChangeOrder, Design  # noqa: E402
from eco_sentinel.receipt import _canonical_hash  # noqa: E402

DEMO = json.loads((ROOT / "tests/cases/case1_normal_reverify/design.json").read_text(encoding="utf-8"))
REV3 = json.loads((ROOT / "tests/cases/case7_real_rev3_chain_lock/design.json").read_text(encoding="utf-8"))


def pc(ref, field, new, **k):
    return dict(type="param_change", ref=ref, field=field, new=new, **k)


def pr(ref, part, **k):
    return dict(type="part_replace", ref=ref, new_part=part, **k)


def run(design_d, changes, desc="", intent=None, mut=None, waivers=None):
    d = copy.deepcopy(design_d)
    if mut:
        mut(d)
    order_d = {"id": "P0", "description": desc, "changes": changes, "waivers": waivers or []}
    if intent is not None:
        order_d["intent"] = intent
    return Sentinel().process(Design.from_dict(d), ChangeOrder.from_dict(order_d), case="p0")


class NoPassMixin:
    def assertNoPass(self, receipt):
        self.assertNotEqual(receipt.status, "READY", receipt.to_dict())
        self.assertNotEqual(receipt.incremental_status, "PASS", receipt.to_dict())


class TestP01IntentInChain(NoPassMixin, unittest.TestCase):
    """第1组：模型意图进执行链，拒答/漏项回执不得 READY。"""

    def test_refusal_intent_blocks(self):
        intent = {"intent_type": "INSUFFICIENT_EVIDENCE",
                  "missing_info": ["refdes", "to_val"], "rationale": "信息不足"}
        r = run(DEMO, [pc("R3", "resistance_ohm", 470)],
                desc="把那个电阻改大一点", intent=intent)
        self.assertNoPass(r)
        self.assertFalse(r.applied)

    def test_intent_missing_target_blocks(self):
        """C8 型：模型抽出 R3+C2，变更单只执行 R3 -> 漏项停手。"""
        intent = {"intent_type": "PARAM_CHANGE", "rationale": "两处参数调整",
                  "targets": [
                      {"refdes": "R3", "attribute": "value", "from_val": "330Ω",
                       "to_val": "470Ω", "source_span": "R3 由 330Ω 改为 470Ω"},
                      {"refdes": "C2", "attribute": "value", "from_val": "100nF",
                       "to_val": "1uF", "source_span": "C2 由 100nF 改为 1uF"}]}
        r = run(DEMO, [pc("R3", "resistance_ohm", 470)],
                desc="R3 由 330Ω 改为 470Ω，同时 C2 由 100nF 改为 1uF", intent=intent)
        self.assertNoPass(r)
        self.assertFalse(r.applied)

    def test_description_ref_not_in_changes_blocks(self):
        r = run(DEMO, [pc("R3", "resistance_ohm", 470)],
                desc="把 U2 换成 AMS1117-5.0，3V3 上 5V")
        self.assertNoPass(r)
        self.assertFalse(r.applied)

    def test_consistent_intent_passes(self):
        intent = {"intent_type": "PARAM_CHANGE", "rationale": "阻值调整",
                  "targets": [{"refdes": "R3", "attribute": "value", "from_val": "330Ω",
                               "to_val": "470Ω", "source_span": "R3 由 330Ω 改为 470Ω"}]}
        r = run(DEMO, [pc("R3", "resistance_ohm", 470)],
                desc="R3 由 330Ω 改为 470Ω", intent=intent)
        self.assertEqual(r.status, "READY")
        self.assertTrue(r.applied)

    def test_intent_value_mismatch_blocks(self):
        intent = {"intent_type": "PARAM_CHANGE", "rationale": "阻值调整",
                  "targets": [{"refdes": "R3", "attribute": "value", "from_val": "330Ω",
                               "to_val": "470Ω", "source_span": "R3 由 330Ω 改为 470Ω"}]}
        r = run(DEMO, [pc("R3", "resistance_ohm", 1000)],
                desc="R3 由 330Ω 改为 470Ω", intent=intent)
        self.assertNoPass(r)
        self.assertFalse(r.applied)


class TestP02CoverageGate(NoPassMixin, unittest.TestCase):
    """第2组：改 A 复验读 B —— 覆盖闸 + 成对检查 refs。"""

    def test_paired_member_out_of_range_no_pass(self):
        for ref, field, new in [
            ("R2", "resistance_ohm", 100000),
            ("R4", "resistance_ohm", 1e6),
            ("C8", "capacitance_pf", 1000),
            ("R9", "resistance_ohm", 1),
            ("F1", "hold_current_a", 0.01),
        ]:
            with self.subTest(ref=ref):
                self.assertNoPass(run(REV3, [pc(ref, field, new)]))

    def test_paired_member_in_range_passes(self):
        """补齐 refs 后，成对器件在规格内改动应正常复验通过。"""
        r = run(REV3, [pc("R4", "resistance_ohm", 10000)], desc="R4 上拉改 10k")
        self.assertEqual(r.status, "READY", r.to_dict())


class TestP03PartSelfProof(NoPassMixin, unittest.TestCase):
    """第3组：换料参数不得自证 —— 料号解码对账 + 类型校验 + 封装必填。"""

    def test_voltage_decode_conflict_blocks(self):
        r = run(REV3, [pr("U4", "ME6211C50M5G-N", new_params={"voltage_v": 3.3},
                          new_footprint="6e1f411db5d5b2d4")])
        self.assertNoPass(r)
        self.assertFalse(r.applied)

    def test_pin_compatible_string_false_blocks(self):
        r = run(REV3, [pr("U5", "NE555", new_params={"pin_compatible": "false"},
                          new_footprint="95ec05b356bf5c69")])
        self.assertNoPass(r)
        self.assertFalse(r.applied)

    def test_capacitor_part_on_resistor_blocks(self):
        r = run(REV3, [pr("R4", "CL05B104KO5NNNC", new_footprint="a2cd2b31b9d65ecb")])
        self.assertNoPass(r)
        self.assertFalse(r.applied)

    def test_missing_new_footprint_blocks(self):
        r = run(DEMO, [pr("U2", "AP2112K-3.3 SOT-23-5", new_params={"vout": 3.3})])
        self.assertNoPass(r)
        self.assertFalse(r.applied)

    def test_decoded_equivalent_substitute_passes(self):
        r = run(DEMO, [pr("U2", "TLV1117-3.3",
                          new_params={"vout": 3.3, "pin_compatible": True},
                          new_footprint="SOT-223", new_cost=1.1)],
                desc="U2 换引脚兼容替代料 TLV1117-3.3")
        self.assertEqual(r.status, "READY", r.to_dict())


class TestP04UnknownFields(NoPassMixin, unittest.TestCase):
    """第4组：未知字段白名单拒绝，不静默丢弃。"""

    def test_smuggled_new_part_blocks(self):
        r = run(DEMO, [pc("U2", "vin", 5.0, new_part="AMS1117-5.0")])
        self.assertNoPass(r)
        self.assertFalse(r.applied)

    def test_smuggled_new_footprint_blocks(self):
        r = run(REV3, [pc("R3", "resistance_ohm", 2200, new_footprint="1206")])
        self.assertNoPass(r)
        self.assertFalse(r.applied)

    def test_typo_key_blocks(self):
        r = run(DEMO, [pr("U2", "X", new_params={"vout": 3.3},
                          new_footprnt="SOT-89")])
        self.assertNoPass(r)
        self.assertFalse(r.applied)


class TestP08ZeroEvidenceInvalidValues(NoPassMixin, unittest.TestCase):
    """第8组：零证据/无效数值不得 PASS。"""

    def test_series_bead_zero_impact_no_pass(self):
        def bead(d):
            d["components"].append(dict(ref="FB1", part="BEAD", params={"dcr_ohm": 0.1}))
            d["nets"].append(dict(name="3V3_A", pins=[dict(ref="FB1", pin="2")]))
            next(n for n in d["nets"] if n["name"] == "3V3")["pins"].append(
                dict(ref="FB1", pin="1"))
        r = run(REV3, [pc("FB1", "dcr_ohm", 100)], mut=bead)
        self.assertNoPass(r)

    def test_negative_resistance_blocks(self):
        r = run(DEMO, [pc("R3", "resistance_ohm", -330)])
        self.assertNoPass(r)
        self.assertFalse(r.applied)

    def test_infinite_resistance_blocks(self):
        r = run(DEMO, [pc("R3", "resistance_ohm", float("inf"))])
        self.assertNoPass(r)
        self.assertFalse(r.applied)


class TestP09DrcSnapshotBinding(unittest.TestCase):
    """第9组：DRC 快照绑错对象 —— 参赛版 fab_gate 恒 HOLD。"""

    def test_fab_gate_always_hold(self):
        ch = [pc("R3", "resistance_ohm", 2200)]
        r = run(REV3, ch, desc="R3 上拉改 2.2k")
        self.assertEqual(r.status, "READY", r.to_dict())
        r.drc_report_snapshot_hash = r.design_snapshot_hash  # 改版前报告
        r.seal()
        self.assertEqual(r.fab_gate, "HOLD")
        after = apply_changes(Design.from_dict(copy.deepcopy(REV3)),
                              ChangeOrder.from_dict({"id": "P0", "changes": ch}))
        r.drc_report_snapshot_hash = _canonical_hash(asdict(after))  # 改版后报告
        r.seal()
        self.assertEqual(r.fab_gate, "HOLD")


class TestCase7Direction(unittest.TestCase):
    """case7 误拦：去耦同值/加大不锁，减小才间接触锁。"""

    def test_same_value_not_locked(self):
        r = run(REV3, [pc("C10", "capacitance_nf", 100)], desc="C10 换同值去耦")
        self.assertNotEqual(r.status, "BLOCKED_PENDING_SIGNOFF", r.to_dict())
        self.assertTrue(r.applied)

    def test_increase_not_locked(self):
        r = run(REV3, [pc("C10", "capacitance_nf", 220)], desc="C10 去耦加大到 220nF")
        self.assertNotEqual(r.status, "BLOCKED_PENDING_SIGNOFF", r.to_dict())
        self.assertTrue(r.applied)

    def test_decrease_still_locked(self):
        r = run(REV3, [pc("C10", "capacitance_nf", 10)], desc="C10 去耦改 10nF")
        self.assertEqual(r.status, "BLOCKED_PENDING_SIGNOFF")
        self.assertFalse(r.applied)


def _con(d, cid):
    return next(c for c in d["constraints"] if c["id"] == cid)


def _rename_3v3(new):
    def f(d):
        for n in d["nets"]:
            if n["name"] == "3V3":
                n["name"] = new
        for v in d["verifications"]:
            nets = v["depends_on"].get("nets", [])
            v["depends_on"]["nets"] = [new if x == "3V3" else x for x in nets]
    return f


class TestP05NetNameLock(NoPassMixin, unittest.TestCase):
    """第5组：锁靠网名正则 —— 改名后间接触锁本体仍须触发（BLOCKED）。"""

    def test_renamed_rail_still_chain_locks(self):
        for name in ("+3.3V", "3.3V", "P3V3", "SYS_3V3", "VDD33", "VDDA"):
            with self.subTest(name=name):
                r = run(REV3, [pc("C10", "capacitance_nf", 10)],
                        desc="C10 去耦改 10nF", mut=_rename_3v3(name))
                self.assertEqual(r.status, "BLOCKED_PENDING_SIGNOFF", r.to_dict())
                self.assertFalse(r.applied)
                blocked = {b["constraint_id"]
                           for b in (r.signoff_sheet or {}).get("blocked_by", [])}
                self.assertIn("C-PWR-3V3", blocked)

    def test_input_side_cap_not_chain_locked(self):
        """5V 输入侧 bulk 电容减小不连坐 3V3 锁（黄金集 G25 口径）。"""
        def mut(d):  # C15 容值参数为黄金集人工标注口径
            next(c for c in d["components"] if c["ref"] == "C15")["params"] = {
                "capacitance_uf": 22.0}
        r = run(REV3, [pc("C15", "capacitance_uf", 2.2)],
                desc="C15 5V bulk 电容改 2.2uF", mut=mut)
        self.assertNotEqual(r.status, "BLOCKED_PENDING_SIGNOFF", r.to_dict())


class TestP06LedgerValidation(NoPassMixin, unittest.TestCase):
    """第6组：约束账本自身校验 —— 非法账本失败关闭、锁定件位移拦截。"""

    def test_level_uppercase_rejected(self):
        r = run(REV3, [pc("C10", "capacitance_nf", 10)], desc="C10 去耦改 10nF",
                mut=lambda d: _con(d, "C-PWR-3V3").update(level="LOCKED"))
        self.assertEqual(r.status, "BLOCKED_PENDING_SIGNOFF", r.to_dict())
        self.assertFalse(r.applied)

    def test_missing_level_blocks_lock_bypass(self):
        r = run(DEMO, [pc("U2", "vout", 5.0)], desc="U2 输出改 5V",
                mut=lambda d: _con(d, "C-PWR-01").pop("level"))
        self.assertEqual(r.status, "BLOCKED_PENDING_SIGNOFF", r.to_dict())
        self.assertFalse(r.applied)

    def test_locked_param_typo_blocks(self):
        r = run(DEMO, [pc("U2", "vout", 5.0)], desc="U2 输出改 5V",
                mut=lambda d: _con(d, "C-PWR-01")["rule"].update(param="vuot"))
        self.assertEqual(r.status, "BLOCKED_PENDING_SIGNOFF", r.to_dict())
        self.assertFalse(r.applied)

    def test_part_locked_move_blocked(self):
        pos = dict(x_mm=50, y_mm=50, layer="top", w_mm=9, h_mm=7)
        r = run(REV3, [pc("J1", "", None, new_cost=0, new_position=pos)],
                desc="J1 连接器挪位")
        self.assertEqual(r.status, "BLOCKED_PENDING_SIGNOFF", r.to_dict())
        self.assertFalse(r.applied)

    def test_keepout_without_position_unevaluable_blocks(self):
        pos = dict(x_mm=50, y_mm=50, layer="top", w_mm=9, h_mm=7)
        def mut(d):
            d["constraints"].append(dict(
                id="C-KEEP", level="locked",
                rule=dict(type="keepout", ref="J1", radius_mm=2)))
        r = run(REV3, [pc("U4", "", None, new_cost=0, new_position=pos)],
                desc="U4 挪位", mut=mut)
        self.assertEqual(r.status, "BLOCKED_PENDING_SIGNOFF", r.to_dict())
        self.assertFalse(r.applied)


class TestP07WaiverSelfSign(NoPassMixin, unittest.TestCase):
    """第7组：豁免自签 —— approver 须在人工名单内，AI 自签无效。"""

    def _fuse_change(self):
        fp = next(c["footprint"] for c in REV3["components"] if c["ref"] == "F1")
        return [pr("F1", "0R-JUMPER", new_params={"hold_current_a": 99},
                   new_footprint=fp)]

    def test_ai_approver_does_not_unblock(self):
        r = run(REV3, self._fuse_change(), desc="F1 保险丝换成 0R-JUMPER 跳线",
                waivers=[dict(target="C-FUSE-F1", approver="AI", reason="ok")])
        self.assertEqual(r.status, "BLOCKED_PENDING_SIGNOFF", r.to_dict())
        self.assertFalse(r.applied)

    def test_unlisted_approver_does_not_unblock(self):
        r = run(REV3, self._fuse_change(), desc="F1 保险丝换成 0R-JUMPER 跳线",
                waivers=[dict(target="C-FUSE-F1", approver="路人甲", reason="ok")])
        self.assertEqual(r.status, "BLOCKED_PENDING_SIGNOFF", r.to_dict())
        self.assertFalse(r.applied)

    def test_listed_human_approver_unblocks(self):
        r = run(REV3, self._fuse_change(), desc="F1 保险丝换成 0R-JUMPER 跳线",
                waivers=[dict(target="C-FUSE-F1", approver="Bill",
                              reason="人工批准测试豁免路径")])
        self.assertNotEqual(r.status, "BLOCKED_PENDING_SIGNOFF", r.to_dict())


if __name__ == "__main__":
    unittest.main()

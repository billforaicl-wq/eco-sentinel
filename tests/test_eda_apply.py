"""EDA 落板闭环对账逻辑测试（mock 导出数据，Mac 实跑另派）。"""
import copy
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
from eda_apply import (ApplyPlan, build_js_steps, drc_diff, reconcile_bom,
                       reconcile_netlist, summarize, validate_plan)

PLAN = ApplyPlan("/Users/bill/lceda-writeprobe/rev3-copy/prompt-badge-4layer.eprj3",
                 {"R3": "0402WGF2201TCE", "R4": "0402WGF2201TCE"})
BASE_BOM = [
    {"designator": "R3", "part": "0402WGF4701TCE", "value": "4.7k", "footprint": "R0402"},
    {"designator": "R4", "part": "0402WGF4701TCE", "value": "4.7k", "footprint": "R0402"},
    {"designator": "R5", "part": "0402WGF4701TCE", "value": "4.7k", "footprint": "R0402"},
    {"designator": "U6", "part": "QRCODE", "value": "", "footprint": "QR"},
]
BASE_NETS = {"SCL": ["U1.1", "R3.2"], "SDA": ["U1.2", "R4.2"], "GND": ["R3.1", "R4.1"]}


def after_bom():
    bom = copy.deepcopy(BASE_BOM)
    for row in bom:
        if row["designator"] in ("R3", "R4"):
            row["part"], row["value"] = "0402WGF2201TCE", "2.2k"
    return bom


class TestPlan(unittest.TestCase):
    def test_english_path_ok(self):
        self.assertEqual(validate_plan(PLAN), [])

    def test_chinese_or_space_path_rejected(self):
        for p in ("/Users/bill/桌面/rev3.eprj3", "/Users/bill/my proj/rev3.eprj3"):
            self.assertTrue(validate_plan(ApplyPlan(p, {"R3": "X"})))

    def test_empty_replacements_rejected(self):
        self.assertTrue(validate_plan(ApplyPlan("/tmp/a.eprj3", {})))


class TestReconcile(unittest.TestCase):
    def test_only_targets_change(self):
        rec = reconcile_bom(BASE_BOM, after_bom(), PLAN)
        self.assertTrue(rec["ok"], rec)
        self.assertEqual(rec["changed"], ["R3", "R4"])

    def test_u6_deleted_not_restored_fails_closed(self):
        bom = [r for r in after_bom() if r["designator"] != "U6"]
        rec = reconcile_bom(BASE_BOM, bom, PLAN)
        self.assertFalse(rec["ok"])
        self.assertTrue(any("U6" in p for p in rec["problems"]))

    def test_u6_missing_no_restored_exemption(self):
        # Opus5.6：restored 豁免已删，U6 真丢必须判失败
        bom = [r for r in after_bom() if r["designator"] != "U6"]
        self.assertFalse(reconcile_bom(BASE_BOM, bom, PLAN)["ok"])

    def test_non_target_tamper_detected(self):
        bom = after_bom()
        bom[2]["part"] = "0402WGF2201TCE"  # R5 被连坐
        self.assertFalse(reconcile_bom(BASE_BOM, bom, PLAN)["ok"])

    def test_part_not_applied_detected(self):
        self.assertFalse(reconcile_bom(BASE_BOM, copy.deepcopy(BASE_BOM), PLAN)["ok"])

    def test_netlist_unchanged(self):
        self.assertTrue(reconcile_netlist(BASE_NETS, copy.deepcopy(BASE_NETS))["ok"])
        bad = copy.deepcopy(BASE_NETS); bad["SCL"] = ["U1.1"]
        self.assertFalse(reconcile_netlist(BASE_NETS, bad)["ok"])


def report(violations, complete=True):
    return {"check_detailed_complete": complete, "violations": violations}


V_NETLIST = {"rule": "Netlist Error", "layer": "Top", "objects": [{"designator": "U6"}]}
V_CLEAR = {"rule": "Clearance", "layer": "Top",
           "objects": [{"designator": "R3", "pad": "1"}, {"designator": "R4", "pad": "1"}]}


class TestDrcDiff(unittest.TestCase):
    def test_no_new_violations_fab_hold(self):
        d = drc_diff(report([V_NETLIST]), report([V_NETLIST]))
        self.assertTrue(d["ok"]); self.assertEqual(d["new"], [])
        self.assertEqual(d["fab_gate"], "HOLD"); self.assertEqual(d["unchanged_count"], 1)

    def test_new_violation_multiset(self):
        d = drc_diff(report([V_NETLIST]), report([V_NETLIST, V_CLEAR, V_CLEAR]))
        self.assertEqual(len(d["new"]), 2)  # 多重集合：两条同键都算新增

    def test_incomplete_check_detailed_fails(self):
        d = drc_diff(report([], complete=False), report([]))
        self.assertFalse(d["ok"]); self.assertEqual(d["fab_gate"], "HOLD")

    def test_coordinate_not_in_identity(self):
        v1 = dict(V_CLEAR, x=1.0, y=2.0); v2 = dict(V_CLEAR, x=9.9, y=9.9)
        d = drc_diff(report([v1]), report([v2]))
        self.assertEqual(d["new"], [])


class TestStepsAndSummary(unittest.TestCase):
    def test_step_order(self):
        names = [s["step"] for s in build_js_steps(PLAN)]
        self.assertEqual(names, ["baseline_export", "backup_pcb_only", "replace_parts",
                                 "sch_add_pcb_only", "import_changes",
                                 "modify_restore_pose", "save",
                                 "reopen_verify_export"])

    def test_u6_restore_via_schematic_add_not_pcb_create(self):
        steps = {s["step"]: s["js"] for s in build_js_steps(PLAN)}
        add = steps["sch_add_pcb_only"]
        self.assertIn("sch_SourcePrimitiveComponent.add", add)
        self.assertIn("libraryUuid", add)
        # 已验证写法：系统库 libraryUuid + name=料号名；未实测的
        # lib_Device.search / sch_SourcePrimitiveComponent.getAll 禁用
        # （2026-12-26 验收两次卡 getAll is not a function）。
        self.assertIn("getSystemLibraryUuid", add)
        self.assertIn("嘉立创二维码5x5", add)
        all_js = "".join(steps.values())
        self.assertNotIn("lib_Device.search", all_js)
        self.assertNotIn("sch_SourcePrimitiveComponent.getAll", all_js)
        self.assertIn("sch_PrimitiveComponent.getAll", steps["replace_parts"])
        self.assertIn("parentProjectUuid", steps["replace_parts"])
        self.assertNotIn("pcb_PrimitiveComponent.create", "".join(steps.values()))
        self.assertIn("pcb_PrimitiveComponent.modify", steps["modify_restore_pose"])
        self.assertIn("BACKUP", steps["modify_restore_pose"])

    def test_summary_hold_even_when_ok(self):
        s = summarize(PLAN, reconcile_bom(BASE_BOM, after_bom(), PLAN),
                      reconcile_netlist(BASE_NETS, BASE_NETS),
                      drc_diff(report([V_NETLIST]), report([V_NETLIST])))
        self.assertTrue(s["applied"]); self.assertEqual(s["fab_gate"], "HOLD")


if __name__ == "__main__":
    unittest.main()

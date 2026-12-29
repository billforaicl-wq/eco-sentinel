"""零差异对账与落板闸门的攻击回归（2026-12-29 复审红灯，对 69f7339 先红）。"""
import copy, gzip, json, subprocess, sys, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "tools"))
import eda_apply, eda_gate
from eco_sentinel.receipt import _canonical_hash, hash_of_saved
from tests import test_arch_round3 as base
from tests.test_arch_round3 import DESIGN, c10, forge, r34

EVID = ROOT / "docs/evidence/acceptance-20261228"
PLAN = {"R3": "0402WGF2201TCE", "R4": "0402WGF2201TCE"}


def export(name):
    return json.loads(gzip.decompress((EVID / f"{name}.json.gz").read_bytes()).decode("utf-8"))["value"]


def edit(exp, ref, pin=None, net=None, **props):
    """在真机导出上改一根线或一个属性。"""
    exp = copy.deepcopy(exp); n = json.loads(exp["netlist"])
    c = next(c for c in n["components"].values() if c["props"]["Designator"] == ref)
    if pin:
        next(p for p in c["pinInfoMap"].values() if p["number"] == pin)["net"] = net
    c["props"].update(props)
    exp["netlist"] = json.dumps(n, ensure_ascii=False)
    return exp


class ZeroDiffOnRealBoard(unittest.TestCase):
    def test_published_exports_recompute(self):
        p = subprocess.run([sys.executable, str(ROOT / "tools/eda_gate.py"), str(EVID)],
                           capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        for run in ("run1", "run2"):
            b, a = export(f"{run}-before"), export(f"{run}-after")
            self.assertEqual(eda_gate.live_binding_diff(DESIGN, b), [])
            rec = eda_gate.reconcile_exports(b, a, PLAN)
            self.assertEqual((rec["ok"], rec["pins"], rec["pins_rewired"], rec["changed"]),
                             (True, [717, 717], 0, ["R3", "R4"]), rec["problems"])

    def test_one_moved_wire_or_part_field_fails(self):
        b, a = export("run1-before"), export("run1-after")
        for bad in (edit(a, "R3", "1", "GND"), edit(a, "U5", "1", ""), edit(a, "C10", Footprint="0603"),
                    edit(a, "R3", Footprint="0603"), {**a, "netlist": ""}):
            self.assertFalse(eda_gate.reconcile_exports(b, bad, PLAN)["ok"])
        self.assertTrue(eda_gate.live_binding_diff(DESIGN, edit(b, "R3", "1", "GND")))
        self.assertTrue(eda_gate.live_binding_diff(DESIGN, {**b, "netlist": ""}))


class Gate(base.Executor):
    """沿用上一轮的执行器桩，只加新攻击（上一轮的用例不重复跑）。"""
    test_end_to_end_then_second_apply_refused = test_needs_human_confirmation = None
    test_forged_receipt_and_fake_project_refused = test_any_unclear_failure_stops = None

    def test_rewired_board_stops(self):
        for fault, words in (("rewired", "接线变了"), ("rewired_before", "还没有写入任何改动"),
                             ("no_netlist", "还没有写入任何改动")):
            with self.subTest(fault):
                self.setUp()
                code, out, rc = self.go(fault=fault)
                self.assertEqual(code, 1, out); self.assertIn(words, out); self.assertFalse(rc.get("eda_applied"))

    def test_any_forged_field_is_caught(self):
        for field, value in (("reverify_details", {"V-I2C1": "已在台架实测通过"}), ("model_outside", []),
                             ("retained", ["V-OSC"]), ("impact_paths", {}), ("fab_gate_reasons", []), ("warnings", ["x"])):
            r = r34(); rc = copy.deepcopy(r["receipt"]); rc[field] = value; rc["hash"] = hash_of_saved(rc)
            with self.subTest(field), self.assertRaisesRegex(ValueError, "现场重算"):
                eda_apply.plan_from_receipt("/tmp/a.eprj3", rc, r["order"], design=DESIGN)

    def test_model_source_and_signer_are_written_down(self):
        r = r34(); rc = copy.deepcopy(r["receipt"])
        rc["model_entry"]["mode"] = "LIVE"; rc["model_output_hash"] = _canonical_hash(rc["model_entry"])
        rc["hash"] = hash_of_saved(rc); self.write(r, rc)
        code, out, done = self.go()
        self.assertEqual(code, 0, out)
        self.assertIn("回执自报", done["model_source"]); self.assertIn("--confirm", done["confirmation_source"])
        self.assertEqual(done["ledger"]["locked"], ["C-PWR-3V3", "C-IF-J1", "C-FUSE-F1"])
        self.assertIn("baseline_export.log", done["log_sha256"])
        self.assertIn("C-PWR-3V3", out); self.assertIn("没有复算的旧结论 7 条", out)

    def test_old_entry_closed(self):
        r = c10(); self.write(r, forge(r))
        p = subprocess.run([sys.executable, str(ROOT / "tools/eda_apply.py"), "/tmp/a.eprj3", str(self.tmp / "receipt.json"),
                            str(self.tmp / "change.json")], capture_output=True, text=True, encoding="utf-8")
        self.assertNotEqual(p.returncode, 0); self.assertNotIn("===", p.stdout)

    def test_two_exports_alone_do_not_prove_a_run(self):
        d = self.tmp / "hand"; d.mkdir()
        for f, e in (("baseline_export", "run1-before"), ("reopen_verify_export", "run1-after")):
            (d / f"{f}.log").write_text(json.dumps({"ok": True, "value": export(e)}, ensure_ascii=False), encoding="utf-8")
        for plan in ({"replacements": PLAN}, {"replacements": PLAN, "steps": ["baseline_export", "replace_parts", "reopen_verify_export"]}):
            (d / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
            p = subprocess.run([sys.executable, str(ROOT / "tools/eda_executor.py"), "--reconcile", str(d)],
                               capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(p.returncode, 1, p.stdout + p.stderr); self.assertFalse((d / "apply_receipt.json").exists())


if __name__ == "__main__":
    unittest.main()

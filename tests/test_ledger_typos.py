"""账本、回执写错或改坏：指出是哪一条，不误报「沿用」，不甩报错，也不照着画（2026-12-30 复审红灯）。"""
import copy, json, subprocess, sys, tempfile, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "tools"))
import eda_apply
from eco_sentinel import term_view
from eco_sentinel.engine import Sentinel
from eco_sentinel.model import ChangeOrder, Design
from eco_sentinel.receipt import hash_of_saved

CASES = ROOT / "tests/cases"
R34, C10 = CASES / "case6_real_rev3_reverify", CASES / "case7_real_rev3_chain_lock"
BOARD = json.loads((R34 / "design.json").read_text(encoding="utf-8"))
ORDER = {d: json.loads((d / "change.json").read_text(encoding="utf-8")) for d in (R34, C10)}
JUNK = (None, 0, "", "x", [], [1, "a"], {}, {"a": 1}, True)


def run(design, case=R34):
    return Sentinel().process(Design.from_dict(design), ChangeOrder.from_dict(ORDER[case]), case="x").to_dict()


def edit(kind, id_, change):
    g = copy.deepcopy(BOARD); change(next(x for x in g[kind] if x["id"] == id_)); return g


class LedgerTypos(unittest.TestCase):
    def test_conclusion_with_wrong_dependency_is_not_called_still_valid(self):
        self.assertIn("V-I2C1", run(BOARD)["reverified"])
        for name, dep, why in (("位号网名都写错", {"components": ["R33", "R44"], "nets": ["SDA11"]}, "R33、R44、SDA11，板上没有"),
                               ("没写依赖", {}, "没写它依赖什么"), ("依赖是空的", {"components": [], "nets": []}, "没写它依赖什么")):
            with self.subTest(name):
                g = edit("verifications", "V-I2C1", lambda v: v.update(depends_on=dep)); r = run(g)
                self.assertTrue(r["status"].startswith("BLOCKED")); self.assertNotIn("V-I2C1", r["retained"])
                self.assertIn(why, r["coverage_basis"]["V-I2C1"])
                self.assertIn("旧结论 V-I2C1", r["signoff_sheet"]["blocked_by"][0]["detail"])
                shown = "\n".join(term_view.lines({"utterance": "x", "receipt": r, "status": r["status"], "replacements": {}, "heard": [],
                                                   "gate_errors": [], "mode": "x"}, Design.from_dict(g), color=False))
                self.assertIn(why, shown)

    def test_other_ledger_slips_stop_and_say_which(self):
        twice = copy.deepcopy(BOARD); twice["verifications"].append(twice["verifications"][0])
        for name, g, why in (
                ("锁的位号写错", edit("constraints", "C-PWR-3V3", lambda c: c["rule"].update(ref="U44")), "约束 C-PWR-3V3 锚点器件 'U44' 不存在"),
                ("检查的位号写错", edit("verifications", "V-I2C1", lambda v: v["check"].update(refs=["R3", "R44"])), "旧结论 V-I2C1 依赖的 R44 板上没有"),
                ("同一条登记两次", twice, "登记了两次")):
            with self.subTest(name):
                r = run(g, C10)
                self.assertTrue(r["status"].startswith("BLOCKED"))
                self.assertIn(why, " ".join(b["detail"] for b in r["signoff_sheet"]["blocked_by"]))

    def test_any_type_anywhere_never_crashes_or_passes(self):
        def paths(o, p=()):
            for k, v in o.items() if isinstance(o, dict) else enumerate(o[:1]) if isinstance(o, list) else ():
                yield (*p, k); yield from paths(v, (*p, k))
        lock = next(i for i, c in enumerate(BOARD["constraints"]) if c["id"] == "C-PWR-3V3")
        for kind, i in (("constraints", lock), ("verifications", 0), ("components", 0), ("nets", 0)):
            for p in paths(BOARD[kind][i]):
                for junk in JUNK:
                    g = {**BOARD, kind: copy.deepcopy(BOARD[kind])}; o = g[kind][i]
                    for k in p[:-1]:
                        o = o[k]
                    o[p[-1]] = junk
                    with self.subTest(where=(kind, *p), junk=junk):
                        try:
                            self.assertNotEqual(run(g, C10)["status"], "READY")
                        except ValueError as e:
                            self.assertRegex(str(e), "[一-鿿]")


class BrokenReceipt(unittest.TestCase):
    def test_landing_gate_refuses_without_crashing(self):
        good = run(BOARD)
        for key in ("impacted", "reverified", "pending_signoff", "waived", "model_outside", "retained"):
            for junk in ([1, "a"], [["x"]], 5, {"a": 1}, True):
                bad = {**copy.deepcopy(good), key: junk}; bad["hash"] = hash_of_saved(bad)
                with self.subTest(key=key, junk=junk), self.assertRaises(ValueError):
                    eda_apply.plan_from_receipt("/tmp/a.eprj3", bad, ORDER[R34], design=Design.from_dict(BOARD))
        order = copy.deepcopy(ORDER[R34]); order["changes"][0]["affects_nets"] = [1, "a"]
        with self.assertRaisesRegex(ValueError, "affects_nets 应该是文字组成的列表"):
            eda_apply.plan_from_receipt("/tmp/a.eprj3", good, order, design=Design.from_dict(BOARD))

    def test_spotlight_draws_only_an_untouched_matching_receipt(self):
        good = run(BOARD, C10)
        for name, receipt, design, change, why in (
                ("原样", good, C10, C10, ""), ("状态被改过", {**good, "status": "READY"}, C10, C10, "回执被改过"),
                ("别的板子", good, CASES / "case1_normal_reverify", C10, "不是这份设计出的"),
                ("别的变更单", good, C10, R34, "变更单和回执不是一套"), ("不是回执", {"a": 1}, C10, C10, "不是一张回执")):
            with self.subTest(name), tempfile.TemporaryDirectory() as d:
                Path(d, "r.json").write_text(json.dumps(receipt, ensure_ascii=False), encoding="utf-8")
                p = subprocess.run([sys.executable, str(ROOT / "tools/eda_spotlight.py"), "--receipt", str(Path(d, "r.json")), "--design",
                                    str(design / "design.json"), "--change", str(change / "change.json"), "--print-js"],
                                   capture_output=True, text=True, encoding="utf-8")
                self.assertEqual(p.returncode, 1 if why else 0, p.stderr); self.assertIn(why, p.stderr); self.assertNotIn("Traceback", p.stderr)
                self.assertEqual(bool(p.stdout), not why)


if __name__ == "__main__":
    unittest.main()

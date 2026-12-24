"""Claude 架构终审 P0 红灯回归（2026-12-24）：①误读四例 ④工程绑定
⑤画面数字 ⑥电容口语链 ⑦定名声明。"""
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "tools"))
import demo_live, eda_apply
from eco_sentinel.adapters import validate_intent
from eco_sentinel.io import load_design
from run_model_ledger import extract_json

DESIGN = load_design(ROOT / "tests/cases/case6_real_rev3_reverify/design.json")
REPLAY = {r["id"]: r["raw_output"] for r in json.loads(
    (ROOT / "docs/demo-replay-rev3.json").read_text(encoding="utf-8"))["cases"]}

def run_utterance(utterance, payload):
    case = {"id": "DX", "utterance": utterance, "expect": "BLOCKED"}
    return demo_live.run_case(DESIGN, case, lambda e: payload, "REPLAY")

def payload(targets):
    return {"intent_type": "PARAM_CHANGE", "targets": targets, "rationale": "x"}

def tgt(ref, to, span, frm="4.7kΩ", attr="value"):
    return {"refdes": ref, "attribute": attr, "from_val": frm,
            "to_val": to, "source_span": span}

class TestMisread(unittest.TestCase):
    def assert_blocked(self, r):
        self.assertTrue(r["status"].startswith("BLOCKED"), r["receipt"])
        self.assertIsNone(r["replacements"])

    def test_negation(self):
        u = "R3、R4 千万不要换成 2.2kΩ"
        self.assert_blocked(run_utterance(u, payload([
            tgt("R3", "2.2kΩ", u), tgt("R4", "2.2kΩ", u)])))

    def test_hypothesis_question(self):
        u = "R3 R4 如果换成 2.2kΩ 会怎样？先别改"
        self.assert_blocked(run_utterance(u, payload([
            tgt("R3", "2.2kΩ", "如果换成 2.2kΩ 会怎样"),
            tgt("R4", "2.2kΩ", "如果换成 2.2kΩ 会怎样")])))

    def test_swapped_values(self):
        u = "R3 换成 2.2kΩ，R4 换成 3.3kΩ"
        self.assert_blocked(run_utterance(u, payload([
            tgt("R3", "3.3kΩ", u), tgt("R4", "2.2kΩ", u)])))

    def test_omitted_action_clause(self):
        u = "把 R3 R4 从 4.7kΩ 换成 2.2kΩ，同时把左边那颗驱动芯片也换掉"
        self.assert_blocked(run_utterance(u, payload([
            tgt("R3", "2.2kΩ", "把 R3 R4 从 4.7kΩ 换成 2.2kΩ"),
            tgt("R4", "2.2kΩ", "把 R3 R4 从 4.7kΩ 换成 2.2kΩ")])))

    def test_c11_negation_distractor_passes(self):
        u = "不要改供电电压，只把 R3 由 330Ω 改为 470Ω"
        errs = validate_intent(payload([tgt("R3", "470Ω", "只把 R3 由 330Ω 改为 470Ω", "330Ω")]),
                               {"R3", "U2"}, source_text=u)
        self.assertEqual(errs, [])

class TestNumbersAndCapacitor(unittest.TestCase):
    def run_demo(self, cid):
        case = next(c for c in demo_live.DEMO_CASES if c["id"] == cid)
        return demo_live.run_case(DESIGN, case, lambda e: extract_json(REPLAY[cid]), "REPLAY")

    def test_demo_numbers(self):
        d1, d2 = self.run_demo("D1"), self.run_demo("D2")
        self.assertEqual(d1["receipt"]["equation"], "8 = 8 + 0 + 0")
        self.assertEqual(d2["receipt"]["equation"], "13 = 0 + 13 + 0")
        first = d2["receipt"]["signoff_sheet"]["blocked_by"][0]
        self.assertEqual(first["constraint_id"], "C-PWR-3V3", d2["receipt"]["signoff_sheet"])

    def test_capacitor_utterance_chain(self):
        u = "把 C10 去耦电容从 100nF 降到 10nF"
        r = run_utterance(u, payload([tgt("C10", "10nF", u, "100nF")]))
        self.assertTrue(r["status"].startswith("BLOCKED"), r["receipt"])
        self.assertIsNone(r["replacements"])
        blob = json.dumps(r["receipt"], ensure_ascii=False)
        self.assertNotIn("resistance_ohm", blob)
        self.assertIn("capacitance", json.dumps(r["order"], ensure_ascii=False))

class TestBindingAndNaming(unittest.TestCase):
    def test_unrelated_project_rejected_and_eda_not_applied(self):
        case = demo_live.DEMO_CASES[0]
        r = demo_live.run_case(DESIGN, case, lambda e: extract_json(REPLAY["D1"]), "REPLAY")
        self.assertFalse(r["receipt"].get("eda_applied", True))
        with self.assertRaises(ValueError):
            eda_apply.plan_from_receipt(
                "/tmp/other/board.eprj3", r["receipt"], r["order"],
                expected_design_snapshot_hash="0" * 64)

    def test_readme_naming(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("BoardSentinel", readme)
        self.assertIn("无关", readme)
        self.assertNotIn("治理层无人值守", readme)
        self.assertIn("8 = 8 + 0 + 0", readme)
        self.assertIn("13 = 0 + 13 + 0", readme)

if __name__ == "__main__":
    unittest.main()

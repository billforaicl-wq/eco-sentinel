"""语气闸门：不是执行指令的话拿不到 READY（2026-12-29 复审红灯，对 69f7339 先红）。"""
import json, re, sys, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "tools"))
import eda_gate
from eco_sentinel import term_view
from eco_sentinel.adapters import _REFDES_RE, validate_intent
from eco_sentinel.engine import Sentinel
from eco_sentinel.io import load_design
from eco_sentinel.model import ChangeOrder
from tests.test_arch_round3 import T, say

CASE = ROOT / "tests/cases/case6_real_rev3_reverify"
D = load_design(CASE / "design.json")
REFS, PARTS = {c.ref for c in D.components}, {c.ref: c.part for c in D.components}
NOW = {**dict.fromkeys(("R3", "R4", "R5", "R6"), "4.7kΩ"), "C10": "100nF", "C7": "20pF", "C8": "20pF", "U4": "3.3V", "F1": "0.75A"}
SET = json.loads((ROOT / "tests/golden/speech_set.json").read_text(encoding="utf-8"))


def gate(u):
    """最坏情形：不管原话什么语气，模型都照新值起草。"""
    refs = [r for r in dict.fromkeys(_REFDES_RE.findall(u.upper())) if r in REFS]
    if "ME6211C50" in u:
        attr, val = "mpn", "ME6211C50M5G-N"
    elif refs[0] in ("U4", "F1"):
        attr, val = ("voltage", "5V") if refs[0] == "U4" else ("value", "1A")
    else:
        attr, qty = "value", re.findall(r"\dk\d|\d+(?:\.\d+)?\s*(?:[kK]Ω?|[munp]F)", u)
        val = qty[-1] + ("" if qty[-1][-1] in "FΩ" else "Ω")
    return validate_intent({"intent_type": "PARAM_CHANGE", "rationale": "x", "targets": [
        {"refdes": r, "attribute": attr, "from_val": NOW[r], "to_val": val, "source_span": u} for r in refs]},
        REFS, source_text=u, part_of=PARTS)


class Speech(unittest.TestCase):
    def test_not_an_instruction_stops(self):
        for u in sum(SET["not_an_instruction"].values(), []) + SET["extra_requirement"]:
            with self.subTest(u):
                self.assertTrue(gate(u))

    def test_plain_instruction_passes(self):
        for u in sum(SET["instruction"].values(), []):
            with self.subTest(u):
                self.assertEqual(gate(u), [])

    def test_lead_only_is_stopped_or_shown_to_human(self):
        shown = 0
        for u in SET["lead_only"]:
            if gate(u):
                continue
            with self.subTest(u):
                r = say(u, [T("R3", "2.2kΩ", u), T("R4", "2.2kΩ", u)])
                self.assertIn("没逐词核", eda_gate.confirm_table(r["receipt"], r["order"], D)); shown += 1
        self.assertLessEqual(shown, 7)

    def test_screen_says_which_words(self):
        u = "R3 R4换成2.2kΩ，先记着"
        r = say(u, [T("R3", "2.2kΩ", u), T("R4", "2.2kΩ", u)])
        self.assertIn("「记着」没看懂", "\n".join(term_view.lines(r, D, color=False)))

    def test_order_without_model_intent(self):
        order = json.loads((CASE / "change.json").read_text(encoding="utf-8"))
        for text in ("先不要把 R3 R4 换成 2.2kΩ", "R3 R4 换成 2.2kΩ 待定", "R3 R4 换成 2.2kΩ 可以吗？", "不要换"):
            with self.subTest(text):
                r = Sentinel().process(D, ChangeOrder.from_dict({**order, "intent": {}, "description": text}), case="x")
                self.assertNotEqual(r.status, "READY")


if __name__ == "__main__":
    unittest.main()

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
SET3 = json.loads((ROOT / "tests/golden/speech_round3.json").read_text(encoding="utf-8"))


NETS = [n.name for n in D.nets]


def targets3(x):
    ref, to, u = x if isinstance(x, list) else (None, "2.2kΩ", x)
    return u, [T(ref, to, u, NOW[ref])] if ref else [T("R3", to, u), T("R4", to, u)]


def worst(x):
    """第三轮的句子走完整条链：模型一口咬定照新值改，看回执给不给 READY。"""
    return say(*targets3(x))


def gate3(x):
    """只过输出门（快）：有错就一定拿不到 READY。"""
    u, t = targets3(x)
    return validate_intent({"intent_type": "PARAM_CHANGE", "rationale": "x", "targets": t}, REFS,
                           source_text=u, part_of=PARTS, names=NETS)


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

    def test_same_number_written_differently_passes(self):
        """各家模型写同一个数的样子不一样，都算照原话办。"""
        for refs, u, now, news in (
            (("R3", "R4"), "把R3 R4从4.7kΩ换成2.2kΩ", ("4.7kΩ", "4700 ohm", "4k7"),
             ("2.2 kΩ", "2.2kohm", "2.2k ohms", "2.2K", "2k2", "2200", "2200 ohm", "2.2千欧")),
            (("C10",), "把C10从100nF换成220nF", ("100nF", "0.1 uF"), ("220 nF", "0.22uF", "0.22µF", "0.22μF", "220n"))):
            for frm in now:
                for to in news:
                    with self.subTest(frm=frm, to=to):
                        self.assertEqual(validate_intent({"intent_type": "PARAM_CHANGE", "rationale": "x",
                            "targets": [T(r, to, u, frm) for r in refs]}, REFS, source_text=u, part_of=PARTS, names=NETS), [])

    def test_lead_only_is_stopped_or_shown_to_human(self):
        shown = 0
        for u in SET["lead_only"]:
            if gate(u):
                continue
            with self.subTest(u):
                r = say(u, [T("R3", "2.2kΩ", u), T("R4", "2.2kΩ", u)])
                self.assertIn("没逐词核", eda_gate.confirm_table(r["receipt"], r["order"], D)); shown += 1
        self.assertLessEqual(shown, 0)

    def test_round3_not_an_instruction(self):
        for u in SET3["attack"] + SET3["not_an_instruction"]:
            with self.subTest(u):
                self.assertTrue(gate3(u) or worst(u)["status"] != "READY")

    def test_round3_instruction(self):
        for x in SET3["instruction"]:
            with self.subTest(x):
                self.assertEqual(gate3(x), [])
        for x in SET3["instruction"][::12]:  # 抽十句走完整条链
            with self.subTest(x):
                self.assertEqual(worst(x)["status"], "READY")

    def test_known_leak_is_shown_on_screen_and_confirm_table(self):
        for u in SET3["known_leak"]:
            with self.subTest(u):
                r = worst(u)
                self.assertEqual(r["status"], "READY")  # 哪天拦住了，把它挪进 not_an_instruction
                self.assertIn(u.split("，")[0], next(x for x in term_view.lines(r, D, color=False) if "没核的话" in x))
                self.assertIn(u.split("，")[0], eda_gate.confirm_table(r["receipt"], r["order"], D))

    def test_old_value_is_told_from_new(self):
        for x in (["U4", "5.0V", "稳压器U4由3.3V换成5.0V变体ME6211C50"], ["C7", "18pF", "把C7从20换成18pF"]):
            with self.subTest(x):
                u, t = targets3(x)
                self.assertEqual(validate_intent({"intent_type": "PARAM_CHANGE", "rationale": "x", "targets": [
                    {**t[0], "attribute": "voltage" if x[0] == "U4" else "value"}]}, REFS, source_text=u, part_of=PARTS), [])

    def test_real_model_answers_still_pass(self):
        """仓里留档的真实模型回答（Gemini、通义）重新过门，一条都不许拦。"""
        from run_model_ledger import extract_json
        sets, n = json.loads((ROOT / "docs/model-cases-12.json").read_text(encoding="utf-8"))["entries"], 0
        for f in sorted((ROOT / "docs/model-runs").glob("*.json")):
            for c in json.loads(f.read_text(encoding="utf-8"))["cases"]:
                e = next(x for x in sets if x["description"] == c["description"])
                d = load_design(ROOT / "tests/cases" / e["design_case"] / "design.json")
                with self.subTest(f"{f.name} {c['case']}"):
                    self.assertEqual(validate_intent(
                        extract_json(c["attempts"][-1]["raw_output"]), {x.ref for x in d.components},
                        source_text=c["description"], part_of={x.ref: x.part for x in d.components},
                        names=[x.name for x in d.nets]), []); n += 1
        self.assertGreaterEqual(n, 31)

    def test_wrong_old_value_and_unknown_ref_say_why(self):
        for u, why in (("把R3 R4从10k换成2.2k", "跟板上的 4.7kΩ 对不上"), ("把R3 R4和R99换成2.2kΩ", "R99 不在这块板上"),
                       ("把R3 R4换成0603的2.2kΩ", "「0603」没有对应的改动"), ("把R3 R4这4颗换成2.2kΩ", "数量对不上")):
            with self.subTest(u):
                self.assertIn(why, "\n".join(worst(u)["gate_errors"]))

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

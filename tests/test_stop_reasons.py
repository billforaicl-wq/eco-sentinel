"""评审会点板子上别的器件来试：没放行就要说出原因，屏幕不能跟回执打架，也不能打出程序内部写法（2026-12-30 复审红灯）。"""
import json, re, sys, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "tools"))
import demo_live
from eco_sentinel import term_view
from eco_sentinel.model import Design
from tests.test_arch_round3 import DESIGN, DESIGN_PATH
from tests.test_part_swap import PART, say, value

WHY = re.compile("✗|触到的锁|停手原因|没过：")
RAW = re.compile(r"\{\}|\{'|\['|\bNone\b")


def screen(r):
    return "\n".join(term_view.lines(r, DESIGN, color=False))


def every_part():
    """板上每颗阻容各换一次：电阻翻倍，电容翻倍。"""
    for c in DESIGN.components:
        for key, unit in (("resistance_ohm", "Ω"), ("capacitance_nf", "nF"), ("capacitance_pf", "pF")):
            if v := c.params.get(key):
                yield value(f"把{c.ref}从{v:g}{unit}换成{v * 2:g}{unit}", (c.ref, f"{v:g}{unit}", f"{v * 2:g}{unit}"))


class StopReasons(unittest.TestCase):
    def check(self, r):
        s, rc = screen(r), r["receipt"]
        with self.subTest(r["utterance"]):
            self.assertTrue(r["status"].startswith("READY") or WHY.search(s), s)
            self.assertNotRegex(s, RAW)
            self.assertEqual("一条都不能算沿用" in s, not rc["retained"] and not rc["impacted"], s)
            self.assertLess(max(map(len, s.splitlines())), 260, s)
        return s

    def test_every_resistor_and_capacitor(self):
        got = [self.check(r) for r in every_part()]
        self.assertGreaterEqual(len(got), 18)

    def test_other_parts(self):
        for ref, new in (("U1", "CH32V203C6T6"), ("U2", "HT16K33A-24SOP"), ("U4", "AMS1117-3.3"), ("LED1", "XL-0402UYC"),
                         ("Y1", "X322516MLB4SI"), ("F1", "ASMD1206-100"), ("J1", "TYPE-C-31-M-12"), ("SW1", "TS-1187A-B-A-B")):
            self.check(say(f"把{ref}换成{new}", (ref, PART(ref), new)))

    def test_reading_and_reason_are_spelled_out(self):
        s = self.check(value("把R1从5.1kΩ换成5.6kΩ", ("R1", "5.1kΩ", "5.6kΩ")))
        self.assertIn("USB-C CC 下拉 5.1kΩ   没过：R1.resistance_ohm=5600.0", s)
        self.assertIn("COL0、COL1、COL10 等 24 个", s)
        s = self.check(value("把C11从100nF换成220nF", ("C11", "100nF", "220nF")))
        self.assertIn("停手原因  C11 换了料，没有一条检查直接读过这颗", s); self.assertIn("沿用 1", s)
        s = self.check(value("把C16从22uF换成10uF", ("C16", "22uF", "10uF")))
        self.assertIn("原值 '22uF' 与工程现值 100nF 对不上", s)

    def test_ready_without_a_part_number_says_so(self):
        r = value("把R3 R4从4.7kΩ换成2.2kΩ", ("R3", "4.7kΩ", "2.2kΩ"), ("R4", "4.7kΩ", "2.2kΩ"))
        self.assertNotIn("推不出来", screen(r))
        other = Design.from_dict(json.loads(DESIGN_PATH.read_text(encoding="utf-8")))
        for ref in ("R3", "R4"):  # 别家的料号，编码规则不认识
            other.component(ref).part = "RC0402FR-074K7L"
        text = "把R3 R4从4.7kΩ换成2.2kΩ"
        p = {"intent_type": "PARAM_CHANGE", "rationale": "x", "targets": [
            {"refdes": ref, "attribute": "value", "from_val": "4.7kΩ", "to_val": "2.2kΩ", "source_span": text} for ref in ("R3", "R4")]}
        r = demo_live.run_case(other, {"id": "X", "utterance": text, "expect": ""}, lambda e: p, "REPLAY")
        self.assertEqual((r["status"], r["replacements"]), ("READY", None))
        self.assertIn("新料号推不出来，落板前要在变更单里写明", "\n".join(term_view.lines(r, other, color=False)))


if __name__ == "__main__":
    unittest.main()

"""换成另一个型号：料号里看不出封装引脚没变、料号跟自报参数对不上、没有检查读过它，都不许 READY（2026-12-30 复审红灯）。"""
import copy, sys, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "tools"))
import demo_live
from eco_sentinel.adapters import same_fit
from eco_sentinel.engine import Sentinel
from eco_sentinel.model import ChangeOrder
from tests.test_arch_round3 import DESIGN

PART = lambda ref: DESIGN.component(ref).part


def say(text, *targets, kind="COMPONENT_SWAP", attr="mpn"):
    """模型答得完全正确；targets 写成 (位号, 旧, 新)。"""
    p = {"intent_type": kind, "rationale": "x", "targets": [
        {"refdes": r, "attribute": attr, "from_val": a, "to_val": b, "source_span": text} for r, a, b in targets]}
    return demo_live.run_case(DESIGN, {"id": "X", "utterance": text, "expect": ""}, lambda e: copy.deepcopy(p), "REPLAY")


def value(text, *targets):
    return say(text, *targets, kind="PARAM_CHANGE", attr="value")


def by_hand(text, ref, part, **params):
    return Sentinel().process(DESIGN, ChangeOrder.from_dict({"id": "T", "description": text, "changes": [{
        "type": "part_replace", "ref": ref, "new_part": part, "new_params": params,
        "new_footprint": DESIGN.component(ref).footprint}]}), case="t")


class AnotherPartNumber(unittest.TestCase):
    def test_same_fit_reads_part_numbers_only(self):
        for new, old, want in (("0402WGF2201TCE", "0402WGF4701TCE", True), ("CL05B224KO5NNNC", "CL05B104KO5NNNC", True),
                               ("ME6211C50M5G-N", "ME6211C33M5G-N", True), ("AMS1117-5.0", "AMS1117-3.3", True),
                               ("ME6211C33P5G-N", "ME6211C33M5G-N", False), ("AMS1117-3.3", "ME6211C33M5G-N", False),
                               ("TLV1117-3.3", "AMS1117-3.3", False), ("0603WAF2201T5E", "0402WGF4701TCE", False),
                               ("CL10B104KB8NNNC", "CL05B104KO5NNNC", False), ("X322516MLB4SI", "X322512MSB4SI", False), ("", "", False)):
            with self.subTest(new):
                self.assertIs(same_fit(new, old), want)

    def test_unproven_fit_stops(self):
        # 稳压器换了封装和引脚顺序、12MHz 晶振换成 16MHz、按键换了尺寸：以前都是 READY
        for ref, new in (("U4", "AMS1117-3.3"), ("U4", "ME6211C33P5G-N"), ("Y1", "X322516MLB4SI"), ("SW1", "TS-1187A-B-A-B"),
                         ("LED1", "XL-0402UYC"), ("U1", "CH32V203C6T6"), ("U5", "LSM6DSOTR")):
            with self.subTest(new):
                r = say(f"把{ref}换成{new}", (ref, PART(ref), new))
                self.assertEqual(r["status"], "BLOCKED_PENDING_SIGNOFF")
                self.assertIn(f"看不出封装和引脚跟原来的 {PART(ref)} 一样", " ".join(r["receipt"]["warnings"]))

    def test_declared_fit_still_needs_a_check_that_reads_it(self):
        r = by_hand("把Y1换成X322516MLB4SI", "Y1", "X322516MLB4SI", pin_compatible=True)
        self.assertEqual(r.status, "PENDING_SIGNOFF")  # 负载电容那条只读 C7、C8，没读过晶振
        self.assertIn("Y1 换料但无受影响检查直接引用该器件", " ".join(r.warnings))
        r = by_hand("把U4换成AMS1117-3.3", "U4", "AMS1117-3.3", pin_compatible=True, voltage_v=3.3)
        self.assertEqual(r.status, "READY"); self.assertIn("引脚兼容只有变更单自报", " ".join(r.warnings))

    def test_locked_part_keeps_its_own_reason(self):
        r = say("把J1换成TYPE-C-31-M-12", ("J1", PART("J1"), "TYPE-C-31-M-12"))["receipt"]
        self.assertEqual([b["constraint_id"] for b in r["signoff_sheet"]["blocked_by"]], ["C-IF-J1"])


class CapacitorPartNumber(unittest.TestCase):
    def test_part_number_beats_what_the_order_says(self):
        # 执行器照料号换：料号是 10nF，变更单自报 220nF，以前绕过 3V3 锁直接 READY
        for text in ("把C10换成220nF", "把C10换成CL05B103KO5NNNC"):
            with self.subTest(text):
                r = by_hand(text, "C10", "CL05B103KO5NNNC", capacitance_nf=220)
                why = {b["constraint_id"]: b["detail"] for b in r.signoff_sheet["blocked_by"]}
                self.assertEqual(r.status, "BLOCKED_PENDING_SIGNOFF"); self.assertIn("C-PWR-3V3", why)
                self.assertIn("料号解码容值 10nF 与自报 220nF 冲突", why["VALIDATION"])
        self.assertEqual(by_hand("把C7换成20pF", "C7", "CL05B104KO5NNNC", capacitance_pf=20).status, "BLOCKED_PENDING_SIGNOFF")
        self.assertIn("查不到容值", " ".join(by_hand("把C10换成CL05XXX", "C10", "CL05XXX", capacitance_nf=100).warnings))

    def test_say_the_part_number(self):
        self.assertEqual(say("把C10换成CL05B224KO5NNNC", ("C10", PART("C10"), "CL05B224KO5NNNC"))["status"], "READY")
        r = say("把C10换成CL05B103KO5NNNC", ("C10", PART("C10"), "CL05B103KO5NNNC"))
        self.assertEqual([b["constraint_id"] for b in r["receipt"]["signoff_sheet"]["blocked_by"]], ["C-PWR-3V3"])


class OnePartTwoAnswers(unittest.TestCase):
    def both(self, text, value_to, part_to):
        p = {"intent_type": "PARAM_CHANGE", "rationale": "x", "targets": [
            {"refdes": "R3", "attribute": "value", "from_val": "4.7kΩ", "to_val": value_to, "source_span": text},
            {"refdes": "R3", "attribute": "mpn", "from_val": PART("R3"), "to_val": part_to, "source_span": text}]}
        return demo_live.run_case(DESIGN, {"id": "X", "utterance": text, "expect": ""}, lambda e: copy.deepcopy(p), "REPLAY")

    def test_two_different_answers_stop(self):
        for r in (value("把R3换成2.2kΩ 3.3kΩ", ("R3", "4.7kΩ", "2.2kΩ"), ("R3", "4.7kΩ", "3.3kΩ")),
                  self.both("把R3换成2.2kΩ的0402WGF3301TCE", "2.2kΩ", "0402WGF3301TCE")):
            with self.subTest(r["utterance"]):
                self.assertEqual(r["status"], "BLOCKED_PENDING_SIGNOFF")
                self.assertIn("R3 在变更单里换了两次", " ".join(r["receipt"]["warnings"]))
        swap = lambda part, ohm: {"type": "part_replace", "ref": "R3", "new_part": part, "new_params": {"resistance_ohm": ohm},
                                  "new_footprint": DESIGN.component("R3").footprint}
        for second in (swap("0402WGF1002TCE", 10000), {"type": "param_change", "ref": "R3", "field": "resistance_ohm", "new": 10000}):
            r = Sentinel().process(DESIGN, ChangeOrder.from_dict({"id": "T", "description": "把R3换成2.2kΩ", "changes": [
                swap("0402WGF2201TCE", 2200), second]}), case="t")
            self.assertEqual(r.status, "BLOCKED_PENDING_SIGNOFF"); self.assertIn("不知道该听哪一", " ".join(r.warnings))

    def test_value_and_part_number_saying_the_same_thing(self):
        r = self.both("把R3换成2.2kΩ，料号0402WGF2201TCE", "2.2kΩ", "0402WGF2201TCE")
        self.assertEqual((r["status"], r["replacements"]), ("READY", {"R3": "0402WGF2201TCE"}))


class OldValue(unittest.TestCase):
    def test_picofarads_are_really_compared(self):
        ok = value("把C7 C8从20pF换成22pF", ("C7", "20pF", "22pF"), ("C8", "20pF", "22pF"))
        self.assertEqual(ok["status"], "READY")
        for old in ("100pF", "33pF", "2pF"):  # 以前容差写死 1nF，这些都当成「原值=现值」
            with self.subTest(old):
                r = value(f"把C7 C8从{old}换成22pF", ("C7", old, "22pF"), ("C8", old, "22pF"))
                self.assertEqual(r["status"], "BLOCKED_PENDING_SIGNOFF")
                self.assertIn(f"原值 '{old}' 与工程现值 20pF 对不上", " ".join(r["receipt"]["warnings"]))

    def test_value_written_in_the_part_number_counts(self):
        r = value("把C14从4.7uF换成10uF", ("C14", "4.7uF", "10uF"))  # 账本没登记 C14 的容值，料号 CL10A475 写着 4.7uF
        self.assertEqual((r["status"], r["receipt"]["signoff_sheet"]), ("PENDING_SIGNOFF", None))
        self.assertIn("C14 换料但无受影响检查直接引用该器件", " ".join(r["receipt"]["warnings"]))
        r = value("把C14从4.7uF换成1uF", ("C14", "4.7uF", "1uF"))
        self.assertIn("C-PWR-3V3", [b["constraint_id"] for b in r["receipt"]["signoff_sheet"]["blocked_by"]])
        r = value("把Y1从1kΩ换成2kΩ", ("Y1", "1kΩ", "2kΩ"))
        self.assertIn("Y1 的数值账本里没登记", " ".join(r["receipt"]["warnings"]))


if __name__ == "__main__":
    unittest.main()

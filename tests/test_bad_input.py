"""读不懂就说人话：模型乱答、change.json 写坏都不崩；手写变更单的原话要跟条目对得上（2026-12-30 复审红灯）。"""
import copy, json, subprocess, sys, tempfile, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "tools"))
import demo_live, eda_apply
from eco_sentinel.adapters import standard_value
from eco_sentinel.engine import Sentinel
from eco_sentinel.io import load_design
from eco_sentinel.model import ChangeOrder
from tests.test_arch_round3 import T, say

CASE = ROOT / "tests/cases/case6_real_rev3_reverify"
D, ORDER = load_design(CASE / "design.json"), json.loads((CASE / "change.json").read_text(encoding="utf-8"))
U = "把R3 R4从4.7kΩ换成2.2kΩ"
JUNK = [None, 0, 2.2, True, "", "R3", [], ["R3", "R4"], {}, {"a": 1}, [[]], "\x00", "４.7", "x" * 300]


def edit(each=None, **kw):
    o = copy.deepcopy({**ORDER, **kw})
    for c in o["changes"]:
        c.update(each or {})
    return o


def run(order):
    return Sentinel().process(D, ChangeOrder.from_dict(order), case="x")


class ModelTalksNonsense(unittest.TestCase):
    def answer(self, payload):
        r = demo_live.run_case(D, {"id": "X", "utterance": U, "expect": ""}, lambda e: copy.deepcopy(payload), "LIVE")
        from eco_sentinel import term_view
        term_view.lines(r, D)
        return r

    def test_any_type_anywhere_never_crashes(self):
        good = {"intent_type": "PARAM_CHANGE", "rationale": "x", "targets": [T("R3", "2.2kΩ", U), T("R4", "2.2kΩ", U)]}
        self.assertEqual(self.answer(good)["status"], "READY")
        for junk in JUNK:
            with self.subTest(whole=junk):
                self.assertNotEqual(self.answer(junk)["status"], "READY")
            for key in ("refdes", "attribute", "from_val", "to_val", "source_span"):
                if junk == "R3" and key == "refdes":
                    continue
                bad = copy.deepcopy(good); bad["targets"][0][key] = junk
                with self.subTest(key=key, junk=junk):
                    self.assertNotEqual(self.answer(bad)["status"], "READY")
            with self.subTest(missing=junk):
                self.assertNotEqual(self.answer({"intent_type": "INSUFFICIENT_EVIDENCE", "missing_info": junk})["status"], "READY")

    def test_no_such_resistor_is_not_made_up(self):
        for v, ok in ((2200, 1), (4700, 1), (2210, 1), (1e-7, 1), (2.2e-7, 1), (2300, 0), (2250, 0), (1.7e-7, 0), (0, 0)):
            self.assertEqual(standard_value(v), bool(ok), v)
        u = "把R3 R4换成2.3kΩ"
        r = say(u, [T("R3", "2.3kΩ", u), T("R4", "2.3kΩ", u)])
        self.assertTrue(r["status"].startswith("BLOCKED"))
        self.assertIn("2300Ω 不是 E24/E96 标准值", json.dumps(r["receipt"]["signoff_sheet"], ensure_ascii=False))
        u = "把R3 R4换成0402WGF2301TCE"  # 人给了具体料号就照办
        self.assertEqual(say(u, [T(x, "0402WGF2301TCE", u, attr="mpn") for x in ("R3", "R4")])["status"], "READY")


class HandWrittenOrder(unittest.TestCase):
    def test_text_must_match_entries(self):
        self.assertEqual(run(ORDER).status, "READY")
        for name, o in {
            "条目偷换成 10kΩ": edit({"new_part": "0402WGF1002TCE", "new_params": {"resistance_ohm": 10000}}),
            "条目偷换成 3.3kΩ": edit({"new_part": "0402WGF3301TCE", "new_params": {"resistance_ohm": 3300}}),
            "原话说 0603": edit(description="把 R3 R4 由 4.7kΩ 换成 0603 封装的 2.2kΩ"),
            "原话的旧值写错": edit(description="把 R3 R4 由 10kΩ 换成 2.2kΩ"),
            "原话方向写反": edit(description="把 R3 R4 由 2.2kΩ 换成 4.7kΩ"),
            "原话无关": edit(description="今天天气不错"),
            "只说要换没说换成多少": edit(description="R3 R4 换个合适的"),
        }.items():
            with self.subTest(name):
                r = run(o)
                self.assertTrue(r.status.startswith("BLOCKED"))
                self.assertRegex(r.signoff_sheet["blocked_by"][0]["detail"], "对不上|原话里找不到")

    def test_landing_gate_refuses_what_it_cannot_do(self):
        def plan(o):
            return eda_apply.plan_from_receipt("/tmp/a.eprj3", run(o).to_dict(), o, design=D).replacements
        self.assertEqual(sorted(plan(ORDER)), ["R3", "R4"])
        for name, o, why in (("挪位", edit({"new_position": {"x_mm": 1, "y_mm": 2, "layer": "top"}}), "还要挪位"),
                             ("原话为空", edit(description=""), "原话里找不到")):
            with self.subTest(name):
                with self.assertRaisesRegex(ValueError, why):
                    plan(o)

    def test_self_reported_pin_compatible_is_written_down(self):
        r = run({"id": "X", "description": "U5 换成 ABC123", "changes": [{
            "type": "part_replace", "ref": "U5", "new_part": "ABC123", "new_params": {"pin_compatible": True},
            "new_footprint": D.component("U5").footprint}]})
        self.assertIn("只有变更单自报", " ".join(r.warnings)); self.assertIn("没有核对规格书", r.reverify_details["V-IMU"])
        same = run({"id": "X", "description": "U5 换同型号", "changes": [{
            "type": "part_replace", "ref": "U5", "new_part": D.component("U5").part, "new_params": {"pin_compatible": True},
            "new_footprint": D.component("U5").footprint}]})
        self.assertNotIn("自报", " ".join(same.warnings))

    def test_broken_json_gets_one_line_not_a_traceback(self):
        def change(k, v):
            o = copy.deepcopy(ORDER); o["changes"][0].pop(k) if v is KeyError else o["changes"][0].update({k: v}); return json.dumps(o)
        for name, text, why in (("缺 type", change("type", KeyError), "第 1 条变更缺字段 type"),
                                ("ref 是列表", change("ref", ["R3", "R4"]), "第 1 条变更的 ref 应该是文字"),
                                ("料号是数字", change("new_part", 2201), "第 1 条变更的 new_part 应该是文字，写成了 2201"),
                                ("参数是文字", change("new_params", "2200"), "第 1 条变更的 new_params 应该是字典"),
                                ("changes 是字典", json.dumps({**ORDER, "changes": {}}), "变更单的 changes 应该是列表"),
                                ("少个括号", json.dumps(ORDER)[:-1], "不是合法的 JSON")):
            with self.subTest(name), tempfile.TemporaryDirectory() as d:
                (Path(d) / "design.json").write_bytes((CASE / "design.json").read_bytes())
                (Path(d) / "change.json").write_text(text, encoding="utf-8")
                p = subprocess.run([sys.executable, "-m", "eco_sentinel.cli", "run-case", d, "--brief"], cwd=ROOT,
                                   capture_output=True, text=True, encoding="utf-8")
                self.assertEqual(p.returncode, 2); self.assertIn(why, p.stderr); self.assertNotIn("Traceback", p.stderr)


if __name__ == "__main__":
    unittest.main()

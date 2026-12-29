"""「沿用」必须是搜出来的，不能是没搜（2026-12-29 复审红灯，对 69f7339 先红）。"""
import json, sys, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "tools"))
import demo_live, eda_spotlight
from eco_sentinel import term_view
from eco_sentinel.cli import run_case
from eco_sentinel.engine import Sentinel
from eco_sentinel.graph import GLOBAL_NETS
from eco_sentinel.io import load_design
from eco_sentinel.model import ChangeOrder

CASES = ROOT / "tests/cases"
DESIGN = load_design(CASES / "case7_real_rev3_chain_lock/design.json")


def walk(design, seeds):
    """与引擎无关的对照实现：反复扩张直到不再变大；案例里的连接器都是 J 开头。"""
    stop = {c.ref for c in design.components if c.ref.startswith("J")} - set(seeds)
    refs, nets, size = set(seeds), set(), -1
    while size != len(refs) + len(nets):
        size = len(refs) + len(nets)
        for n in design.nets:
            if n.name not in GLOBAL_NETS and n.refs() & (refs - stop):
                nets.add(n.name); refs |= n.refs()
    return refs, nets, stop


def one(ref, field, new):
    return Sentinel().process(DESIGN, ChangeOrder.from_dict({"id": "T", "description": "", "waivers": [], "changes": [
        {"type": "param_change", "ref": ref, "field": field, "new": new, "affects_nets": []}]}), case="t")


class CoverageBasis(unittest.TestCase):
    def test_real_board_numbers(self):
        want = {"case5_real_rev3_locked": (12, 0, 1), "case6_real_rev3_reverify": (5, 7, 1),
                "case7_real_rev3_chain_lock": (10, 2, 1)}
        for case, n in want.items():
            with self.subTest(case):
                r = run_case(CASES / case)
                self.assertEqual((len(r["impacted"]), len(r["model_outside"]), len(r["retained"])), n)

    def test_retained_means_independent_search_found_nothing(self):
        for case in sorted(p.name for p in CASES.iterdir()):
            design = load_design(CASES / case / "design.json")
            r = run_case(CASES / case)
            seeds = {c["ref"] for c in json.loads((CASES / case / "change.json").read_text(encoding="utf-8"))["changes"]}
            refs, nets, stop = walk(design, seeds)
            for v in design.verifications:
                hit = v.dep_nets & nets or (v.dep_components - (stop if v.dep_nets else set())) & refs
                with self.subTest(case=case, item=v.id):
                    if v.id in r["retained"]:
                        self.assertFalse(hit, "没搜到底就写成了沿用")
                    if v.id in r["model_outside"]:
                        self.assertTrue(hit)

    def test_every_uncounted_item_says_why(self):
        for case in sorted(p.name for p in CASES.iterdir()):
            r = run_case(CASES / case)
            with self.subTest(case):
                self.assertEqual(set(r["coverage_basis"]), set(r["model_outside"]) | set(r["retained"]))
                self.assertTrue(all(r["coverage_basis"][i].startswith("未判定") for i in r["model_outside"]))
                self.assertTrue(all(r["coverage_basis"][i].startswith("沿用") for i in r["retained"]))

    def test_nothing_computed_is_never_retained(self):
        for order in ({"changes": []}, {"changes": [{"type": "param_change", "ref": "R999", "field": "resistance_ohm",
                                                     "new": 1, "affects_nets": []}]}):
            r = Sentinel().process(DESIGN, ChangeOrder.from_dict({"id": "T", "description": "", "waivers": [], **order}), case="t")
            with self.subTest(order):
                self.assertEqual((r.status, r.retained, len(r.model_outside)), ("BLOCKED_PENDING_SIGNOFF", [], 13))

    def test_crystal_load_cap_drifts_both_ways(self):
        down, up, same = one("C7", "capacitance_pf", 18), one("C8", "capacitance_pf", 100), one("C8", "capacitance_pf", 20)
        self.assertEqual(sorted(down.impacted), sorted(up.impacted))
        self.assertGreater(len(up.impacted), len(same.impacted))
        self.assertIn("V-OSC", up.pending_signoff)

    def test_screens_show_unjudged_items(self):
        case = CASES / "case7_real_rev3_chain_lock"
        r = run_case(case)
        board = [t for t, _ in eda_spotlight.storyboard(
            DESIGN, r, json.loads((case / "change.json").read_text(encoding="utf-8")))]
        self.assertEqual([sum(t.startswith(k) for t in board) for k in ("要重签", "未判定", "沿用")], [10, 2, 1])
        u = "板子有点热，帮我优化一下"
        refused = demo_live.run_case(DESIGN, {"id": "D3", "utterance": u, "expect": ""}, lambda e: {
            "intent_type": "INSUFFICIENT_EVIDENCE", "missing_info": ["改哪颗"], "rationale": ""}, "REPLAY")
        self.assertIn("一条都不能算沿用", "\n".join(term_view.lines(refused, DESIGN, color=False)))


if __name__ == "__main__":
    unittest.main()

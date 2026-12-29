"""文档里写给人看的数字和命令，要和代码跑出来的一致。"""
import json
import re
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "tools")]
import eda_gate
import run_model_ledger
from eco_sentinel import __version__
from eco_sentinel.engine import Sentinel
from eco_sentinel.io import load_change_order, load_design

README = (ROOT / "README.md").read_text(encoding="utf-8")
DOCS = [p for p in ROOT.rglob("*.md") if ".git" not in p.parts]


class Docs(unittest.TestCase):
    def test_result_block_is_what_the_command_prints(self):
        shown = re.search(r"```text\n(原话.*?)\n```", README, re.S)[1]
        out = subprocess.run([sys.executable, "-m", "eco_sentinel.cli", "run-case",
                              "tests/cases/case7_real_rev3_chain_lock", "--brief"],
                             cwd=ROOT, capture_output=True, text=True, encoding="utf-8").stdout
        self.assertEqual(shown, out.rstrip())

    def test_case_table_equations(self):
        rows = dict(re.findall(r"^\| `(case\d\w+)` \|.*?(\d+ = \d+ \+ \d+ \+ \d+) \|$", README, re.M))
        cases = sorted(p for p in (ROOT / "tests/cases").iterdir() if p.is_dir())
        self.assertEqual(sorted(rows), [c.name for c in cases])
        for c in cases:
            r = Sentinel().process(load_design(c / "design.json"), load_change_order(c / "change.json"), case=c.name)
            self.assertEqual(rows[c.name], r.to_dict()["equation"], c.name)

    def test_zero_diff_numbers_come_from_the_raw_exports(self):
        d = ROOT / "docs/evidence/acceptance-20261228"
        for run in ("run1", "run2"):
            before, after = (eda_gate.read_export(d / f"{run}-{x}.json.gz") for x in ("before", "after"))
            rec = eda_gate.reconcile_exports(before, after, {"R3": "0402WGF2201TCE", "R4": "0402WGF2201TCE"})
            self.assertEqual((rec["pins"], rec["pins_rewired"], rec["changed"], rec["count"][0], rec["nets"][0]),
                             ([717, 717], 0, ["R3", "R4"], 295, 74))
        self.assertIn("717 个引脚，接线变化 0 处", README)
        self.assertIn("295 件、693 脚、74 网", README)

    def test_no_vendor_count_without_a_full_run(self):
        _, passed = run_model_ledger.summary()
        if any(subprocess.run(["git", "-C", str(ROOT), "cat-file", "-e", f"{c}^{{commit}}"], capture_output=True).returncode
               for c in passed):
            self.skipTest("没有完整的 git 历史（下载的 zip 或浅克隆），核不了成绩属于哪个版本")
        now = {maker for commit, makers in passed.items() if run_model_ledger._same_code(commit) for maker in makers}
        self.assertEqual("不报厂商数" in README, not now, f"当前版本跑满全对的厂商：{sorted(now)}")

    def test_links_and_paths(self):
        for doc in DOCS:
            text = doc.read_text(encoding="utf-8")
            self.assertNotIn("/Users/", text, doc.name)
            for link in re.findall(r"\]\((?!https?://|#)([^)]+)\)", text):
                if "/issues/new?template=" in link:
                    target = ROOT / ".github/ISSUE_TEMPLATE" / link.split("template=")[1]
                else:
                    target = doc.parent / link.split("#")[0]
                self.assertTrue(target.exists(), f"{doc.name} → {link}")
            for command in re.findall(r"(?:python3|bash) ([\w./-]+\.(?:py|sh))", text):
                self.assertTrue((ROOT / command).exists(), f"{doc.name} 里的 {command}")

    def test_label_kit_has_no_answers_and_runs(self):
        kit = json.loads((ROOT / "tests/golden/external_template.json").read_text(encoding="utf-8"))
        self.assertEqual([e["expected_impacted_subset"] for e in kit["entries"]], [None] * 10)
        page = (ROOT / "docs/label-kit.md").read_text(encoding="utf-8")
        for e in kit["entries"]:
            self.assertIn(f"| {e['id']} | {e['description']} |", page)
        for v in load_design(ROOT / "tests/cases" / kit["design_case"] / "design.json").verifications:
            self.assertIn(f"| {v.id} |", page)

    def test_one_version_number(self):
        self.assertRegex(__version__, r"^\d+\.\d+\.\d+$")
        self.assertNotRegex(README, r"v0\.[0-4]\.")


if __name__ == "__main__":
    unittest.main()

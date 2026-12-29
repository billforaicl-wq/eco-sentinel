"""Claude 终审第三轮红灯（2026-12-28，对 3adcccf 先红）。

覆盖：同一处改动只有一个数、伪造回执、静默丢弃、人工确认、现场绑定、
落板失败停手、重开对账、文档公布的哈希能由当前代码复算。
"""
import copy, json, os, shutil, subprocess, sys, tempfile, unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "tools"))
import demo_live, eda_apply, eda_gate
from eco_sentinel.cli import run_case
from eco_sentinel.engine import Sentinel
from eco_sentinel.io import load_design
from eco_sentinel.model import ChangeOrder
from eco_sentinel.receipt import _canonical_hash

DESIGN_PATH = ROOT / "tests/cases/case6_real_rev3_reverify/design.json"
DESIGN = load_design(DESIGN_PATH)
EVID = ROOT / "docs/evidence/b0b1"
PCB = ('{"type":"DOCHEAD"}||{"docType":"PCB"}|\n{"type":"LINE","id":"L1"}||{"netName":"SDA1","startX":0,"endX":10}|\n'
       '{"type":"VIA","id":"V1"}||{"netName":"SDA1"}|\n')
ALL_CASES = json.loads((ROOT / "docs/model-cases-12.json").read_text(encoding="utf-8"))["entries"]


def T(ref, to, span, frm="4.7kΩ", attr="value"):
    return {"refdes": ref, "attribute": attr, "from_val": frm, "to_val": to, "source_span": span}


def say(u, targets, it="PARAM_CHANGE"):
    p = {"intent_type": it, "targets": targets, "rationale": "x"}
    return demo_live.run_case(DESIGN, {"id": "X", "utterance": u, "expect": ""}, lambda e: p, "REPLAY")


def r34():
    u = "把R3 R4从4.7kΩ换成2.2kΩ"
    return say(u, [T("R3", "2.2kΩ", u), T("R4", "2.2kΩ", u)])


def c10(to="10nF"):
    u = f"把C10从100nF换成{to}"
    return say(u, [T("C10", to, u, "100nF")])


def evidence(name, step):
    v = next(s for s in json.loads((EVID / f"{name}.json").read_text(encoding="utf-8"))["value"]["steps"]
             if s["name"] == step)["value"]
    return {"comps": v["map"], "nets": v["nets"], "drc": v["drc"]}


def forge(result):
    """把触锁回执改成 READY，再用公开算法重算哈希。"""
    rc = copy.deepcopy(result["receipt"])
    rc.update(status="READY", applied=True, incremental_status="PASS", reverified=list(rc["impacted"]),
              pending_signoff=[], signoff_sheet=None, warnings=[], fab_gate_reasons=[])
    core = {k: v for k, v in rc.items() if k not in ("equation", "equation_ok", "hash")}
    for k in ("impacted", "reverified", "pending_signoff", "waived", "model_outside", "retained"):
        core[k] = sorted(core[k])
    rc["hash"] = _canonical_hash(core)
    return rc


class OneChangeOneNumber(unittest.TestCase):
    """口语链与案例必须同口径，否则片子、README、案例表会给出两个数。"""

    def test_same_scope_as_cases(self):
        u = "把U4换成5V输出的稳压器"
        u4 = say(u, [T("U4", "5V", u, "3.3V", "voltage")], "POWER_RAIL_CHANGE")
        for got, case in ((r34(), "case6_real_rev3_reverify"), (c10(), "case7_real_rev3_chain_lock"),
                          (u4, "case5_real_rev3_locked")):
            with self.subTest(case):
                want = run_case(ROOT / "tests/cases" / case)
                self.assertEqual(got["receipt"]["equation"], want["equation"])
                self.assertEqual(sorted(got["receipt"]["impacted"]), sorted(want["impacted"]))
                self.assertEqual(sorted(got["receipt"]["retained"]), sorted(want["retained"]))

    def test_bigger_or_same_capacitor_not_called_smaller(self):
        for to in ("220nF", "0.1uF", "100nF"):
            with self.subTest(to):
                r = c10(to)
                self.assertNotIn("容值减小", json.dumps(r["receipt"], ensure_ascii=False))
                self.assertEqual(r["status"], "READY", r["receipt"]["signoff_sheet"])


class ReceiptGate(unittest.TestCase):
    def test_forged_ready_receipt_rejected(self):
        r = c10()
        self.assertTrue(r["status"].startswith("BLOCKED"))
        fake = forge(r)
        eda_apply.plan_from_receipt("/tmp/a.eprj3", fake, r["order"])  # 只验哈希时会被骗过
        with self.assertRaisesRegex(ValueError, "现场重算"):
            eda_apply.plan_from_receipt("/tmp/a.eprj3", fake, r["order"], design=DESIGN)

    def test_genuine_receipt_passes_recheck(self):
        r = r34()
        plan = eda_apply.plan_from_receipt("/tmp/a.eprj3", r["receipt"], r["order"], design=DESIGN)
        self.assertEqual(sorted(plan.replacements), ["R3", "R4"])

    def test_non_replacement_change_not_silently_dropped(self):
        order = copy.deepcopy(r34()["order"])
        order.update(intent={}, intent_gate_status="", description="R3 R4 换 2.2kΩ，C10 加大到 220nF")
        order["changes"].append({"type": "param_change", "ref": "C10", "field": "capacitance_nf",
                                 "new": 220, "affects_nets": []})
        rc = Sentinel().process(DESIGN, ChangeOrder.from_dict(order), case="mix")
        self.assertEqual(rc.status, "READY")
        with self.assertRaisesRegex(ValueError, "不静默丢弃"):
            eda_apply.plan_from_receipt("/tmp/a.eprj3", rc.to_dict(), order)


class ReconcileOnRealEvidence(unittest.TestCase):
    """直接拿 2026-12-22 Mac 真机导出的 295 件数据核对。"""
    PLAN = {"R3": "0402WGF2201TCE", "R4": "0402WGF2201TCE"}

    def test_live_export_matches_snapshot(self):
        # 12-22 那批导出没带网表，只核器件表；逐脚核对见 tests/test_zero_diff.py
        old = lambda *a: eda_gate.live_binding_diff(DESIGN, evidence(*a), need_pins=False)
        self.assertEqual(old("eda-b0-run1", "baseline"), [])
        self.assertTrue(old("eda-b1-run1", "afterB1"))

    def test_only_r3_r4_changed(self):
        for run in ("eda-b1-run1", "eda-b1-run2"):
            rec = eda_gate.reconcile_exports(evidence(run, "baselineB1"), evidence(run, "afterB1"), self.PLAN,
                                             need_pins=False)
            self.assertTrue(rec["ok"], rec)
            self.assertEqual((rec["changed"], rec["count"], rec["nets"]), (["R3", "R4"], [295, 295], [74, 74]))

    def test_lost_u6_or_collateral_fails(self):
        b, a = evidence("eda-b1-run1", "baselineB1"), evidence("eda-b1-run1", "afterB1")
        ok = lambda x: eda_gate.reconcile_exports(b, x, self.PLAN, need_pins=False)["ok"]
        lost = copy.deepcopy(a); del lost["comps"]["U6"]
        moved = copy.deepcopy(a); moved["comps"]["C10"]["x"] += 1
        self.assertEqual([ok(a), ok(lost), ok(moved), ok(b)], [True, False, False, False])


class Executor(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, self.tmp)
        board = self.tmp / "board"; (board / "pcb").mkdir(parents=True)
        (board / "b.eprj3").write_text("{}"); (board / "pcb/PCB1.epcb2").write_text(PCB)
        (board / "sch/Schematic1").mkdir(parents=True); (board / "sch/Schematic1/P1.esch2").write_text("x")
        self.write(r34())
        self.cli = self.tmp / ("cli.cmd" if os.name == "nt" else "cli")
        self.cli.write_text(f'@"{sys.executable}" "{ROOT / "tests/fake_lceda.py"}" %*\n' if os.name == "nt" else
                            f'#!/bin/sh\nexec "{sys.executable}" "{ROOT}/tests/fake_lceda.py" "$@"\n', encoding="utf-8")
        self.cli.chmod(0o755)

    def write(self, r, receipt=None):
        self.receipt = receipt or r["receipt"]
        (self.tmp / "receipt.json").write_text(json.dumps(self.receipt, ensure_ascii=False), encoding="utf-8")
        (self.tmp / "change.json").write_text(json.dumps(r["order"], ensure_ascii=False), encoding="utf-8")
        self.phrase = eda_gate.confirm_phrase(self.receipt, r["order"])

    def go(self, *extra, confirm=True, fault="", project="board/b.eprj3"):
        cmd = [sys.executable, str(ROOT / "tools/eda_executor.py"), "--project", str(self.tmp / project),
               "--receipt", str(self.tmp / "receipt.json"), "--change", str(self.tmp / "change.json"),
               "--design", str(DESIGN_PATH), "--lceda-pro", str(self.cli), "--out", str(self.tmp / "out")]
        if confirm:
            cmd += ["--confirm", self.phrase]
        p = subprocess.run(cmd + list(extra), capture_output=True, text=True, encoding="utf-8", stdin=subprocess.DEVNULL,
                           env=dict(os.environ, FAKE_STATE=str(self.tmp / "state.json"), FAKE_FAULT=fault))
        f = self.tmp / "out/apply_receipt.json"
        return p.returncode, p.stdout + p.stderr, json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}

    def test_end_to_end_then_second_apply_refused(self):
        code, out, rc = self.go()
        self.assertEqual(code, 0, out)
        self.assertTrue(rc["eda_applied"]); self.assertEqual(rc["fab_gate"], "HOLD")
        self.assertEqual(rc["reconcile"]["changed"], ["R3", "R4"])
        code, out, _ = self.go()
        self.assertEqual(code, 1); self.assertIn("还没有写入任何改动", out)

    def test_needs_human_confirmation(self):
        self.assertEqual(self.go(confirm=False)[0], 1)
        self.phrase = self.phrase[:-1] + ("0" if self.phrase[-1] != "0" else "1")
        self.assertEqual(self.go()[0], 1)
        self.assertFalse((self.tmp / "state.json").exists(), "没确认就碰了 EDA")

    def test_forged_receipt_and_fake_project_refused(self):
        r = c10(); self.write(r, forge(r))
        code, out, _ = self.go("--dry-run"); self.assertEqual(code, 1); self.assertIn("现场重算", out)
        self.write(r34()); (self.tmp / "other.eprj3").write_text('{"name":"555"}')
        shutil.rmtree(self.tmp / "board")
        self.assertEqual(self.go("--dry-run", project="other.eprj3")[0], 1)

    def test_any_unclear_failure_stops(self):
        for fault in ("text:replace_parts", "false:import_changes", "text:save", "collateral", "lost_u6", "not_saved"):
            with self.subTest(fault):
                self.setUp()
                code, out, rc = self.go(fault=fault)
                self.assertEqual(code, 1, out)
                self.assertFalse(rc.get("eda_applied"), rc)


class DemoEntry(unittest.TestCase):
    def test_say_and_emit_hand_over_to_executor(self):
        u = "把R3 R4从4.7kΩ换成2.2kΩ"
        raw = json.dumps({"intent_type": "PARAM_CHANGE", "rationale": "x",
                          "targets": [T("R3", "2.2kΩ", u), T("R4", "2.2kΩ", u)]}, ensure_ascii=False)
        with tempfile.TemporaryDirectory() as d, patch.object(demo_live, "_live_call", lambda p: (raw, {}, "m")), \
                patch.object(sys, "argv", ["demo_live.py", "--live", "--say", u, "--emit", d, "--out", f"{d}/a.json"]):
            self.assertEqual(demo_live.main(), 0)
            rc, od = (json.loads(Path(d, n).read_text(encoding="utf-8")) for n in ("receipt.json", "change.json"))
        self.assertEqual(sorted(eda_apply.plan_from_receipt("/tmp/a.eprj3", rc, od, design=DESIGN).replacements),
                         ["R3", "R4"])


class LedgerReachable(unittest.TestCase):
    """台账：闸门不得把答对的题打成 SCHEMA_REJECTED，判分表不得有拿不到的分。"""

    def rescore(self, answers):
        import contextlib, io
        import run_model_ledger as ledger

        def call(model, prompt):
            return next(out for desc, out in answers.items() if f"变更描述：{desc}" in prompt), {}, "archived"
        with tempfile.TemporaryDirectory() as d, patch.dict(ledger.VENDORS, {"google": ("Google", call)}), \
                patch.object(ledger, "load_cases", lambda: [c for c in ALL_CASES if c["description"] in answers]), \
                contextlib.redirect_stdout(io.StringIO()):
            a = ledger.run_vendor("google", "archived", "test", out_dir=Path(d), interval_s=0)
        return [c["case"] for c in a["cases"] if not c["hit"]], len(a["cases"])

    def test_archived_gemini_outputs_not_regressed(self):
        for f, n in (("2026-12-16", 12), ("2026-12-24", 11)):
            arch = json.loads((ROOT / f"docs/model-runs/{f}-google-gemini-flash-lite-latest.json")
                              .read_text(encoding="utf-8"))
            with self.subTest(f):
                self.assertEqual(self.rescore({c["description"]: c["attempts"][-1]["raw_output"]
                                               for c in arch["cases"]}), ([], n))


class SemanticGate(unittest.TestCase):
    def test_not_an_instruction(self):
        for u in ("R3 R4 不用换成2.2kΩ", "撤销昨天把R3 R4换成2.2kΩ的改动", "客户拒绝把R3 R4换成2.2kΩ",
                  "把R3 R4换成2.2kΩ。等我确认后再执行", "只在仿真里把R3 R4换成2.2kΩ"):
            with self.subTest(u):
                self.assertIsNone(say(u, [T("R3", "2.2kΩ", u), T("R4", "2.2kΩ", u)])["replacements"])

    def test_swapped_values_and_dropped_requirements(self):
        u = "R3换成2.2kΩ R4换成3.3kΩ"
        self.assertIsNone(say(u, [T("R3", "3.3kΩ", u), T("R4", "2.2kΩ", u)])["replacements"])
        for u in ("把R3 R4从4.7kΩ换成2.2kΩ，左边那颗驱动芯片拿掉", "R3 R4换成2.2kΩ，功率要1W的",
                  "R3 R4换成2.2kΩ，封装改0603"):
            with self.subTest(u):
                self.assertIsNone(say(u, [T("R3", "2.2kΩ", u), T("R4", "2.2kΩ", u)])["replacements"])

    def test_natural_speech_passes(self):
        for u in ("R3 R4上拉太弱，换成2.2kΩ", "R3和R4，换成2.2kΩ", "能不能帮我把R3 R4换成2.2kΩ",
                  "把R3 R4换成2.2kΩ，其他不要改"):
            with self.subTest(u):
                self.assertEqual(say(u, [T("R3", "2.2kΩ", u), T("R4", "2.2kΩ", u)])["status"], "READY")


class Spotlight(unittest.TestCase):
    """EDA 画布指示框：每个框都由回执推出，且只调用只读接口。"""

    def test_boxes_come_from_receipt_and_read_only(self):
        import eda_spotlight
        case = ROOT / "tests/cases/case7_real_rev3_chain_lock"
        r = run_case(case)
        order = json.loads((case / "change.json").read_text(encoding="utf-8"))
        board = eda_spotlight.storyboard(DESIGN, r, order)
        self.assertEqual(sum(t.startswith("要重签") for t, _ in board), len(r["pending_signoff"]))
        self.assertEqual(sum(t.startswith("沿用") for t, _ in board), len(r["retained"]))
        where = eda_spotlight.anchors(DESIGN, r)
        refs = [x for v in where.values() for x in v]
        self.assertEqual(len(refs), len(set(refs)), "一颗器件被两种颜色框住")
        js = eda_spotlight.HEADER + "".join(x for _, x in board)
        self.assertIn("await __list(() => eda.dmt_Pcb.getAllPcbsInfo()", js, "工程刚打开时 PCB 列表还是空的，要等")
        for word in (".save(", ".modify(", ".create(", ".replace(", ".add(", ".delete(", "importChanges"):
            self.assertNotIn(word, js)


class DocsMatchCode(unittest.TestCase):
    def test_published_hashes_reproduce(self):
        doc = (ROOT / "docs/real-project-case.md").read_text(encoding="utf-8")
        for c in ("case5_real_rev3_locked", "case6_real_rev3_reverify", "case7_real_rev3_chain_lock"):
            with self.subTest(c):
                r = run_case(ROOT / "tests/cases" / c)
                for k in ("hash", "design_snapshot_hash"):
                    self.assertTrue(r[k] in doc, f"文档没有当前代码复算出的 {k}：{r[k]}")


if __name__ == "__main__":
    unittest.main()

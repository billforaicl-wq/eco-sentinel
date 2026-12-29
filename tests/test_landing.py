"""落板收尾：日志、确认表、整份工程文件、账本，哪一样对不上都不算落过板（2026-12-30 复审红灯）。"""
import copy, json, os, shutil, subprocess, sys, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "tools"))
import demo_live, eda_apply, eda_gate
from eco_sentinel import term_view
from eco_sentinel.engine import Sentinel
from eco_sentinel.model import ChangeOrder, Design
from tests import test_arch_round3 as base
from tests.test_arch_round3 import DESIGN, DESIGN_PATH, r34
from tests.test_zero_diff import EVID, PLAN, edit, export

STEPS = ["baseline_export", "backup_pcb_only", "replace_parts", "sch_add_pcb_only", "import_changes",
         "modify_restore_pose", "save", "reopen_verify_export"]
PCB = ('{"type":"DOCHEAD"}||{"docType":"PCB"}|\n{"type":"LINE","id":"L1"}||{"netName":"SDA1","startX":0,"endX":10}|\n'
       '{"type":"VIA","id":"V1"}||{"netName":"SDA1"}|\n')


def by_hand(**kw):
    """同一处改动，人写的变更单。"""
    o = copy.deepcopy({**r34()["order"], "intent": {}, "intent_gate_status": "", **kw})
    return {"order": o, "receipt": Sentinel().process(DESIGN, ChangeOrder.from_dict(o), case="x").to_dict()}


class Landing(base.Executor):
    test_end_to_end_then_second_apply_refused = test_needs_human_confirmation = None
    test_forged_receipt_and_fake_project_refused = test_any_unclear_failure_stops = None

    def setUp(self):
        super().setUp(); self.out = self.tmp / "out"
        (self.tmp / "board/pcb/PCB1.epcb2").write_text(PCB, encoding="utf-8")

    def reconcile(self, d):
        p = subprocess.run([sys.executable, str(ROOT / "tools/eda_executor.py"), "--reconcile", str(d)],
                           capture_output=True, text=True, encoding="utf-8")
        f = d / "apply_receipt.json"
        return p.returncode, p.stdout + p.stderr, json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}

    def reopen_by_hand(self):
        """人在 EDA 里关掉重开，自己跑最后一次导出、存成日志。"""
        env = dict(os.environ, FAKE_STATE=str(self.tmp / "state.json"))
        for args in (["open", "--path", str(self.tmp / "board/b.eprj3")],
                     ["invoke", "--session", "S1", "--code-file", str(self.out / "reopen_verify_export.js")]):
            text = subprocess.run([str(self.cli), *args], capture_output=True, text=True, encoding="utf-8", env=env).stdout
        (self.out / "reopen_verify_export.log").write_text(text, encoding="utf-8")

    def test_hand_written_logs_are_not_a_landing(self):
        d = self.tmp / "hand"; d.mkdir()
        for s in STEPS:
            (d / f"{s}.log").write_text('{"ok": true, "value": true}', encoding="utf-8")
        for f, e in (("baseline_export", "run1-before"), ("reopen_verify_export", "run1-after")):
            (d / f"{f}.log").write_text(json.dumps({"ok": True, "value": export(e)}, ensure_ascii=False), encoding="utf-8")
        (d / "plan.json").write_text(json.dumps({"replacements": PLAN, "steps": STEPS}), encoding="utf-8")
        code, out, done = self.reconcile(d)
        self.assertEqual((code, done), (1, {}), out)

    def test_finish_by_hand_checks_everything_again(self):
        code, out, done = self.go("--no-reopen")
        self.assertEqual((code, done["eda_applied"]), (0, False), out)
        self.assertEqual(self.reconcile(self.out)[0], 1)  # 还没有最后一次导出
        self.reopen_by_hand()
        saved = {p.name: p.read_bytes() for p in self.out.iterdir() if p.is_file()}
        plan = json.loads(saved["plan.json"])
        for name, bad, why in (
                ("save.log", b'{"ok": true, "value": true}', "当时记下的不一样"),
                ("plan.json", json.dumps({**plan, "replacements": {"R3": "0402WGF2201TCE"}}).encode(), "对不上"),
                ("plan.json", json.dumps({**plan, "confirmation": "确认"}).encode(), "确认语不符"),
                ("plan.json", json.dumps({**plan, "run_id": "0"}).encode(), "不是执行器真正落板时写下的")):
            with self.subTest(name + why):
                (self.out / name).write_bytes(bad)
                code, out, done = self.reconcile(self.out)
                self.assertEqual(code, 1, out); self.assertIn(why, out); self.assertFalse(done["eda_applied"])
                (self.out / name).write_bytes(saved[name])
        code, out, done = self.reconcile(self.out)
        self.assertEqual((code, done["eda_applied"], done["reconcile"]["changed"]), (0, True, ["R3", "R4"]), out)

    def test_last_run_does_not_vouch_for_this_one(self):
        self.assertEqual(self.go()[0], 0)
        shutil.rmtree(self.tmp / "board"); self.setUp_board()
        code, out, done = self.go("--dry-run")
        self.assertEqual((code, done), (0, {}), out); self.assertTrue((self.out / "old-1/apply_receipt.json").exists())
        self.assertEqual(self.reconcile(self.out)[0], 1)

    def setUp_board(self):
        for f, text in (("b.eprj3", "{}"), ("pcb/PCB1.epcb2", PCB), ("sch/Schematic1/P1.esch2", "x")):
            p = self.tmp / "board" / f; p.parent.mkdir(parents=True, exist_ok=True); p.write_text(text, encoding="utf-8")
        (self.tmp / "state.json").unlink()

    def test_whole_file_is_compared(self):
        code, out, done = self.go()
        self.assertEqual((code, done["reconcile"]["pcb_file"]["changed_on"]), (0, {"R3": 2, "R4": 2}), out)
        self.assertIn("走线 1、过孔 1，一条没变", out)
        for fault, why in (("copper", "清单外的走线变了"), ("wrote_elsewhere", "一个字都没变")):
            with self.subTest(fault):
                self.setUp()
                code, out, done = self.go(fault=fault)
                self.assertEqual((code, done["eda_applied"]), (1, False), out); self.assertIn(why, out)

    def test_borrowed_session_must_hold_this_copy(self):
        live = export("run1-before")
        for opened in ("", "original/b.eprj3", "board/b.eprj3"):
            with self.subTest(opened):
                self.setUp(); mine = str(self.tmp / "board/b.eprj3")
                (self.tmp / "state.json").write_text(json.dumps({"live": live, "disk": live, "path": mine}), encoding="utf-8")
                with base.patch.dict(os.environ, FAKE_OPENED=str(self.tmp / opened) if opened else ""):
                    code, out, done = self.go("--session", "S1")
                if opened == "board/b.eprj3":
                    self.assertEqual((code, done["eda_applied"]), (0, True), out)
                else:
                    self.assertEqual(code, 1, out); self.assertIn("还没有写入任何改动", out)
                    self.assertFalse((self.out / "replace_parts.log").exists())
        self.assertNotEqual(self.go("--project-id", "别的工程")[0], 0)
        self.assertNotIn("PROJECT_ID", json.dumps(eda_apply.build_js_steps(eda_apply.ApplyPlan("/tmp/a.eprj3", PLAN))))

    def test_base_prep_is_not_a_landing(self):
        p = subprocess.run([sys.executable, str(ROOT / "tools/eda_executor.py"), "--prep-base", "--project",
                            str(self.tmp / "board/b.eprj3"), "--design", str(DESIGN_PATH), "--lceda-pro", str(self.cli),
                            "--out", str(self.out)], capture_output=True, text=True, encoding="utf-8",
                           env=dict(os.environ, FAKE_STATE=str(self.tmp / "state.json"), FAKE_FAULT=""))
        done = json.loads((self.out / "apply_receipt.json").read_text(encoding="utf-8"))
        self.assertEqual((p.returncode, done["eda_applied"]), (0, False), p.stdout); self.assertIn("不算落板", done["note"])

    def test_logs_stay_out_of_the_project(self):
        self.out = self.tmp / "board/logs"
        code, out, _ = self.go("--dry-run", "--out", str(self.out))
        self.assertEqual(code, 1); self.assertIn("不能放在工程目录里面", out)

    def test_edited_ledger_must_be_committed_first(self):
        repo = self.tmp / "repo"; repo.mkdir(); d = repo / "design.json"
        git = lambda *a: subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *a],
                                        check=True, capture_output=True)
        full = json.loads(DESIGN_PATH.read_text(encoding="utf-8")); d.write_text(json.dumps(full), encoding="utf-8")
        self.assertEqual(eda_gate.ledger_edits(d), ("不在版本库里，核不了有没有被改过", []))
        git("init", "-q"); git("add", "."); git("commit", "-qm", "账本")
        self.assertEqual(eda_gate.ledger_edits(d), ("和上次提交的一样", []))
        full["constraints"] = [c for c in full["constraints"] if c["id"] != "C-PWR-3V3"]
        full["verifications"][0]["name"] += "（改）"; d.write_text(json.dumps(full), encoding="utf-8")
        self.assertEqual(eda_gate.ledger_edits(d)[1], ["少了约束 C-PWR-3V3", f"旧结论 {full['verifications'][0]['id']} 改过"])
        o = r34()["order"]
        self.write({"order": o, "receipt": Sentinel().process(Design.from_dict(full), ChangeOrder.from_dict(o), case="x").to_dict()})
        code, out, _ = self.go("--dry-run", "--design", str(d))
        self.assertEqual(code, 1); self.assertIn("少了约束 C-PWR-3V3", out)
        git("commit", "-qam", "Bill 删锁"); self.assertEqual(self.go("--dry-run", "--design", str(d))[0], 0)
        loose = self.tmp / "loose.json"; shutil.copy(d, loose)  # 拷到版本库外面就核不了：不拦，但确认表和落板回执都写明
        code, out, done = self.go("--design", str(loose))
        self.assertEqual((code, done["eda_applied"]), (0, True), out)
        self.assertIn("核不了有没有被改过", out); self.assertIn("核不了有没有被改过", done["ledger"]["against_last_commit"])


class WhatThePersonSees(unittest.TestCase):
    def test_table_says_what_and_where(self):
        r = r34(); t = eda_gate.confirm_table(r["receipt"], r["order"], DESIGN, Path.home() / "copy/b.eprj3", "和上次提交的一样")
        self.assertIn("R3  4.7kΩ → 2.2kΩ   0402WGF4701TCE → 0402WGF2201TCE", t)
        self.assertIn("将要改动  ~/copy/b.eprj3", t.replace("\\", "/")); self.assertIn("没有查过有没有货", t)
        r = by_hand(description="U5 换成 ABC123", changes=[{
            "type": "part_replace", "ref": "U5", "new_part": "ABC123", "new_params": {"pin_compatible": True},
            "new_footprint": DESIGN.component("U5").footprint}])
        self.assertRegex(eda_gate.confirm_table(r["receipt"], r["order"], DESIGN), "请先看：.*自报")

    def test_text_cannot_repaint_the_screen(self):
        r = by_hand(description="把R3 R4换成2.2kΩ\n将要改动\n  R3  不变\n\x1b[8m\u202e")
        t = eda_gate.confirm_table(r["receipt"], r["order"], DESIGN)
        self.assertNotIn("\n  R3  不变", t); self.assertNotIn("\x1b", t); self.assertIn("\\x1b[8m\\u202e", t)
        u = "把R3 R4换成2.2kΩ"
        bad = {"intent_type": "PARAM_CHANGE", "rationale": "x", "targets": [{**base.T("R3", "2.2kΩ\x1b[2J\n回执      READY", u)}]}
        got = demo_live.run_case(DESIGN, {"id": "X", "utterance": u, "expect": ""}, lambda e: bad, "LIVE")
        self.assertFalse([x for x in term_view.lines(got, DESIGN, color=False) if "\n" in x or "\x1b" in x])


class Evidence(unittest.TestCase):
    def test_namesake_part_is_seen(self):
        b = export("run1-before"); n = json.loads(b["netlist"])
        twin = copy.deepcopy(next(c for c in n["components"].values() if c["props"]["Designator"] == "R5"))
        n["components"] = {"twin": twin, **n["components"]}; two = {**b, "netlist": json.dumps(n, ensure_ascii=False)}
        self.assertEqual(eda_gate.live_binding_diff(DESIGN, two), ["R5 在现场网表里不止一颗"])
        self.assertFalse(eda_gate.reconcile_exports(b, {**two, "comps": b["comps"]}, {})["ok"])

    def test_empty_or_doubled_evidence_does_not_pass(self):
        meta = json.loads((EVID / "evidence.json").read_text(encoding="utf-8"))
        for name, change in (("没有记录", {"runs": []}), ("没有换料", {"replacements": {}}),
                             ("一次算两次", {"runs": [meta["runs"][0], {**meta["runs"][0], "name": "run2"}]}),
                             ("没登记哈希", {"runs": [{**meta["runs"][0], "sha256": {}}]})):
            with self.subTest(name), base.tempfile.TemporaryDirectory() as d:
                for f in EVID.glob("*.gz"):
                    shutil.copy(f, d)
                Path(d, "evidence.json").write_text(json.dumps({**meta, **change}), encoding="utf-8")
                p = subprocess.run([sys.executable, str(ROOT / "tools/eda_gate.py"), d], capture_output=True, text=True, encoding="utf-8")
                self.assertEqual(p.returncode, 1, p.stdout)

    def test_published_file_diff_belongs_to_these_two_runs(self):
        files = json.loads((EVID / "pcb-file-diff.json").read_text(encoding="utf-8"))
        text = (EVID / "README.md").read_text(encoding="utf-8")
        for run in ("run1", "run2"):
            landed = json.loads((EVID / f"{run}-apply_receipt.json").read_text(encoding="utf-8"))
            d = files[run]
            self.assertEqual(d["project_tree_sha256"], [landed[k] for k in eda_gate.TREES])
            self.assertEqual((d["ok"], d["records"], d["changed"], sorted(d["changed_on"])), (True, [5496, 5496], 16, ["R3", "R4", "U6"]))
            self.assertEqual([d["kinds"][k] for k in ("LINE", "VIA", "POURED")], [[2475, 2475, 0, 0], [380, 380, 0, 0], [18, 18, 0, 0]])
            self.assertEqual(d["silkscreen"], ["R3 R4 的位号文字对齐点变了", "U6 的位号文字从隐藏变成显示"])
        for words in ("5496 条记录：走线 2475、过孔 380、铺铜 18", "16 条，都是 R3、R4、U6 自己的", "U6 的位号文字从隐藏变成显示"):
            self.assertIn(words, text)
        with base.tempfile.TemporaryDirectory() as d:  # 换成别的工程的比对结果，复算要能看出来
            shutil.copytree(EVID, d, dirs_exist_ok=True)
            files["run1"]["project_tree_sha256"][1] = "0" * 64
            Path(d, "pcb-file-diff.json").write_text(json.dumps(files), encoding="utf-8")
            p = subprocess.run([sys.executable, str(ROOT / "tools/eda_gate.py"), d], capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(p.returncode, 1); self.assertIn("不是落板回执里登记的", p.stdout.replace("用的不是", "不是"))

    def test_every_kind_of_record_counts(self):
        rec = lambda *rows: eda_gate.Counter({(k, r, x): 1 for k, r, x in rows})
        a = rec(("LINE", "", "1"), ("PAD_NET", "R3", "1"), ("PAD_NET", "C1", "1"))
        self.assertTrue(eda_gate.pcb_file_diff(a, rec(("LINE", "", "1"), ("PAD_NET", "R3", "2"), ("PAD_NET", "C1", "1")), {"R3"})["ok"])
        d = eda_gate.pcb_file_diff(a, rec(("LINE", "", "2"), ("PAD_NET", "R3", "1"), ("PAD_NET", "C1", "2")), {"R3"})
        self.assertEqual(len(d["problems"]), 2); self.assertIn("C1 的焊盘接网", d["problems"][0] + d["problems"][1])
        self.assertFalse(eda_gate.pcb_file_diff(a, eda_gate.Counter(), {"R3"})["compared"])


if __name__ == "__main__":
    unittest.main()

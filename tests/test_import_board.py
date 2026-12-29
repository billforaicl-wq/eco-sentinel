"""自带板入口：导入结果要和手工核过的快照一致，起草的账本没人点头就不算数。

第二块板是合成的小板，只证明流程不依赖官方 rev3 板的位号、页名和二维码件；
它没有上过真机，不能当作兼容性证据。
"""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "tools")]
import demo_live
import eda_apply
import eda_gate
import import_board
from eco_sentinel.io import load_design

REV3 = ROOT / "docs/evidence/acceptance-20261228/run1-before.json.gz"
LIB = {  # 位号: (料号, 库属性)
    "R7": ("0402WGF4701TCE", {"Value": "4.7kΩ"}), "R8": ("0402WGF4701TCE", {"Value": "4.7kΩ"}),
    "C5": ("CL05B104KO5NNNC", {"Value": "100nF"}), "J3": ("PZ254V-11-04P", {}),
    "U2": ("ME6211C33M5G-N", {"Output Type": "固定", "Output Voltage": "3.3V"}),
    "U9": ("SHT30-DIS-B2.5KS", {}), "H1": (None, {"DeviceName": "安装孔 M2"}), "R9": ("0402WGF1002TCE", {})}
NETS = {"+3V3": ["R7.1", "R8.1", "C5.1", "U2.5", "U9.5"], "GND": ["C5.2", "U2.2", "U9.2", "J3.4"],
        "SDA": ["R7.2", "U9.1", "J3.2"], "SCL": ["R8.2", "U9.4", "J3.3"], "VIN": ["U2.1", "J3.1", "R9.1"]}


def small_board() -> dict:
    parts = {ref: {"props": {"Designator": ref, "Manufacturer Part": mpn, "Footprint": "fp", **props}, "pinInfoMap": {}}
             for ref, (mpn, props) in LIB.items()}
    for net, pins in NETS.items():
        for pin in pins:
            ref, number = pin.split(".")
            parts[ref]["pinInfoMap"][number] = {"number": number, "net": net}
    return {"ok": True, "value": {
        "comps": {r: {"mpn": mpn, "x": i, "y": 0, "layer": 1, "rot": 0} for i, (r, (mpn, _)) in enumerate(LIB.items())},
        "nets": sorted(NETS), "drc": {"state": "passed", "total": 0, "violations": []},
        "netlist": json.dumps({"components": parts}, ensure_ascii=False)}}


def epcb2_text() -> str:
    """同一块小板写成 .epcb2 的记录格式。"""
    rows = []
    for ref, (mpn, props) in LIB.items():
        rows += [({"type": "DOCHEAD"}, {"docType": "DEVICE", "uuid": f"d{ref}"}),
                 ({"type": "META"}, {"attributes": {**props, **({"Manufacturer Part": mpn} if mpn else {})}})]
    rows.append(({"type": "DOCHEAD"}, {"docType": "PCB", "uuid": "pcb"}))
    for ref, (mpn, props) in LIB.items():
        name = json.dumps({"name": mpn or props["DeviceName"]}, ensure_ascii=False)
        rows.append(({"type": "COMPONENT", "id": ref.lower()}, {"attrs": {"DeviceName": name}}))
        for key, value in (("Designator", ref), ("Device", f"d{ref}"), ("Footprint", "fp"), ("Name", "={Value}")):
            rows.append(({"type": "ATTR"}, {"parentId": ref.lower(), "key": key, "value": value}))
    for net, pins in NETS.items():
        for pin in pins:
            ref, number = pin.split(".")
            rows.append(({"type": "PAD_NET", "id": json.dumps(["PAD_NET", ref.lower(), number])}, {"padNet": net}))
    return "\n".join(f"{json.dumps(h, ensure_ascii=False)}||{json.dumps(b, ensure_ascii=False)}|" for h, b in rows)


def shape(design) -> tuple:
    return ({c.ref: (c.part, c.footprint) for c in design.components},
            {(p["ref"], str(p["pin"])): n.name for n in design.nets for p in n.pins})


class ImportBoard(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory(); self.addCleanup(self._dir.cleanup)
        self.tmp = Path(self._dir.name)

    def run_import(self, *args):
        text = io.StringIO()
        with patch.object(sys, "argv", ["import_board.py", *map(str, args), "--out", str(self.tmp / "b"), "--by", "测试"]), \
                contextlib.redirect_stdout(text), contextlib.redirect_stderr(text):
            code = import_board.main()
        made = self.tmp / "b/design.json"
        return code, text.getvalue(), load_design(made) if made.exists() else None

    def small(self, accept="all"):
        path = self.tmp / "small.log"
        path.write_text(json.dumps(small_board(), ensure_ascii=False), encoding="utf-8")
        return self.run_import("--export", path, "--accept", accept)

    def ask(self, says, targets, *extra):
        raw = json.dumps({"intent_type": "PARAM_CHANGE", "rationale": "x", "targets": [
            {"refdes": r, "attribute": "value", "from_val": a, "to_val": b, "source_span": says} for r, a, b in targets]},
            ensure_ascii=False)
        with patch.object(demo_live, "_live_call", lambda p: (raw, {}, "桩")), contextlib.redirect_stdout(io.StringIO()), \
                patch.object(sys, "argv", ["demo_live.py", "--live", "--design", str(self.tmp / "b/design.json"),
                                           "--say", says, "--emit", str(self.tmp), "--out", str(self.tmp / "log.json")]):
            demo_live.main()
        return json.loads((self.tmp / "receipt.json").read_text(encoding="utf-8"))

    def test_rev3_import_equals_hand_checked_snapshot(self):
        code, text, got = self.run_import("--export", REV3, "--accept", "all")
        self.assertEqual(code, 0, text)
        want = load_design(ROOT / "tests/cases/case6_real_rev3_reverify/design.json")
        self.assertEqual(shape(got), shape(want))
        for c in want.components:  # 供电电压、引脚兼容是人声明的，库里没有；其余数值要逐个相同
            for key, value in c.params.items():
                if key not in ("supply_v", "pin_compatible"):
                    self.assertEqual(got.component(c.ref).params.get(key), value, c.ref)
        self.assertEqual(eda_gate.live_binding_diff(got, eda_gate.read_export(REV3)), [])

    def test_nothing_enters_the_ledger_without_a_yes(self):
        code, _, got = self.small("")
        self.assertEqual((code, got.constraints, got.verifications), (0, [], []))
        receipt = self.ask("把R7从4.7kΩ换成2.2kΩ", [("R7", "4.7kΩ", "2.2kΩ")])
        self.assertEqual((receipt["status"], receipt["applied"]), ("NO_EVIDENCE", False))
        self.assertIn("没看懂", self.small("1-99")[1])

    def test_only_library_values_are_used(self):
        _, text, got = self.small()
        self.assertEqual(got.component("R9").params, {})
        self.assertIn("库里没写数值，问到它们会停手：R9", text)
        self.assertEqual(import_board.volts_of("VCC_3V3"), 3.3)
        self.assertEqual([import_board.volts_of(n) for n in ("+5V", "1V25", "+3.3V", "VDD", "SDA1")],
                         [5.0, 1.25, 3.3, None, None])

    def test_project_file_and_live_export_agree(self):
        path = self.tmp / "PCB1.epcb2"
        path.write_text(epcb2_text(), encoding="utf-8")
        code, text, from_file = self.run_import("--epcb2", path, "--accept", "all")
        self.assertEqual(code, 0, text)
        self.assertEqual(shape(from_file), shape(self.small()[2]))

    def test_second_board_from_import_to_reconcile(self):
        self.small()
        self.assertEqual(self.ask("把C5从100nF降到10nF", [("C5", "100nF", "10nF")])["status"], "BLOCKED_PENDING_SIGNOFF")
        receipt = self.ask("把R7 R8从4.7kΩ换成2.2kΩ", [("R7", "4.7kΩ", "2.2kΩ"), ("R8", "4.7kΩ", "2.2kΩ")])
        self.assertEqual(receipt["status"], "READY", receipt["equation"])
        board = self.tmp / "board"
        for name in ("pcb/PCB1.epcb2", "sch/主控/第一页.esch2", "b.eprj3"):
            (board / name).parent.mkdir(parents=True, exist_ok=True); (board / name).write_text("x", encoding="utf-8")
        cli = self.tmp / ("cli.cmd" if os.name == "nt" else "cli")
        cli.write_text(f'@"{sys.executable}" "{ROOT / "tests/fake_lceda.py"}" %*\n' if os.name == "nt" else
                       f'#!/bin/sh\nexec "{sys.executable}" "{ROOT}/tests/fake_lceda.py" "$@"\n', encoding="utf-8")
        cli.chmod(0o755)
        order = json.loads((self.tmp / "change.json").read_text(encoding="utf-8"))

        def go():
            return subprocess.run(
                [sys.executable, str(ROOT / "tools/eda_executor.py"), "--project", str(board / "b.eprj3"),
                 "--receipt", str(self.tmp / "receipt.json"), "--change", str(self.tmp / "change.json"),
                 "--design", str(self.tmp / "b/design.json"), "--lceda-pro", str(cli), "--out", str(self.tmp / "out"),
                 "--confirm", eda_gate.confirm_phrase(receipt, order)],
                capture_output=True, text=True, encoding="utf-8", stdin=subprocess.DEVNULL,
                env=dict(os.environ, FAKE_STATE=str(self.tmp / "state.json"), FAKE_BOARD=str(self.tmp / "small.log")))
        p = go()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        applied = json.loads((self.tmp / "out/apply_receipt.json").read_text(encoding="utf-8"))
        self.assertTrue(applied["eda_applied"])
        self.assertEqual(applied["reconcile"]["changed"], ["R7", "R8"])
        self.assertNotIn("backup_pcb_only", applied["steps_ok"])
        self.assertIn('schematicName: "主控", pageName: "第一页"', (self.tmp / "out/replace_parts.js").read_text(encoding="utf-8"))
        (board / "sch/主控/第二页.esch2").write_text("x", encoding="utf-8")
        p = go()
        self.assertEqual(p.returncode, 1); self.assertIn("只支持一页原理图", p.stdout)


if __name__ == "__main__":
    unittest.main()

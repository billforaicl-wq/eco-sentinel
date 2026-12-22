"""模型进执行链端到端测试（Claude 第二轮①验收）。

换模型输出→回执/换料清单跟着变；断模型→不出回执；
--live 无 key 报错不切重放；重放全程标注 REPLAY。
"""
import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

import demo_live
from eco_sentinel.io import load_design
from run_model_ledger import extract_json

DESIGN = load_design(ROOT / "tests/cases/case6_real_rev3_reverify/design.json")
REPLAY = {r["id"]: r["raw_output"] for r in json.loads(
    (ROOT / "docs/demo-replay-rev3.json").read_text(encoding="utf-8"))["cases"]}


def run(case_id, raw, mode="REPLAY"):
    case = next(c for c in demo_live.DEMO_CASES if c["id"] == case_id)
    return demo_live.run_case(DESIGN, case, lambda errors: extract_json(raw), mode)


class TestEndToEnd(unittest.TestCase):
    def test_d1_ready_with_replacements(self):
        r = run("D1", REPLAY["D1"])
        self.assertEqual(r["status"], "READY")
        self.assertEqual(r["replacements"],
                         {"R3": "0402WGF2201TCE", "R4": "0402WGF2201TCE"})

    def test_d2_locked_blocked_no_plan(self):
        r = run("D2", REPLAY["D2"])
        self.assertTrue(r["status"].startswith("BLOCKED"))
        self.assertIsNone(r["replacements"])

    def test_d3_insufficient_blocked_no_plan(self):
        r = run("D3", REPLAY["D3"])
        self.assertTrue(r["status"].startswith("BLOCKED"))
        self.assertIsNone(r["replacements"])

    def test_model_output_change_changes_receipt_and_plan(self):
        # 同一口语，模型改报 3.3kΩ（原文没写）→ 四道核对停手，
        # 回执与换料清单随模型输出变，不再 READY。
        raw = REPLAY["D1"].replace("2.2kΩ", "3.3kΩ")
        r = run("D1", raw)
        self.assertTrue(r["status"].startswith("BLOCKED"), r["receipt"])
        self.assertIsNone(r["replacements"])
        # 模型只报 R3 漏 R4 → 漏项停手
        payload = json.loads(REPLAY["D1"])
        payload["targets"] = payload["targets"][:1]
        r2 = run("D1", json.dumps(payload, ensure_ascii=False))
        self.assertTrue(r2["status"].startswith("BLOCKED"))
        self.assertIsNone(r2["replacements"])

    def test_model_down_no_receipt(self):
        case = demo_live.DEMO_CASES[0]

        def boom(errors):
            raise demo_live.ModelUnavailable("连接失败")

        with self.assertRaises(demo_live.ModelUnavailable):
            demo_live.run_case(DESIGN, case, boom, "LIVE")

    def test_live_without_key_errors_no_replay_fallback(self):
        with patch.dict(os.environ, {}, clear=True), \
                patch.object(demo_live, "CONNECTOR_HELPER", Path("/nonexistent")):
            with self.assertRaises(demo_live.ModelUnavailable):
                demo_live._live_call("prompt")

    def test_replay_labeled_in_receipt(self):
        r = run("D1", REPLAY["D1"], mode="REPLAY")
        self.assertEqual(r["receipt"]["model_entry"]["mode"], "REPLAY")
        self.assertEqual(r["mode"], "REPLAY")


if __name__ == "__main__":
    unittest.main()

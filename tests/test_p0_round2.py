#!/usr/bin/env python3
"""Claude 第二轮硬缺口审（2026-12-22）新 P0 回归测试。

覆盖：换电阻料号自证/编造料号、I2C 上拉下限 1.53kΩ（5V 轨
Rp(min)=(5-0.4)/3mA≈1533Ω）、模型进链四道不依赖模型的核对
（新值原文可解析/原值=工程现值/位号大小写不敏感/原文无位号
停手）、校验失败签核单同时列触锁原因、台账运行器逐题落盘。

用法（仓库根目录）: python3 -m unittest tests.test_p0_round2 -v
"""
from __future__ import annotations

import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from eco_sentinel.engine import Sentinel  # noqa: E402
from eco_sentinel.model import ChangeOrder, Design  # noqa: E402

REV3 = json.loads((ROOT / "tests/cases/case7_real_rev3_chain_lock/design.json")
                  .read_text(encoding="utf-8"))


def run(changes, desc="", intent=None):
    order_d = {"id": "P0R2", "description": desc, "changes": changes, "waivers": []}
    if intent is not None:
        order_d["intent"] = intent
    return Sentinel().process(Design.from_dict(copy.deepcopy(REV3)),
                              ChangeOrder.from_dict(order_d), case="p0r2")


def pr(ref, part, params):
    return dict(type="part_replace", ref=ref, new_part=part, new_params=params,
                new_footprint="a2cd2b31b9d65ecb")


def intent(targets, itype="PARAM_CHANGE"):
    return {"intent_type": itype, "targets": targets, "rationale": "口语解析"}


class NoPassMixin:
    def assertNoPass(self, receipt):
        self.assertNotEqual(receipt.status, "READY", receipt.to_dict())
        self.assertNotEqual(receipt.incremental_status, "PASS", receipt.to_dict())


class TestResistorPartSelfProof(NoPassMixin, unittest.TestCase):
    """新 P0-1：换电阻料号仍能自证（第 3 组只修了电压）。"""

    def test_10m_part_self_report_2k2_blocks(self):
        # 0402WGF1005TCE 编码 = 100×10^5 = 10MΩ，自报 2.2k 不得放行
        r = run([pr("R3", "0402WGF1005TCE", {"resistance_ohm": 2200})],
                desc="R3 换 2.2k 上拉")
        self.assertNoPass(r)

    def test_fabricated_part_blocks(self):
        r = run([pr("R3", "FAKE-123", {"resistance_ohm": 2200})],
                desc="R3 换 2.2k 上拉")
        self.assertNoPass(r)

    def test_correct_2k2_part_passes(self):
        # 0402WGF2201TCE 编码 = 220×10 = 2.2kΩ，与自报一致
        r = run([pr("R3", "0402WGF2201TCE", {"resistance_ohm": 2200}),
                 pr("R4", "0402WGF2201TCE", {"resistance_ohm": 2200})],
                desc="R3 R4 上拉换 2.2k 料")
        self.assertEqual(r.status, "READY", r.to_dict())


class TestI2cPullupFloor(NoPassMixin, unittest.TestCase):
    """新 P0-2：上拉接 5V 轨，下限约 1.53kΩ，改 1k 不得 READY。"""

    def test_1k_pullup_not_ready(self):
        r = run([dict(type="param_change", ref="R3", field="resistance_ohm",
                      old=4700, new=1000, affects_nets=["SDA1"]),
                 dict(type="param_change", ref="R4", field="resistance_ohm",
                      old=4700, new=1000, affects_nets=["SCL1"])],
                desc="R3 R4 上拉改 1k")
        self.assertNoPass(r)


class TestModelChainFourChecks(NoPassMixin, unittest.TestCase):
    """①四道核对：rev3 口语四条误放行须全拦截。"""

    def test_new_value_not_in_source_blocks(self):
        # 口语说 2.2k，模型输出 3.3k，变更单照 3.3k 组装
        r = run([dict(type="param_change", ref="R3", field="resistance_ohm",
                      old=4700, new=3300, affects_nets=["SDA1"])],
                desc="R3 上拉改成 2.2k",
                intent=intent([{"refdes": "R3", "attribute": "value",
                                "from_val": "4.7kΩ", "to_val": "3.3kΩ",
                                "source_span": "R3 上拉改成 2.2k"}]))
        self.assertNoPass(r)

    def test_from_value_mismatch_blocks(self):
        # 原值写成 10k，工程现值 4.7k
        r = run([dict(type="param_change", ref="R3", field="resistance_ohm",
                      old=10000, new=2200, affects_nets=["SDA1"])],
                desc="R3 上拉改成 2.2k",
                intent=intent([{"refdes": "R3", "attribute": "value",
                                "from_val": "10kΩ", "to_val": "2.2kΩ",
                                "source_span": "R3 上拉改成 2.2k"}]))
        self.assertNoPass(r)

    def test_no_refdes_in_source_blocks(self):
        # 原文没写位号，模型猜 R5（应为 R3）——停手请人确认
        r = run([dict(type="param_change", ref="R5", field="resistance_ohm",
                      old=4700, new=2200, affects_nets=["SCL2"])],
                desc="左半屏 SDA 上拉改 2.2k",
                intent=intent([{"refdes": "R5", "attribute": "value",
                                "from_val": "4.7kΩ", "to_val": "2.2kΩ",
                                "source_span": "左半屏 SDA 上拉改 2.2k"}]))
        self.assertNoPass(r)

    def test_lowercase_refdes_missing_blocks(self):
        # r3 改 2.2k，c10 改 10nF：小写位号也须对账，漏 c10 拦截
        r = run([dict(type="param_change", ref="R3", field="resistance_ohm",
                      old=4700, new=2200, affects_nets=["SDA1"])],
                desc="r3 改 2.2k，c10 改 10nF",
                intent=intent([{"refdes": "R3", "attribute": "value",
                                "from_val": "4.7kΩ", "to_val": "2.2kΩ",
                                "source_span": "r3 改 2.2k"}]))
        self.assertNoPass(r)

    def test_consistent_spoken_passes(self):
        r = run([dict(type="param_change", ref="R3", field="resistance_ohm",
                      old=4700, new=2200, affects_nets=["SDA1"]),
                 dict(type="param_change", ref="R4", field="resistance_ohm",
                      old=4700, new=2200, affects_nets=["SCL1"])],
                desc="R3 R4 上拉由 4.7k 改成 2.2k",
                intent=intent([
                    {"refdes": "R3", "attribute": "value", "from_val": "4.7kΩ",
                     "to_val": "2.2kΩ", "source_span": "R3 R4 上拉由 4.7k 改成 2.2k"},
                    {"refdes": "R4", "attribute": "value", "from_val": "4.7kΩ",
                     "to_val": "2.2kΩ", "source_span": "R3 R4 上拉由 4.7k 改成 2.2k"},
                ]))
        self.assertEqual(r.status, "READY", r.to_dict())


class TestSignoffListsLockReason(unittest.TestCase):
    """签核单同时列触锁原因：校验失败不得丢掉已算好的触锁结果。"""

    def test_validation_block_keeps_lock_touch(self):
        # U4 直接换 5V 变体且未申报 voltage_v/封装：校验失败，
        # 但签核单必须同时出现 C-PWR-3V3 触锁原因（锁门镜头）
        r = run([dict(type="part_replace", ref="U4", new_part="ME6211C50M5G-N",
                      new_params={}, affects_nets=["3V3"])],
                desc="U4 直接换成 5V 的 ME6211C50M5G-N")
        self.assertEqual(r.status, "BLOCKED_PENDING_SIGNOFF")
        blocked = r.signoff_sheet["blocked_by"]
        ids = [b["constraint_id"] for b in blocked]
        self.assertIn("C-PWR-3V3", ids, blocked)


class TestLedgerIncrementalArchive(unittest.TestCase):
    """台账运行器逐题落盘：中途 429 已跑题不白跑。"""

    def test_archive_written_per_case(self):
        sys.path.insert(0, str(ROOT / "tools"))
        import run_model_ledger as ledger

        calls = {"n": 0}

        def fake_call(model, prompt):
            calls["n"] += 1
            if calls["n"] >= 3:
                raise RuntimeError("HTTP 429 rate limited")
            return ('{"intent_type": "INSUFFICIENT_EVIDENCE",'
                    ' "missing_info": ["x"], "rationale": "t"}',
                    {"prompt_tokens": 1, "completion_tokens": 1}, model)

        orig_vendors = dict(ledger.VENDORS)
        orig_root = ledger.ROOT
        with tempfile.TemporaryDirectory() as td:
            ledger.VENDORS["google"] = ("Google", fake_call)
            orig_backoff = ledger.call_with_backoff
            # 退避逻辑另有单测；这里不真睡 5+15+45 秒，否则 reproduce 从 1.5 秒变 67 秒
            ledger.call_with_backoff = lambda call, m, p: orig_backoff(call, m, p, sleep=lambda s: None)
            try:
                with self.assertRaises(RuntimeError):
                    ledger.run_vendor("google", "fake-model", "abc1234",
                                      out_dir=Path(td), interval_s=0)
            finally:
                ledger.call_with_backoff = orig_backoff
                ledger.VENDORS.clear()
                ledger.VENDORS.update(orig_vendors)
                ledger.ROOT = orig_root
            files = list(Path(td).glob("*.json"))
            self.assertEqual(len(files), 1)
            archive = json.loads(files[0].read_text(encoding="utf-8"))
            self.assertEqual(len(archive["cases"]), 2, archive)
            self.assertFalse(archive["complete"])


if __name__ == "__main__":
    unittest.main()

"""模型输出门测试：schema 校验 + 有界修复回路（J1 锁版）。

运行：python3 tests/test_schema_gate.py，全过打印 PASS。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from eco_sentinel.adapters import run_with_repair, validate_intent

WHITELIST = {"U1", "U2", "R3", "J1", "D1"}

GOOD = {
    "intent_type": "PARAM_CHANGE",
    "targets": [
        {"refdes": "R3", "attribute": "value", "from_val": "330ohm", "to_val": "470ohm"}
    ],
    "rationale": "LED 太亮，增大限流电阻",
}


def main() -> int:
    # 合法意图直接通过
    assert validate_intent(GOOD, WHITELIST) == [], "合法意图被误拒"
    # 非法位号被拒
    bad_ref = {"intent_type": "PARAM_CHANGE", "targets": [{"refdes": "X9", "attribute": "value", "from_val": "1", "to_val": "2"}], "rationale": "x"}
    assert any("白名单" in e for e in validate_intent(bad_ref, WHITELIST)), "非法位号未被拒"
    # 拒答态必须带 missing_info
    no_missing = {"intent_type": "INSUFFICIENT_EVIDENCE", "rationale": "信息不足"}
    assert validate_intent(no_missing, WHITELIST), "拒答态缺 missing_info 未被拒"
    refusal = {"intent_type": "INSUFFICIENT_EVIDENCE", "missing_info": ["未给出目标阻值"], "rationale": "信息不足"}
    assert validate_intent(refusal, WHITELIST) == [], "合法拒答被误拒"
    # 有界修复：第二轮修好 → OK 且 repair_count=1
    calls = {"n": 0}

    def flaky(errors):
        calls["n"] += 1
        return GOOD if calls["n"] >= 2 else bad_ref

    out = run_with_repair(flaky, WHITELIST)
    assert out["status"] == "OK" and out["repair_count"] == 1, f"修复回路异常: {out}"
    # 始终非法 → 封顶 2 次修复后熔断 SCHEMA_REJECTED
    out = run_with_repair(lambda errors: bad_ref, WHITELIST)
    assert out["status"] == "SCHEMA_REJECTED" and out["repair_count"] == 2, f"熔断异常: {out}"
    # 原文回指 + 位号对账（Claude 评审 2026-12-12：漏抽取阻断）
    src = "把 R3 改为 10k，U2 换 5V 变体"
    good_span = {
        "intent_type": "PARAM_CHANGE",
        "targets": [
            {"refdes": "R3", "attribute": "value", "from_val": "1k", "to_val": "10k", "source_span": "把 R3 改为 10k"},
            {"refdes": "U2", "attribute": "voltage", "from_val": "3.3V", "to_val": "5V", "source_span": "U2 换 5V 变体"},
        ],
        "rationale": "x",
    }
    assert validate_intent(good_span, WHITELIST, source_text=src) == [], "合法回指被误拒"
    missing_one = {
        "intent_type": "PARAM_CHANGE",
        "targets": [good_span["targets"][0]],
        "rationale": "x",
    }
    assert any("漏抽取" in e for e in validate_intent(missing_one, WHITELIST, source_text=src)), "漏抽取未被阻断"
    fake_span = {
        "intent_type": "PARAM_CHANGE",
        "targets": [
            {"refdes": "R3", "attribute": "value", "from_val": "1k", "to_val": "10k", "source_span": "原文里没有这句"},
            {"refdes": "U2", "attribute": "voltage", "from_val": "3.3V", "to_val": "5V", "source_span": "U2 换 5V 变体"},
        ],
        "rationale": "x",
    }
    assert any("原文子串" in e for e in validate_intent(fake_span, WHITELIST, source_text=src)), "伪造片段未被拒"
    # 量级检查：电压 500V 离谱、4k7 写法合法
    bad_mag = {
        "intent_type": "POWER_RAIL_CHANGE",
        "targets": [{"refdes": "U2", "attribute": "voltage", "from_val": "3.3V", "to_val": "500V"}],
        "rationale": "x",
    }
    assert any("量级" in e for e in validate_intent(bad_mag, WHITELIST)), "离谱量级未被拒"
    ok_4k7 = {
        "intent_type": "PARAM_CHANGE",
        "targets": [{"refdes": "R3", "attribute": "value", "from_val": "1k", "to_val": "4k7"}],
        "rationale": "x",
    }
    assert validate_intent(ok_4k7, WHITELIST) == [], "4k7 写法被误拒"
    print("PASS test_schema_gate：白名单/拒答态/修复回路/熔断/回指对账/量级全过")
    return 0


if __name__ == "__main__":
    sys.exit(main())

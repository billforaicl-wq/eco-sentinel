#!/usr/bin/env python3
"""一键运行全部测试案例：逐项比对期望回执，全部通过才退出码 0。

用法（仓库根目录）: python3 tests/run_all.py
输出：每案例回执摘要 + 汇总表；明细写入 tests/results/summary.json
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from eco_sentinel.adapters import get_adapter  # noqa: E402
from eco_sentinel.engine import Sentinel  # noqa: E402
from eco_sentinel.io import load_change_order, load_design  # noqa: E402

CASES_DIR = ROOT / "tests" / "cases"


def run_case(case_dir: Path) -> tuple[bool, list, dict]:
    design = load_design(case_dir / "design.json")
    order = load_change_order(case_dir / "change.json")
    expected = json.loads((case_dir / "expected.json").read_text(encoding="utf-8"))

    adapter = get_adapter("rule-engine")
    receipt = Sentinel(adapter=adapter).process(design, order, case=case_dir.name)
    got = receipt.to_dict()

    failures = []
    for field in ("status", "applied", "equation"):
        if got[field] != expected[field]:
            failures.append(f"{field}: 期望 {expected[field]!r}，实际 {got[field]!r}")
    for field in ("impacted", "reverified", "pending_signoff", "waived"):
        if sorted(got[field]) != sorted(expected[field]):
            failures.append(f"{field}: 期望 {sorted(expected[field])}，实际 {sorted(got[field])}")
    if not receipt.verify():
        failures.append("回执校验失败（方程或哈希不成立）")
    if "signoff_blocked_by" in expected:
        blocked = [b["constraint_id"] for b in (got["signoff_sheet"] or {}).get("blocked_by", [])]
        if sorted(blocked) != sorted(expected["signoff_blocked_by"]):
            failures.append(f"签核单拦截约束: 期望 {expected['signoff_blocked_by']}，实际 {blocked}")

    classification = adapter.classify_change(order.description)
    if classification.category != expected.get("expected_category"):
        failures.append(
            f"模型归类: 期望 {expected.get('expected_category')}，实际 {classification.category}"
        )

    return not failures, failures, got


def main() -> int:
    case_dirs = sorted(p for p in CASES_DIR.iterdir() if p.is_dir())
    results = []
    all_ok = True
    print("=" * 72)
    print("改版哨兵 ECO Sentinel · 测试案例运行")
    print("=" * 72)
    for case_dir in case_dirs:
        ok, failures, got = run_case(case_dir)
        all_ok = all_ok and ok
        mark = "PASS" if ok else "FAIL"
        print(f"\n[{mark}] {case_dir.name}")
        print(f"  状态: {got['status']} | 回执方程: {got['equation']} | 改版已执行: {got['applied']}")
        print(f"  影响项: {got['impacted']} → 已复验 {got['reverified']} / 待签核 {got['pending_signoff']} / 豁免 {got['waived']}")
        for vid, detail in got["reverify_details"].items():
            print(f"    {vid}: {detail}")
        if got["signoff_sheet"]:
            for b in got["signoff_sheet"]["blocked_by"]:
                print(f"    签核拦截: {b['constraint_id']} {b['description']}（{b['detail']}）")
        for f in failures:
            print(f"  ✗ {f}")
        results.append({"case": case_dir.name, "ok": ok, "failures": failures, "receipt": got})

    out_dir = ROOT / "tests" / "results"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "summary.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    passed = sum(1 for r in results if r["ok"])
    print("\n" + "=" * 72)
    print(f"汇总: {passed}/{len(results)} 案例通过；明细已写入 tests/results/summary.json")
    print("=" * 72)
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())

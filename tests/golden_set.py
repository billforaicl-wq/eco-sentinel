#!/usr/bin/env python3
"""人工标注黄金集召回（与扰动一致性基准分开报告）。

黄金集在真实工程 rev3-4layer 上人工标注 26 条 ECO：每条写明
期望受影响验证项（子集口径）、期望锁门约束与标注理由。召回 =
期望影响项被引擎实际影响集覆盖的比例；锁门与状态逐条断言。
标注理由见 tests/golden/golden_set.json，汇总见 docs/golden-set.md。

用法（仓库根目录）: python3 tests/golden_set.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from eco_sentinel.engine import Sentinel  # noqa: E402
from eco_sentinel.io import load_design  # noqa: E402
from eco_sentinel.model import ChangeOrder  # noqa: E402


def main() -> int:
    data = json.loads((ROOT / "tests/golden/golden_set.json").read_text(encoding="utf-8"))
    design = load_design(ROOT / "tests/cases" / data["design_case"] / "design.json")
    for ref, params in data.get("param_annotations", {}).items():
        design.component(ref).params.update(params)

    total_expected = 0
    total_hit = 0
    failures = []
    for e in data["entries"]:
        order = ChangeOrder.from_dict(
            {"id": e["id"], "description": e["description"], "changes": [e["change"]], "waivers": []}
        )
        receipt = Sentinel().process(design, order, case=e["id"])
        expected = set(e["expected_impacted_subset"])
        hit = expected & set(receipt.impacted)
        total_expected += len(expected)
        total_hit += len(hit)
        blocked = {b["constraint_id"] for b in (receipt.signoff_sheet or {}).get("blocked_by", [])}
        problems = []
        if hit != expected:
            problems.append(f"漏报影响项 {sorted(expected - hit)}（实际 {sorted(receipt.impacted)}）")
        if set(e["expected_blocked_by"]) != blocked:
            problems.append(f"锁门期望 {e['expected_blocked_by']} 实际 {sorted(blocked)}")
        if e.get("expected_status") and receipt.status != e["expected_status"]:
            problems.append(f"状态期望 {e['expected_status']} 实际 {receipt.status}")
        mark = "PASS" if not problems else "FAIL"
        print(f"[{mark}] {e['id']} {e['description']} -> {receipt.status} 影响 {len(receipt.impacted)} 项")
        for p in problems:
            print(f"    ✗ {p}")
            failures.append((e["id"], p))

    recall = total_hit / total_expected if total_expected else 0.0
    print(
        f"\n黄金集：{len(data['entries'])} 条人工标注 | 期望影响项 {total_expected} | "
        f"命中 {total_hit} | 影响项召回 {recall:.1%} | 失败 {len(failures)} 条"
    )
    out = ROOT / "tests/results/golden.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        json.dumps(
            {"entries": len(data["entries"]), "expected_items": total_expected,
             "hit_items": total_hit, "recall": recall, "failures": failures},
            ensure_ascii=False, indent=2,
        ),
        encoding="utf-8",
    )
    return 0 if not failures and recall >= 0.85 else 1


if __name__ == "__main__":
    sys.exit(main())

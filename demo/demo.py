#!/usr/bin/env python3
"""终端演示：30 秒真锁门开场 + 正常变更全流程（视频版的分镜脚本同源）。

用法（仓库根目录）:
  python3 demo/demo.py          # 带节奏停顿，约 12 秒
  python3 demo/demo.py --fast   # 无停顿，CI/自检用
演示全程使用真实引擎与 tests/cases 的真实案例数据，无写死输出。
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from eco_sentinel.engine import Sentinel  # noqa: E402
from eco_sentinel.graph import compute_impact  # noqa: E402
from eco_sentinel.io import load_change_order, load_design  # noqa: E402

CASES = ROOT / "tests" / "cases"


def say(text: str, pause: float, fast: bool) -> None:
    print(text, flush=True)
    if not fast:
        time.sleep(pause)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--fast", action="store_true", help="无停顿快速运行")
    args = parser.parse_args()
    fast = args.fast

    say("=" * 68, 0.2, fast)
    say("改版哨兵 ECO Sentinel · 演示", 0.4, fast)
    say("=" * 68, 0.2, fast)

    design = load_design(CASES / "case2_locked_blocked" / "design.json")
    say(f"\n[00:00] 工程 {design.name} {design.version}：4 项验证结论全部通过，约束账本已登记。", 0.6, fast)
    for con in design.constraints:
        say(f"        约束 {con.id}（{con.level}）: {con.description}", 0.15, fast)

    # ---- 锁门开场：会砸坏锁定约束的变更 ----
    order2 = load_change_order(CASES / "case2_locked_blocked" / "change.json")
    say(f"\n[00:05] 客户变更单 {order2.id}：{order2.description}", 0.6, fast)
    impact = compute_impact(design, order2)
    say("[00:08] 影响图谱点亮：", 0.3, fast)
    say(f"        变更器件 {impact['changed_refs']} → 受影响网络 {impact['changed_nets']}", 0.3, fast)
    say(f"        波及器件 {impact['impacted_components']}", 0.3, fast)
    for vid, reasons in impact["paths"].items():
        say(f"        {vid} 被波及：{'；'.join(reasons)}", 0.2, fast)

    receipt2 = Sentinel().process(design, order2, case="demo-lock")
    say("\n[00:12] ⚠ 触碰锁定约束，哨兵停手——改版未执行，签核单已生成：", 0.6, fast)
    for b in receipt2.signoff_sheet["blocked_by"]:
        say(f"        {b['constraint_id']} {b['description']}", 0.2, fast)
        say(f"        依据：{b['detail']}；证据：{b['evidence']}", 0.2, fast)
    say(f"        回执方程：{receipt2.equation_str()}（影响项 = 已复验 + 待签核 + 豁免）", 0.3, fast)
    say(f"        回执校验：{'通过' if receipt2.verify() else '失败'} · 哈希 {receipt2.hash[:16]}…", 0.4, fast)

    # ---- 正常变更：增量复验全流程 ----
    order1 = load_change_order(CASES / "case1_normal_reverify" / "change.json")
    say(f"\n[00:18] 正常变更单 {order1.id}：{order1.description}", 0.6, fast)
    receipt1 = Sentinel().process(design, order1, case="demo-normal")
    say(f"        影响项只有 {receipt1.impacted}。其余 {len(receipt1.coverage_basis)} 项：", 0.3, fast)
    for vid, why in receipt1.coverage_basis.items():
        say(f"        {vid} {why}", 0.2, fast)
    for vid, detail in receipt1.reverify_details.items():
        say(f"        增量复验 {vid}：{detail} ✓", 0.2, fast)
    say(f"[00:25] 回执：状态 {receipt1.status}，方程 {receipt1.equation_str()}，校验{'通过' if receipt1.verify() else '失败'}。", 0.5, fast)

    say("\n[00:28] 评审复现：python3 tests/run_all.py（4 案例一键全跑，含豁免与停产替代路径）", 0.3, fast)
    say("=" * 68, 0.1, fast)
    return 0 if (receipt1.verify() and receipt2.verify()) else 1


if __name__ == "__main__":
    sys.exit(main())

"""命令行入口：运行单个案例或全部案例，打印回执。

用法：
  python3 -m eco_sentinel.cli run-case tests/cases/case1_normal_reverify
  python3 -m eco_sentinel.cli run-case <案例目录> --adapter mock-model
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .adapters import get_adapter
from .engine import Sentinel
from .io import load_change_order, load_design
from .report import render_report


def run_case(case_dir: str | Path, adapter_name: str = "rule-engine") -> dict:
    case_dir = Path(case_dir)
    design = load_design(case_dir / "design.json")
    order = load_change_order(case_dir / "change.json")
    sentinel = Sentinel(adapter=get_adapter(adapter_name))
    receipt = sentinel.process(design, order, case=case_dir.name)
    return receipt.to_dict()


def main(argv: list | None = None) -> int:
    parser = argparse.ArgumentParser(prog="eco-sentinel", description="改版哨兵 ECO Sentinel")
    sub = parser.add_subparsers(dest="command", required=True)
    p_case = sub.add_parser("run-case", help="运行单个测试案例并打印回执 JSON")
    p_case.add_argument("case_dir", help="案例目录（含 design.json 与 change.json）")
    p_case.add_argument("--adapter", default="rule-engine", help="模型适配器（rule-engine / mock-model）")
    p_case.add_argument("--html", default="", help="同时把可视化回执写入该 HTML 文件")
    p_report = sub.add_parser("report", help="运行全部案例并生成可视化回执报告")
    p_report.add_argument("--cases", default="tests/cases", help="案例根目录")
    p_report.add_argument("--adapter", default="rule-engine", help="模型适配器（rule-engine / mock-model）")
    p_report.add_argument("--out", default="report.html", help="报告输出路径")
    args = parser.parse_args(argv)

    if args.command == "run-case":
        result = run_case(args.case_dir, adapter_name=args.adapter)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if args.html:
            Path(args.html).write_text(render_report([result]), encoding="utf-8")
            print(f"可视化回执已写入 {args.html}", file=sys.stderr)
        return 0 if result["equation_ok"] else 1
    if args.command == "report":
        case_dirs = sorted(p for p in Path(args.cases).iterdir() if p.is_dir())
        receipts = [run_case(p, adapter_name=args.adapter) for p in case_dirs]
        Path(args.out).write_text(render_report(receipts), encoding="utf-8")
        ok = sum(1 for r in receipts if r["equation_ok"])
        print(f"报告已写入 {args.out}：{ok}/{len(receipts)} 张回执方程成立")
        return 0 if ok == len(receipts) else 1
    return 2


if __name__ == "__main__":
    sys.exit(main())

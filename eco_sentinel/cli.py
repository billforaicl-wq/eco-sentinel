"""命令行入口：运行单个案例或全部案例，打印回执。

用法：
  python3 -m eco_sentinel.cli run-case tests/cases/case1_normal_reverify           # 完整回执 JSON
  python3 -m eco_sentinel.cli run-case tests/cases/case1_normal_reverify --brief   # 只看结论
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
from .term_view import lines


def run_case(case_dir: str | Path, adapter_name: str = "rule-engine") -> dict:
    case_dir = Path(case_dir)
    design = load_design(case_dir / "design.json")
    order = load_change_order(case_dir / "change.json")
    sentinel = Sentinel(adapter=get_adapter(adapter_name))
    receipt = sentinel.process(design, order, case=case_dir.name)
    return receipt.to_dict()


def brief(case_dir: str | Path, receipt: dict) -> str:
    """回执的终端摘要（变更单直接给出改动，没有经过模型）。"""
    design, order = load_design(Path(case_dir) / "design.json"), load_change_order(Path(case_dir) / "change.json")
    now = {c.ref: c for c in design.components}
    targets = [{"refdes": ch.ref, "from_val": now[ch.ref].params.get(ch.param) if ch.param else now[ch.ref].part,
                "to_val": ch.new if ch.param else ch.new_part} for ch in order.changes if ch.ref in now]
    return "\n".join(lines({"utterance": order.description, "heard": "变更单  ", "mode": "没有经过模型",
                            "intent": {"targets": targets}, "receipt": receipt,
                            "replacements": {ch.ref: ch.new_part for ch in order.changes if ch.new_part}
                            if receipt["status"].startswith("READY") else None}, design, color=sys.stdout.isatty()))


def main(argv: list | None = None) -> int:
    try:
        return _main(argv)
    except (OSError, ValueError) as e:  # 文件不在、JSON 写坏、字段类型不对
        print(f"读不了，没有出回执：{e}", file=sys.stderr)
        return 2


def _main(argv: list | None) -> int:
    parser = argparse.ArgumentParser(prog="eco-sentinel", description="改版哨兵 ECO Sentinel")
    sub = parser.add_subparsers(dest="command", required=True)
    p_case = sub.add_parser("run-case", help="运行单个测试案例并打印回执 JSON")
    p_case.add_argument("case_dir", help="案例目录（含 design.json 与 change.json）")
    p_case.add_argument("--adapter", default="rule-engine", help="模型适配器（rule-engine / mock-model）")
    p_case.add_argument("--html", default="", help="同时把可视化回执写入该 HTML 文件")
    p_case.add_argument("--brief", action="store_true", help="只打印结论，不打印整份 JSON")
    p_report = sub.add_parser("report", help="运行全部案例并生成可视化回执报告")
    p_report.add_argument("--cases", default="tests/cases", help="案例根目录")
    p_report.add_argument("--adapter", default="rule-engine", help="模型适配器（rule-engine / mock-model）")
    p_report.add_argument("--out", default="report.html", help="报告输出路径")
    args = parser.parse_args(argv)

    if args.command == "run-case":
        result = run_case(args.case_dir, adapter_name=args.adapter)
        print(brief(args.case_dir, result) if args.brief else json.dumps(result, ensure_ascii=False, indent=2))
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

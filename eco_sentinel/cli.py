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
    args = parser.parse_args(argv)

    if args.command == "run-case":
        result = run_case(args.case_dir, adapter_name=args.adapter)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result["equation_ok"] else 1
    return 2


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Skill 薄封装入口：只转发仓库既有命令，不复制引擎逻辑。

用法（仓库根目录）：
  python3 skill/eco-sentinel/scripts/run_eco.py reproduce
  python3 skill/eco-sentinel/scripts/run_eco.py case <案例目录>
  python3 skill/eco-sentinel/scripts/run_eco.py live [--only D1]
  python3 skill/eco-sentinel/scripts/run_eco.py replay
退出码透传被转发命令；未知子命令退出 2。
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__, file=sys.stderr)
        return 2
    cmd, rest = argv[0], argv[1:]
    if cmd == "reproduce":
        args = ["bash", "reproduce.sh", *rest]
    elif cmd == "case":
        if not rest:
            print("case 需要案例目录，如 tests/cases/case6_real_rev3_reverify", file=sys.stderr)
            return 2
        args = [sys.executable, "-m", "eco_sentinel.cli", "run-case", *rest]
    elif cmd == "live":
        args = [sys.executable, "tools/demo_live.py", "--live", *rest]
    elif cmd == "replay":
        args = [sys.executable, "tools/demo_live.py", "--replay",
                "docs/demo-replay-rev3.json", *rest]
    else:
        print(f"未知子命令 {cmd}（reproduce/case/live/replay）", file=sys.stderr)
        return 2
    return subprocess.run(args, cwd=ROOT).returncode


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

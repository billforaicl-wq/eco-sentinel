#!/bin/bash
# 改版哨兵 ECO Sentinel 一键复现：全部测试案例 + 模型输出门 + 扰动召回基准 + 可视化回执报告
# 用法：bash reproduce.sh   （需 Python ≥ 3.10，无第三方依赖；Windows 在 Git Bash 里跑）
set -e
cd "$(dirname "$0")"
export PYTHONUTF8=1
PY=""
for p in python3 python py; do  # Windows 上 python3 可能只是应用商店的占位程序，要真跑得起来才算
  if "$p" -c 'import sys; sys.exit(sys.version_info < (3, 10))' >/dev/null 2>&1; then PY="$p"; break; fi
done
if [ -z "$PY" ]; then echo "没找到 Python 3.10 或更新的版本" >&2; exit 1; fi
echo "== 1/4 全部测试案例 =="
"$PY" tests/run_all.py
echo "== 2/4 模型输出门、落板闸门、台账与可视化回执的测试 =="
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT; ALL="真机证据复算"
( "$PY" tools/eda_gate.py docs/evidence/acceptance-20261228 >"$T/$ALL" 2>&1 && touch "$T/$ALL.ok" ) &
for f in tests/test_*.py; do  # 每个文件一个进程，同时跑；新加的测试文件不用再登记
  t="$(basename "$f" .py)"; ALL="$ALL $t"
  if grep -q "unittest.TestCase" "$f"; then set -- -m unittest "tests.$t"; else set -- "$f"; fi
  ( "$PY" "$@" >"$T/$t" 2>&1 && touch "$T/$t.ok" ) &
done
echo "$(echo $ALL | wc -w | tr -d ' ') 组同时在跑"; wait
BAD=""
for t in $ALL; do echo "-- $t"; cat "$T/$t"; [ -e "$T/$t.ok" ] || BAD="$BAD $t"; done  # 没留下 .ok 的都算没通过
if [ -n "$BAD" ]; then echo "没通过：$BAD" >&2; exit 1; fi
echo "== 3/4 扰动召回基准（召回门 ≥85%）+ 人工标注黄金集 =="
"$PY" tests/perturbation_bench.py
"$PY" tests/golden_set.py
echo "== 4/4 生成可视化回执报告 =="
"$PY" -m eco_sentinel.cli report --out report.html
echo "完成：用浏览器打开 report.html 即可逐项核对回执方程与复验读数。"

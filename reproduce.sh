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
echo "== 2/4 模型输出门与可视化回执单元测试 =="
"$PY" -m unittest tests.test_engine
"$PY" -m unittest tests.test_p0_final_review
"$PY" -m unittest tests.test_p0_round2
"$PY" -m unittest tests.test_eda_apply
"$PY" -m unittest tests.test_opus56
"$PY" -m unittest tests.test_demo_live
"$PY" -m unittest tests.test_arch_final_p0
"$PY" -m unittest tests.test_ledger_scoring
"$PY" -m unittest tests.test_arch_round3
"$PY" -m unittest tests.test_coverage_basis
"$PY" -m unittest tests.test_zero_diff
"$PY" -m unittest tests.test_speech
"$PY" -m unittest tests.test_bad_input
"$PY" -m unittest tests.test_landing
"$PY" -m unittest tests.test_ledger_vendors
"$PY" -m unittest tests.test_ledger_honesty
"$PY" -m unittest tests.test_import_board
"$PY" -m unittest tests.test_docs
"$PY" tools/eda_gate.py docs/evidence/acceptance-20261228
"$PY" tests/test_schema_gate.py
"$PY" tests/test_report.py
echo "== 3/4 扰动召回基准（召回门 ≥85%）+ 人工标注黄金集 =="
"$PY" tests/perturbation_bench.py
"$PY" tests/golden_set.py
echo "== 4/4 生成可视化回执报告 =="
"$PY" -m eco_sentinel.cli report --out report.html
echo "完成：用浏览器打开 report.html 即可逐项核对回执方程与复验读数。"

#!/bin/bash
# 改版哨兵 ECO Sentinel 一键复现：全部测试案例 + 模型输出门 + 扰动召回基准 + 可视化回执报告
# 用法：bash reproduce.sh   （需 Python ≥ 3.10，无第三方依赖）
set -e
cd "$(dirname "$0")"
echo "== 1/4 全部测试案例 =="
python3 tests/run_all.py
echo "== 2/4 模型输出门与可视化回执单元测试 =="
python3 -m unittest tests.test_engine
python3 -m unittest tests.test_p0_final_review
python3 -m unittest tests.test_p0_round2
python3 -m unittest tests.test_eda_apply
python3 -m unittest tests.test_opus56
python3 -m unittest tests.test_demo_live
python3 -m unittest tests.test_arch_final_p0
python3 -m unittest tests.test_ledger_scoring
python3 -m unittest tests.test_arch_round3
python3 -m unittest tests.test_coverage_basis
python3 -m unittest tests.test_zero_diff
python3 -m unittest tests.test_speech
python3 -m unittest tests.test_ledger_vendors
python3 tools/eda_gate.py docs/evidence/acceptance-20261228
python3 tests/test_schema_gate.py
python3 tests/test_report.py
echo "== 3/4 扰动召回基准（召回门 ≥85%）+ 人工标注黄金集 =="
python3 tests/perturbation_bench.py
python3 tests/golden_set.py
echo "== 4/4 生成可视化回执报告 =="
python3 -m eco_sentinel.cli report --out report.html
echo "完成：用浏览器打开 report.html 即可逐项核对回执方程与复验读数。"

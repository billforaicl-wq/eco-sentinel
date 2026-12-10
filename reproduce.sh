#!/bin/bash
# 改版哨兵 ECO Sentinel 一键复现：跑全部测试案例 + 生成可视化回执报告
# 用法：bash reproduce.sh   （需 Python ≥ 3.10，无第三方依赖）
set -e
cd "$(dirname "$0")"
echo "== 1/3 全部测试案例 =="
python3 tests/run_all.py
echo "== 2/3 可视化回执单元测试 =="
python3 tests/test_report.py
echo "== 3/3 生成可视化回执报告 =="
python3 -m eco_sentinel.cli report --out report.html
echo "完成：用浏览器打开 report.html 即可逐项核对回执方程与复验读数。"

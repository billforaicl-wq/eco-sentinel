#!/usr/bin/env bash
# 录制环境一键预备（Mac 终端跑一次）。
# 做四件事：①从干净基线复制录制副本（英文路径，录坏重跑本脚本恢复）
# 基线须是未换料干净态（R3/R4=4701、U6 只在 PCB）；lceda-b0b1/run1 已跑完
# B1 是 2201 态，照它备副本落板段无变化可拍（2026-12-26 验收查出）。
# ②打印三条口语演示命令 ③打开 EDA 副本 ④打印录制顺序。
# 不自动改板、不自动录屏；落板动作录制时按分镜真实执行。
set -euo pipefail

BASE="${ECO_B0_BASE:-$HOME/Desktop/01 项目文件夹/嘉立创改版哨兵/lceda-smoke/rev3-4layer-copy}"
REC="${ECO_REC_DIR:-$HOME/lceda-record}"
REPO="$(cd "$(dirname "$0")/.." && pwd)"

echo "== 1/4 干净录制副本 =="
if [ ! -d "$BASE" ]; then
  echo "找不到干净基线目录: $BASE（或用 ECO_B0_BASE 指定未换料干净副本）" >&2; exit 1
fi
rm -rf "$REC"
mkdir -p "$REC"
cp -R "$BASE"/. "$REC"/
echo "副本就绪: $REC（干净态：R3/R4=4701、U6 只在 PCB，落板时执行器补 U6；录坏重跑本脚本恢复）"
ls "$REC"/prompt-badge-4layer.eprj3 >/dev/null || { echo "副本缺 prompt-badge-4layer.eprj3，基线不对" >&2; exit 1; }

echo "== 2/4 终端演示命令（录制时逐条跑，字号先放大） =="
if [ -n "${GEMINI_API_KEY:-}" ]; then
  echo "GEMINI_API_KEY 已注入本终端（只报有无、不显示值），demo_live --live 可跑"
else
  echo "警告: 本终端无 GEMINI_API_KEY，demo_live --live 会报错退出。" >&2
  echo "录前在本终端 export GEMINI_API_KEY=<从密码管理器取的免费层key>（不写文件不进仓），或改录 --replay 并口播标注重放。" >&2
fi
cat <<EOF
cd "$REPO"
python3 tools/demo_live.py --live --only D1   # 合规换料 READY+换料清单
python3 -m eco_sentinel.cli run-case tests/cases/case7_real_rev3_chain_lock  # C10间接触锁 BLOCKED 10=0+10+0（U4备用: demo_live --only D2）
python3 tools/eda_executor.py --project ~/lceda-record/prompt-badge-4layer.eprj3 --receipt receipt.json --change change.json --design tests/cases/case6_real_rev3_reverify/design.json --session <SID>  # READY回执落板（干净态不加 --b1，执行器先补U6再换料）
bash reproduce.sh                              # 收尾全过定格
EOF

echo "== 3/4 打开 EDA =="
if [ -d "/Applications/嘉立创EDA(专业版).app" ]; then
  open -a "嘉立创EDA(专业版)" "$REC" || open -a "嘉立创EDA(专业版)"
  echo "EDA 已拉起，在工程列表打开 $REC 里的副本工程（暗黑主题）"
else
  echo "未找到嘉立创EDA(专业版).app，请手动打开后载入 $REC 副本" >&2
fi

echo "== 4/4 录制顺序（分镜 仓外分镜定版） =="
cat <<'EOF'
0-10s 开板全景 → 10-40s 落板段(连续不剪20-25s) → 40-58s 触锁段
→ 58-72s BOM+DRC对账 → 72-84s reproduce定格
鼠标不入镜；关通知；1920x1080；等待标倍速。
口播以定版稿为准；增量通过不等于可投板，闸门恒HOLD。
EOF
echo "RECORD_PREP_DONE"

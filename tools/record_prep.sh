#!/usr/bin/env bash
# 录制环境一键预备（Bill 录时在 Mac 终端跑一次即可）。
# 做四件事：①从 B0 基线复制干净录制副本（英文路径，录坏重跑本脚本恢复）
# ②打印三条口语演示命令 ③打开 EDA 副本 ④打印录制顺序与禁说提醒。
# 不自动改板、不自动录屏；落板动作录制时按分镜真实执行。
set -euo pipefail

BASE="${ECO_B0_BASE:-$HOME/lceda-b0b1/run1}"
REC="${ECO_REC_DIR:-$HOME/lceda-record}"
REPO="$(cd "$(dirname "$0")/.." && pwd)"

echo "== 1/4 干净录制副本 =="
if [ ! -d "$BASE" ]; then
  echo "找不到 B0 基线目录: $BASE（先跑 B0，或用 ECO_B0_BASE 指定）" >&2; exit 1
fi
rm -rf "$REC"
mkdir -p "$REC"
cp -R "$BASE"/. "$REC"/
echo "副本就绪: $REC（B0 态：U6 已补、R3/R4=4701；录坏重跑本脚本恢复）"

echo "== 2/4 终端演示命令（录制时逐条跑，字号先放大） =="
cat <<EOF
cd "$REPO"
python3 tools/demo_live.py --live --only D1   # 合规换料 READY+换料清单
python3 tools/demo_live.py --live --only D2   # U4 换 5V 触锁 BLOCKED
python3 tools/eda_executor.py --project ~/lceda-record/rev3-copy.eprj3 --receipt receipt.json --change change.json --design tests/cases/case6_real_rev3_reverify/design.json --session <SID> --b1  # READY回执落板一条命令
bash reproduce.sh                              # 收尾全过定格
EOF

echo "== 3/4 打开 EDA =="
if [ -d "/Applications/嘉立创EDA(专业版).app" ]; then
  open -a "嘉立创EDA(专业版)" "$REC" || open -a "嘉立创EDA(专业版)"
  echo "EDA 已拉起，在工程列表打开 $REC 里的副本工程（暗黑主题）"
else
  echo "未找到嘉立创EDA(专业版).app，请手动打开后载入 $REC 副本" >&2
fi

echo "== 4/4 录制顺序（分镜 docs/share-video-gemini-final-20261224.md） =="
cat <<'EOF'
0-10s 开板全景 → 10-40s 落板段(连续不剪20-25s) → 40-58s 触锁段
→ 58-72s BOM+DRC对账 → 72-84s reproduce定格
鼠标不入镜；关通知；1920x1080；等待标倍速。
禁说：三家横评/嘉立创已适配/不改崩/100%召回/可投板/自动改板。
EOF
echo "RECORD_PREP_DONE"

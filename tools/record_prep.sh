#!/usr/bin/env bash
# 录制环境一键预备（Mac 终端跑一次）。
# 做四件事：①从干净基线复制录制副本（英文路径，录坏重跑本脚本恢复）
# 基线须是未换料干净态（R3/R4=4701、U6 只在 PCB）；lceda-b0b1/run1 已跑完
# B1 是 2201 态，照它备副本落板段无变化可拍（2026-12-26 验收查出）。
# ②打印三条口语演示命令 ③打开 EDA 副本 ④打印录制顺序。
# 不自动改板、不自动录屏；落板动作录制时按分镜真实执行。
set -euo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
BASE="${ECO_B0_BASE:-$REPO/../lceda-smoke/rev3-4layer-copy}"
REC="${ECO_REC_DIR:-$HOME/lceda-record}"

echo "== 1/4 干净录制副本 =="
if [ ! -d "$BASE" ]; then
  echo "找不到干净基线目录: $BASE（或用 ECO_B0_BASE 指定未换料干净副本）" >&2; exit 1
fi
if [ -e "$REC" ] && [ ! -f "$REC/prompt-badge-4layer.eprj3" ]; then
  echo "$REC 已经存在，但不是录制副本，不敢清空；请换一个 ECO_REC_DIR" >&2; exit 1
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
# ① 触锁：看着无害的一颗电容（真模型）
python3 tools/demo_live.py --live --say "把C10从100nF降到10nF" --emit /tmp/eco/c10
#    真 PCB 画布上逐个框出 10 条要重签的结论（只看不改；--clear 清掉）
python3 tools/eda_spotlight.py --receipt /tmp/eco/c10/receipt.json --change /tmp/eco/c10/change.json --design tests/cases/case6_real_rev3_reverify/design.json --session <SID>
# ② 合规：真模型 → READY → 写出交接文件
python3 tools/demo_live.py --live --say "把R3 R4从4.7kΩ换成2.2kΩ" --emit /tmp/eco/r34
# ③ 落板：人工输入确认语 → 换料 → 关掉重开 → 对账（底板已补过 U6 时加 --b1）
#    想先摆好窗口：lceda-pro open --path "$REC/prompt-badge-4layer.eprj3" --headless false，把返回的 sessionId 接在 --session 后面
python3 tools/eda_executor.py --project "$REC/prompt-badge-4layer.eprj3" --receipt /tmp/eco/r34/receipt.json --change /tmp/eco/r34/change.json --design tests/cases/case6_real_rev3_reverify/design.json --out /tmp/eco/apply
# ④ 收尾
bash reproduce.sh
# 可选：先做一块已补 U6 的录制底板，落板时画面里只有 R3/R4 在变
python3 tools/eda_executor.py --prep-base --project "$REC/prompt-badge-4layer.eprj3" --design tests/cases/case6_real_rev3_reverify/design.json --out /tmp/eco/base
EOF

echo "== 3/4 打开 EDA =="
if [ -d "/Applications/嘉立创EDA(专业版).app" ]; then
  open -a "嘉立创EDA(专业版)" "$REC" || open -a "嘉立创EDA(专业版)"
  echo "EDA 已拉起，在工程列表打开 $REC 里的副本工程（暗黑主题）"
else
  echo "未找到嘉立创EDA(专业版).app，请手动打开后载入 $REC 副本" >&2
fi

echo "== 4/4 录前检查 =="
echo "底板确认：PCB 里 2.2k 料号应为 0 处 → 实际 $(grep -c 0402WGF2201TCE "$REC/pcb/PCB1.epcb2" || true) 处"
echo "关通知、菜单栏时钟打开秒显示、录屏工具里取消显示指针；增量通过不等于可投板，闸门恒 HOLD。"
echo "RECORD_PREP_DONE"

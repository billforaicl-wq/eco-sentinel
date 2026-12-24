# EDA 落板干净基线 B0/B1 方案（Opus5.6 终审，2026-12-22）

现状（2026-12-22 Mac 实跑）：B0/B1 干净基线连跑两次通过（见下证据包）。此前 full1 干净副本 importChanges 丢 U6（295→294）、full6 脏副本补回，为方案来源。DRC 1→0 不证明 U6 恢复（294 件 DRC 也为 0），
U6 在位只认 BOM 对账。先删 U6 记录再对账=改基线迁就工具，禁止；
restored 豁免已从 reconcile_bom 删除。

## B0（单独一步，只补 U6）
干净副本（英文路径、核哈希）只做：原理图 add U6 同系统库器件
（sch_SourcePrimitiveComponent.add，系统库 libraryUuid）→
waitForAllDocsConsistent → importChanges → modify 回备份位姿 →
pcb/sch 分别保存 → 关会话读磁盘 → 冷启动重导 BOM/网表/DRC。
验收：与干净基线按位号比，只多 U6 一件（原理图侧），PCB 件数与
位姿与基线一致，其余零变化。任一 ok:false 立即停。

## B1（在 B0 基线上只换料）
以 B0 产物为基线，只换回执驱动清单（READY+哈希闸门生成，如
R3/R4 换 2.2k）：replace → waitForAllDocsConsistent → 开 PCB
importChanges（推断 U6 不动，动了停手）→ 保存 → 关会话读盘 →
冷启动重导对账：只变目标器件、U6 零变化无豁免、网络一致、
DRC 差分展示（fab_gate 恒 HOLD）。

## 落盘验证
关会话读磁盘 + 冷启动重导两边对上、按位号比；须覆盖拦截用例：
丢 U6 拦截、没存上拦截、过孔挪 1 拦截、少报 R4 拦截。
B0/B1 已连跑两次通过；原始证据包见 docs/evidence/b0b1/（BOM/网表/DRC 原始输出、工程哈希、时间）。12-26 晚验收从干净副本口语到落板对账再连跑两次。

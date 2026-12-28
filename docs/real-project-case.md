# 真实大工程拦截案例：嘉立创官方 rev3-4layer（2026-12-16）

P0-1 里程碑：真实工程建图 + 触锁拦截 + 合规增量复验 + 连锁触锁名场面，
作 12 月分享片实机演示母板。真实运行、真实回执，不造假。

## 工程来源与量级

- 来源（公开、零成本）：嘉立创官方仓
  https://github.com/easyeda/using-easyeda-cli-to-design-pcb-with-ai
  `board/rev3-4layer/`（提示符徽章 Prompt Badge，四层板，
  32×8 LED 点阵 + CH32V203C8T6 主控 + HT16K33A×2 + LSM6DS3TR-C IMU
  + USB-C 供电/通信，96.5×49.5mm）。
- 获取方式：只读解析 `pcb/PCB1.epcb2` 的 PCB 文档段
  （COMPONENT/ATTR/PAD_NET 记录）提取位号、型号、焊盘-网络连接；
  不写回、不修改工程文件（编辑器或 Agent 正在操作时不要同时改文件，
  本案例为只读离线解析副本；CLI 只读探针已于 2026-12-16 在 Mac
  EDA 专业版跑通（网表 74/BOM 295/DRC 导出对账一致），未固化进仓）。
- 构建脚本：`tools/build_real_case.py`（可复现：传入 PCB1.epcb2 路径
  重新生成两案例的 design.json/change.json）。
- 量级：**295 个器件**（官方口径 294 + U6 嘉立创二维码；
  LED×256、C×17、R×9、U×6、SW×3、J×2、Y×1、F×1）、
  **74 个命名网络**、719 条焊盘-网络连接。
- 约束账本 5 条、验证账本 13 项：**我方 2026-12-16 依据器件型号与
  网络连接所做标注，非官方结论**；参数由型号编码解码
  （5101=5.1kΩ、4701=4.7kΩ、1002=10kΩ、0402CG200J=20pF、
  ME6211C33=3.3V）；成本未定价（cost=0，不做 BOM 成本判定）。

## 用例 1：触锁拦截（case5_real_rev3_locked）

变更单 ECO-REAL-001：AI 建议统一供电电压，稳压器 U4 由
ME6211C33（3.3V）换成 5.0V 变体 ME6211C50，声明影响网络 3V3/5V。

实跑结果（`python3 -m eco_sentinel.cli run-case tests/cases/case5_real_rev3_locked`）：

- 状态 `BLOCKED_PENDING_SIGNOFF`，改版未执行（applied=false），
  投板闸门 HOLD。
- 签核单拦截约束 `C-PWR-3V3`（3V3 电源轨锁定 3.3V±5%）：
  「U4.voltage_v=5.0，要求 3.3±0.165」。
- 影响项 12/13（电源轨分级特判二跳波及 V-KEY/V-OSC）：V-PWR-3V3、V-PWR-5V、V-I2C1、V-I2C2、V-LED-L、
  V-LED-R、V-IMU、V-MCU、V-BOOT、V-KEY、V-OSC、V-DECOUPLE-3V3 全部进待签核；
  回执方程 `12 = 0 + 12 + 0`。
- 未波及沿用原结论 1 项：V-USB-CC；模型外未覆盖 0 项。
- 回执哈希 `5a13ece11e27358fb45010511733f7817824f0c2018ed01c7fef09f0fac49fba`
  （由当前代码复算，tests/test_arch_round3.py 会逐次核对），
  设计快照哈希 `d2efa5d8a08292e03426e492bd142100948d4fcc08cb5f0ad632ca4dd69ede93`。

## 用例 2：合规增量复验（case6_real_rev3_reverify）

变更单 ECO-REAL-002：I2C1 上拉电阻 R3/R4 由 4.7kΩ 换料为 2.2kΩ
（0402WGF2201TCE，SDA/SCL 成对），改善上升沿，声明影响网络 SDA1/SCL1。
只改参数值不改料号 BOM 仍采购 4.7k，故本案例为换料案例（2026-12-22 二轮审修正）。

实跑结果：

- 状态 `READY`，增量状态 PASS，改版已执行；投板闸门仍 HOLD
  （未接全量 DRC/DFM，增量通过 ≠ 可直接投板）。
- 影响项 5/13，全部增量复验通过：V-I2C1（R3/R4=2200Ω ∈ [1.7k,10k]，
  上拉接 5V 轨按 5.5V 上限下限 Rp(min)=(5.5-0.4)/3mA=1.7kΩ）、
  V-PWR-5V、V-LED-L、V-IMU、V-MCU（后四项因 SDA1/SCL1 波及 U1/U2
  被保守计入，复验确认不变）；回执方程 `5 = 5 + 0 + 0`。
- 其余 8 项标「模型外·未覆盖」（V-BOOT、V-I2C2、V-KEY、V-LED-R、
  V-OSC、V-PWR-3V3、V-USB-CC、V-DECOUPLE-3V3）：传播边界外可达但二阶邻域未覆盖，
  不计为未受影响——模型没算到不等于确认安全。
- 回执哈希 `309300e0c4a60e85bfece515ea6b6162b4a15bf255d4dc1672fb70fe8b3038a7`
  （由当前代码复算，tests/test_arch_round3.py 会逐次核对）。

## 用例 3：连锁触锁名场面（case7_real_rev3_chain_lock，2026-12-16 复盘新增）

变更单 ECO-REAL-003：AI 降本建议把 C10 去耦电容容值由 100nF 改为
10nF，同封装、同位置，AI 自评「不影响功能」，变更单未声明任何
受影响网络（affects_nets 为空）。

哨兵沿图谱追踪：C10 并联在 3V3 电源轨上（去耦电容）→ 容值真变
触发电源轨分级特判 → 二跳波及锁定锚点 U4（C-PWR-3V3）与下游
I2C/晶振/IMU/启动/按键结论。实跑结果：

- 状态 `BLOCKED_PENDING_SIGNOFF`，改版未执行，投板闸门 HOLD。
- 签核单拦截 `C-PWR-3V3`，种类「间接触锁（经电源/时钟网二跳
  波及锁定锚点）」：`C10 -> ['3V3'] -> U4`。
- 影响项 10/13 全部进待签核，方程 `10 = 0 + 10 + 0`；沿用原结论
  3 项（V-LED-L、V-LED-R、V-USB-CC），模型外未覆盖 0 项。
- 回执哈希 `b8c4d0a50668ea3daabc717614e32b9dad9be84db4eed468e60e5a6467fd7bc3`
  （由当前代码复算，tests/test_arch_round3.py 会逐次核对）。去耦方向判断：C10 同值/加大
  （100→100/220nF）不锁、复验通过，只有容值减小才间接触锁。
- 这正是与 Diff 工具的分野：Diff 只看「一颗电容容值变了」，
  哨兵在落板前拦停「并联在锁定电源轨上的电容容值减小，须签核」，
  并列出 13 条旧结论里哪 10 条要重签、哪 3 条可以沿用。

## 未覆盖 / 漏报清单（公开）

- 约束与验证账本为我方标注（13 项），不是官方验证结论；
  真实工程召回率未测（无独立人工真值集，门槛 85% 待后续标注集）。
- 未覆盖：DRC/DFM 几何规则、热/EMC/信号完整性、LED 电流与亮度、
  USB 枚举与台架现象、BOM 成本（未定价）、封装 3D/机械干涉。
- 影响传播：二阶邻域 + 电源/时钟网分级特判二跳（轨压/容值真变
  才触发，等效替代不连坐）+ 同层空间邻近边（包围盒边距 ≤2mm，
  需坐标登记，本工程未提取坐标故空间边未启用）；affects_nets
  只能扩大不能缩小，AI 少报挡不住图谱推导。用例 2 的 7 项
  「模型外·未覆盖」为传播边界外保守标记。
- 未连接焊盘（空网络，如 U1 未用引脚）不入图；U6 二维码无焊盘网络。

## 视频 facts 数据（供 facts.md 引用，每句上屏文字出处即本文件）

- 工程：嘉立创官方 rev3-4layer 提示符徽章，四层板，295 器件、74 网络。
- 触锁拦截：U4 换 5V 变体被 C-PWR-3V3 锁门，12/13 验证项待签核，
  方程 12 = 0 + 12 + 0，改版未执行。
- 连锁触锁：C10 去耦 100nF→10nF（AI 自评无害、未声明影响面）
  经 3V3 二跳触锁 C-PWR-3V3，10/13 待签核，方程 10 = 0 + 10 + 0；
  C10 同值/加大不锁（方向判断）。
- 合规复验：R3 上拉 4.7k→2.2k，5/13 项增量复验全过，
  方程 5 = 5 + 0 + 0，8 项模型外未覆盖如实标注，投板闸门恒 HOLD。
- 复现命令：`bash reproduce.sh`（7/7 案例通过，含本三案例）；
  单跑：`python3 -m eco_sentinel.cli run-case tests/cases/case5_real_rev3_locked`
  `.../case6_real_rev3_reverify` 与 `.../case7_real_rev3_chain_lock`；可视化回执 `report.html` 含两张真实回执。

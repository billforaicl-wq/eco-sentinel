# 改版哨兵 ECO Sentinel

#嘉立创EDA AI生态热身赛

**对比工具告诉你改了什么，它告诉你什么不能再信。**

板子验证过一遍，又要改一颗料。以前确认过的结论，哪些还能用，哪些要重新确认？改版哨兵沿着网表逐条找出来：
受影响的要重签，锁死的约束碰到就停，没人点头不往下走。对应官方挑战方向「AI 辅助工程改版」。

## 只改一颗电容

嘉立创官方四层板，295 个器件、74 个网络。把去耦电容 C10 从 100nF 降到 10nF，同封装、同位置，看着没什么影响：

```text
原话      AI 降本建议：C10 去耦电容容值由 100nF 改为 10nF，同封装、同位置，AI 自评不影响功能
变更单    C10 100 → 10   没有经过模型
本地核对  变更单通过校验 ✓
触到的锁  C-PWR-3V3  3V3 电源轨锁定 3.3V±5%
旧结论    共 13 条：要重签 10 ｜ 已复验 0 ｜ 未判定 2 ｜ 沿用 1
  要重签  启动配置下拉 10kΩ · 3V3 去耦电容 C10 容值 · I2C1 总线上拉 · I2C2 总线上拉 · IMU SPI 接口 · 按键接口 · 主控接口 · 12MHz 晶振负载电容 · 3V3 电源轨稳压 · 5V 轨供电
  未判定  左半屏 LED 矩阵驱动 · 右半屏 LED 矩阵驱动   走得到但没复算
  沿用    USB-C CC 下拉 5.1kΩ   走遍 292 件 71 网，碰不到它依赖的 CC1、CC2（连接器 J1 各脚在板内互不导通）
回执      BLOCKED  10 = 0 + 10 + 0   哈希 538e66da501a   投板闸门 HOLD
换料清单  没有。工程没有被改动
```

C10 并在锁死的 3V3 电源轨上。去耦变弱，挂在这条轨上的 10 条旧结论都得重新确认，所以停手，工程一个字没改。

再看一处能放行的：把 R3、R4 两颗上拉电阻从 4.7kΩ 换成 2.2kΩ。受影响的 5 条重算后都在范围内，
回执 READY；另有 7 条走得到但没复算，如实标成「未判定」。
然后在嘉立创EDA 专业版里真的换料、存盘、关掉工程、重新打开，再导出一遍逐脚比：**717 个引脚，接线变化 0 处，
料号只有 R3、R4 变了**，连跑两次结果相同。原始导出就在仓里，下面第二条命令可以自己复算。

放行只说明算得到的那几条处理完了。能不能投板始终由人决定，投板闸门恒为 HOLD。

## 安装，然后自己验一遍

需要 Python 3.10 以上，不用装任何依赖，也不用装 EDA。Windows 请在 Git Bash 里运行，`python3` 不可用就换成 `python`。

```bash
git clone https://github.com/billforaicl-wq/eco-sentinel.git
cd eco-sentinel
```

| 想验什么 | 命令 |
|---|---|
| 上面那颗电容的判定 | `python3 -m eco_sentinel.cli run-case tests/cases/case7_real_rev3_chain_lock --brief` |
| 真机换料前后，清单外的器件、接线、走线零差异 | `python3 tools/eda_gate.py docs/evidence/acceptance-20261228` |
| 一句话进、回执出（重放留档的模型输出，画面标 REPLAY） | `python3 tools/demo_live.py --replay docs/demo-replay-rev3.json` |
| 全部测试，并生成可视化回执 `report.html`（约半分钟） | `bash reproduce.sh` |

## 它怎么判

1. **图谱是眼。** 器件和网络连成一张图，从改动的那颗料出发，经过哪条网、碰到哪条旧结论，路径逐条写出来。
2. **锁门是盾。** 约束分锁定、可调、自由三级。碰到锁定的就停手出签核单，工程不动。
3. **复验是刀。** 只重算被牵连的结论。没牵连的再全图搜一遍：走得到但没算的标「未判定」，走遍全图也碰不到的才叫「沿用」，每条都写依据。
4. **方程是证。** 影响 = 已复验 + 待签核 + 豁免，按编号一一对上，不多不少。回执带 SHA-256，绑定设计、变更单和引擎版本，改一个字就对不上。
   哈希只证明没被改过，不证明结论正确，也不是签名。

## 用大模型听懂一句话

神经符号解耦：**语义归大模型，风控归确定性规则。** 大模型听懂人话，把一句变更起草成结构化意图，并标出每一项的原文出处；
放不放行由网表证据和规则决定。意图里的每一项都要对得上：位号在板上、原值等于现值、新值出自原话、提到的器件一个不漏。
改动那句话和它后面的话，逐词都要认识，不认识就停手问你。

| 你说 | 它怎么做 |
|---|---|
| 把R3 R4从4.7kΩ换成2.2kΩ | READY，给出换料清单 |
| 把U4换成5V输出的稳压器，3.3V改成5V供电 | 碰到 3V3 的锁，停手，12 条待签核 |
| 板子有点热，帮我优化一下 | 信息不足，列出缺什么，不猜 |
| 记着把R3 R4从4.7kΩ换成2.2kΩ，等我通知 | 「记着」没看懂，停手，请你直说 |

```bash
export ZHIPU_API_KEY=你的Key       # 国内直连：智谱免费型号。腾讯、讯飞、火山、阿里云、DeepSeek 也能接
python3 tools/demo_live.py --live --vendor zhipu --say "把C10从100nF降到10nF"

export GEMINI_API_KEY=你的Key      # 或者 Google AI Studio 免费层，不用写 --vendor
python3 tools/demo_live.py --live --say "把C10从100nF降到10nF"
```

没有 Key 或连不上就报错退出，不会悄悄换成重放。可能花钱的型号，不写明同意就不发请求。
每家的 Key 去哪领、要加什么开关、实测成绩怎么算，见 [多模型台账](docs/model-ledger.md)。
**当前版本还没有哪家跑满 12 题，不报厂商数。**

## 用自己的板子

工程存成 `.eprj3` 文件夹格式，不用开 EDA：

```bash
python3 tools/import_board.py --epcb2 我的板子/pcb/PCB1.epcb2 --out boards/mine --by 你的名字
python3 tools/demo_live.py --live --design boards/mine/design.json --say "把R3从4.7kΩ换成2.2kΩ"
```

工具读出器件、接线和库里写明的数值，按网表起草一份账本（电源轨、连接器、保险丝、上下拉、晶振负载、去耦），
逐条问你要不要。以前真验证过的才留下，没选的一条都不写。试过了欢迎
[告诉我们结果](../../issues/new?template=try-on-your-board.yml)，判错了更要说。

## 真的改到嘉立创EDA 里

```bash
python3 tools/demo_live.py --live --say "把R3 R4从4.7kΩ换成2.2kΩ" --emit out/r34
python3 tools/eda_executor.py --project ~/board-copy/board.eprj3 --receipt out/r34/receipt.json \
  --change out/r34/change.json --design tests/cases/case6_real_rev3_reverify/design.json --out out/apply
```

给它一份工程副本：安全沙箱，原工程零污染。执行器不信回执自己写的 READY，会现场重算一遍；把换什么、锁着什么、
哪几条没算列给你看，等你输入带回执哈希的确认语；动手前核对打开的就是那块板；换完关掉重开，逐件逐脚对账。
任何一步没有明确成功就停。
步骤和限制见 [落到嘉立创EDA](docs/eda-apply.md)。

## 目标验收表

目标取自 2026-12-11 立项版本，只精简了措辞，没有增删。

| # | 立项目标 | 怎么验 | 状态 |
|---|---|---|---|
| G1 | 变更影响分析：列出受影响的器件、网络、已验证结论，每项带网表路径 | `python3 tests/run_all.py`，案例 1–4 | ✅ |
| G2 | 约束锁定守门：碰到锁定约束就停手出签核单，不执行改版 | 同上，案例 2；真实工程看案例 5、7 | ✅ |
| G3 | 增量复验：只复验受影响的项，未受影响的保留原结论 | 同上，案例 1；真实工程看案例 6 | ✅ |
| G4 | 可复算回执：影响 = 已复验 + 待签核 + 豁免，哈希绑定设计与版本，投板闸门恒 HOLD | `python3 -m unittest tests.test_engine` | ✅ |
| G5 | 豁免路径：必须有批准人和理由，单独计数 | `python3 tests/run_all.py`，案例 3 | ✅ |
| G6 | 停产替代：给出替代件的影响与成本复验 | 同上，案例 4 | ✅ |
| G7 | 模型接入：接入大模型，运行记录可复现 | `python3 tools/run_model_ledger.py --summary` 与 [台账](docs/model-ledger.md) | 🔶 最终版本打标签后统一重跑 |
| G8 | EDA 工程接入：经嘉立创EDA CLI 读取真实工程的网表和 BOM 建图 | `python3 -m unittest tests.test_import_board`：真机导出建图，与核对过的快照 295 件、693 脚、74 网逐项相同 | ✅ |
| G9 | 演示视频：锁门开场、正常变更全流程、异常拒答 | 视频链接 | 🔶 待录制 |
| G10 | 一致性量化：增量传播与全量重算对拍 | `python3 tests/perturbation_bench.py`：95 组改动，漏报 0 | ✅ |

立项之后加做的：在真 EDA 里换料并逐脚对账（[原始导出](docs/evidence/acceptance-20261228/README.md)）、
人工标注的 26 条改动（[黄金集](docs/golden-set.md)，期望影响项 38 条全部命中）、自己的板子能导入。

## 测试案例与预期结果

每个案例目录里有输入设计 `design.json`、变更单 `change.json`、期望结果 `expected.json`。

| 案例 | 改什么 | 预期结果 |
|---|---|---|
| `case1_normal_reverify` | LED 限流电阻 330Ω→470Ω | READY，1 = 1 + 0 + 0 |
| `case2_locked_blocked` | 3.3V 稳压器换成 5V 的，碰到锁定的 3V3 | 停手，工程未改，3 = 0 + 3 + 0 |
| `case3_waiver_path` | 换同封装 USB-C 连接器，要上台架验证 | 有人签字豁免才放行，1 = 0 + 0 + 1 |
| `case4_eol_substitute` | 稳压器停产，换引脚兼容的替代件 | READY，含成本复验，3 = 3 + 0 + 0 |
| `case5_real_rev3_locked` | 官方四层板：U4 稳压器换成 5V 的 | 停手，12 = 0 + 12 + 0 |
| `case6_real_rev3_reverify` | 官方四层板：R3、R4 上拉 4.7kΩ→2.2kΩ | READY，5 = 5 + 0 + 0 |
| `case7_real_rev3_chain_lock` | 官方四层板：C10 去耦 100nF→10nF | 停手，10 = 0 + 10 + 0 |

三个真实工程案例的来历、路径和没覆盖的地方，见 [真实工程案例](docs/real-project-case.md)。

## 代码在哪

```text
eco_sentinel/  graph.py 影响图谱 · constraints.py 约束账本 · engine.py 判定 · receipt.py 回执
               speech.py 听懂再动手 · adapters.py 模型输出核对 · term_view.py / report.py 给人看的结果
tools/         demo_live.py 一句话进回执出 · import_board.py 导入自己的板子 · run_model_ledger.py 模型台账
               eda_executor.py 落板 · eda_gate.py 落板前后对账与复算 · eda_spotlight.py 在 PCB 画布上框出受影响的结论
tests/         7 个案例、单元测试、扰动对拍、人工标注集
demo/          30 秒终端演示
skill/         给 Agent 宿主用的入口，只转发上面的命令
```

## 已知限制

- **账本由人维护。** 约束和旧结论是人登记的。写错位号、网名会停手指出是哪一条；漏登一把锁，引擎看不见。官方板的 5 条约束、13 条结论是我们自己按型号和网表标的，不是官方结论。
- **只算能算的。** 电压、阻值容值范围、LED 电流、引脚兼容标记、BOM 成本能重算；热、EMC、信号完整性、台架现象不能，走人工签核。
- **传播有边界。** 默认算到改动的网络和它上面的器件，电源轨和时钟网多走一步，认网靠网名和锁定约束。地网络不扩散。
  全图搜索不穿过连接器，线缆或对端板把引脚连起来的情况不在模型里。
- **铺垫里的意思可能听不出来。** 改动前面的理由只认词、不懂道理：「I2C已经够快了，把R3 R4换成2.2kΩ」前后矛盾，它照样放行。
  落板前的确认表会把没逐词核的几句单独列出来，要人看过再输入确认语。
- **会多报。** 95 组合成改动里漏报 0（对拍双方共用检查函数，不等于真实工程召回），但标出来要复验的约六成重算后其实没变。守门工具宁可多查。
- **标注有局限。** 26 条黄金集和引擎出自同一团队，只有一块板。[帮忙标 10 条](docs/label-kit.md) 就是为了补这一块。
- **落板只会换料。** 不会改线，只支持一页原理图的工程，只在 Mac 上跑过。已公开的两次真机记录用的是重放的模型输出，
  确认语由脚本代填，见 [证据说明](docs/evidence/acceptance-20261228/README.md)。
- **防误操作，不防造假。** 回执和落板记录有哈希，没有签名；有权限的人可以改账本再重出一份，脚本也能代人敲确认语。
  哪些程序说了算、哪些要靠人，见 [信任边界](docs/trust.md)。

## 协议与名字

MIT，见 [LICENSE](LICENSE)。工具生态赛道的 BoardSentinel 中文名也叫「改版哨兵」，两个项目互相无关，本项目以英文名 ECO Sentinel 区分。

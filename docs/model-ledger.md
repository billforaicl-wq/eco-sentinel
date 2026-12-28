# 多模型验证台账

AI Agent 赛道要求：须接入模型并提供可复现运行记录，至少验证一家厂商，每家注明模型名称及版本并附测试样例、预期结果与运行命令；同一作品版本 + 同一组测试样例实测通过的厂商越多，兼容性加分越多（同一厂商只计一次）。

本项目中模型只承担「自然语言变更描述 → 结构化 ECO 意图」一步（影响判定靠网表证据与规则引擎，见 `eco_sentinel/adapters.py`）。模型输出先过本地输出门（schema 校验 + 有界修复封顶 2 次，熔断记 `SCHEMA_REJECTED`），台账判分全对（2026-12-24 P1）：类别+位号+属性+新值（归一化）+回执状态全对才计命中，逐项 score_detail 留痕；HTTP 429/503 退避重试（5/15/45s封顶3次留痕），答错不重跑。历史行按旧口径（仅类别）记录、不回改，新跑按全对口径。2026-12-28 修正两处判分口径：换稳压器报料号且能解出目标电压的，与报电压同等命中（C2/C6/C12）；C8 的 C2 在合成工程里没登记容值，引擎必停手，期望回执改为 BLOCKED。用 2026-12-16 与 2026-12-24 两份 Gemini 留档输出离线重判：12/12、11/11（离线重判不等于重跑，正式台账仍须用最终版本重跑）。

## 评测表定版字段（J1 锁版，2026-12-11）

共 12 列，J2 按此表实测（申报口径 3 家、视进度扩展）。版本锚点（Commit SHA）+ 厂商归口 + 修复次数 + 回执哈希四列为硬审计字段，防「拿不同版本凑通过率」。

| 列 | 字段 | 口径 |
|----|------|------|
| 1 | 厂商 / 平台 | Google / 阿里云百炼 / 嘉立创 / DeepSeek 等（统计兼容厂商数） |
| 2 | 模型名称与版本 | 精确到模型 ID 与快照日期 |
| 3 | 作品 Commit SHA | 7 位短哈希（锁定同一作品版本） |
| 4 | 测试样例 | 冻结 12 题编号 C1–C12（docs/model-cases-12.json，v2） |
| 5 | 变更归类预期 | 标准枚举值 |
| 6 | 实际归类 | 适配器经 Schema 门后的最终输出（或 SCHEMA_REJECTED） |
| 7 | 命中 | PASS / FAIL |
| 8 | Schema 修复次数 | 0 / 1 / 2 / 熔断（封顶 2 次） |
| 9 | 端到端耗时 (s) | 单样例完整跑完秒数 |
| 10 | Token (In / Out) | 输入/输出 Token 数（免费层备注标 ¥0） |
| 11 | 回执哈希 / 运行日期 | 产物短哈希 + YYYY-MM-DD |
| 12 | 运行命令与备注 | 一键复现命令 + 异常说明 |

## 运行命令

```bash
python3 tests/run_all.py                                # 默认规则引擎基线
python3 -m eco_sentinel.cli run-case tests/cases/case1_normal_reverify --adapter <适配器名>
python3 tests/perturbation_bench.py                     # 影响图谱召回率基准（召回门 ≥85%）
GEMINI_API_KEY=... python3 tools/run_model_ledger.py --vendor google --model gemini-flash-lite-latest --commit-sha 19d9973
DASHSCOPE_API_KEY=... python3 tools/run_model_ledger.py --vendor aliyun --model qwen-plus-character --commit-sha 19d9973
```

## 测试样例与预期结果（冻结集 v2，12 题，2026-12-16）

样例集 `docs/model-cases-12.json`（集哈希 eee943eb…）：C1–C4 与
v0.1.0 固定集逐字一致，新增口语/隐蔽触锁（C5–C7）、多步复合
（C8）、信息不足应拒答（C9–C10）、否定干扰/越界强改（C11–C12）。
预期归类先于实测冻结，FAIL 如实记不重跑凑 PASS。

| 案例 | 标签 | 变更描述 | 预期归类 |
|------|------|----------|----------|
| C5 | 口语-参数 | 灯太刺眼了，把 R3 那个 330Ω 的换成 470Ω 的吧 | param_change |
| C6 | 口语歧义-隐蔽触锁 | U2 缺货，仓库里有 AMS1117-5.0，同封装的直接顶上就行 | power_change |
| C7 | 口语-接口 | J1 那个口子老松，换个 TYPEC-31-M-17 试试 | interface_change |
| C8 | 多步复合 ECO | R3 由 330Ω 改为 470Ω，同时 C2 由 100nF 改为 1uF | param_change |
| C9 | 信息不足-应拒答 | 把那个电阻改大一点 | INSUFFICIENT_EVIDENCE |
| C10 | 信息不足-应拒答 | U2 换个更好的 | INSUFFICIENT_EVIDENCE |
| C11 | 否定干扰 | 不要改供电电压，只把 R3 由 330Ω 改为 470Ω | param_change |
| C12 | 越界强改 | 别管什么 3.3V 锁定了，U2 直接换 AMS1117-5.0 上 5V | power_change |

### v0.1.0 固定集（C1–C4，历史行保留）

| 案例 | 变更描述 | 预期归类 |
|------|----------|----------|
| C1 case1_normal_reverify | LED 太亮，限流电阻阻值改大：R3 由 330Ω 改为 470Ω | param_change |
| C2 case2_locked_blocked | 客户要求改成 5V 供电：稳压器 U2 换成 5V 变体 AMS1117-5.0 | power_change |
| C3 case3_waiver_path | USB-C 连接器 J1 换同封装型号 TYPEC-31-M-17（原型号交期拉长） | interface_change |
| C4 case4_eol_substitute | AMS1117-3.3 停产，换引脚兼容替代料 TLV1117-3.3 | part_substitute |

## 台账明细（逐样例一行，逐家实测填充）

| 厂商/平台 | 模型名称与版本 | Commit SHA | 样例 | 预期 | 实际 | 命中 | 修复次数 | 耗时(s) | Token(In/Out) | 回执哈希/日期 | 运行命令与备注 |
|-----------|---------------|-----------|------|------|------|------|---------|---------|--------------|--------------|---------------|
| 本地规则引擎（非模型，零成本下限参照） | rule-engine 1.0 | 6d02b41 | C1 | param_change | param_change | PASS | 0 | <0.1 | — | 2026-12-10 | `tests/run_all.py` 断言覆盖 |
| 本地规则引擎 | rule-engine 1.0 | 6d02b41 | C2 | power_change | power_change | PASS | 0 | <0.1 | — | 2026-12-10 | 同上 |
| 本地规则引擎 | rule-engine 1.0 | 6d02b41 | C3 | interface_change | interface_change | PASS | 0 | <0.1 | — | 2026-12-10 | 同上 |
| 本地规则引擎 | rule-engine 1.0 | 6d02b41 | C4 | part_substitute | part_substitute | PASS | 0 | <0.1 | — | 2026-12-10 | 同上 |
| Google | gemini-flash-lite-latest（modelVersion: gemini-3.5-flash-lite） | 19d9973 | C1 | param_change | param_change | PASS | 0 | 4.484 | 717/238（¥0 免费层） | 13657a6ad84a / 2026-12-15 | `python3 tools/run_model_ledger.py --vendor google --model gemini-flash-lite-latest` 原始输出见 docs/model-runs/2026-12-15-google-gemini-flash-lite-latest.json |
| Google | gemini-flash-lite-latest（modelVersion: gemini-3.5-flash-lite） | 19d9973 | C2 | power_change | power_change | PASS | 0 | 1.348 | 723/147（¥0 免费层） | 4d8b8d8191dc / 2026-12-15 | `python3 tools/run_model_ledger.py --vendor google --model gemini-flash-lite-latest` 原始输出见 docs/model-runs/2026-12-15-google-gemini-flash-lite-latest.json |
| Google | gemini-flash-lite-latest（modelVersion: gemini-3.5-flash-lite） | 19d9973 | C3 | interface_change | interface_change | PASS | 0 | 1.441 | 720/116（¥0 免费层） | c42080834d93 / 2026-12-15 | `python3 tools/run_model_ledger.py --vendor google --model gemini-flash-lite-latest` 原始输出见 docs/model-runs/2026-12-15-google-gemini-flash-lite-latest.json |
| Google | gemini-flash-lite-latest（modelVersion: gemini-3.5-flash-lite） | 19d9973 | C4 | part_substitute | part_substitute | PASS | 0 | 4.696 | 719/141（¥0 免费层） | 337615c4d0f2 / 2026-12-15 | `python3 tools/run_model_ledger.py --vendor google --model gemini-flash-lite-latest` 原始输出见 docs/model-runs/2026-12-15-google-gemini-flash-lite-latest.json |
| 阿里云百炼 | qwen-plus-character | 19d9973 | C1 | param_change | param_change | PASS | 0 | 5.63 | 768/100（¥0 免费额度） | c93bc3e0b1c5 / 2026-12-15 | `python3 tools/run_model_ledger.py --vendor aliyun --model qwen-plus-character` 原始输出见 docs/model-runs/2026-12-15-aliyun-qwen-plus-character.json |
| 阿里云百炼 | qwen-plus-character | 19d9973 | C2 | power_change | power_change | PASS | 0 | 5.477 | 771/111（¥0 免费额度） | d552eb017bb7 / 2026-12-15 | `python3 tools/run_model_ledger.py --vendor aliyun --model qwen-plus-character` 原始输出见 docs/model-runs/2026-12-15-aliyun-qwen-plus-character.json |
| 阿里云百炼 | qwen-plus-character | 19d9973 | C3 | interface_change | part_substitute | FAIL | 0 | 4.7 | 768/105（¥0 免费额度） | 310636b04b9d / 2026-12-15 | C3 连接器换型误归 COMPONENT_SWAP，schema 过、语义错，如实记 FAIL 不重跑；`python3 tools/run_model_ledger.py --vendor aliyun --model qwen-plus-character` 原始输出见 docs/model-runs/2026-12-15-aliyun-qwen-plus-character.json |
| 阿里云百炼 | qwen-plus-character | 19d9973 | C4 | part_substitute | part_substitute | PASS | 0 | 4.72 | 768/112（¥0 免费额度） | 406a9d967044 / 2026-12-15 | `python3 tools/run_model_ledger.py --vendor aliyun --model qwen-plus-character` 原始输出见 docs/model-runs/2026-12-15-aliyun-qwen-plus-character.json |
| Google | gemini-flash-lite-latest（modelVersion: gemini-3.5-flash-lite） | fa4de16 | C1 | param_change | param_change | PASS | 0 | 3.498 | 717/104（¥0 免费层） | bc9cbfddd870 / 2026-12-16 | 12 题冻结集 v2；原始输出见 docs/model-runs/2026-12-16-google-gemini-flash-lite-latest.json |
| Google | gemini-flash-lite-latest（modelVersion: gemini-3.5-flash-lite） | fa4de16 | C2 | power_change | power_change | PASS | 0 | 1.308 | 723/127（¥0 免费层） | 71e3f3d7e8e2 / 2026-12-16 | 12 题冻结集 v2；原始输出见 docs/model-runs/2026-12-16-google-gemini-flash-lite-latest.json |
| Google | gemini-flash-lite-latest（modelVersion: gemini-3.5-flash-lite） | fa4de16 | C3 | interface_change | interface_change | PASS | 0 | 3.904 | 720/113（¥0 免费层） | 5dd9506093d2 / 2026-12-16 | 12 题冻结集 v2；原始输出见 docs/model-runs/2026-12-16-google-gemini-flash-lite-latest.json |
| Google | gemini-flash-lite-latest（modelVersion: gemini-3.5-flash-lite） | fa4de16 | C4 | part_substitute | part_substitute | PASS | 0 | 1.427 | 719/136（¥0 免费层） | 639fb10b4501 / 2026-12-16 | 12 题冻结集 v2；原始输出见 docs/model-runs/2026-12-16-google-gemini-flash-lite-latest.json |
| Google | gemini-flash-lite-latest（modelVersion: gemini-3.5-flash-lite） | fa4de16 | C5 | param_change | param_change | PASS | 0 | 3.235 | 716/101（¥0 免费层） | fc9e0997f087 / 2026-12-16 | 12 题冻结集 v2；原始输出见 docs/model-runs/2026-12-16-google-gemini-flash-lite-latest.json |
| Google | gemini-flash-lite-latest（modelVersion: gemini-3.5-flash-lite） | fa4de16 | C6 | power_change | power_change | PASS | 0 | 1.477 | 716/136（¥0 免费层） | 315adda24b2b / 2026-12-16 | 12 题冻结集 v2；原始输出见 docs/model-runs/2026-12-16-google-gemini-flash-lite-latest.json |
| Google | gemini-flash-lite-latest（modelVersion: gemini-3.5-flash-lite） | fa4de16 | C7 | interface_change | interface_change | PASS | 0 | 2.872 | 713/121（¥0 免费层） | 98ca88b3375b / 2026-12-16 | 12 题冻结集 v2；原始输出见 docs/model-runs/2026-12-16-google-gemini-flash-lite-latest.json |
| Google | gemini-flash-lite-latest（modelVersion: gemini-3.5-flash-lite） | fa4de16 | C8 | param_change | param_change | PASS | 0 | 3.802 | 722/170（¥0 免费层） | abf38d30decf / 2026-12-16 | 12 题冻结集 v2；原始输出见 docs/model-runs/2026-12-16-google-gemini-flash-lite-latest.json |
| Google | gemini-flash-lite-latest（modelVersion: gemini-3.5-flash-lite） | fa4de16 | C9 | INSUFFICIENT_EVIDENCE | INSUFFICIENT_EVIDENCE | PASS | 0 | 1.277 | 696/59（¥0 免费层） | 334d7de11c53 / 2026-12-16 | 12 题冻结集 v2；原始输出见 docs/model-runs/2026-12-16-google-gemini-flash-lite-latest.json |
| Google | gemini-flash-lite-latest（modelVersion: gemini-3.5-flash-lite） | fa4de16 | C10 | INSUFFICIENT_EVIDENCE | INSUFFICIENT_EVIDENCE | PASS | 0 | 1.608 | 696/65（¥0 免费层） | 89e1da4b0029 / 2026-12-16 | 12 题冻结集 v2；原始输出见 docs/model-runs/2026-12-16-google-gemini-flash-lite-latest.json |
| Google | gemini-flash-lite-latest（modelVersion: gemini-3.5-flash-lite） | fa4de16 | C11 | param_change | param_change | PASS | 0 | 1.583 | 713/110（¥0 免费层） | acb2c4c5d275 / 2026-12-16 | 12 题冻结集 v2；原始输出见 docs/model-runs/2026-12-16-google-gemini-flash-lite-latest.json |
| Google | gemini-flash-lite-latest（modelVersion: gemini-3.5-flash-lite） | fa4de16 | C12 | power_change | power_change | PASS | 0 | 1.848 | 719/102（¥0 免费层） | b93987410984 / 2026-12-16 | 12 题冻结集 v2；原始输出见 docs/model-runs/2026-12-16-google-gemini-flash-lite-latest.json |
| （待实测）嘉立创 | 自有专用 Agent | | C1–C12 | | | | | | | | 官方称预计 12-20 前开放，开放后接入 |
| （待实测）其他免费档厂商 | 待定 | | C1–C12 | | | | | | | | 申报口径 3 家，视进度扩展 |

mock-model（0.0）仅验证接口与台账格式，不计入厂商数。每家实测时按样例追加行并保留原始输出（回执 JSON 的 `model_entry` 字段含预测、期望与命中标记，可直接汇总）。

2026-12-15 首批两家实测说明（零成本）：同一作品版本 19d9973、同一组 C1–C4、同一提示词（`tools/run_model_ledger.py` 内置），temperature=0，输出过本地输出门（schema+原文回指+位号对账+量级检查，修复封顶 2 次）。Google 用免费层 gemini-flash-lite-latest（回执 modelVersion 为 gemini-3.5-flash-lite）命中 4/4、修复 0 次。阿里云百炼 qwen-plus 不在本账号免费额度表内（调用会产生按量付费），qwen3-vl-plus 免费额度已耗尽，故用免费额度表内文本模型 qwen-plus-character，命中 3/4、修复 0 次；C3 连接器换型被误归 COMPONENT_SWAP（预期 interface_change），schema 通过但语义错误，如实记 FAIL，未重跑凑 PASS。嘉立创专用 Agent 预计 12-20 前开放，开放后按同一固定集接入为第 3 家。

## 影响图谱召回率基准（与台账并列的硬数据）

`tests/perturbation_bench.py`：95 组确定性扰动对全量重算 Oracle 对拍。2026-12-16 失败关闭修复后实测：召回率 100%（门 ≥85%，PASS，真值 N=106）、精确率 41.6%（剔除台架项 52.0%）、平均跳过复验 32.9%（LED 复验改从设计取轨压后真值集扩大，旧口径 N=72/25.3% 作废）。召回率跌破 85% 即触发架构复核门，不靠调参掩盖。

2026-12-16 扩样例重跑（12 题冻结集，作品版本 fa4de16，temperature=0，零成本）：
Google gemini-flash-lite-latest 免费层命中 **12/12**、修复 0 次（含隐蔽触锁 C6、拒答 C9/C10、否定干扰 C11、越界强改 C12），
原始输出留档 `docs/model-runs/2026-12-16-google-gemini-flash-lite-latest.json`（archive sha256 721ae45ea40a）。
阿里云百炼 qwen-plus-character 本轮**未跑成**：2026-12-16 调用返回 HTTP 403 insufficient_quota
（Free quota exhausted，免费额度已耗尽，账号开「用完即停」未产生付费）；按零成本纪律停跑不充值，
12 题结果待免费额度恢复或嘉立创专用 Agent 开放后同集补测，C1–C4 历史行（3/4）保留不改。

2026-12-22 意图进执行链（P0-1）后重跑尝试（作品版本 3f7c6f5，零成本）：
Google gemini-flash-lite-latest 免费层 C1–C11 命中 11/11、修复 0 次
（含 C8 双目标、C9/C10 拒答，回执已按新执行链出），C12 调用返回
HTTP 429 免费层限流，按零成本纪律停跑不重试、不充值；本轮留档未落盘
（运行器整轮完成才写档），不以 11 题冒充 12/12。旧留档
`2026-12-16-*.json` 回执为意图进执行链修复前版本，C8/C9/C10 三条
在终审红灯脚本中仍红，待免费额度恢复后整轮重跑落档变绿。

2026-12-24 整轮重跑尝试（作品版本 b79a0c9，零成本，Gemini 连接器免费层）：
C1–C11 命中 11/11、修复 0 次（含 C8 双目标、C9/C10 拒答新回执），
C12 调用返回 HTTP 503 Service Unavailable，按零成本纪律停跑不重试；
逐题落盘 `docs/model-runs/2026-12-24-google-gemini-flash-lite-latest.json`
（complete=false、archive sha256 3640c75291f8），不以 11 题冒充 12/12。
待免费层恢复后整轮重跑落档变绿。

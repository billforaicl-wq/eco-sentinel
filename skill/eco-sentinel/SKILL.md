---
name: eco-sentinel
description: 嘉立创EDA 工程改一颗料之前，查清哪些以前验证过的结论不能再信。一句话说改动，得到要重签、已复验、未判定、沿用四类清单和可复算的回执；碰到锁定约束就停手等人签字。
---

# 改版哨兵 ECO Sentinel

你（宿主里的模型）负责听懂用户要改什么，能不能放行由仓库里的代码判定。本 Skill 只转发仓库已有的命令，
不要自己推断影响范围，也不要改写回执里的数字。

## 入口（在仓库根目录运行，Python ≥3.10，无第三方依赖）

```bash
# 一键复现全部测试 + 可视化回执 report.html
python3 skill/eco-sentinel/scripts/run_eco.py reproduce

# 单案例回执（case1..case7，含 rev3 真实工程三例）
python3 skill/eco-sentinel/scripts/run_eco.py case tests/cases/case6_real_rev3_reverify

# 口语端到端：真模型（无 key 报错、不降级）/ 重放（标注 REPLAY）
python3 skill/eco-sentinel/scripts/run_eco.py live --only D1
python3 skill/eco-sentinel/scripts/run_eco.py replay

# 用户自己的板子：先导入（逐条问用户哪些旧结论真验证过，不要替他选），再问改动
python3 tools/import_board.py --epcb2 <工程>/pcb/PCB1.epcb2 --out boards/mine --by <用户名>
python3 tools/demo_live.py --live --design boards/mine/design.json --say "<用户原话，不要改写>"
# 默认用 Gemini；国内模型加 --vendor zhipu / tencent / spark / volcengine / deepseek / aliyun
```

## 硬规则（调用方必须遵守）

- 回执非 READY（BLOCKED/待签核/零证据）时**不得落板**，只报签核单与缺项。
- `fab_gate` 恒 HOLD：增量 PASS 不等于可投板，不得对外宣称可直接打样。
- `--live` 无模型 key/断连即报错停手，禁止自动切 `--replay` 冒充实跑；
  重放结果必须标注 REPLAY。
- 豁免须人工批准人+理由；模型不得自签豁免，也不得代填落板确认语。
- 未实测厂商不得宣称已适配；召回数字须带口径（合成扰动/黄金集，见 README）。

## 证据与文档

- 目标验收表、案例与限制：仓库 `README.md`
- 真实工程案例：`docs/real-project-case.md`；落到嘉立创EDA：`docs/eda-apply.md`
- 多模型台账：`docs/model-ledger.md`

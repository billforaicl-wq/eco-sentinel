---
name: eco-sentinel
description: 硬件 ECO 改版守门：口语变更→模型意图→确定性四道核对→影响图谱/锁定约束守门→增量复验回执；触锁停手签核，READY 才生成换料清单，投板闸门恒 HOLD。用于嘉立创 EDA 工程改版评估与演示复现。
---

# 改版哨兵 ECO Sentinel（薄封装）

语义归大模型，风控归确定性。本 Skill 只转发到仓库既有入口，不复制引擎逻辑；
所有裁决（影响传播、锁门、复验、回执哈希、READY 闸门）在仓库代码内确定性执行。

## 入口（在仓库根目录运行，Python ≥3.10，无第三方依赖）

```bash
# 一键复现全部测试 + 可视化回执 report.html
python3 skill/eco-sentinel/scripts/run_eco.py reproduce

# 单案例回执（case1..case7，含 rev3 真实工程三例）
python3 skill/eco-sentinel/scripts/run_eco.py case tests/cases/case6_real_rev3_reverify

# 口语端到端：真模型（无 key 报错、不降级）/ 重放（标注 REPLAY）
python3 skill/eco-sentinel/scripts/run_eco.py live --only D1
python3 skill/eco-sentinel/scripts/run_eco.py replay
```

## 硬规则（调用方必须遵守）

- 回执非 READY（BLOCKED/待签核/零证据）时**不得落板**，只报签核单与缺项。
- `fab_gate` 恒 HOLD：增量 PASS 不等于可投板，不得对外宣称可直接打样。
- `--live` 无模型 key/断连即报错停手，禁止自动切 `--replay` 冒充实跑；
  重放结果必须标注 REPLAY。
- 豁免须人工批准人+理由；模型不得自签豁免。
- 未实测厂商不得宣称已适配；召回数字须带口径（合成扰动/黄金集，见 README）。

## 证据与文档

- 目标验收表、案例与限制：仓库 `README.md`
- 真实工程案例：`docs/real-project-case.md`；B0/B1 落板：`docs/eda-apply-b0b1.md`
- 多模型台账：`docs/model-ledger.md`；分镜与录制：`docs/share-video-storyboard-final.md`

"""扰动召回基准：量化增量传播与全量重算的一致性（J1 锁版，J2 必交项）。

4 个手工案例只是冒烟测试。本基准对演示板自动生成确定性扰动
（单点参数缩放/成本变化/引脚兼容翻转/换料 + 双点组合），以全量重算
（Oracle：改版前后逐项重跑全部可计算检查，读数或结论变化者为真值集 T）
与影响图谱预测集 P 对拍：

- 召回率 Recall = |P ∩ T| / |T|（影响项级，分母为真值影响项总数 N）：
  合成集作回归测试要求 0 漏报；真实工程召回须另以人工标注集验证
  （门槛 85%，公开漏报清单）。
- 结论变化精确率 = |P ∩ T| / |P|：被标受影响项中重算后结论真变化的
  占比；其余为「复验后确认不变」，是守门工具的保守代价，不等于
  影响判断错误率。
- 平均跳过复验比例 = 1 - |P| / 全部验证项：证明增量真省工时
  （与图规模相关，须同报验证项总数）。

口径声明（防循环论证误读）：Oracle 与图谱共用同一套检查函数，对拍
证明的是「增量传播 ≡ 全量重算」的一致性，不等于真实工程召回；
检查函数看不到的问题（热/机械/EMC/台架现象）两边都看不到。需实物
台架的检查 Oracle 无法观测，不计入召回分母、单独报告；图谱按依赖
登记保守纳入预测，这类项计入精确率分母并另给剔除口径。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from eco_sentinel.engine import apply_changes, run_check  # noqa: E402
from eco_sentinel.graph import compute_impact  # noqa: E402
from eco_sentinel.model import Change, ChangeOrder, Design  # noqa: E402

DESIGN_PATH = ROOT / "tests" / "cases" / "case1_normal_reverify" / "design.json"
RECALL_GATE = 0.85


def oracle_truth(design: Design, order: ChangeOrder) -> set:
    """全量重算真值集：改版前后读数或结论变化的可计算验证项。"""
    after = apply_changes(design, order)
    truth = set()
    for v in design.verifications:
        if v.check.get("requires_hardware"):
            continue
        before = run_check(design, v)
        after_r = run_check(after, v)
        if before != after_r:
            truth.add(v.id)
    return truth


def build_perturbations(design: Design) -> list:
    """确定性扰动集：单点（参数缩放/成本/翻转/换料）+ 双点组合。"""
    singles = []
    for comp in sorted(design.components, key=lambda c: c.ref):
        for key in sorted(comp.params):
            val = comp.params[key]
            if isinstance(val, bool):
                singles.append(
                    (f"{comp.ref}.{key} 翻转", [Change(type="param_change", ref=comp.ref, param=key, new=not val)])
                )
            elif isinstance(val, (int, float)):
                for factor in (0.5, 0.9, 1.1, 2.0):
                    singles.append(
                        (
                            f"{comp.ref}.{key} ×{factor}",
                            [Change(type="param_change", ref=comp.ref, param=key, new=round(val * factor, 6))],
                        )
                    )
        for factor in (1.5, 3.0):
            singles.append(
                (
                    f"{comp.ref} 成本 ×{factor}",
                    [Change(type="param_change", ref=comp.ref, new_cost=round(comp.cost * factor, 4))],
                )
            )
    # 换料类扰动（带新参数与声明受影响网络两种路径）
    singles.append(
        ("U2 换 5V 变体", [Change(type="part_replace", ref="U2", new_part="AMS1117-5.0", new_params={"vout": 5.0}, affects_nets=["3V3"])])
    )
    singles.append(
        ("U2 换 2.5V 变体", [Change(type="part_replace", ref="U2", new_part="AMS1117-2.5", new_params={"vout": 2.5})])
    )
    singles.append(
        ("J1 换同封装连接器", [Change(type="part_replace", ref="J1", new_part="TYPEC-31-M-17", new_params={"pin_compatible": True})])
    )
    singles.append(
        ("J1 换不兼容连接器", [Change(type="part_replace", ref="J1", new_part="TYPEC-OTHER", new_params={"pin_compatible": False})])
    )
    perturbations = list(singles)
    # 双点组合：取单点表前 12 项两两组合（确定性，不随机）
    head = singles[:12]
    for i in range(len(head)):
        for j in range(i + 1, len(head)):
            refs = {c.ref for c in head[i][1]} | {c.ref for c in head[j][1]}
            if len(refs) < 2:
                continue
            perturbations.append((f"{head[i][0]} + {head[j][0]}", head[i][1] + head[j][1]))
    return perturbations


def run_bench() -> dict:
    design = Design.from_dict(json.loads(DESIGN_PATH.read_text(encoding="utf-8")))
    total_checks = len(design.verifications)
    rows = []
    sum_hit = sum_truth = sum_pred = 0
    skip_ratios = []
    for idx, (label, changes) in enumerate(build_perturbations(design), start=1):
        order = ChangeOrder(id=f"PERT-{idx:03d}", description=label, changes=changes)
        predicted = set(compute_impact(design, order)["impacted_verifications"])
        truth = oracle_truth(design, order)
        hit = predicted & truth
        sum_hit += len(hit)
        sum_truth += len(truth)
        sum_pred += len(predicted)
        skip_ratios.append(1 - len(predicted) / total_checks)
        rows.append(
            {
                "id": order.id,
                "label": label,
                "predicted": sorted(predicted),
                "truth": sorted(truth),
                "missed": sorted(truth - predicted),
                "extra": sorted(predicted - truth),
            }
        )
    recall = sum_hit / sum_truth if sum_truth else 1.0
    precision = sum_hit / sum_pred if sum_pred else 1.0
    # 台架项读数恒定、Oracle 不可观测，结构性计入精确率分母会低估；
    # 单独给出剔除台架项后的精确率，两口径并列不藏数。台架项召回
    # 未被本基准测量，单独声明。
    hardware_ids = {v.id for v in design.verifications if v.check.get("requires_hardware")}
    pred_excl_hw = sum(len(set(r["predicted"]) - hardware_ids) for r in rows)
    precision_excl_hw = sum_hit / pred_excl_hw if pred_excl_hw else 1.0
    # 扰动类型分布（代表性声明）：按标签归类计数
    def _ptype(label: str) -> str:
        if " + " in label:
            return "双点组合"
        if "成本" in label:
            return "成本变化"
        if "翻转" in label:
            return "布尔翻转"
        if "换" in label:
            return "换料"
        return "参数缩放"

    type_counts: dict = {}
    for r in rows:
        type_counts[_ptype(r["label"])] = type_counts.get(_ptype(r["label"]), 0) + 1
    return {
        "perturbations": len(rows),
        "perturbation_types": type_counts,
        "total_checks": total_checks,
        "oracle_impacted_total": sum_truth,
        "missed_total": sum_truth - sum_hit,
        "recall": round(recall, 4),
        "precision": round(precision, 4),
        "precision_excl_hardware": round(precision_excl_hw, 4),
        "hardware_checks_unmeasured": sorted(hardware_ids),
        "avg_skip_ratio": round(sum(skip_ratios) / len(skip_ratios), 4),
        "recall_gate": RECALL_GATE,
        "gate_pass": recall >= RECALL_GATE,
        "missed_cases": [r for r in rows if r["missed"]],
        "rows": rows,
    }


def main() -> int:
    result = run_bench()
    out = ROOT / "tests" / "results" / "perturbation.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"扰动基准：{result['perturbations']} 组扰动 | 召回率 {result['recall']:.1%} "
        f"| 精确率 {result['precision']:.1%}（剔除台架项 {result['precision_excl_hardware']:.1%}）"
        f" | 平均跳过复验 {result['avg_skip_ratio']:.1%}"
    )
    if result["missed_cases"]:
        for r in result["missed_cases"]:
            print(f"  漏报 {r['id']} {r['label']}: {r['missed']}")
    print(f"召回门（≥{RECALL_GATE:.0%}）：{'PASS' if result['gate_pass'] else 'FAIL — 触发 Claude 架构复核门'}")
    print(f"明细已写入 {out.relative_to(ROOT)}")
    return 0 if result["gate_pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

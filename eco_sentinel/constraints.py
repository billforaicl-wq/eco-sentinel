"""约束账本：三级约束的触碰判定与规则求值。

规则类型：
- param_equals: 指定器件参数须等于目标值（带容差），如电源轨电压
- param_range:  指定器件参数须落在区间内
- part_locked:  指定器件不许换料（位置/型号锁定，如连接器）
- cost_max:     整单 BOM 成本上限

触碰判定分两类：
- 违规触碰：改版后设计违反规则（param_equals/cost_max 等求值失败）
- 变更触碰：part_locked 器件被换料（即使新料等效，也须签核或豁免）

locked 级触碰且无有效豁免 → 停手出签核单；adjustable 级违规只记录警告。
"""
from __future__ import annotations

from .model import ChangeOrder, Constraint, Design


def evaluate_rule(design: Design, constraint: Constraint) -> tuple[bool, str]:
    """在给定设计上求值一条约束，返回 (是否满足, 说明)。"""
    rule = constraint.rule
    rtype = rule.get("type", "")
    if rtype == "param_equals":
        comp = design.component(rule["ref"])
        actual = comp.params.get(rule["param"])
        target = rule["value"]
        tol = float(rule.get("tol", 0.0))
        ok = actual is not None and abs(float(actual) - float(target)) <= tol
        return ok, f"{rule['ref']}.{rule['param']}={actual}，要求 {target}±{tol}"
    if rtype == "param_range":
        comp = design.component(rule["ref"])
        actual = comp.params.get(rule["param"])
        lo, hi = float(rule["min"]), float(rule["max"])
        ok = actual is not None and lo <= float(actual) <= hi
        return ok, f"{rule['ref']}.{rule['param']}={actual}，要求 [{lo}, {hi}]"
    if rtype == "cost_max":
        total = design.total_cost()
        limit = float(rule["value"])
        return total <= limit, f"BOM 成本 ¥{total:.2f}，上限 ¥{limit:.2f}"
    if rtype == "part_locked":
        comp = design.component(rule["ref"])
        expected = rule.get("part", "")
        ok = (comp.part == expected) if expected else True
        return ok, f"{rule['ref']} 当前料号 {comp.part}，锁定料号 {expected or '(位置锁定)'}"
    return False, f"未知规则类型 {rtype!r}，规则不可求值，按不满足处理（失败关闭）"


def find_touches(before: Design, after: Design, order: ChangeOrder) -> list:
    """找出被本次变更触碰的约束（违规触碰 + part_locked 变更触碰）。"""
    changed_refs = {c.ref for c in order.changes}
    replaced_refs = {c.ref for c in order.changes if c.type == "part_replace"}
    touches = []
    for con in before.constraints:
        ok_after, detail = evaluate_rule(after, con)
        touched = False
        kind = ""
        if con.rule.get("type") not in ("param_equals", "param_range", "cost_max", "part_locked"):
            touched, kind = True, "规则不可求值（未知规则类型，失败关闭）"
        elif con.rule.get("type") == "part_locked" and con.rule.get("ref") in replaced_refs:
            touched, kind = True, "变更触碰（锁定器件被换料）"
        elif not ok_after:
            ok_before, _ = evaluate_rule(before, con)
            if ok_before:
                touched, kind = True, "违规触碰（改版后违反约束）"
        if touched:
            touches.append(
                {
                    "constraint_id": con.id,
                    "level": con.level if con.level in ("locked", "adjustable", "free") else "locked",
                    "description": con.description,
                    "kind": kind,
                    "detail": detail,
                    "evidence": con.evidence,
                }
            )
    return touches


def make_signoff_sheet(order: ChangeOrder, touches: list, impacted_verifications: list) -> dict:
    """生成签核单：锁定约束被触碰时停手，等人工批准。"""
    return {
        "change_id": order.id,
        "change_description": order.description,
        "blocked_by": [
            {
                "constraint_id": t["constraint_id"],
                "description": t["description"],
                "kind": t["kind"],
                "detail": t["detail"],
                "evidence": t["evidence"],
            }
            for t in touches
            if t["level"] == "locked"
        ],
        "impacted_verifications": list(impacted_verifications),
        "required_action": "人工签核批准（附批准人与理由写入变更单 waivers）或改回锁定值后重新提交",
        "status": "PENDING_SIGNOFF",
    }

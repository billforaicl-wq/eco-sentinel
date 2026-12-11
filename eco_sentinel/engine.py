"""哨兵引擎：影响分析 → 约束守门 → 副本改版 → 增量复验 → 回执。

纪律：
- 锁定约束被触碰且无有效豁免 → 停手出签核单，工程副本不落盘改版。
- 复验只跑受影响项；需实物台架的检查不假装自动通过，走签核/豁免。
- 复验失败不静默放行：该项进待签核，回执状态降级并写明读数。
"""
from __future__ import annotations

from dataclasses import asdict

from .adapters import ModelAdapter, RuleEngineAdapter
from .constraints import find_touches, make_signoff_sheet
from .graph import compute_impact
from .model import ChangeOrder, Design, Verification
from .receipt import Receipt, _canonical_hash


def apply_changes(design: Design, order: ChangeOrder) -> Design:
    """在工程副本上执行改版（原设计不动）。"""
    after = design.copy()
    for ch in order.changes:
        comp = after.component(ch.ref)
        if ch.type == "param_change":
            if ch.param:
                comp.params[ch.param] = ch.new
            if ch.new_cost is not None:
                comp.cost = float(ch.new_cost)
        elif ch.type == "part_replace":
            if ch.new_part:
                comp.part = ch.new_part
            if ch.new_cost is not None:
                comp.cost = float(ch.new_cost)
            comp.params.update(ch.new_params)
        elif ch.type == "net_change":
            comp.params.update(ch.new_params)
    return after


def run_check(design: Design, verification: Verification) -> tuple[bool, str]:
    """执行一项可计算复验检查，返回 (是否通过, 读数说明)。"""
    check = verification.check
    ctype = check.get("type", "")
    if check.get("requires_hardware"):
        return False, "需实物台架验证，离线不可自动复验"
    if ctype == "led_current":
        resistor = design.component(check["resistor_ref"])
        r_ohm = float(resistor.params["resistance_ohm"])
        current_ma = (float(check["rail_v"]) - float(check["vf"])) / r_ohm * 1000.0
        limit = float(check["max_ma"])
        return current_ma <= limit, f"LED 电流 {current_ma:.2f}mA，上限 {limit}mA"
    if ctype == "rail_voltage":
        comp = design.component(check["ref"])
        actual = float(comp.params[check["param"]])
        target, tol = float(check["value"]), float(check.get("tol", 0.0))
        return abs(actual - target) <= tol, f"{check['ref']}.{check['param']}={actual}V，要求 {target}±{tol}V"
    if ctype == "bom_cost":
        total = design.total_cost()
        limit = float(check["max"])
        return total <= limit, f"BOM 成本 ¥{total:.2f}，上限 ¥{limit:.2f}"
    if ctype == "pin_compatible":
        comp = design.component(check["ref"])
        ok = bool(comp.params.get("pin_compatible"))
        return ok, f"{check['ref']} 引脚兼容标记: {ok}"
    if ctype == "param_range":
        comp = design.component(check["ref"])
        actual = float(comp.params[check["param"]])
        lo, hi = float(check["min"]), float(check["max"])
        return lo <= actual <= hi, f"{check['ref']}.{check['param']}={actual}，要求 [{lo}, {hi}]"
    return False, f"未知检查类型 {ctype}，按未通过处理（不静默放行）"


class Sentinel:
    def __init__(self, adapter: ModelAdapter | None = None):
        self.adapter = adapter or RuleEngineAdapter()

    def process(self, design: Design, order: ChangeOrder, case: str = "") -> Receipt:
        classification = self.adapter.classify_change(order.description)
        impact = compute_impact(design, order)
        impacted = list(impact["impacted_verifications"])
        model_outside = list(impact["beyond_boundary_verifications"])
        retained = [
            v.id
            for v in design.verifications
            if v.id not in set(impacted) and v.id not in set(model_outside)
        ]
        design_snapshot_hash = _canonical_hash(asdict(design))

        after = apply_changes(design, order)
        touches = find_touches(design, after, order)
        locked_touches = [t for t in touches if t["level"] == "locked"]
        warnings = [
            f"可调约束警告 {t['constraint_id']}: {t['detail']}"
            for t in touches
            if t["level"] != "locked"
        ]

        waivers_used = []
        blocking = []
        for t in locked_touches:
            waiver = order.waiver_for(t["constraint_id"])
            if waiver:
                waivers_used.append(
                    {"target": t["constraint_id"], "approver": waiver.approver, "reason": waiver.reason}
                )
            else:
                blocking.append(t)

        model_entry = self.adapter.ledger_entry(case or order.id, classification, expected="")

        if blocking:
            receipt = Receipt(
                case=case,
                change_id=order.id,
                status="BLOCKED_PENDING_SIGNOFF",
                impacted=impacted,
                reverified=[],
                pending_signoff=list(impacted),
                waived=[],
                applied=False,
                signoff_sheet=make_signoff_sheet(order, blocking, impacted),
                waivers_used=waivers_used,
                impact_paths=impact["paths"],
                warnings=warnings,
                model_entry=model_entry,
                model_outside=model_outside,
                retained=retained,
                design_snapshot_hash=design_snapshot_hash,
            )
            return receipt.seal()

        # 未被锁定约束拦下：副本改版生效，增量复验受影响项
        reverified, pending, waived = [], [], []
        details = {}
        ver_by_id = {v.id: v for v in design.verifications}
        for vid in impacted:
            waiver = order.waiver_for(vid)
            if waiver:
                waived.append(vid)
                waivers_used.append(
                    {"target": vid, "approver": waiver.approver, "reason": waiver.reason}
                )
                details[vid] = f"人工豁免（{waiver.approver}）：{waiver.reason}"
                continue
            ok, detail = run_check(after, ver_by_id[vid])
            details[vid] = detail
            if ok:
                reverified.append(vid)
            else:
                pending.append(vid)

        if pending:
            status = "PENDING_SIGNOFF"
        elif waived:
            status = "READY_WITH_WAIVER"
        else:
            status = "READY"

        receipt = Receipt(
            case=case,
            change_id=order.id,
            status=status,
            impacted=impacted,
            reverified=reverified,
            pending_signoff=pending,
            waived=waived,
            applied=True,
            signoff_sheet=None,
            waivers_used=waivers_used,
            impact_paths=impact["paths"],
            reverify_details=details,
            warnings=warnings,
            model_entry=model_entry,
            model_outside=model_outside,
            retained=retained,
            design_snapshot_hash=design_snapshot_hash,
        )
        return receipt.seal()

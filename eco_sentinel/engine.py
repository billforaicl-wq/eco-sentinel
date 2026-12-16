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
            if ch.new_footprint:
                comp.footprint = ch.new_footprint
            if ch.new_position:
                comp.position = dict(ch.new_position)
        elif ch.type == "net_change":
            comp.params.update(ch.new_params)
            if ch.new_position:
                comp.position = dict(ch.new_position)
        if ch.type == "param_change" and ch.new_position:
            comp.position = dict(ch.new_position)
    return after


def run_check(design: Design, verification: Verification) -> tuple[bool, str]:
    """执行一项可计算复验检查，返回 (是否通过, 读数说明)。"""
    check = verification.check
    ctype = check.get("type", "")
    if check.get("requires_hardware"):
        return False, "需实物台架验证，离线不可自动复验"
    if ctype == "led_current":
        # 轨压与 Vf 必须从改版后设计的参数取，禁止写死在检查规格里
        # （2026-12-16 Claude 复盘 P0-2：写死 3.3V/Vf 会在改 5V 后误报合格）。
        # 规格未绑定来源器件/参数 → 失败关闭，不假装复验通过。
        try:
            resistor = design.component(check["resistor_ref"])
            r_ohm = float(resistor.params["resistance_ohm"])
            rail_v = float(design.component(check["rail_ref"]).params[check["rail_param"]])
            vf = float(design.component(check["led_ref"]).params[check["vf_param"]])
        except (KeyError, TypeError, ValueError) as exc:
            return False, f"LED 检查规格未绑定轨压/Vf 来源或参数缺失（{exc}），按未通过处理"
        current_ma = (rail_v - vf) / r_ohm * 1000.0
        limit = float(check["max_ma"])
        return current_ma <= limit, (
            f"LED 电流 {current_ma:.2f}mA（轨压 {rail_v}V − Vf {vf}V，R={r_ohm:g}Ω），上限 {limit}mA"
        )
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


def _critical_params(design: Design) -> dict:
    """每器件的关键参数：被锁定约束或验证检查引用的参数，换料必须重新申报。"""
    crit: dict[str, set] = {}
    for con in design.constraints:
        if con.level == "locked" and con.rule.get("ref") and con.rule.get("param"):
            crit.setdefault(con.rule["ref"], set()).add(con.rule["param"])
    for v in design.verifications:
        chk = v.check
        if chk.get("ref") and chk.get("param"):
            crit.setdefault(chk["ref"], set()).add(chk["param"])
        if chk.get("type") == "pin_compatible" and chk.get("ref"):
            crit.setdefault(chk["ref"], set()).add("pin_compatible")
        if chk.get("type") == "led_current":
            if chk.get("rail_ref") and chk.get("rail_param"):
                crit.setdefault(chk["rail_ref"], set()).add(chk["rail_param"])
            if chk.get("led_ref") and chk.get("vf_param"):
                crit.setdefault(chk["led_ref"], set()).add(chk["vf_param"])
    return crit


def validate_order(design: Design, order: ChangeOrder) -> list:
    """变更单合法性校验（失败关闭，2026-12-16 Claude 复盘 P0-1/4）。

    空单、未知器件/参数名/变更类型、换料未申报关键参数（新料参数
    缺证据时旧参数不得沿用判定）一律拒绝执行，进待签核。
    """
    errors: list[str] = []
    if not order.changes:
        errors.append("空变更单：无任何变更条目，拒绝执行")
        return errors
    refs = {c.ref for c in design.components}
    net_names = {n.name for n in design.nets}
    crit = _critical_params(design)
    for ch in order.changes:
        if ch.ref not in refs:
            errors.append(f"未知器件位号 {ch.ref!r}，拒绝执行")
            continue
        comp = design.component(ch.ref)
        for net in ch.affects_nets:
            if net not in net_names:
                errors.append(f"{ch.ref} 声明的受影响网络 {net!r} 不存在，拒绝执行")
        if ch.type == "param_change":
            if ch.param:
                if ch.param not in comp.params:
                    errors.append(
                        f"{ch.ref} 无参数 {ch.param!r}（现有 {sorted(comp.params)}），参数名疑似写错，拒绝执行"
                    )
                elif ch.new is None:
                    errors.append(f"{ch.ref}.{ch.param} 未给出新值，拒绝执行")
            elif ch.new_cost is None:
                errors.append(f"{ch.ref} param_change 未指明参数也未改成本，拒绝执行")
        elif ch.type == "part_replace":
            if not ch.new_part:
                errors.append(f"{ch.ref} part_replace 未给出新料号，拒绝执行")
            missing = crit.get(ch.ref, set()) - set(ch.new_params)
            if missing:
                errors.append(
                    f"{ch.ref} 换料 {ch.new_part or '?'} 未申报关键参数 {sorted(missing)}"
                    "（新料参数缺证据，旧值不得沿用），拒绝执行待签核"
                )
        elif ch.type == "net_change":
            if not ch.new_params:
                errors.append(f"{ch.ref} net_change 未给出任何参数变更，拒绝执行")
            for key in ch.new_params:
                if key not in comp.params:
                    errors.append(f"{ch.ref} 无参数 {key!r}，参数名疑似写错，拒绝执行")
        else:
            errors.append(f"未知变更类型 {ch.type!r}（{ch.ref}），拒绝执行")
    return errors


class Sentinel:
    def __init__(self, adapter: ModelAdapter | None = None):
        self.adapter = adapter or RuleEngineAdapter()

    def process(self, design: Design, order: ChangeOrder, case: str = "") -> Receipt:
        classification = self.adapter.classify_change(order.description)
        validation_errors = validate_order(design, order)
        refs = {c.ref for c in design.components}
        if all(ch.ref in refs for ch in order.changes):
            impact = compute_impact(design, order)
        else:
            impact = {"impacted_verifications": [], "beyond_boundary_verifications": [], "paths": {}}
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
        change_order_hash = _canonical_hash(asdict(order))

        if validation_errors:
            receipt = Receipt(
                case=case,
                change_id=order.id,
                status="BLOCKED_PENDING_SIGNOFF",
                impacted=impacted,
                reverified=[],
                pending_signoff=list(impacted),
                waived=[],
                applied=False,
                signoff_sheet={
                    "change_id": order.id,
                    "change_description": order.description,
                    "blocked_by": [
                        {
                            "constraint_id": "VALIDATION",
                            "description": "变更单合法性校验失败（失败关闭）",
                            "kind": "校验拒绝",
                            "detail": err,
                            "evidence": "",
                        }
                        for err in validation_errors
                    ],
                    "impacted_verifications": list(impacted),
                    "required_action": "补齐/修正变更单后重新提交（换料须申报关键参数新值）",
                    "status": "PENDING_SIGNOFF",
                },
                waivers_used=waivers_used,
                impact_paths=impact["paths"],
                warnings=warnings + validation_errors,
                model_entry=model_entry,
                model_outside=model_outside,
                retained=retained,
                design_snapshot_hash=design_snapshot_hash,
                change_order_hash=change_order_hash,
            )
            return receipt.seal()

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
                change_order_hash=change_order_hash,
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
            change_order_hash=change_order_hash,
        )
        return receipt.seal()

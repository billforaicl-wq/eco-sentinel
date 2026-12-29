"""约束账本：三级约束的触碰判定与规则求值。

规则类型：
- param_equals: 指定器件参数须等于目标值（带容差），如电源轨电压
- param_range:  指定器件参数须落在区间内
- part_locked:  指定器件不许换料（位置/型号锁定，如连接器）
- cost_max:     整单 BOM 成本上限
- footprint_equals: 指定器件封装须等于目标封装（结构/焊盘定版）
- keepout:      指定器件禁布区——其它器件包围盒边距不得小于 radius_mm

另有两类合成触碰（无须登记约束）：
- footprint_mismatch：换料新封装与原封装不同 → locked 锁门待签核
  （同值不同封装是表面无害、实则改焊盘/结构的高危改动）。
- 间接触锁：变更经电源轨/时钟网二跳波及锁定约束的锚点器件
  （如改去耦电容波及 3V3 轨上的稳压器）→ 该锁定约束待签核。

触碰判定分两类：
- 违规触碰：改版后设计违反规则（param_equals/cost_max 等求值失败）
- 变更触碰：part_locked 器件被换料（即使新料等效，也须签核或豁免）

locked 级触碰且无有效豁免 → 停手出签核单；adjustable 级违规只记录警告。
"""
from __future__ import annotations

import math

from .adapters import decode_part_resistance, decode_part_voltage, known_params
from .graph import (ImpactGraph, _bbox_gap, capacitance_kept, constraint_rail_nets,
                    derived_changed_nets, missing_deps)
from .model import ChangeOrder, Constraint, Design

KNOWN_RULE_TYPES = ("param_equals", "param_range", "cost_max", "part_locked",
                    "footprint_equals", "keepout")


def evaluate_rule(design: Design, constraint: Constraint) -> tuple[bool, str]:
    """在给定设计上求值一条约束，返回 (是否满足, 说明)；规则写坏了按不满足处理，原因由账本校验说。"""
    try:
        return _evaluate_rule(design, constraint)
    except (KeyError, TypeError, ValueError) as e:
        return False, f"规则写坏了，没法求值（{e.args[0] if e.args else e}）"


def _evaluate_rule(design: Design, constraint: Constraint) -> tuple[bool, str]:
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
        lo, hi = float(rule["min"]), float(rule["max"])
        parts, ok = [], True
        for ref in rule.get("refs") or [rule["ref"]]:
            actual = design.component(ref).params.get(rule["param"])
            try:
                ok = ok and actual is not None and lo <= float(actual) <= hi
            except (TypeError, ValueError):
                ok = False
            parts.append(f"{ref}.{rule['param']}={actual}")
        return ok, "，".join(parts) + f"，要求 [{lo}, {hi}]"
    if rtype == "cost_max":
        total = design.total_cost()
        limit = float(rule["value"])
        return total <= limit, f"BOM 成本 ¥{total:.2f}，上限 ¥{limit:.2f}"
    if rtype == "footprint_equals":
        comp = design.component(rule["ref"])
        expected = rule.get("footprint", "")
        ok = comp.footprint == expected
        return ok, f"{rule['ref']} 当前封装 {comp.footprint}，锁定封装 {expected}"
    if rtype == "keepout":
        anchor = design.component(rule["ref"])
        radius = float(rule.get("radius_mm", 0.0))
        if not anchor.position:
            return False, f"{rule['ref']} 禁布区无坐标登记，规则不可求值（失败关闭）"
        worst = None
        for other in design.components:
            if other.ref == anchor.ref or not other.position:
                continue
            gap = _bbox_gap(anchor.position, other.position)
            if gap is not None and gap < radius and (worst is None or gap < worst[1]):
                worst = (other.ref, gap)
        if worst:
            return False, f"{worst[0]} 距 {rule['ref']} 禁布区边距 {worst[1]:.2f}mm < {radius}mm"
        return True, f"{rule['ref']} 禁布区半径 {radius}mm 内无器件侵入"
    if rtype == "part_locked":
        comp = design.component(rule["ref"])
        expected = rule.get("part", "")
        ok = (comp.part == expected) if expected else True
        return ok, f"{rule['ref']} 当前料号 {comp.part}，锁定料号 {expected or '(位置锁定)'}"
    return False, f"未知规则类型 {rtype!r}，规则不可求值，按不满足处理（失败关闭）"


def _part_locked_moved(before: Design, after: Design, ref: str) -> bool:
    """part_locked 器件位置/封装是否被改动（型号锁定含位置锁定，P0-6）。"""
    try:
        b, a = before.component(ref), after.component(ref)
    except KeyError:
        return True
    return b.position != a.position or b.footprint != a.footprint


def find_touches(before: Design, after: Design, order: ChangeOrder) -> list:
    """找出被本次变更触碰的约束（违规触碰 + part_locked 变更触碰）。"""
    changed_refs = {c.ref for c in order.changes}
    replaced_refs = {c.ref for c in order.changes if c.type == "part_replace"}
    touches = []
    for con in before.constraints:
        ok_after, detail = evaluate_rule(after, con)
        touched = False
        kind = ""
        if con.rule.get("type") not in KNOWN_RULE_TYPES:
            touched, kind = True, "规则不可求值（未知规则类型，失败关闭）"
        elif con.rule.get("type") == "part_locked" and con.rule.get("ref") in replaced_refs:
            touched, kind = True, "变更触碰（锁定器件被换料）"
        elif con.rule.get("type") == "part_locked" and con.rule.get("ref") in changed_refs \
                and _part_locked_moved(before, after, con.rule["ref"]):
            touched, kind = True, "变更触碰（锁定器件被挪位/改封装，位置锁定）"
        elif con.rule.get("type") == "keepout" and not ok_after \
                and "不可求值" in detail:
            touched, kind = True, "规则不可求值（keepout 无坐标登记，失败关闭）"
        elif not ok_after:
            ok_before, _ = evaluate_rule(before, con)
            if ok_before:
                touched, kind = True, "违规触碰（改版后违反约束）"
        # 料号解码触锁（第二轮①）：锚点换料但未申报关键参数时，
        # after 副本仍是旧值、规则求值不违规；新料号编码解出的
        # 电压/阻值若违反锁定值，触锁原因照样列入签核单。
        if not touched and con.level == "locked" \
                and con.rule.get("type") in ("param_equals", "param_range"):
            anchor = con.rule.get("ref")
            for ch in order.changes:
                if ch.type != "part_replace" or ch.ref != anchor or not ch.new_part:
                    continue
                param = con.rule.get("param", "")
                decoded = (decode_part_voltage(ch.new_part)
                           if param in ("voltage_v", "vout", "supply_v")
                           else decode_part_resistance(ch.new_part)
                           if param == "resistance_ohm" else None)
                if decoded is None:
                    continue
                if con.rule["type"] == "param_equals":
                    bad = abs(decoded - float(con.rule["value"])) > float(con.rule.get("tol", 0.0))
                else:
                    bad = not (float(con.rule["min"]) <= decoded <= float(con.rule["max"]))
                if bad:
                    touched, kind = True, "违规触碰（新料号解码值违反锁定约束）"
                    detail = (f"{anchor} 换料 {ch.new_part} 料号解码 {param}={decoded:g}，"
                              f"违反锁定约束 {con.id}（{con.description}）")
                    break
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
    # 间接触锁：变更种子不在锁定锚点上，但经电源/时钟网波及锚点
    # （种子 -> 电源轨/时钟网 -> 锚点器件，二跳）→ 锁定约束待签核。
    graph = ImpactGraph(before)
    touched_ids = {t["constraint_id"] for t in touches}
    for con in before.constraints:
        if con.level != "locked" or con.id in touched_ids:
            continue
        anchor = con.rule.get("ref")
        # 间接触锁只对数值型锁定（电压/参数区间）；part_locked 只在
        # 器件本身被换/封装变化时触发，不因同轨改动连坐。
        if con.rule.get("type") not in ("param_equals", "param_range"):
            continue
        if not anchor or anchor in changed_refs:
            continue
        # 锚定轨按账本锚点器件/引脚角色+拓扑推导，不靠网名正则
        # （P0-5：3V3 改名 VDDA 间接触锁仍触发；5V 输入侧不连坐）。
        anchor_critical = constraint_rail_nets(before, con)
        if not anchor_critical:
            continue
        for ch in order.changes:
            comp = before.component(ch.ref)
            if capacitance_kept(known_params(comp), ch, graph.on_clock(ch.ref)):
                continue  # 容值同值/加大不间接触锁，改参数与换料同口径
            seed_nets = set(ch.affects_nets) | derived_changed_nets(before, graph, ch)
            hit = seed_nets & anchor_critical
            if hit:
                touches.append({
                    "constraint_id": con.id,
                    "level": "locked",
                    "description": con.description,
                    "kind": "间接触锁（经电源/时钟网二跳波及锁定锚点）",
                    "detail": f"{ch.ref} -> {sorted(hit)} -> {anchor}（锁定锚点），"
                              + ("并联在锁定电源轨上的电容容值减小，须签核"
                                 if any(k.startswith("capacitance") for k in comp.params)
                                 else "改动波及锁定电源轨，须签核"),
                    "evidence": con.evidence,
                })
                touched_ids.add(con.id)
                break

    # footprint_mismatch 合成锁门：换料封装变化一律待签核。
    for ch in order.changes:
        if ch.type == "part_replace" and ch.new_footprint:
            orig = before.component(ch.ref).footprint
            if orig and ch.new_footprint != orig:
                touches.append({
                    "constraint_id": f"C-FOOTPRINT-{ch.ref}",
                    "level": "locked",
                    "description": f"{ch.ref} 封装锁定（焊盘/结构定版）",
                    "kind": "footprint_mismatch（换料封装变化）",
                    "detail": f"{ch.ref} 封装 {orig} -> {ch.new_footprint}，同值不同封装须签核",
                    "evidence": "合成规则：封装变化改焊盘与结构，默认锁门",
                })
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


LEVELS = ("locked", "adjustable", "free")


def _is_num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def validate_constraint_ledger(design: Design) -> list:
    """约束账本自身校验（P0-6）：账本写错不得让锁门静默失效。

    level 大小写/缺失/非法、规则类型未知、锚点器件或参数不存在
    （参数名写错）、数值字段非法、keepout 无坐标不可求值、规则
    显式 net 不存在或锚点不在该网——一律返回错误，引擎失败关闭。
    """
    errors = []
    refs = {c.ref for c in design.components}
    net_names = {n.name for n in design.nets}
    ids = [v.id for v in design.verifications]
    errors += [f"旧结论 {i} 登记了两次，账本不可核，拒绝执行" for i in sorted({i for i in ids if ids.count(i) > 1})]
    for v in design.verifications:
        lost = missing_deps(design, v)
        if lost is None:
            errors.append(f"旧结论 {v.id} 没写依赖哪些器件和网络，没法判断受不受影响，先补账本")
        elif lost:
            errors.append(f"旧结论 {v.id} 依赖的 {'、'.join(lost)} 板上没有，账本可能写错了，先改账本")
    seen = set()
    for con in design.constraints:
        cid = con.id or "(无id)"
        if not con.id:
            errors.append("约束账本条目缺 id，账本不可核，拒绝执行")
        elif con.id in seen:
            errors.append(f"约束 {cid} id 重复登记，账本不可核，拒绝执行")
        seen.add(con.id)
        if con.level not in LEVELS:
            errors.append(
                f"约束 {cid} level={con.level!r} 非法（须为 locked/adjustable/free"
                " 小写原样，缺失或大小写写错不默认放行），拒绝执行待签核")
        rule = con.rule or {}
        rtype = rule.get("type", "")
        if rtype not in KNOWN_RULE_TYPES:
            errors.append(f"约束 {cid} 规则类型 {rtype!r} 未知，规则不可求值，拒绝执行")
            continue
        ref = rule.get("ref")
        if rtype != "cost_max":
            if ref not in refs:
                errors.append(f"约束 {cid} 锚点器件 {ref!r} 不存在，拒绝执行")
                continue
        if rule.get("net") is not None:
            if rule["net"] not in net_names:
                errors.append(f"约束 {cid} 显式锚定网 {rule['net']!r} 不存在，拒绝执行")
            elif ref and ref not in next(n for n in design.nets
                                         if n.name == rule["net"]).refs():
                errors.append(f"约束 {cid} 锚点 {ref} 不在显式锚定网 {rule['net']!r} 上，拒绝执行")
        if rtype in ("param_equals", "param_range"):
            param = rule.get("param")
            for r in rule.get("refs") or [ref]:
                if r not in refs:
                    errors.append(f"约束 {cid} 锚点器件 {r!r} 不存在，拒绝执行")
                elif param not in design.component(r).params:
                    errors.append(
                        f"约束 {cid} 锁定参数 {r}.{param!r} 不存在"
                        f"（现有 {sorted(design.component(r).params)}），"
                        "参数名疑似写错，锁门不得静默失效，拒绝执行待签核")
            if rtype == "param_equals":
                if not _is_num(rule.get("value")):
                    errors.append(f"约束 {cid} value={rule.get('value')!r} 非有限数值，拒绝执行")
                if not _is_num(rule.get("tol", 0.0)) or float(rule.get("tol", 0.0)) < 0:
                    errors.append(f"约束 {cid} tol={rule.get('tol')!r} 非法，拒绝执行")
            else:
                lo, hi = rule.get("min"), rule.get("max")
                if not _is_num(lo) or not _is_num(hi) or float(lo) > float(hi):
                    errors.append(f"约束 {cid} 区间 [{lo!r}, {hi!r}] 非法，拒绝执行")
        elif rtype == "cost_max":
            if not _is_num(rule.get("value")) or float(rule["value"]) < 0:
                errors.append(f"约束 {cid} 成本上限 {rule.get('value')!r} 非法，拒绝执行")
        elif rtype == "footprint_equals":
            if not rule.get("footprint"):
                errors.append(f"约束 {cid} 未登记锁定封装，拒绝执行")
        elif rtype == "keepout":
            if not _is_num(rule.get("radius_mm")) or float(rule["radius_mm"]) <= 0:
                errors.append(f"约束 {cid} keepout radius_mm={rule.get('radius_mm')!r} 非法，拒绝执行")
            if not design.component(ref).position:
                errors.append(
                    f"约束 {cid} keepout 锚点 {ref} 无坐标登记，规则不可求值"
                    "（失败关闭），拒绝执行待签核")
    return errors

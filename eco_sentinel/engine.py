"""哨兵引擎：影响分析 → 约束守门 → 副本改版 → 增量复验 → 回执。

纪律：
- 锁定约束被触碰且无有效豁免 → 停手出签核单，工程副本不落盘改版。
- 复验只跑受影响项；需实物台架的检查不假装自动通过，走签核/豁免。
- 复验失败不静默放行：该项进待签核，回执状态降级并写明读数。
"""
from __future__ import annotations

import math
from dataclasses import asdict

from .adapters import (_REFDES_RE, CAP_TO_NF, ModelAdapter, RuleEngineAdapter, _parse_quantity,
                       decode_part_capacitance_nf, decode_part_resistance, decode_part_voltage,
                       footprint_package, known_params, mentioned_refdes, order_text_errors, part_family,
                       part_package, quantities_in_text, same_fit, standard_value, unsaid, validate_intent)
from .constraints import find_touches, make_signoff_sheet, validate_constraint_ledger
from .graph import compute_impact
from .model import ChangeOrder, Design, Verification
from .receipt import Receipt, _canonical_hash
from .speech import tone_errors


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
    """执行一项可计算复验检查，返回 (是否通过, 读数说明)；检查写坏了按未通过处理。"""
    try:
        return _run_check(design, verification)
    except (KeyError, TypeError, ValueError) as e:
        return False, f"检查写坏了，没法算（{e.args[0] if e.args else e}），按未通过处理"


def _run_check(design: Design, verification: Verification) -> tuple[bool, str]:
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
        if not all(math.isfinite(x) for x in (r_ohm, rail_v, vf)) or r_ohm <= 0:
            return False, f"LED 检查数值非法（R={r_ohm}Ω 轨压 {rail_v}V Vf {vf}V），按未通过处理"
        current_ma = (rail_v - vf) / r_ohm * 1000.0
        limit = float(check["max_ma"])
        return 0 < current_ma <= limit, (
            f"LED 电流 {current_ma:.2f}mA（轨压 {rail_v}V − Vf {vf}V，R={r_ohm:g}Ω），上限 {limit}mA"
        )
    if ctype == "rail_voltage":
        target, tol = float(check["value"]), float(check.get("tol", 0.0))
        parts, ok = [], True
        for ref in check.get("refs") or [check["ref"]]:
            try:
                actual = float(design.component(ref).params[check["param"]])
            except (KeyError, TypeError, ValueError):
                return False, f"{ref}.{check['param']} 缺失或非法，按未通过处理"
            ok = ok and math.isfinite(actual) and abs(actual - target) <= tol
            parts.append(f"{ref}.{check['param']}={actual}V")
        return ok, "，".join(parts) + f"，要求 {target}±{tol}V"
    if ctype == "bom_cost":
        total = design.total_cost()
        limit = float(check["max"])
        return math.isfinite(total) and 0 <= total <= limit, f"BOM 成本 ¥{total:.2f}，上限 ¥{limit:.2f}"
    if ctype == "pin_compatible":
        parts, ok = [], True
        for ref in check.get("refs") or [check["ref"]]:
            val = design.component(ref).params.get("pin_compatible")
            ok = ok and val is True
            parts.append(f"{ref} 引脚兼容标记: {val}")
        return ok, "，".join(parts)
    if ctype == "param_range":
        # refs 成对检查（P0-2）：改 A 必须读 A，成对器件逐颗读数
        lo, hi = float(check["min"]), float(check["max"])
        parts, ok = [], True
        for ref in check.get("refs") or [check["ref"]]:
            try:
                actual = float(design.component(ref).params[check["param"]])
            except (KeyError, TypeError, ValueError):
                return False, f"{ref}.{check['param']} 缺失或非法，按未通过处理"
            ok = ok and math.isfinite(actual) and lo <= actual <= hi
            parts.append(f"{ref}.{check['param']}={actual}")
        return ok, "，".join(parts) + f"，要求 [{lo}, {hi}]"
    return False, f"未知检查类型 {ctype}，按未通过处理（不静默放行）"


def _critical_params(design: Design) -> dict:
    """每器件的关键参数：被锁定约束或验证检查引用的参数，换料必须重新申报。"""
    crit: dict[str, set] = {}
    for con in design.constraints:
        if con.level == "locked" and con.rule.get("ref") and con.rule.get("param"):
            crit.setdefault(con.rule["ref"], set()).add(con.rule["param"])
    for v in design.verifications:
        chk = v.check
        for ref in chk.get("refs") or ([chk["ref"]] if chk.get("ref") else []):
            if chk.get("param"):
                crit.setdefault(ref, set()).add(chk["param"])
            if chk.get("type") == "pin_compatible":
                crit.setdefault(ref, set()).add("pin_compatible")
        if chk.get("type") == "led_current":
            if chk.get("rail_ref") and chk.get("rail_param"):
                crit.setdefault(chk["rail_ref"], set()).add(chk["rail_param"])
            if chk.get("led_ref") and chk.get("vf_param"):
                crit.setdefault(chk["led_ref"], set()).add(chk["vf_param"])
    return crit


# 参数物理范围（Claude 终审 P0-8）：负值/无穷/离谱量级一律失败关闭，
# 不许算出负电流还判合格。键为参数名，值为 (下限, 上限, 下限是否可取)。
_PARAM_RANGES = {
    "resistance_ohm": (0.0, 1e9, True),
    "dcr_ohm": (0.0, 1e6, True),
    "capacitance_pf": (0.0, 1e9, False),
    "capacitance_nf": (0.0, 1e9, False),
    "capacitance_uf": (0.0, 1e9, False),
    "voltage_v": (0.0, 60.0, False),
    "vout": (0.0, 60.0, False),
    "vin": (0.0, 60.0, False),
    "supply_v": (0.0, 60.0, False),
    "vf": (0.0, 10.0, False),
    "frequency_hz": (0.0, 1e10, False),
    "hold_current_a": (0.0, 100.0, False),
}
_VOLTAGE_PARAMS = {"voltage_v", "vout", "supply_v"}
_KNOWN_PARAMS = set(_PARAM_RANGES) | {"pin_compatible"}


def _value_errors(ref: str, key: str, val, existing=None) -> list:
    """单参数值类型+物理范围校验（bool 不算数值，字符串不冒充数值）。"""
    if key == "pin_compatible" or isinstance(existing, bool):
        if not isinstance(val, bool):
            return [f"{ref}.{key} 须为布尔值，实际 {val!r}，拒绝执行"]
        return []
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return [f"{ref}.{key} 须为数值，实际 {val!r}（类型混淆），拒绝执行"]
    if not math.isfinite(val):
        return [f"{ref}.{key}={val} 非有限数值，拒绝执行"]
    rng = _PARAM_RANGES.get(key)
    if rng:
        lo, hi, lo_ok = rng
        if val > hi or val < lo or (val == lo and not lo_ok):
            return [f"{ref}.{key}={val} 超出物理范围 ({lo}, {hi}]，拒绝执行"]
    return []


_PARAM_UNITS = {"resistance_ohm": "Ω", "capacitance_pf": "pF", "capacitance_nf": "nF", "capacitance_uf": "uF",
                "voltage_v": "V", "vout": "V", "vin": "V", "supply_v": "V", "hold_current_a": "A", "frequency_hz": "Hz"}


def order_targets(design: Design, order: ChangeOrder) -> list:
    """把变更条目写成「位号 从什么 到什么」，拿去跟原话对。"""
    out = []
    for ch in order.changes:
        comp = next((c for c in design.components if c.ref == ch.ref), None)
        if comp is None:
            continue
        for key, val in {**ch.new_params, **({ch.param: ch.new} if ch.param else {})}.items():
            nums = [v if isinstance(v, (int, float)) and not isinstance(v, bool) else None for v in (comp.params.get(key), val)]
            out.append({"refdes": ch.ref, **{k: "" if v is None else format(v, ".12g") + _PARAM_UNITS.get(key, "")
                                             for k, v in zip(("from_val", "to_val"), nums)}})
        if ch.new_part:
            out.append({"refdes": ch.ref, "from_val": comp.part, "to_val": ch.new_part})
    return out


def _intent_errors(design: Design, order: ChangeOrder) -> list:
    """模型意图进执行链对账（P0-1）：拒答/熔断/漏项/值不一致即停手。"""
    errors = []
    refs = {c.ref for c in design.components}
    change_refs = {c.ref for c in order.changes}
    # 描述提及位号与变更条目对账（无模型意图时也做确定性对账）
    mentioned = mentioned_refdes(order.description, refs)
    missing_desc = sorted(mentioned - change_refs)
    if missing_desc:
        errors.append(
            f"变更描述提及位号 {'、'.join(missing_desc)} 未出现在变更条目中"
            "（描述与条目不一致，疑似漏项），拒绝执行待签核")
    if order.intent_gate_status == "SCHEMA_REJECTED":
        errors.append("模型意图输出门熔断（SCHEMA_REJECTED），转人工待签核")
        return errors
    if not order.intent:
        # 变更单是人写的：不逐词核，但说明里写着「不要换」「没定」，或者写的数跟条目对不上，照样停手
        spans = [(m.start(1), m.group(1)) for m in _REFDES_RE.finditer((order.description or "").upper())]
        errors += tone_errors(order.description, lambda a, b: any(a <= p < b and r in change_refs for p, r in spans))
        targets, part_of = order_targets(design, order), {c.ref: c.part for c in design.components}
        errors += order_text_errors(targets, order.description, {r: part_of[r] for r in change_refs & set(part_of)},
                                    [n.name for n in design.nets])
        lost = unsaid(targets, order.description, part_of) if order.description else []
        return errors + ([f"原话里找不到 {'、'.join(lost)} 的这处改动，停手待签核"] if lost else [])
    gate_errors = validate_intent(order.intent, refs, source_text=order.description,
                                  part_of={c.ref: c.part for c in design.components},
                                  names=[n.name for n in design.nets])
    if gate_errors:
        errors.extend(f"模型意图未过输出门：{e}" for e in gate_errors)
        return errors
    if order.intent.get("intent_type") == "INSUFFICIENT_EVIDENCE":
        errors.append("模型判定信息不足拒答（INSUFFICIENT_EVIDENCE），"
                      "回执不得 READY，转人工待签核")
        return errors
    targets = order.intent.get("targets", [])
    target_refs = {t["refdes"] for t in targets}
    if target_refs != change_refs:
        errors.append(
            f"模型意图里的位号 {'、'.join(sorted(target_refs)) or '（空）'} 与变更条目的 "
            f"{'、'.join(sorted(change_refs)) or '（空）'} 不一致（漏项/多项），拒绝执行待签核")
        return errors
    # 四道不依赖模型的核对（Claude 第二轮①）：意图与变更单同源时
    # 互相对账必然一致，必须拿原文与工程现值当第三方证据。
    mentioned = mentioned_refdes(order.description, refs)
    for t in targets:
        ref = t["refdes"]
        # 核对四：原文没写位号停手请人确认，不许模型猜；原文写了
        # 该器件现料号（确定性映射）不算猜。
        comp = design.component(ref)
        if ref not in mentioned and comp.part not in (order.description or ""):
            errors.append(
                f"变更描述未提及位号 {ref}（也未写其现料号 {comp.part}），"
                "模型不得猜位号，停手请人确认待签核")
        if t.get("attribute") in ("value", "voltage"):
            span = t.get("source_span", "")
            span_qtys = quantities_in_text(span)
            # 核对一：新值必须能从原文片段解析出来
            to_qty = _parse_quantity(t.get("to_val", ""))
            if to_qty is None or not any(
                    abs(q - to_qty) <= max(1e-15, abs(to_qty) * 0.01) for q in span_qtys):
                errors.append(
                    f"模型意图 {ref} 新值 {t.get('to_val')!r} 无法从原文片段 "
                    f"{span!r} 解析（原文没写这个值），拒绝执行待签核")
            # 核对二：原值必须等于工程现值
            from_qty = _parse_quantity(t.get("from_val", ""))
            now = {k: v for k, v in known_params(comp).items()
                   if isinstance(v, (int, float)) and not isinstance(v, bool)}
            if not now:
                errors.append(f"{ref} 的数值账本里没登记，料号 {comp.part} 也看不出来，原值没法核，停手待签核")
            elif from_qty is None or not any(
                    abs(v * CAP_TO_NF.get(k, 1e9) * 1e-9 - from_qty) <= max(1e-15, abs(from_qty) * 0.01)
                    for k, v in now.items()):  # 容差只按比例：以前写死 1nF，皮法级电容等于没核
                shown = "、".join(f"{v:g}{_PARAM_UNITS.get(k, '')}" for k, v in now.items())
                errors.append(f"模型意图 {ref} 原值 {t.get('from_val')!r} 与工程现值 {shown} 对不上，拒绝执行待签核")
    # 逐 target 新值对账：意图说改到多少，条目必须改到多少
    scale = {"capacitance_pf": 1e-12, "capacitance_nf": 1e-9, "capacitance_uf": 1e-6}
    for t in targets:
        ref, attr, to_val = t["refdes"], t.get("attribute"), t.get("to_val", "")
        chs = [c for c in order.changes if c.ref == ref]
        if attr == "mpn":
            if not any(c.type == "part_replace" and c.new_part == to_val for c in chs):
                errors.append(f"模型意图 {ref} 换料 {to_val!r} 与变更条目不一致，拒绝执行")
        elif attr == "footprint":
            if not any(c.new_footprint == to_val for c in chs):
                errors.append(f"模型意图 {ref} 封装 {to_val!r} 与变更条目不一致，拒绝执行")
        elif attr in ("value", "voltage"):
            qty = _parse_quantity(to_val)
            matched = False
            for c in chs:
                candidates = []
                if c.type == "param_change" and c.param:
                    candidates.append((c.param, c.new))
                candidates.extend(c.new_params.items())
                for key, val in candidates:
                    if isinstance(val, (int, float)) and not isinstance(val, bool):
                        expected = qty / scale[key] if key in scale else qty
                        if qty is not None and abs(val - expected) <= max(1e-9, abs(expected) * 1e-6):
                            matched = True
            if not matched:
                errors.append(
                    f"模型意图 {ref} 新值 {to_val!r} 与变更条目新值不一致，拒绝执行")
    return errors


def validate_order(design: Design, order: ChangeOrder) -> list:
    """变更单合法性校验（失败关闭，2026-12-16 Claude 复盘 P0-1/4）。

    空单、未知器件/参数名/变更类型、换料未申报关键参数（新料参数
    缺证据时旧参数不得沿用判定）一律拒绝执行，进待签核。
    """
    errors: list[str] = []
    errors.extend(validate_constraint_ledger(design))
    if order.extra_keys:
        errors.append(f"变更单含未知字段 {'、'.join(order.extra_keys)}（白名单拒绝），拒绝执行")
    errors.extend(_intent_errors(design, order))
    if not order.changes:
        errors.append("空变更单：无任何变更条目，拒绝执行")
        return errors
    refs = {c.ref for c in design.components}
    # 描述夹带（Opus5.6 三洞之三）：条目位号须在描述中出现（或写其
    # 现料号），描述写 R3 R4 条目夹带 R5 一律停手，不靠意图对账兜底。
    if order.description:
        mentioned = mentioned_refdes(order.description, refs)
        # 描述一个位号都没写时不判夹带（无意图口语由意图门/人工确认管）；
        # 写了位号却夹带未写位号才停手。
        for ch in order.changes if mentioned else []:
            if ch.ref in refs and ch.ref not in mentioned \
                    and design.component(ch.ref).part not in order.description:
                errors.append(
                    f"变更条目位号 {ch.ref} 未在变更描述中出现（疑似夹带），拒绝执行待签核")
    net_names = {n.name for n in design.nets}
    crit = _critical_params(design)
    held = {c.rule.get("ref") for c in design.constraints  # 型号上了锁的归锁管：没人签字过不去，签了字就是有人批准
            if c.level == "locked" and c.rule.get("type") == "part_locked"}
    swapped, first = {}, {}
    for ch in order.changes:  # 同一颗写了两样：后一条会盖掉前一条，不能替人挑
        if ch.type == "part_replace" and swapped.setdefault(ch.ref, ch) is not ch:
            errors.append(f"{ch.ref} 在变更单里换了两次（{swapped[ch.ref].new_part or '没写料号'}、{ch.new_part or '没写料号'}），"
                          "不知道该听哪一条，停手待签核")
            continue
        for key, val in {**ch.new_params, **({ch.param: ch.new} if ch.param else {})}.items():
            if first.setdefault((ch.ref, key), val) != val:
                errors.append(f"{ch.ref}.{key} 写了两个不同的值（{first[ch.ref, key]}、{val}），不知道该听哪一个，停手待签核")
    for ch in order.changes:
        if ch.extra_keys:
            errors.append(
                f"{ch.ref} {ch.type} 含白名单外字段 {'、'.join(ch.extra_keys)}"
                "（夹带或键名写错，不静默丢弃），拒绝执行")
        if ch.new_cost is not None:
            if isinstance(ch.new_cost, bool) or not isinstance(ch.new_cost, (int, float)) \
                    or not math.isfinite(ch.new_cost) or ch.new_cost < 0:
                errors.append(f"{ch.ref} new_cost={ch.new_cost!r} 非法（须有限非负数值），拒绝执行")
        for key, val in ch.new_params.items():
            known = key in _KNOWN_PARAMS or (
                ch.ref in refs and key in design.component(ch.ref).params)
            if not known:
                errors.append(f"{ch.ref} new_params 含未知参数 {key!r}，拒绝执行")
            else:
                existing = design.component(ch.ref).params.get(key) if ch.ref in refs else None
                errors.extend(_value_errors(ch.ref, key, val, existing))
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
                        f"{ch.ref} 无参数 {ch.param!r}（现有 {'、'.join(sorted(comp.params)) or '一个都没有'}），参数名疑似写错，拒绝执行"
                    )
                elif ch.new is None:
                    errors.append(f"{ch.ref}.{ch.param} 未给出新值，拒绝执行")
                else:
                    errors.extend(_value_errors(ch.ref, ch.param, ch.new,
                                                comp.params.get(ch.param)))
            elif ch.new_cost is None:
                errors.append(f"{ch.ref} param_change 未指明参数也未改成本，拒绝执行")
        elif ch.type == "part_replace":
            if not ch.new_part:
                odd = next((v for k, v in ch.new_params.items() if k in ("resistance_ohm",) or k.startswith("capacitance")), None)
                errors.append(f"{ch.ref} part_replace 未给出新料号，拒绝执行" + (
                    f"（{odd:g}{_PARAM_UNITS.get(next(iter(ch.new_params)), '')} 不是 E24/E96 标准值，推不出现成料号，请直接写料号）"
                    if isinstance(odd, (int, float)) and not standard_value(odd) else ""))
            # 换了型号，封装和引脚要么从料号里看得出没变，要么有人核过规格书、写明引脚兼容
            unproven = bool(ch.new_part) and ch.new_part != comp.part and ch.ref not in held \
                and ch.new_params.get("pin_compatible") is not True and not same_fit(ch.new_part, comp.part)
            if unproven:
                errors.append(
                    f"{ch.ref} 换料 {ch.new_part}：从料号看不出封装和引脚跟原来的 {comp.part} 一样，停手待签核。"
                    "人核过规格书，再在变更单里写明 pin_compatible")
            missing = crit.get(ch.ref, set()) - set(ch.new_params) - ({"pin_compatible"} if unproven else set())
            if missing:
                errors.append(
                    f"{ch.ref} 换料 {ch.new_part or '?'} 未申报关键参数 {'、'.join(sorted(missing))}"
                    "（新料参数缺证据，旧值不得沿用），拒绝执行待签核"
                )
            if not ch.new_footprint:
                errors.append(
                    f"{ch.ref} 换料未申报 new_footprint（封装须显式申报，"
                    "同封装也要写明），拒绝执行待签核")
            # 封装前缀比对（Opus5.6 三洞之一）：0603 料报 0402 封装
            # （同封装申报绕过 footprint_mismatch）即停手。
            pkg_new, pkg_old = part_package(ch.new_part), part_package(comp.part)
            pkg_fp = footprint_package(ch.new_footprint)
            if pkg_new and pkg_fp and pkg_new != pkg_fp:
                errors.append(
                    f"{ch.ref} 换料 {ch.new_part} 封装前缀 {pkg_new} 与申报封装 "
                    f"{ch.new_footprint}（{pkg_fp}）不一致，拒绝执行待签核")
            elif pkg_new and pkg_old and pkg_new != pkg_old \
                    and ch.new_footprint == comp.footprint:
                errors.append(
                    f"{ch.ref} 换料 {ch.new_part} 封装 {pkg_new} 与原器件封装 "
                    f"{pkg_old} 不同却申报同封装，拒绝执行待签核")
            # 料号解码对账（P0-3）：自报电压与料号编码冲突即停；
            # 电压类关键参数解不出编码即待签核，不许自证。
            decoded_v = decode_part_voltage(ch.new_part)
            declared_v = [ch.new_params[k] for k in _VOLTAGE_PARAMS if k in ch.new_params]
            if decoded_v is not None:
                for val in declared_v:
                    if isinstance(val, (int, float)) and abs(val - decoded_v) > 1e-9:
                        errors.append(
                            f"{ch.ref} 换料 {ch.new_part} 料号解码电压 {decoded_v}V "
                            f"与自报 {val}V 冲突（参数自证），拒绝执行待签核")
            elif ch.new_part and crit.get(ch.ref, set()) & _VOLTAGE_PARAMS and ch.new_part != comp.part:
                errors.append(
                    f"{ch.ref} 换料 {ch.new_part} 料号解码表查不到输出电压"
                    "（关键参数无独立证据），拒绝执行待签核")
            fam_new, fam_old = part_family(ch.new_part), part_family(comp.part)
            if fam_new and fam_old and fam_new != fam_old:
                errors.append(
                    f"{ch.ref} 换料功能族不一致：原 {comp.part}（{fam_old}）"
                    f"-> {ch.new_part}（{fam_new}），拒绝执行待签核")
            # 电阻料号解码对账（第二轮新 P0-1）：自报阻值与料号编码
            # 冲突即停；阻值是关键参数而料号解不出编码（编造料号
            # FAKE-123 之类）即待签核，不许自证。
            decoded_r = decode_part_resistance(ch.new_part)
            if decoded_r is not None:
                val = ch.new_params.get("resistance_ohm")
                if isinstance(val, (int, float)) and abs(val - decoded_r) > max(1e-9, decoded_r * 0.01):
                    errors.append(
                        f"{ch.ref} 换料 {ch.new_part} 料号解码阻值 {decoded_r:g}Ω "
                        f"与自报 {val:g}Ω 冲突（参数自证），拒绝执行待签核")
            elif ch.new_part and "resistance_ohm" in crit.get(ch.ref, set()) and ch.new_part != comp.part:
                errors.append(
                    f"{ch.ref} 换料 {ch.new_part} 料号解码表查不到阻值"
                    "（关键参数无独立证据，编造/未知料号不放行），拒绝执行待签核")
            # 电容同理：执行器照料号换，料号写 10nF、变更单填 220nF，按 220nF 放行就是假保证
            decoded_c = decode_part_capacitance_nf(ch.new_part)
            told = {k: v for k, v in ch.new_params.items()
                    if k in CAP_TO_NF and isinstance(v, (int, float)) and not isinstance(v, bool)}
            if decoded_c is not None:
                for k, v in told.items():
                    if abs(v * CAP_TO_NF[k] - decoded_c) > decoded_c * 0.01:
                        errors.append(
                            f"{ch.ref} 换料 {ch.new_part} 料号解码容值 {decoded_c / CAP_TO_NF[k]:g}{_PARAM_UNITS[k]} "
                            f"与自报 {v:g}{_PARAM_UNITS[k]} 冲突（参数自证），拒绝执行待签核")
            elif crit.get(ch.ref, set()) & set(CAP_TO_NF) and fam_new and ch.new_part != comp.part:
                errors.append(
                    f"{ch.ref} 换料 {ch.new_part} 料号解码表查不到容值"
                    "（关键参数无独立证据），拒绝执行待签核")
            # 未知功能族 + 申报数值关键参数 + 无任何解码证据 = 自证
            crit_numeric = {k for k in crit.get(ch.ref, set()) if k != "pin_compatible"}
            if (ch.new_part and fam_new is None and crit_numeric and ch.new_part != comp.part
                    and decoded_v is None and decoded_r is None):
                errors.append(
                    f"{ch.ref} 换料 {ch.new_part} 功能族未知且关键参数 "
                    f"{'、'.join(sorted(crit_numeric))} 无料号解码证据（参数自证），拒绝执行待签核")
        elif ch.type == "net_change":
            if not ch.new_params:
                errors.append(f"{ch.ref} net_change 未给出任何参数变更，拒绝执行")
            for key in ch.new_params:
                if key not in comp.params:
                    errors.append(f"{ch.ref} 无参数 {key!r}，参数名疑似写错，拒绝执行")
        else:
            errors.append(f"未知变更类型 {ch.type!r}（{ch.ref}），拒绝执行")
    return errors


def _check_references(verification) -> set:
    """一项检查直接引用的 (位号, 参数) 集合（覆盖闸口径）。"""
    chk = verification.check
    refs = set()
    for ref in chk.get("refs") or ([chk["ref"]] if chk.get("ref") else []):
        if chk.get("param"):
            refs.add((ref, chk["param"]))
        if chk.get("type") == "pin_compatible":
            refs.add((ref, "pin_compatible"))
    if chk.get("type") == "led_current":
        if chk.get("resistor_ref"):
            refs.add((chk["resistor_ref"], "resistance_ohm"))
        if chk.get("rail_ref") and chk.get("rail_param"):
            refs.add((chk["rail_ref"], chk["rail_param"]))
        if chk.get("led_ref") and chk.get("vf_param"):
            refs.add((chk["led_ref"], chk["vf_param"]))
    return refs


def _uncovered_changes(design: Design, order: ChangeOrder, impacted: list, waived: list) -> list:
    """覆盖闸（P0-2/P0-8）：被改参数无检查直接引用 -> 待签核说明清单。

    param_change 严格到参数级（改 A 读 B 不算覆盖）；part_replace 的
    申报参数只要该器件被任一受影响检查直接引用即算有证据（引脚兼容
    等申报项），但器件完全无人引用仍待签核。成本变化须有 BOM 检查。
    """
    ver_by_id = {v.id: v for v in design.verifications}
    covered, covered_refs, has_bom = set(), set(), False
    for vid in impacted:
        v = ver_by_id[vid]
        if v.check.get("type") == "bom_cost":
            has_bom = True
        for ref, param in _check_references(v):
            covered.add((ref, param))
            covered_refs.add(ref)
        if vid in waived:  # 有人签过字的结论，它依赖的器件算有人负责；没签字的，要有检查直接读到这颗才算
            covered_refs.update(v.dep_components)
    uncovered = []
    for ch in order.changes:
        comp = design.component(ch.ref)
        if ch.type == "param_change" and ch.param:
            if comp.params.get(ch.param) != ch.new and (ch.ref, ch.param) not in covered:
                uncovered.append(
                    f"{ch.ref}.{ch.param} 改了，没有一条检查直接读它（改 A 读 B 不算复验），没有依据放行，待签核")
        elif ch.type == "net_change":
            for key in ch.new_params:
                if comp.params.get(key) != ch.new_params[key] and (ch.ref, key) not in covered:
                    uncovered.append(
                        f"{ch.ref}.{key} 改了，没有一条检查直接读它，没有依据放行，待签核")
        elif ch.type == "part_replace":
            if ch.ref not in covered_refs:
                uncovered.append(
                    f"{ch.ref} 换了料，没有一条检查直接读过这颗，没有依据放行，待签核")
        if ch.new_cost is not None and ch.new_cost != comp.cost and not has_bom:
            uncovered.append(
                f"{ch.ref} 成本变了，没有 BOM 成本检查受影响，待签核")
    return uncovered


class Sentinel:
    def __init__(self, adapter: ModelAdapter | None = None):
        self.adapter = adapter or RuleEngineAdapter()

    def process(self, design: Design, order: ChangeOrder, case: str = "") -> Receipt:
        classification = self.adapter.classify_change(order.description)
        validation_errors = validate_order(design, order)
        refs = {c.ref for c in design.components}
        known = all(ch.ref in refs for ch in order.changes)
        if known:
            impact = compute_impact(design, order)
        else:
            # 有位号不在板上，影响面没法算：一条都不能写成「沿用」
            everything = [v.id for v in design.verifications]
            impact = {"impacted_verifications": [], "beyond_boundary_verifications": everything, "paths": {},
                      "basis": {i: "未判定：变更单里有板上没有的位号，影响面没有计算" for i in everything}}
        impacted = list(impact["impacted_verifications"])
        model_outside = list(impact["beyond_boundary_verifications"])
        retained = [
            v.id
            for v in design.verifications
            if v.id not in set(impacted) and v.id not in set(model_outside)
        ]
        design_snapshot_hash = _canonical_hash(asdict(design))

        # 位号不在板上时 validation_errors 必不为空，下面直接出停手回执
        after = apply_changes(design, order) if known else design
        touches = find_touches(design, after, order) if known else []
        locked_touches = [t for t in touches if t["level"] == "locked"]
        warnings = [
            f"可调约束警告 {t['constraint_id']}: {t['detail']}"
            for t in touches
            if t["level"] != "locked"
        ]

        waivers_used = []
        blocking = []
        for t in locked_touches:
            waiver = order.waiver_for(t["constraint_id"], design.approvers)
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
                    # 签核单同时列触锁原因（第二轮①）：校验失败提前
                    # 返回不得丢掉已算好的触锁结果，锁门原因须可见。
                    "blocked_by": [
                        {
                            "constraint_id": "VALIDATION",
                            "description": "变更单合法性校验失败（失败关闭）",
                            "kind": "校验拒绝",
                            "detail": err,
                            "evidence": "",
                        }
                        for err in validation_errors
                    ] + [
                        {
                            "constraint_id": t["constraint_id"],
                            "description": t.get("description", ""),
                            "kind": "锁定约束触碰",
                            "detail": t["detail"],
                            "evidence": t.get("evidence", ""),
                        }
                        for t in blocking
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
                coverage_basis=impact["basis"],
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
                coverage_basis=impact["basis"],
                design_snapshot_hash=design_snapshot_hash,
                change_order_hash=change_order_hash,
            )
            return receipt.seal()

        # 未被锁定约束拦下：副本改版生效，增量复验受影响项
        reverified, pending, waived = [], [], []
        # 引脚兼容从料号编码里推不出来：换了别的料号又只有变更单自己说兼容的，回执要写明
        self_told = [ch.ref for ch in order.changes if ch.new_params.get("pin_compatible") is True
                     and ch.new_part != design.component(ch.ref).part]
        warnings += [f"{r} 换成 {ch.new_part}，引脚兼容只有变更单自报，签字前请对规格书" for r in self_told
                     for ch in order.changes if ch.ref == r]
        details = {}
        ver_by_id = {v.id: v for v in design.verifications}
        for vid in impacted:
            waiver = order.waiver_for(vid, design.approvers)
            if waiver:
                waived.append(vid)
                waivers_used.append(
                    {"target": vid, "approver": waiver.approver, "reason": waiver.reason}
                )
                details[vid] = f"人工豁免（{waiver.approver}）：{waiver.reason}"
                continue
            check = ver_by_id[vid].check
            ok, detail = run_check(after, ver_by_id[vid])
            told = [r for r in self_told if check.get("type") == "pin_compatible" and r in (check.get("refs") or [check.get("ref")])]
            if told:
                detail += "（变更单自报，没有核对规格书）"
            details[vid] = detail
            if ok:
                reverified.append(vid)
            else:
                pending.append(vid)

        uncovered = _uncovered_changes(design, order, impacted, waived)
        warnings = warnings + uncovered
        if not impacted:
            # 零证据（P0-8）：影响 0 项不得 PASS，方程 0=0+0+0 不是证据
            status = "NO_EVIDENCE"
            warnings.append("这次改动一条旧结论都没碰到，拿不出复验读数，不能当通过，待人工确认影响面")
        elif pending or uncovered:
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
            applied=bool(impacted),
            signoff_sheet=None,
            waivers_used=waivers_used,
            impact_paths=impact["paths"],
            reverify_details=details,
            warnings=warnings,
            model_entry=model_entry,
            model_outside=model_outside,
            retained=retained,
            coverage_basis=impact["basis"],
            design_snapshot_hash=design_snapshot_hash,
            change_order_hash=change_order_hash,
        )
        return receipt.seal()

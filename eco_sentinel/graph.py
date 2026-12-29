"""影响图谱：器件 ↔ 网络二部图上的变更传播。

传播规则（可核、保守、不过度扩散）：
1. 变更器件为种子；变更声明的受影响网络（affects_nets）为电气性质
   被改变的网络；未声明时取变更器件所在网络（全局网络除外）。
2. 受影响器件 = 种子器件 ∪ 受影响网络上的全部器件（二阶波及）。
3. 受影响验证项 = 依赖登记与受影响器件或受影响网络相交的验证项。
4. 全局网络（地网络集合 GLOBAL_NETS）不做通配扩散——否则任何变更
   都会波及全板，影响清单失去意义；但变更声明触及地拓扑（affects_nets
   含全局网络）时，依赖地网络的验证项计入受影响。电源轨/时钟网已实现分级特判（net_class + 二跳波及面 tier2_nets）；
   affects_nets 只能扩大不能缩小；同层空间邻近（包围盒边距
   ≤2mm）建空间边计入波及。
5. BOM 成本类验证项（scope=bom）仅当整单成本实际变化时才算受影响。
6. 传播边界外：没进影响清单、但从改动器件出发全图可达的验证项标为
   「模型外·未覆盖」（未判定）单列回执，不计为「未受影响」——模型没算到
   不等于确认安全。只有全图搜索也碰不到的才算「沿用」。
7. 全图搜索不穿过连接器：连接器各引脚在板内互不导通，波及它的供电脚
   不等于波及它的信号脚；改动的就是连接器本身时，它的所有网络照常展开。
   线缆或对端板把引脚连起来的情况不在模型内。

每项影响都记录传播路径（变更器件 → 网络 → 验证项）；没进影响清单的每一项
也写明判定依据和最近几跳可达，回执里逐项可追。
"""
from __future__ import annotations

import math
import re

from .adapters import CAP_TO_NF, decode_part_capacitance_nf, known_params, part_family
from .model import ChangeOrder, Design

GLOBAL_NETS = {"GND", "AGND", "DGND", "PGND"}

# 网络分级特判（2026-12-16 复盘 P0）：电源轨/时钟网是隐式耦合通道，
# 改动波及它们时按高权重传播（全网器件 + 经其器件的二跳网络），
# 防「只改一颗去耦/负载电容」式漏报；普通信号网维持二阶邻域，
# 防单改一颗滤波电容引发全板误报爆炸。
_POWER_RE = re.compile(
    r"^(VBUS|VIN|VOUT|VCC|VDD|VEE|PWR|AVDD|DVDD|VCORE|VSYS|BAT|"
    r"\+?\d+V\d*|\d+V\d+)([_\-].*)?$",
    re.IGNORECASE,
)
_CLOCK_RE = re.compile(r"(CLK|OSC|XTAL|MCLK|HSE|LSE)", re.IGNORECASE)

SPATIAL_THRESHOLD_MM = 2.0  # 同层包围盒边距 ≤ 此值建空间邻近边


def _net_voltage_token(name: str):
    """网名里明示的电压值（3V3->3.3、+3.3V->3.3、5V->5.0），无则 None。"""
    m = re.search(r"(\d+)\.(\d+)\s*V", name or "", re.IGNORECASE)
    if m:
        return float(f"{m.group(1)}.{m.group(2)}")
    m = re.search(r"(\d+)V(\d+)", name or "", re.IGNORECASE)
    if m:
        return float(f"{m.group(1)}.{m.group(2)}")
    m = re.search(r"(\d+)\s*V(?![\d.])", name or "", re.IGNORECASE)
    if m:
        return float(m.group(1))
    return None


_OUTPUT_PIN_RE = re.compile(r"^(OUT|VOUT|OUTPUT|VO)$", re.IGNORECASE)


def missing_deps(design: Design, v) -> list | None:
    """这条旧结论登记的依赖里，板上没有的那几个；什么依赖都没登记的返回 None。"""
    chk = v.check
    refs = v.dep_components | set(chk.get("refs") or []) | {chk[k] for k in ("ref", "resistor_ref", "rail_ref", "led_ref") if chk.get(k)}
    if not v.dep_components and not v.dep_nets and v.depends_on.get("scope") != "bom":
        return None
    return sorted(refs - {c.ref for c in design.components}) + sorted(v.dep_nets - {n.name for n in design.nets})


def constraint_rail_nets(design: Design, con) -> set:
    """锁定约束的锚定轨：按账本锚点器件/引脚角色+拓扑推导，不靠网名正则
    （Claude 终审 P0-5：3V3 改名 VDDA 锁门不得失效）。

    优先级：规则显式 net（须真实存在且锚点挂在该网）> 锚点输出脚
    （OUT/VOUT 角色）所在网 > 拓扑推导——锚点非地网络中剔除上游侧
    （网名明示电压与锁定值不符的输入轨、串联保险丝所在网）。
    """
    rule = con.rule or {}
    anchor = rule.get("ref")
    if not anchor:
        return set()
    nets_by_name = {n.name: n for n in design.nets}
    declared = rule.get("net")
    if declared and declared in nets_by_name and anchor in nets_by_name[declared].refs():
        return {declared}
    anchor_nets = {n.name for n in design.nets
                   if anchor in n.refs() and n.name not in GLOBAL_NETS}
    out_nets = {n.name for n in design.nets for pin in n.pins
                if pin.get("ref") == anchor
                and _OUTPUT_PIN_RE.match(str(pin.get("pin", "")))}
    out_nets &= anchor_nets
    if out_nets:
        return out_nets
    locked_v = rule.get("value") if rule.get("type") == "param_equals" else None
    rails = set()
    for name in anchor_nets:
        token = _net_voltage_token(name)
        if isinstance(locked_v, (int, float)) and token is not None \
                and abs(token - float(locked_v)) > 0.01:
            continue  # 明示电压不符：上游输入轨，不是锁定输出轨
        if any(r.startswith("F") for r in nets_by_name[name].refs()):
            continue  # 串联保险丝所在网是供电入口侧
        rails.add(name)
    return rails or anchor_nets


def locked_rail_nets(design: Design) -> set:
    """全部 locked 数值约束锚定的轨网集合（改名后仍按拓扑认轨）。"""
    rails = set()
    for con in design.constraints:
        if con.level == "locked" and (con.rule or {}).get("type") in (
                "param_equals", "param_range"):
            rails |= constraint_rail_nets(design, con)
    return rails


def net_class(name: str, design: Design | None = None) -> str:
    """网络分级：ground / power / clock / signal。

    传 design 时锁定轨按约束账本锚定判 power，网名改成 VDDA 之类
    不再降级为信号网（P0-5）；无 design 时退回网名正则（仅展示用）。
    """
    if name in GLOBAL_NETS:
        return "ground"
    if design is not None and name in locked_rail_nets(design):
        return "power"
    if _POWER_RE.match(name or ""):
        return "power"
    if _CLOCK_RE.search(name or ""):
        return "clock"
    return "signal"


def _bbox_gap(a: dict, b: dict) -> float | None:
    """两器件包围盒边距（mm）；坐标/层缺失或不同层返回 None。"""
    try:
        if a.get("layer", "top") != b.get("layer", "top"):
            return None
        dx = abs(float(a["x_mm"]) - float(b["x_mm"])) - (
            float(a.get("w_mm", 0)) + float(b.get("w_mm", 0))
        ) / 2.0
        dy = abs(float(a["y_mm"]) - float(b["y_mm"])) - (
            float(a.get("h_mm", 0)) + float(b.get("h_mm", 0))
        ) / 2.0
    except (KeyError, TypeError, ValueError):
        return None
    return math.hypot(max(dx, 0.0), max(dy, 0.0))


def capacitance_kept(params: dict, ch, on_clock: bool = False) -> bool:
    """容值没变坏（改参数与换料同口径）：不动锁定轨，也不算容值减小。

    去耦电容同值或加大都算没变坏；晶振负载电容有中心值，加大一样会跑偏，
    只有同值才算没变（以前 C8 20→100pF 只算到 1 项，C7 20→18pF 反而算到 9 项）。
    """
    new = {k: v for k, v in ch.new_params.items() if k.startswith("capacitance")}
    if ch.type == "param_change" and ch.param.startswith("capacitance"):
        new = {ch.param: ch.new}
    num = lambda v: isinstance(v, (int, float)) and not isinstance(v, bool)
    coded = decode_part_capacitance_nf(ch.new_part) if ch.type == "part_replace" else None
    if coded is not None:  # 执行器是照料号换的，料号写多少就按多少算，不听变更单自报
        new = {k: coded / CAP_TO_NF[k] for k in new if k in CAP_TO_NF}
    return bool(new) and all(
        num(params.get(k)) and num(v) and v >= params[k] * (1 - 1e-6)
        and (not on_clock or v <= params[k] * (1 + 1e-6)) for k, v in new.items())


def derived_changed_nets(design: Design, graph: "ImpactGraph", ch) -> set:
    """图谱推导的受影响网络（affects_nets 只能在此基础上扩大）。

    信号网默认计入；电源/时钟网只在改动确实改变其电气性质时计入：
    换源器件（稳压器/供电参数）、改并联在轨上的去耦/负载电容
    （器件只接电源/时钟+地）、改电压/频率/容值类参数且器件挂在
    电源/时钟网上。普通上拉电阻改阻值不算改电源轨，防误报爆炸。
    """
    seed_nets = {n for n in graph.nets_of(ch.ref) if n not in GLOBAL_NETS}
    critical = {n for n in seed_nets if net_class(n, design) in ("power", "clock")}
    derived = {n for n in seed_nets if n not in critical}
    if not critical:
        return derived
    comp = next((c for c in design.components if c.ref == ch.ref), None)
    params = known_params(comp) if comp else {}
    cap_weakened = not capacitance_kept(params, ch, graph.on_clock(ch.ref))
    shunt = cap_weakened and seed_nets <= critical and (
        ch.ref.startswith("C") or any(k.startswith("capacitance") for k in params)
    )  # 只接电源/时钟+地的电容：去耦/负载电容类
    source = any(k in params for k in ("voltage_v", "vout", "supply_v")) or any(
        k in ch.new_params for k in ("voltage_v", "vout", "supply_v")
    )
    critical_param = cap_weakened and ch.param in (
        "voltage_v", "vout", "supply_v", "frequency_hz", "capacitance_pf", "capacitance_nf",
    )
    if shunt or critical_param:
        derived |= critical
    elif source:
        # 源器件换型改的是输出轨；输入轨（VBUS/VIN）电压不变，
        # 不因 LDO 换型把 USB 枚举等输入侧结论卷入（声明了才算）。
        derived |= {n for n in critical if n.upper() not in ("VBUS", "VIN")}
    return derived


class ImpactGraph:
    def __init__(self, design: Design):
        self.design = design
        self.comp_nets: dict[str, set] = {}
        self.net_comps: dict[str, set] = {}
        for net in design.nets:
            refs = net.refs()
            self.net_comps[net.name] = refs
            for ref in refs:
                self.comp_nets.setdefault(ref, set()).add(net.name)

    def nets_of(self, ref: str) -> set:
        return set(self.comp_nets.get(ref, set()))

    def comps_on(self, net: str) -> set:
        return set(self.net_comps.get(net, set()))

    def on_clock(self, ref: str) -> bool:
        return any(net_class(n, self.design) == "clock" for n in self.nets_of(ref))


_CONNECTOR_REF_RE = re.compile(r"^(J|P|CN)\d")


def is_connector(comp) -> bool:
    return bool(_CONNECTOR_REF_RE.match(comp.ref)) or part_family(comp.part) == "connector"


def trace_reach(graph: ImpactGraph, seeds, declared_nets=()) -> tuple[dict, dict, set]:
    """从改动器件出发的全图搜索（规则 6、7），不限深度，地网不扩散，不穿过连接器。

    返回 ({位号: (跳数, 路径)}, {网名: (跳数, 路径)}, 不往下传的连接器)。
    改动器件自己的网络必须展开：2026-12-29 前这里把改动网络预先标成「已访问」，
    搜索一步都没走出去，C10 案例因此把 2 条没算过的结论写成了「沿用」。
    """
    stop = {c.ref for c in graph.design.components if is_connector(c)} - set(seeds)
    comps, nets = {r: (0, r) for r in seeds}, {}
    todo = [(n, 1, r) for r in seeds for n in sorted(graph.nets_of(r))]
    todo += [(n, 1, "变更单声明") for n in sorted(declared_nets)]
    while todo:
        following = []
        for net, hop, path in todo:
            if net in GLOBAL_NETS or net in nets:
                continue
            nets[net] = (hop, f"{path} –{net}")
            for ref in sorted(graph.comps_on(net) - set(comps)):
                comps[ref] = (hop, f"{path} –{net}– {ref}")
                if ref not in stop:
                    following += [(n, hop + 1, comps[ref][1]) for n in sorted(graph.nets_of(ref))]
        todo = following
    return comps, nets, stop


def compute_impact(design: Design, order: ChangeOrder) -> dict:
    """返回影响分析结果：受影响器件/网络/验证项及每项的传播路径。"""
    graph = ImpactGraph(design)
    changed_refs = [c.ref for c in order.changes]

    # affects_nets 只能扩大不能缩小（Claude 复盘）：声明网络与种子器件
    # 所在网络取并集，AI 少报影响面挡不住图谱证据。
    changed_nets: set = set()
    for ch in order.changes:
        changed_nets.update(ch.affects_nets)
        changed_nets.update(derived_changed_nets(design, graph, ch))

    impacted_components: set = set(changed_refs)
    for net in changed_nets:
        impacted_components.update(graph.comps_on(net))

    # 电源/时钟特判二跳：波及电源轨/时钟网时，经该网器件到达的其它
    # 网络（非地）计入二跳波及面——轨压/时钟一动，下游结论全失效。
    # 二跳只在电源/时钟的电气量真变（或未知）时触发：等效替代料
    # 电压不变不连坐下游接口结论，改轨压/去耦容值则下游全失效。
    comp_by_ref0 = {c.ref: c for c in design.components}
    value_changed_nets: set = set()
    for ch in order.changes:
        comp = comp_by_ref0.get(ch.ref)
        old_params = known_params(comp) if comp else {}
        changed_keys = []
        if ch.type == "param_change" and ch.param and old_params.get(ch.param) != ch.new:
            changed_keys.append(ch.param)
        for k, v in ch.new_params.items():
            if old_params.get(k) != v:
                changed_keys.append(k)
        critical_keys = {"voltage_v", "vout", "supply_v", "frequency_hz",
                         "capacitance_pf", "capacitance_nf"}
        if set(changed_keys) & critical_keys or ch.type == "part_replace" and not ch.new_params:
            value_changed_nets.update(derived_changed_nets(design, graph, ch))
            value_changed_nets.update(ch.affects_nets)
    tier2_nets: set = set()
    for net in changed_nets & value_changed_nets:
        if net_class(net, design) in ("power", "clock"):
            for ref in graph.comps_on(net):
                tier2_nets.update(
                    n for n in graph.nets_of(ref) if n not in GLOBAL_NETS and n not in changed_nets
                )

    # 空间邻近边：变更器件（挪位后位置优先）与同层器件包围盒边距
    # ≤ 阈值即建边，防挪元件撞定位孔/连接器/禁布区类物理干涉漏报。
    spatial_neighbors: dict = {}
    comp_by_ref = {c.ref: c for c in design.components}
    for ch in order.changes:
        seed = comp_by_ref.get(ch.ref)
        if seed is None:
            continue
        seed_pos = ch.new_position or seed.position
        if not seed_pos:
            continue
        for other in design.components:
            if other.ref == ch.ref or not other.position:
                continue
            gap = _bbox_gap(seed_pos, other.position)
            if gap is not None and gap <= SPATIAL_THRESHOLD_MM:
                spatial_neighbors.setdefault(other.ref, []).append(
                    f"{ch.ref} 空间邻近（同层包围盒边距 {gap:.2f}mm ≤ {SPATIAL_THRESHOLD_MM}mm）"
                )
    impacted_components.update(spatial_neighbors)

    # 成本是否实际变化（决定 BOM 类验证项是否受影响）
    new_cost = design.total_cost()
    for ch in order.changes:
        if ch.new_cost is not None:
            new_cost += float(ch.new_cost) - design.component(ch.ref).cost
    cost_changed = abs(new_cost - design.total_cost()) > 1e-9

    # 变更声明触及地拓扑时，地网络依赖项计入受影响（规则 4）
    declared_globals: set = set()
    for ch in order.changes:
        declared_globals.update(n for n in ch.affects_nets if n in GLOBAL_NETS)

    impacted_verifications: list = []
    paths: dict = {}
    for v in design.verifications:
        reasons = []
        hit_comps = v.dep_components & impacted_components
        hit_nets = v.dep_nets & changed_nets
        if hit_comps:
            reasons.append(f"依赖器件被波及: {sorted(hit_comps)}")
        if hit_nets:
            reasons.append(f"依赖网络电气性质改变: {sorted(hit_nets)}")
        if declared_globals and (v.dep_nets & GLOBAL_NETS):
            reasons.append(f"变更触及地拓扑 {sorted(declared_globals)}，地网络依赖项计入")
        hit_tier2 = v.dep_nets & tier2_nets
        if hit_tier2 and not hit_comps:
            reasons.append(
                f"电源/时钟网二跳波及: 经 {sorted(n for n in changed_nets & value_changed_nets if net_class(n, design) in ('power', 'clock'))} "
                f"到达 {sorted(hit_tier2)}"
            )
        hit_spatial = v.dep_components & set(spatial_neighbors)
        if hit_spatial:
            reasons.append(
                "空间邻近波及: "
                + "; ".join(f"{r}（{spatial_neighbors[r][0]}）" for r in sorted(hit_spatial))
            )
        if v.depends_on.get("scope") == "bom" and cost_changed:
            reasons.append(f"BOM 整单成本变化: {design.total_cost():.2f} -> {new_cost:.2f}")
        if reasons:
            impacted_verifications.append(v.id)
            paths[v.id] = reasons

    # 没进影响清单的每一项都要说清凭什么（规则 6、7）：全图可达的标模型外·
    # 未覆盖，全图也碰不到的才沿用；依据和最近几跳写进回执。
    reach_comps, reach_nets, stop = trace_reach(graph, changed_refs, changed_nets)
    impacted_set = set(impacted_verifications)
    beyond_boundary: list = []
    basis: dict = {}
    for v in design.verifications:
        if v.id in impacted_set:
            continue
        # 登记了依赖网络的结论，连接器按脚算：只看它依赖的网络有没有被碰到
        deps = v.dep_components - (stop if v.dep_nets else set())
        hits = [reach_comps[r] for r in deps if r in reach_comps]
        hits += [reach_nets[n] for n in v.dep_nets if n in reach_nets]
        lost = missing_deps(design, v)
        if not changed_refs:
            beyond_boundary.append(v.id)
            basis[v.id] = "未判定：变更单没有可执行条目，影响面没有计算"
        elif lost is None or lost:  # 账本写错字时，「碰不到」只说明板上没有这个名字
            beyond_boundary.append(v.id)
            basis[v.id] = f"未判定：账本写它依赖 {'、'.join(lost)}，板上没有" if lost else "未判定：账本没写它依赖什么"
        elif hits:
            hop, path = min(hits)
            beyond_boundary.append(v.id)
            basis[v.id] = f"未判定：最近 {hop} 跳可达（{path}），本次没有复算"
        elif v.depends_on.get("scope") == "bom":
            basis[v.id] = f"沿用：整单 BOM 成本没有变化（¥{new_cost:.2f}）"
        else:
            need = "、".join(sorted(v.dep_nets) or sorted(v.dep_components))
            basis[v.id] = f"沿用：走遍 {len(reach_comps)} 件 {len(reach_nets)} 网，碰不到它依赖的 {need}"
            touched = sorted(v.dep_components & stop & set(reach_comps))
            if touched:
                basis[v.id] += f"（连接器 {'、'.join(touched)} 各脚在板内互不导通）"

    return {
        "changed_refs": changed_refs,
        "changed_nets": sorted(changed_nets),
        "net_classes": {n: net_class(n, design) for n in sorted(changed_nets)},
        "tier2_nets": sorted(tier2_nets),
        "spatial_neighbors": {k: v for k, v in sorted(spatial_neighbors.items())},
        "impacted_components": sorted(impacted_components),
        "impacted_verifications": impacted_verifications,
        "beyond_boundary_verifications": beyond_boundary,
        "basis": basis,
        "paths": paths,
        "cost_before": design.total_cost(),
        "cost_after": round(new_cost, 4),
    }

"""影响图谱：器件 ↔ 网络二部图上的变更传播。

传播规则（可核、保守、不过度扩散）：
1. 变更器件为种子；变更声明的受影响网络（affects_nets）为电气性质
   被改变的网络；未声明时取变更器件所在网络（GND 除外）。
2. 受影响器件 = 种子器件 ∪ 受影响网络上的全部器件（二阶波及）。
3. 受影响验证项 = 依赖登记与受影响器件或受影响网络相交的验证项。
4. GND 是全局网络，不参与扩散——否则任何变更都会波及全板，
   影响清单失去意义；GND 相关结论（如地弹、回流）应单独登记依赖。
5. BOM 成本类验证项（scope=bom）仅当整单成本实际变化时才算受影响。

每项影响都记录传播路径（变更器件 → 网络 → 验证项），回执里逐项可追。
"""
from __future__ import annotations

from .model import ChangeOrder, Design

GLOBAL_NETS = {"GND", "AGND", "DGND", "PGND"}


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


def compute_impact(design: Design, order: ChangeOrder) -> dict:
    """返回影响分析结果：受影响器件/网络/验证项及每项的传播路径。"""
    graph = ImpactGraph(design)
    changed_refs = [c.ref for c in order.changes]

    changed_nets: set = set()
    for ch in order.changes:
        if ch.affects_nets:
            changed_nets.update(ch.affects_nets)
        else:
            changed_nets.update(n for n in graph.nets_of(ch.ref) if n not in GLOBAL_NETS)

    impacted_components: set = set(changed_refs)
    for net in changed_nets:
        impacted_components.update(graph.comps_on(net))

    # 成本是否实际变化（决定 BOM 类验证项是否受影响）
    new_cost = design.total_cost()
    for ch in order.changes:
        if ch.new_cost is not None:
            new_cost += float(ch.new_cost) - design.component(ch.ref).cost
    cost_changed = abs(new_cost - design.total_cost()) > 1e-9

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
        if v.depends_on.get("scope") == "bom" and cost_changed:
            reasons.append(f"BOM 整单成本变化: {design.total_cost():.2f} -> {new_cost:.2f}")
        if reasons:
            impacted_verifications.append(v.id)
            paths[v.id] = reasons

    return {
        "changed_refs": changed_refs,
        "changed_nets": sorted(changed_nets),
        "impacted_components": sorted(impacted_components),
        "impacted_verifications": impacted_verifications,
        "paths": paths,
        "cost_before": design.total_cost(),
        "cost_after": round(new_cost, 4),
    }

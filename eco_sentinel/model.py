"""设计数据模型：器件 / 网络 / 约束 / 验证结论 / 变更单。

离线 JSON 表示与 EDA 工程导出的网表、BOM 同构：器件带位号、型号、
参数与成本；网络带引脚连接；约束与已验证结论显式登记依赖关系——
依赖写得越显式，影响分析越可核。CLI 直驱路线接入时，只需把
EDA 导出的网表/BOM 映射到同一组结构（见 io.py）。
"""
from __future__ import annotations

import copy
import json
from dataclasses import dataclass, field


@dataclass
class Component:
    ref: str
    part: str
    value: str = ""
    footprint: str = ""
    cost: float = 0.0
    params: dict = field(default_factory=dict)
    # 空间信息（可选，EDA 导出时填充）：中心坐标 mm / 层 / 包围盒宽高 mm
    position: dict = field(default_factory=dict)

    @classmethod
    def from_dict(cls, d: dict) -> "Component":
        return cls(
            ref=d["ref"],
            part=d.get("part", ""),
            value=d.get("value", ""),
            footprint=d.get("footprint", ""),
            cost=float(d.get("cost", 0.0)),
            params=dict(d.get("params", {})),
            position=dict(d.get("position", {})),
        )

    def to_dict(self) -> dict:
        return {
            "ref": self.ref,
            "part": self.part,
            "value": self.value,
            "footprint": self.footprint,
            "cost": self.cost,
            "params": dict(self.params),
            "position": dict(self.position),
        }


@dataclass
class Net:
    name: str
    pins: list = field(default_factory=list)  # [{"ref": "U1", "pin": "VDD"}, ...]

    @classmethod
    def from_dict(cls, d: dict) -> "Net":
        return cls(name=d["name"], pins=list(d.get("pins", [])))

    def refs(self) -> set:
        return {p["ref"] for p in self.pins}


@dataclass
class Constraint:
    """设计约束账本条目。level: locked（改动须人工签核）/ adjustable / free。"""

    id: str
    description: str
    level: str  # locked | adjustable | free
    rule: dict = field(default_factory=dict)
    evidence: str = ""

    @classmethod
    def from_dict(cls, d: dict) -> "Constraint":
        return cls(
            id=d["id"],
            description=d.get("description", ""),
            level=d.get("level", ""),  # 缺 level 不默认 free，账本校验失败关闭（P0-6）
            rule=dict(d.get("rule", {})),
            evidence=d.get("evidence", ""),
        )


@dataclass
class Verification:
    """已验证结论：带依赖登记与可复验的检查规格。"""

    id: str
    name: str
    depends_on: dict = field(default_factory=dict)  # {"components": [...], "nets": [...]}
    check: dict = field(default_factory=dict)
    evidence: str = ""
    status: str = "pass"

    @classmethod
    def from_dict(cls, d: dict) -> "Verification":
        return cls(
            id=d["id"],
            name=d.get("name", ""),
            depends_on=dict(d.get("depends_on", {})),
            check=dict(d.get("check", {})),
            evidence=d.get("evidence", ""),
            status=d.get("status", "pass"),
        )

    @property
    def dep_components(self) -> set:
        return set(self.depends_on.get("components", []))

    @property
    def dep_nets(self) -> set:
        return set(self.depends_on.get("nets", []))


@dataclass
class Design:
    name: str
    version: str
    components: list = field(default_factory=list)
    nets: list = field(default_factory=list)
    constraints: list = field(default_factory=list)
    verifications: list = field(default_factory=list)
    approvers: list = field(default_factory=list)  # 人工签核名单（豁免 approver 须在名单内，P0-7）

    @classmethod
    def from_dict(cls, d: dict) -> "Design":
        return cls(
            name=d.get("name", ""),
            version=d.get("version", ""),
            components=[Component.from_dict(c) for c in d.get("components", [])],
            nets=[Net.from_dict(n) for n in d.get("nets", [])],
            constraints=[Constraint.from_dict(c) for c in d.get("constraints", [])],
            verifications=[Verification.from_dict(v) for v in d.get("verifications", [])],
            approvers=list(d.get("approvers", [])),
        )

    def component(self, ref: str) -> Component:
        for c in self.components:
            if c.ref == ref:
                return c
        raise KeyError(f"component not found: {ref}")

    def total_cost(self) -> float:
        return round(sum(c.cost for c in self.components), 4)

    def copy(self) -> "Design":
        return copy.deepcopy(self)


_SHAPE_NAMES = {str: "文字", dict: "字典 {}", list: "列表 []"}
_CHANGE_SHAPE = {"type": str, "ref": str, "field": str, "new_part": str, "new_footprint": str,
                 "new_params": dict, "affects_nets": list, "new_position": dict}
_ORDER_SHAPE = {"id": str, "description": str, "changes": list, "waivers": list, "intent": dict, "intent_gate_status": str}


def _check_shape(d, shape: dict, where: str, required=()) -> dict:
    """手写的变更单写坏了，说清楚是哪一条的哪个字段，不甩一屏报错。"""
    if not isinstance(d, dict):
        raise ValueError(f"{where}应该是字典 {{}}，写成了 {json.dumps(d, ensure_ascii=False)}")
    for key in required:
        if key not in d:
            raise ValueError(f"{where}缺字段 {key}")
    for key, kind in shape.items():
        if key in d and not isinstance(d[key], kind):
            raise ValueError(f"{where}的 {key} 应该是{_SHAPE_NAMES[kind]}，写成了 {json.dumps(d[key], ensure_ascii=False)}")
    return d


@dataclass
class Change:
    type: str  # param_change | part_replace | net_change
    ref: str
    param: str = ""  # param_change 时被改的参数名（JSON 键 field）
    old: object = None
    new: object = None
    new_part: str = ""
    new_cost: float | None = None
    new_params: dict = field(default_factory=dict)
    affects_nets: list = field(default_factory=list)
    new_footprint: str = ""  # part_replace 时新封装（与原封装不同触发 footprint_mismatch 锁门）
    new_position: dict = field(default_factory=dict)  # 挪位后的中心坐标/层/包围盒
    extra_keys: list = field(default_factory=list)  # 白名单外未知字段（校验拒绝，不静默丢弃）

    # 按变更类型的字段白名单（Claude 终审 P0-4）：白名单外键一律拒绝，
    # 防夹带 new_part/new_footprint 或键名写错被静默丢弃后误放行。
    _ALLOWED = {
        "param_change": {"type", "ref", "field", "old", "new", "new_cost",
                         "affects_nets", "new_position"},
        "part_replace": {"type", "ref", "old", "new_part", "new_cost", "new_params",
                         "affects_nets", "new_footprint", "new_position"},
        "net_change": {"type", "ref", "old", "new_params", "affects_nets",
                       "new_position"},
    }

    @classmethod
    def from_dict(cls, d: dict, where: str = "变更条目") -> "Change":
        _check_shape(d, _CHANGE_SHAPE, where, ("type", "ref"))
        allowed = cls._ALLOWED.get(d.get("type"), {"type", "ref"})
        return cls(
            type=d["type"],
            ref=d["ref"],
            param=d.get("field", ""),
            old=d.get("old"),
            new=d.get("new"),
            new_part=d.get("new_part", ""),
            new_cost=d.get("new_cost"),
            new_params=dict(d.get("new_params", {})),
            affects_nets=list(d.get("affects_nets", [])),
            new_footprint=d.get("new_footprint", ""),
            new_position=dict(d.get("new_position", {})),
            extra_keys=sorted(set(d) - allowed),
        )


@dataclass
class Waiver:
    target: str  # 约束 ID 或验证项 ID
    approver: str
    reason: str

    @classmethod
    def from_dict(cls, d: dict, where: str = "豁免") -> "Waiver":
        _check_shape(d, {"target": str, "approver": str, "reason": str}, where, ("target",))
        return cls(target=d["target"], approver=d.get("approver", ""), reason=d.get("reason", ""))

    # 非人工 approver 黑名单：即使误入名单也不得自签（P0-7）
    _NON_HUMAN = {"ai", "agent", "model", "system", "bot", "claude",
                  "gemini", "gpt", "llm", "auto", "自动", "系统", "模型"}

    def valid(self, approvers=None) -> bool:
        """豁免有效须 approver 在设计人工签核名单内且理由非空。

        无名单（approvers 为空）时任何豁免都无效——名单须由设计账本
        显式登记，变更单自带 approver 不能自证（P0-7 豁免自签）。
        """
        name = (self.approver or "").strip()
        if not name or not (self.reason or "").strip():
            return False
        if name.lower() in self._NON_HUMAN:
            return False
        return name in {str(a).strip() for a in (approvers or [])}


@dataclass
class ChangeOrder:
    id: str
    description: str
    changes: list = field(default_factory=list)
    waivers: list = field(default_factory=list)
    # 模型结构化意图（进执行链对账，Claude 终审 P0-1）：拒答/熔断/漏项
    # 一律停手，不得出现「模型已拒答、回执却 READY」。
    intent: dict = field(default_factory=dict)
    intent_gate_status: str = ""  # OK | SCHEMA_REJECTED | ""（无模型意图）
    extra_keys: list = field(default_factory=list)

    @classmethod
    def from_dict(cls, d: dict) -> "ChangeOrder":
        _check_shape(d, _ORDER_SHAPE, "变更单")
        return cls(
            id=d.get("id", ""),
            description=d.get("description", ""),
            changes=[Change.from_dict(c, f"第 {i} 条变更") for i, c in enumerate(d.get("changes", []), 1)],
            waivers=[Waiver.from_dict(w, f"第 {i} 条豁免") for i, w in enumerate(d.get("waivers", []), 1)],
            intent=dict(d.get("intent", {})),
            intent_gate_status=d.get("intent_gate_status", ""),
            extra_keys=sorted(set(d) - {"id", "description", "changes", "waivers",
                                        "intent", "intent_gate_status"}),
        )

    def waiver_for(self, target: str, approvers=None) -> Waiver | None:
        for w in self.waivers:
            if w.target == target and w.valid(approvers):
                return w
        return None

"""模型适配器接口：模型只做语义归类，影响判定靠网表证据。

AI Agent 赛道要求接入模型并提供可复现运行记录。设计上把模型放在
「把自然语言变更描述归类为变更类型」这一步：归类错了只影响台账
比对，不影响影响图谱的正确性（图谱由规则与网表证据计算）。
同一组测试案例在多家模型上跑归类，逐项比对命中，即兼容性台账。
"""
from __future__ import annotations

from dataclasses import dataclass

CATEGORIES = ("power_change", "part_substitute", "param_change", "interface_change", "other")

# 模型输出门（J1 锁版，借 KiCad Astra「模型只提意图、本地把关」）：
# 真实模型只输出结构化 ECO 意图 JSON，本地 schema 校验 + 有界修复回路
# 把关后才允许进入归类台账；模型绝不直接触碰网表或跳过规则引擎。
INTENT_TYPES = (
    "PARAM_CHANGE",
    "COMPONENT_SWAP",
    "POWER_RAIL_CHANGE",
    "CONNECTOR_CHANGE",
    "INSUFFICIENT_EVIDENCE",
)
INTENT_ATTRIBUTES = ("value", "voltage", "footprint", "mpn")
MAX_REPAIR_RETRIES = 2  # 首答 + 至多 2 次定向修复，第 3 次仍非法即熔断


def validate_intent(payload: dict, refdes_whitelist: set) -> list:
    """校验模型输出的结构化意图，返回错误清单（空 = 通过）。"""
    errors = []
    if not isinstance(payload, dict):
        return ["payload 不是 JSON 对象"]
    intent = payload.get("intent_type")
    if intent not in INTENT_TYPES:
        errors.append(f"intent_type 非法: {intent!r}（须为 {INTENT_TYPES} 之一）")
        return errors
    rationale = payload.get("rationale", "")
    if not isinstance(rationale, str) or len(rationale) > 100:
        errors.append("rationale 须为 ≤100 字字符串")
    if intent == "INSUFFICIENT_EVIDENCE":
        missing = payload.get("missing_info")
        if not isinstance(missing, list) or not missing or not all(
            isinstance(m, str) and m.strip() for m in missing
        ):
            errors.append("INSUFFICIENT_EVIDENCE 须带非空 missing_info 字符串数组")
        return errors
    targets = payload.get("targets")
    if not isinstance(targets, list) or not targets:
        errors.append("非拒答态须带非空 targets 数组")
        return errors
    for i, t in enumerate(targets):
        if not isinstance(t, dict):
            errors.append(f"targets[{i}] 不是对象")
            continue
        ref = t.get("refdes")
        if ref not in refdes_whitelist:
            errors.append(f"targets[{i}].refdes {ref!r} 不在当前网表位号白名单内")
        if t.get("attribute") not in INTENT_ATTRIBUTES:
            errors.append(f"targets[{i}].attribute 非法: {t.get('attribute')!r}")
        for key in ("from_val", "to_val"):
            val = t.get(key)
            if not isinstance(val, str) or not val.strip():
                errors.append(f"targets[{i}].{key} 须为带单位归一化的非空字符串")
    return errors


def run_with_repair(produce, refdes_whitelist: set, max_retries: int = MAX_REPAIR_RETRIES) -> dict:
    """有界修复回路：produce(errors) 产出意图 payload，errors 为上轮校验错误。

    返回 {"status": "OK"|"SCHEMA_REJECTED", "payload": ..., "repair_count": n,
    "errors": [...]}。熔断如实记失败，不静默重试、不人工兜底。
    """
    errors: list = []
    payload = None
    for attempt in range(max_retries + 1):
        payload = produce(errors)
        errors = validate_intent(payload, refdes_whitelist)
        if not errors:
            return {"status": "OK", "payload": payload, "repair_count": attempt, "errors": []}
    return {
        "status": "SCHEMA_REJECTED",
        "payload": payload,
        "repair_count": max_retries,
        "errors": errors,
    }


@dataclass
class Classification:
    category: str
    confidence: float
    rationale: str


class ModelAdapter:
    """适配器基类：真实模型（云端 API / 本地模型）按此接口接入。"""

    name = "base"
    version = "0"

    def classify_change(self, description: str) -> Classification:  # pragma: no cover
        raise NotImplementedError

    def ledger_entry(self, case: str, result: Classification, expected: str) -> dict:
        return {
            "model": self.name,
            "version": self.version,
            "case": case,
            "predicted": result.category,
            "expected": expected,
            "hit": result.category == expected,
            "confidence": result.confidence,
            "run_command": f"python3 -m eco_sentinel.cli run-case tests/cases/{case}",
        }


class RuleEngineAdapter(ModelAdapter):
    """确定性关键词规则基线：零成本、可复现，作为多模型比对的下限参照。"""

    name = "rule-engine"
    version = "1.0"

    _RULES = [
        ("power_change", ("电压", "供电", "电源", "12V", "5V", "3.3V", "稳压", "LDO")),
        ("part_substitute", ("停产", "替代", "换料", "缺货", "EOL")),
        ("interface_change", ("接口", "USB", "连接器", "增删", "新增")),
        ("param_change", ("电阻", "电容", "参数", "阻值", "容值")),
    ]

    def classify_change(self, description: str) -> Classification:
        for category, keywords in self._RULES:
            hits = [k for k in keywords if k in description]
            if hits:
                return Classification(
                    category=category,
                    confidence=0.9,
                    rationale=f"命中关键词: {', '.join(hits)}",
                )
        return Classification(category="other", confidence=0.5, rationale="未命中任何关键词规则")


class MockModelAdapter(ModelAdapter):
    """离线 mock：验证接口与台账格式，不代表任何真实模型能力。"""

    name = "mock-model"
    version = "0.0"

    def classify_change(self, description: str) -> Classification:
        return Classification(category="other", confidence=0.0, rationale="mock 固定输出，仅验证管线")


def get_adapter(name: str = "rule-engine") -> ModelAdapter:
    if name == "rule-engine":
        return RuleEngineAdapter()
    if name == "mock-model":
        return MockModelAdapter()
    raise ValueError(f"unknown adapter: {name}（真实模型适配器立项后按同一接口接入）")

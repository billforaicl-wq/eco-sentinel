"""模型适配器接口：神经符号解耦——语义归大模型，风控归确定性。

模型起草结构化 ECO 意图，确定性代码逐项核对原文与工程现值，
引擎裁决：模型不能放行，也不能解锁。意图进执行链对账（拒答/
熔断/漏项/新值与原文或条目不一致一律停手），同一组冻结样例在
多家模型上跑，逐项比对命中与回执，即兼容性台账。
"""
from __future__ import annotations

import math
import re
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


_UNIT_MULT = {"k": 1e3, "K": 1e3, "M": 1e6, "m": 1e-3, "u": 1e-6, "n": 1e-9, "p": 1e-12}
_QTY_RE = re.compile(
    r"^\s*(\d+(?:\.\d+)?)([kKMmunp])(\d)?\s*[A-Za-zΩµμ%]*\s*$|^\s*(\d+(?:\.\d+)?)\s*[A-Za-zΩµμ%]*\s*$"
)
# 位号须为独立 token：I2C1/AMS1117/ME6211C33 里的子串不是位号，
# 否则描述对账会把总线名/料号误认成漏抽取位号。
_REFDES_RE = re.compile(r"(?<![A-Z0-9])([A-Z]{1,3}\d{1,4})(?![A-Z0-9])")


def mentioned_refdes(text: str, whitelist: set) -> set:
    """描述中确定性抽取的位号（独立 token 且在白名单内，大小写不敏感）。

    口语小写位号（r3/c10）同样算提及：漏抽取对账不许靠大小写绕过
    （Claude 第二轮四道核对之三）。
    """
    return set(_REFDES_RE.findall((text or "").upper())) & set(whitelist)


# 料号解码表（Claude 终审 P0-3）：换料关键参数不得由变更单自证，
# 能从料号编码解出的电压与自报值对账，冲突即停；解不出的电压类
# 换料待签核。只登记已实测/公开编码规则，不猜未知料号。
_VOLTAGE_PATTERNS = (
    (re.compile(r"ME6211C(\d)(\d)"), lambda m: int(m.group(1)) + int(m.group(2)) / 10.0),
    (re.compile(r"(?:AMS1117|TLV1117|AP2112K|HT7333|XC6206P)(?:-|_)?(\d+\.\d+)"),
     lambda m: float(m.group(1))),
    (re.compile(r"(?:AMS1117|TLV1117)-(\d+\.\d+)"), lambda m: float(m.group(1))),
)

_PART_FAMILIES = (
    (re.compile(r"^CL\d"), "capacitor"),
    (re.compile(r"^(RC\d|0402WGF|0603WAF|CRCW)"), "resistor"),
    (re.compile(r"^NE555"), "timer"),
    (re.compile(r"^LSM6"), "imu"),
    (re.compile(r"^(ME6211|AMS1117|TLV1117|AP2112)"), "regulator"),
    (re.compile(r"^HT16K33"), "led_driver"),
    (re.compile(r"^CH32"), "mcu"),
    (re.compile(r"^TYPE-?C"), "connector"),
    (re.compile(r"^ASMD"), "fuse"),
)


def decode_part_voltage(part: str):
    """从料号编码解输出电压（V），解不出返回 None。"""
    for pattern, fn in _VOLTAGE_PATTERNS:
        m = pattern.search(part or "")
        if m:
            return fn(m)
    return None


def part_family(part: str):
    """已知料号功能族，未知返回 None（不猜）。"""
    for pattern, family in _PART_FAMILIES:
        if pattern.search(part or ""):
            return family
    return None


# 电阻料号阻值解码（Claude 第二轮新 P0-1：第 3 组只修了电压，
# 换电阻料号仍能自证）。国巨 0402WGF/0603WAF 等四位编码：
# 前三位有效数字、第四位十进制指数（4701=470×10=4.7kΩ，
# 2201=2.2kΩ，1005=100×10^5=10MΩ）。只登记已核编码规则。
_RESISTOR_PATTERNS = (
    # 锚尾：编造尾缀（0402WGF2201ZZZ）解不出阻值 -> 无独立证据待签核
    re.compile(r"^(?:0402WGF|0603WAF|0603WGF|0805W8F|1206W4F)(\d{3})(\d)(?:TCE)?$"),
)


_PKG_RE = re.compile(r"(0402|0603|0805|1206)")


def part_package(part: str):
    """料号封装前缀（0402/0603/...），无则 None。"""
    m = _PKG_RE.match(part or "")
    return m.group(1) if m else None


def footprint_package(footprint: str):
    """封装名内含的封装码（R0402->0402），哈希型封装名返回 None。"""
    m = _PKG_RE.search(footprint or "")
    return m.group(1) if m else None


def decode_part_resistance(part: str):
    """从电阻料号编码解阻值（Ω），解不出返回 None。"""
    for pattern in _RESISTOR_PATTERNS:
        m = pattern.search(part or "")
        if m:
            return int(m.group(1)) * (10 ** int(m.group(2)))
    return None



def _parse_quantity(text: str):
    """解析带单位量值（含 4k7 式写法、µ/μ 与全角归一），失败返回 None。"""
    if not isinstance(text, str):
        return None
    t = text.replace("µ", "u").replace("μ", "u")
    t = "".join(chr(ord(c) - 0xFEE0) if "！" <= c <= "～" else c for c in t)
    m = _QTY_RE.match(t)
    if not m:
        return None
    if m.group(1) is not None:
        whole, unit, frac = m.group(1), m.group(2), m.group(3)
        val = float(whole) * _UNIT_MULT[unit]
        if frac:
            val += float(frac) * _UNIT_MULT[unit] / 10.0
        return val
    return float(m.group(4))


_QTY_TOKEN_RE = re.compile(r"\d+(?:\.\d+)?[kKMmunp]?\d?\s*(?:Ω|ohm|V|F|Hz|%)?", re.I)


def quantities_in_text(text: str) -> list:
    """从原文片段确定性抽取全部量值（四道核对之一：新值须原文可解析）。

    料号内嵌数值（如 AMS1117-5.0 的 5.0）也算原文证据；位号数字
    （R3 的 3）会混入，只作候选集比对、不单独作放行依据。
    """
    vals = []
    for tok in _QTY_TOKEN_RE.findall(text or ""):
        qty = _parse_quantity(tok.strip())
        if qty is not None:
            vals.append(qty)
    return vals


def _magnitude_ok(attribute: str, val: float) -> bool:
    """量级范围检查：挡量级笔误（如 10k 写成 10M 这类单位合法但离谱的值）。"""
    if not math.isfinite(val) or val <= 0:
        return False
    if attribute == "voltage":
        return val <= 60.0
    return val <= 1e9


def _norm_text(text: str) -> str:
    return re.sub(r"\s+", "", text or "")


def validate_intent(payload: dict, refdes_whitelist: set, source_text: str = "") -> list:
    """校验模型输出的结构化意图，返回错误清单（空 = 通过）。

    输出门保证结构合法与可追溯，不保证意图解析正确：语义合法但选错
    位号（如把 U3 认成白名单内的 U5）门挡不住，靠 source_span 原文
    回指与位号对账收窄。source_text 非空时启用：①每个 target 须带
    source_span 且为变更单原文子串；②变更单中确定性抽取的位号
    （与白名单交集）须全部出现在 targets 中，缺失按疑似漏抽取阻断。
    """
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
    target_refs = set()
    for i, t in enumerate(targets):
        if not isinstance(t, dict):
            errors.append(f"targets[{i}] 不是对象")
            continue
        ref = t.get("refdes")
        if ref not in refdes_whitelist:
            errors.append(f"targets[{i}].refdes {ref!r} 不在当前网表位号白名单内")
        else:
            target_refs.add(ref)
        if t.get("attribute") not in INTENT_ATTRIBUTES:
            errors.append(f"targets[{i}].attribute 非法: {t.get('attribute')!r}")
        for key in ("from_val", "to_val"):
            val = t.get(key)
            if not isinstance(val, str) or not val.strip():
                errors.append(f"targets[{i}].{key} 须为带单位归一化的非空字符串")
            elif t.get("attribute") in ("value", "voltage"):
                qty = _parse_quantity(val)
                if qty is None or not _magnitude_ok(t.get("attribute"), qty):
                    errors.append(f"targets[{i}].{key} 量值不可解析或量级离谱: {val!r}")
        if source_text:
            span = t.get("source_span", "")
            if not isinstance(span, str) or not span.strip():
                errors.append(f"targets[{i}] 须带 source_span（变更单原文片段）")
            elif _norm_text(span) not in _norm_text(source_text):
                errors.append(f"targets[{i}].source_span 不是变更单原文子串: {span!r}")
    if source_text:
        mentioned = mentioned_refdes(source_text, refdes_whitelist)
        missing = sorted(mentioned - target_refs)
        if missing:
            errors.append(f"变更单提及位号 {missing} 未出现在 targets 中（疑似漏抽取，阻断）")
    return errors


def run_with_repair(
    produce, refdes_whitelist: set, max_retries: int = MAX_REPAIR_RETRIES, source_text: str = ""
) -> dict:
    """有界修复回路：produce(errors) 产出意图 payload，errors 为上轮校验错误。

    返回 {"status": "OK"|"SCHEMA_REJECTED", "payload": ..., "repair_count": n,
    "errors": [...]}。修复超限即失败关闭（SCHEMA_REJECTED 转人工），
    绝不降级采用最后一次输出；熔断如实记失败，不静默重试。
    """
    errors: list = []
    payload = None
    for attempt in range(max_retries + 1):
        payload = produce(errors)
        errors = validate_intent(payload, refdes_whitelist, source_text=source_text)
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

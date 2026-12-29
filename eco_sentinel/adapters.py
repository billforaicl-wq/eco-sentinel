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

from .speech import _POLITE_RE, clauses, tone_errors, unread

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
# 换电阻料号仍能自证）。厚声 0402WGF/0603WAF 等四位编码：
# 前三位有效数字、第四位十进制指数（4701=470×10=4.7kΩ，
# 2201=2.2kΩ，1005=100×10^5=10MΩ）。只登记已核编码规则。
_RESISTOR_PATTERNS = (
    # 锚尾：编造尾缀（0402WGF2201ZZZ）解不出阻值 -> 无独立证据待签核
    re.compile(r"^(?:0402WGF|0603WAF|0603WGF|0805W8F|1206W4F)(\d{3})(\d)(?:TCE)?$"),
)


_PKG_RE = re.compile(r"(0402|0603|0805|1206)")
_CL_PACKAGE = {"CL05": "0402", "CL10": "0603", "CL21": "0805", "CL31": "1206"}


def part_package(part: str):
    """料号里写着的封装（0402WGF…、三星 CL05…=0402），无则 None。"""
    m = _PKG_RE.match(part or "")
    return m.group(1) if m else _CL_PACKAGE.get((part or "")[:4])


def footprint_package(footprint: str):
    """封装名内含的封装码（R0402->0402），哈希型封装名返回 None。"""
    m = _PKG_RE.search(footprint or "")
    return m.group(1) if m else None


_E24 = {10, 11, 12, 13, 15, 16, 18, 20, 22, 24, 27, 30, 33, 36, 39, 43, 47, 51, 56, 62, 68, 75, 82, 91}
_E96 = {round(100 * 10 ** (k / 96)) for k in range(96)}


def standard_value(q: float) -> bool:
    """是不是 E24/E96 标准值。2.25kΩ 这种没有现成料，不能按编码硬推一个料号出来。"""
    if not q or q <= 0:
        return False
    mant = q / 10 ** math.floor(math.log10(q) + 1e-9)  # 1.0 ~ 9.99
    return any(abs(mant * k - round(mant * k)) < 1e-6 and round(mant * k) in s for k, s in ((10, _E24), (100, _E96)))


def decode_part_resistance(part: str):
    """从电阻料号编码解阻值（Ω），解不出返回 None。"""
    for pattern in _RESISTOR_PATTERNS:
        m = pattern.search(part or "")
        if m:
            return int(m.group(1)) * (10 ** int(m.group(2)))
    return None



def decode_part_capacitance_nf(part: str):
    """三星 CL 系列容值编码（CL05B104=10x10^4pF=100nF），解不出 None。"""
    m=re.match(r"^CL\d{2}[A-Z](\d{2})(\d)", part or "")
    if not m: return None
    return int(m.group(1))*(10**int(m.group(2)))/1000.0


CAP_TO_NF = {"capacitance_pf": 1e-3, "capacitance_nf": 1.0, "capacitance_uf": 1e3}


def known_params(comp) -> dict:
    """器件登记的参数；没登记容值、料号里又写着的，按料号补上。只用来核对，不写回设计。"""
    nf = decode_part_capacitance_nf(comp.part)
    if nf is None or any(k in comp.params for k in CAP_TO_NF):
        return comp.params
    return {**comp.params, "capacitance_nf": nf}


def _without_voltage(part: str):
    """稳压器料号去掉电压那几位：ME6211C33M5G-N 和 ME6211C50M5G-N 剩下的一样，认不出的返回 None。"""
    for pattern, _ in _VOLTAGE_PATTERNS:
        m = pattern.search(part or "")
        if m:
            return part[:m.start(1)] + "…" + part[m.end(m.lastindex):]
    return None


def same_fit(new: str, old: str) -> bool:
    """只看料号，能不能确定封装和引脚没变：同封装的贴片电阻、电容，或者只有电压那几位不同的稳压器。"""
    if part_family(new) in ("resistor", "capacitor") and part_family(new) == part_family(old):
        return part_package(new) is not None and part_package(new) == part_package(old)
    return _without_voltage(new) is not None and _without_voltage(new) == _without_voltage(old)


_TOLERANCE_RE = re.compile(r"^(?:(?:0402|0603)W[GA]|0805W8|1206W4)([A-Z])\d{4}|^CL\d{2}[A-Z]\d{3}([A-Z])")
_TOLERANCE = {"B": 0.1, "D": 0.5, "F": 1.0, "G": 2.0, "J": 5.0, "K": 10.0, "M": 20.0}


def part_tolerance(part: str):
    """料号编码里的精度（%），解不出 None。"""
    m = _TOLERANCE_RE.match(part or "")
    return _TOLERANCE.get(m.group(1) or m.group(2)) if m else None


_CN_UNITS = ((re.compile(r"千欧姆?|[kK]欧姆?"), "kΩ"), (re.compile(r"兆欧姆?|M欧姆?"), "MΩ"), (re.compile(r"(?<=\d)\s*欧姆?"), "Ω"),
             (re.compile(r"微法拉?"), "uF"), (re.compile(r"纳法拉?"), "nF"), (re.compile(r"皮法拉?"), "pF"), (re.compile(r"(?<=\d)\s*伏特?"), "V"),
             (re.compile(r"(?<=[\dkKM])\s*ohms?(?![A-Za-z])", re.I), "Ω"))


def norm_units(text: str) -> str:
    """「2.2千欧」「220纳法」「5伏」「470 ohm」换成符号，「2.2 kΩ」去掉空格；Ω 的两种编码并成一种。"""
    text = (text or "").replace("\u2126", "Ω")
    for pat, unit in _CN_UNITS:
        text = pat.sub(unit, text)
    return re.sub(r"(?<=\d) +(?=[kKMmunpµμ]?(?:Ω|ohm|F|V|Hz)(?![A-Za-z])|[kKMunp](?![A-Za-z0-9]))", "", text)


def _parse_quantity(text: str):
    """解析带单位量值（含 4k7 式写法、µ/μ 与全角归一），失败返回 None。"""
    if not isinstance(text, str):
        return None
    text = re.sub(r"^\s*(\d+)[vV](\d)\s*$", r"\1.\2V", norm_units(text))  # 3V3 = 3.3V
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
    for tok in _QTY_TOKEN_RE.findall(norm_units(text)):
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



_ACTION_RE = re.compile(
    r"换掉|换成|换个|替换|更换|换|改成|改为|改到|改用|删掉|删除|删|拿掉|去掉|拆掉|"
    r"加上|增加|新增|降到|升到|升级|挪到|挪|移到|重布|改(?=\s*\d)")
_UNIT_QTY_RE = re.compile(
    r"(?<![A-Za-z0-9.\-])\d+(?:\.\d+)?\s*(?:[kKMmunpµμ]?(?:Ω|ohm|F|V|W|A|Hz)(?![A-Za-z0-9])|%|℃)")


def _value_spans(text: str, val: str, attribute: str) -> list:
    """新值在原文出现的位置：量值按数值比，料号/封装按文本比。"""
    if attribute in ("value", "voltage"):
        q = _parse_quantity(val or "")
        if q is None:
            return []
        out = []
        for m in _QTY_TOKEN_RE.finditer(text):
            x = _parse_quantity(m.group(0).strip())
            if x is not None and abs(x - q) <= max(1e-15, abs(q) * 1e-6):
                out.append(m.start())
        return out
    return [m.start() for m in re.finditer(re.escape(val or "\0"), text, re.I)]


_NAME_RE = re.compile(r"(?:I2C|IIC|SPI|UART|USART|CAN|USB|SWD|I2S|PWM|ADC|GPIO|IO|SDA|SCL|SCK|MOSI|MISO|CS|TXD?|RXD?|CC|INT)"
                      r"\d{0,2}(?:\.\d)?", re.I)
_COUNT_RE = re.compile(r"(\d+|[两俩二三四五六七八九十])\s*(颗|个|只|枚|处|路|组|对)")
_CN_NUM = dict(zip("两俩二三四五六七八九十", (2, 2, 2, 3, 4, 5, 6, 7, 8, 9, 10)))
# 哪个数是旧值：前面写着「从、原来是」，或者后面接着「换成」再跟一个数
_OLD_BEFORE_RE = re.compile(r"(?:从|由|(?:原来|原先|原本|现在|目前|以前|之前|旧|老)(?:的|是|为|值)*|\bfrom|\bwas)\s*$", re.I | re.A)
_OLD_AFTER_RE = re.compile(r"[^\d，,。；;！!？?（）()\n]{0,6}?(?:[换改调降减增到至→⇒=]|变(?!体)|升(?!沿)|加[到大]|提[高升到]|->|\bto\b|\bwith\b)"
                           r"[^\d，,。；;！!？?（）()\n]{0,4}\d", re.A)
_UNIT_RE = re.compile(r"(?:Ω|ohms?|V|F|Hz|A|W|%)$", re.I)
_CONTEXT_RE = {"R": re.compile(r"(?:Hz|A|F|mV)$"), "C": re.compile(r"(?:Hz|A|mV)$")}  # 铺垫里说的总线频率、电流不是对阻容的要求

_LEAD_QTY_RE = re.compile(  # 铺垫里带单位的量值、没写单位的 3.3k、封装码
    _UNIT_QTY_RE.pattern + r"|(?<![A-Za-z0-9.\-])(?:\d+(?:\.\d+)?[kKMunp](?![A-Za-z0-9])|0[2468]0[1235](?!\d)|12(?:06|10)(?!\d))")
_SPEED_RE = re.compile(r"I2C|SPI|总线|通信|频率|速率|速度|波特|跑", re.I)  # 「I2C 提到 400k」


def _same(a, b) -> bool:
    return a is not None and b is not None and abs(a - b) <= max(1e-15, abs(b) * 1e-6)


def _facts(text) -> list:
    """一个量值或料号说的是多少：[(数值, 单位)]。"""
    text = text if isinstance(text, str) else ""
    unit = _UNIT_RE.search(norm_units(text).strip())
    nf = decode_part_capacitance_nf(text)
    got = [(_parse_quantity(text), unit.group(0).upper() if unit else ""), (decode_part_voltage(text), "V"),
           (decode_part_resistance(text), "Ω"), (nf * 1e-9 if nf else None, "F")]
    return [(q, u) for q, u in got if q is not None]


def _head(text):
    """「20→18pF」「从4.7换成2.2k」：旧值常省掉单位，拿数字部分比。"""
    m = re.match(r"\s*(\d+(?:\.\d+)?)", text) if _parse_quantity(text) is not None else None
    return float(m.group(1)) if m else None


def _claimer(targets, refs, part_of, names):
    """带数字的词由谁认领：要改的位号、新旧值、新旧料号、现在的封装和精度、板上的网络名。"""
    parts = [p for t in targets for p in (part_of.get(t.get("refdes")), t.get("to_val"), t.get("from_val"))
             if isinstance(p, str)]
    facts = [f for p in parts for f in _facts(p)]
    packages, tolerance = {part_package(p) for p in parts}, {part_tolerance(p) for p in parts}
    heads = {_head(p) for p in parts}

    def claimed(tok, rest=""):
        t = tok.strip(".-+_")
        if t.upper() in refs or t.upper() in names or _NAME_RE.fullmatch(t):
            return True
        if len(t) >= 5 and any(p.upper().startswith(t.upper()) for p in parts):
            return True  # 「ME6211C50」是 ME6211C50M5G-N 的前半截
        if t.endswith("%"):
            return _parse_quantity(t) in tolerance
        if re.sub(r"^[RC](?=0)", "", t.upper()) in packages:
            return True
        if t.isdigit() and re.match(r"\s*(?:颗|个|只|枚|处|路|组|对)", rest):
            return True  # 颗数对不对另外核
        if re.fullmatch(r"\d+(?:\.\d+)?", t) and float(t) in heads:
            return True
        return any(_same(q, x) and (not u or not y or u == y) for q, u in _facts(t) for x, y in facts)
    return claimed


def _old_values(parts) -> list:
    """写在旧值位置上的量值：[(位置, 原文)]。"""
    return [(a + m.start(), m.group(0)) for a, _, c in parts
            for m in re.finditer(r"(?<![A-Za-z0-9.\-])\d[\dA-Za-zΩµμ.]*", c)
            if _parse_quantity(m.group(0)) is not None
            and (_OLD_BEFORE_RE.search(c[:m.start()]) or _OLD_AFTER_RE.match(c[m.end():]))]


def order_text_errors(targets, source_text, part_of=None, names=()) -> list:
    """手写变更单（没有模型意图）：原话里写了数的，都要跟条目对得上，旧值新值不能写反。"""
    text, part_of, errors = norm_units(source_text), part_of or {}, []
    claimed = _claimer(targets, {t["refdes"] for t in targets}, part_of, {str(n).upper() for n in names})
    said = [m.group(0).strip() for m in _LEAD_QTY_RE.finditer(text)]
    said += [w for w in re.findall(r"[A-Za-z0-9.\-]{8,}", text) if _facts(w)]  # 料号编码里写着的阻值、电压
    for word in dict.fromkeys(said):
        if not claimed(word.replace(" ", "")):
            errors.append(f"原话写着 {word}，变更条目里没有对应的改动，两边对不上，停手待签核")
    now = [f for t in targets for f in _facts(t["from_val"])]
    for _, word in _old_values(clauses(text)):
        if now and not any(_same(q, x) for q, _ in _facts(word) for x, _ in now) \
                and not (re.fullmatch(r"[\d.]+", word) and _head(word) in {_head(t["from_val"]) for t in targets}):
            errors.append(f"原话说原来是 {word}，跟板上的 {'、'.join(dict.fromkeys(t['from_val'] for t in targets))} 对不上，停手待签核")
    return errors


def unsaid(targets, source_text, part_of) -> list:
    """落板前查：哪几处改动在原话里找不到（位号或现料号、新值或新料号）。换同型号的只要提到是哪颗。"""
    text, out = norm_units(source_text), []
    words = re.findall(r"[A-Za-z0-9.\-Ωµμ]+", text)
    for ref in dict.fromkeys(t["refdes"] for t in targets):
        mine, part = [t for t in targets if t["refdes"] == ref], part_of.get(ref) or ""
        named = ref in {w.upper() for w in words} or (part and part in text)
        new = all(t["from_val"] == t["to_val"] for t in mine) or any(
            (len(w) >= 5 and t["to_val"].upper().startswith(w.upper()))
            or any(_same(q, x) for q, _ in _facts(w) for x, _ in _facts(t["to_val"])) for t in mine for w in words)
        if not (named and new):
            out.append(ref)
    return out


def _clause_errors(targets, whitelist, source_text, part_of=None, names=()):
    """按位号绑定核对（不再要求位号与新值在同一分句）。

    原文按位号出现处切段，每段里的值归该段位号，相邻位号（R3 R4）共用
    后一段；新值须落在自己那一段、且不在旧值的位置上，否则视为写反或串话。
    位号没写、写了现料号的，现料号当位号用。看不懂的话（speech.py）、多出来的
    动作、没人认领的数字、不在板上的位号一律停手。
    """
    source_text = norm_units(source_text)
    text = _POLITE_RE.sub(lambda m: " " * len(m.group(0)), source_text)
    part_of, names = part_of or {}, {str(n).upper() for n in names}
    errors = []
    refs = [t.get("refdes") for t in targets if t.get("refdes") in whitelist]
    marks = [(m.start(1), m.end(1), m.group(1)) for m in _REFDES_RE.finditer(text.upper())
             if m.group(1) in whitelist]
    prefixes = {re.match(r"[A-Z]*", r).group(0) for r in whitelist}
    for m in _REFDES_RE.finditer(text.upper()):
        ref = m.group(1)
        if ref not in whitelist and ref.rstrip("0123456789") in prefixes and ref not in names \
                and not re.match(r"[RC]\d{4}$", ref) and not re.match(r"\.\d", text[m.end():]):
            errors.append(f"分句核对：{ref} 不在这块板上，停手（位号写错了，或者说的是别的板子）")
    for ref in refs:
        part = part_of.get(ref) or ""
        if part and ref not in {m[2] for m in marks}:
            marks += [(m.start(), m.end(), ref) for m in re.finditer(re.escape(part), text)]
    marks.sort()
    segs, runs = [], [len(set(refs))]
    for i in range(len(marks)):
        j = i
        while j + 1 < len(marks) and re.fullmatch(
                r"(?:[\s、,，和与及跟/&]|and|还有|以及)*", text[marks[j][1]:marks[j + 1][0]], re.I):
            j += 1
        end = marks[j + 1][0] if j + 1 < len(marks) else len(text)
        segs.append((marks[i][2], marks[j][1], end)); runs.append(j - i + 1)
    if "分别" in text or "依次" in text:
        errors.append("分句核对：含「分别/依次」的并列赋值不自动配对，停手请逐个写明")
    parts = clauses(source_text)
    old, claimed = _old_values(parts), []
    for t in targets:
        ref = t.get("refdes")
        if ref not in whitelist:
            continue
        spans = [p for p in _value_spans(text, t.get("to_val", ""), t.get("attribute")) if p not in {o[0] for o in old}]
        mine = [(a, b) for r, a, b in segs if r == ref]
        ok = [p for a, b in mine for p in spans if a <= p < b]
        claimed += ok
        if not ok:
            errors.append(f"分句核对：{ref} 与新值 {t.get('to_val')!r} 在原文里对不上号"
                          "（疑似值写反/串话），停手待签核")
        now = _facts(t.get("from_val")) + _facts(part_of.get(ref))
        for p, said in old:
            if any(a <= p < b for a, b in mine) and now \
                    and not any(_same(q, x) for q, _ in _facts(said) for x, _ in now) \
                    and not (re.fullmatch(r"[\d.]+", said) and _head(said) == _head(t.get("from_val") or "")):
                errors.append(f"分句核对：原文说 {ref} 原来是 {said}，跟板上的 {t.get('from_val')} 对不上，停手")
    is_claimed = _claimer(targets, set(refs), part_of, names)
    is_target = lambda a, b: any(a <= m[0] < b and m[2] in refs for m in marks)
    ends = [(p, p + len(re.match(r"[A-Za-z0-9.\-+_%Ωµμ]*", text[p:]).group(0))) for p in set(claimed)]
    errors += tone_errors(source_text, is_target, ends, is_claimed)
    first = min((a for a, b, _ in parts if any(a <= p < b for p in claimed)), default=len(text))
    loose = []
    for k, (a, b, c) in enumerate(parts):
        for m in _ACTION_RE.finditer(c):
            if any(a + m.end() <= p < b for p in claimed):
                continue
            # 「C10换大一点，用220nF」：这句每个词都懂，新值写在紧接着的下一句
            after = parts[k + 1][:2] if k + 1 < len(parts) else (0, 0)
            if a < first and is_target(a, b) and not is_target(*after) and not unread(c, claimed=is_claimed) \
                    and any(after[0] <= p < after[1] for p in claimed):
                continue
            loose.append(c)  # 动作后面没有任何一个目标新值
        for n, unit in _COUNT_RE.findall(c) if a >= first or is_target(a, b) else []:
            n = _CN_NUM.get(n) or int(n)
            if n > 1 and n not in runs and not (unit in "处路组对" and any(r % n == 0 for r in runs)):
                errors.append(f"分句核对：原文说 {n} {unit}，写出来的位号是 {'、'.join(dict.fromkeys(refs))}，数量对不上，停手")
    if loose:
        errors.append(f"分句核对：分句 {loose[0].strip()!r} 有变更动作却没有对应的新值"
                      "（疑似漏项），停手待签核")
    context = _CONTEXT_RE.get("".join({r.rstrip("0123456789") for r in refs}))
    for a, b, c in parts:  # 改动那句和后面的话已经逐词核过，这里只看铺垫
        for m in _LEAD_QTY_RE.finditer(c) if a < first else []:
            qty = m.group(0).strip()
            if not is_claimed(qty.replace(" ", "")) and not (context and context.search(qty)) \
                    and not (qty[-1] in "kKM" and _SPEED_RE.search(c)):
                errors.append(f"分句核对：量值 {qty!r} 没有对应的变更条目"
                              "（附加要求可能被丢掉），停手待签核")
    return errors


def validate_intent(payload: dict, refdes_whitelist: set, source_text: str = "",
                    part_of: dict | None = None, names=()) -> list:
    """校验模型输出的结构化意图，返回错误清单（空 = 通过）。

    输出门保证结构合法与可追溯，不保证意图解析正确：语义合法但选错
    位号（如把 U3 认成白名单内的 U5）门挡不住，靠 source_span 原文
    回指与位号对账收窄。source_text 非空时启用：①每个 target 须带
    source_span 且为变更单原文子串；②变更单中确定性抽取的位号
    （与白名单交集）须全部出现在 targets 中，缺失按疑似漏抽取阻断。
    names 是板上的网络名，原文提到它们不算附加要求。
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
        if not isinstance(ref, str) or ref not in refdes_whitelist:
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
        whole = [t for t in targets if isinstance(t, dict)
                 and all(isinstance(t.get(k), str) for k in ("refdes", "attribute", "from_val", "to_val"))]
        errors.extend(_clause_errors(whole, refdes_whitelist, source_text, part_of, names))
        mentioned = mentioned_refdes(source_text, refdes_whitelist)
        missing = sorted(mentioned - target_refs)
        if missing:
            errors.append(f"变更单提及位号 {missing} 未出现在 targets 中（疑似漏抽取，阻断）")
    return errors


def run_with_repair(
    produce, refdes_whitelist: set, max_retries: int = MAX_REPAIR_RETRIES, source_text: str = "",
    part_of: dict | None = None, names=()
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
        errors = validate_intent(payload, refdes_whitelist, source_text=source_text,
                                 part_of=part_of, names=names)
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

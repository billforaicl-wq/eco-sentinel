"""听懂再动手：改动那句话和它后面的话，每个词都要认识。

逐词剥掉位号、量值、料号和下面登记过的词，剩下任何一个字就是没看懂，停手请人直说。
这样不用穷举「不想改」有多少种说法。改动之前的铺垫（为什么改）不逐词要求，只查
否定、假设、撤回；这一段仍可能漏，最后一道是落板前的人工确认（tools/eda_gate.py）。
"""
from __future__ import annotations

import re

# 改动那一句里允许出现的词。不收「了、是、不、没、会、能、想、等」这类会翻转语气的字。
_CORE = """
把 将 给 由 从 到 至 为 成 的 那 这 和 与 及 跟 以及 都 也 全 全部 统一 一律 一起 同时 顺便 另外 并 并且 然后 再 先 就 只
还 还是 请 麻烦 劳驾 帮 帮我 帮忙 给我 一下 吧 要 需要 直接 就行 就好 就可以 即可 试试 试一下 尽快 马上 立刻 现在 今天 谢谢
客户要求 客户要 客户让 老板要求 老板让 领导要求 领导让 按要求 仓库里有 仓库有 库里有 手头有
换 换成 换为 换到 换个 换上 换用 换料 更换 替换 改 改成 改为 改到 改用 更改 修改 变更 变成 变为 调 调成 调到 调为 调整
降 降到 降至 降低 减 减到 减小 减少 升 升到 升至 提高 提升 加大 增大 加到 改大 改小 调大 调小 设为 设成 定为 选用 采用 使用 用 上 顶上
一 两 二 三 四 五 六 个 颗 只 枚 处 路 组 点 些 一点 一些 大 小 高 低
左边 右边 旁边 附近 左侧 右侧 上面 下面 中间 左半屏 右半屏 左 右 原来的 原先的 原有的 现在的 目前的 旧的 新的 原来是 现在是 原 现 新
电阻 电容 电感 磁珠 二极管 三极管 稳压器 稳压 芯片 主控 单片机 驱动 传感器 晶振 连接器 接口 接插件 排针 按键 开关 口子 口 座子 保险丝 灯
上拉 下拉 限流 去耦 旁路 滤波 负载 匹配 反馈 分压 输出 输入 阻值 容值 感值 数值 值 电压 电流 供电 电源 电源轨 型号 规格 料号 位号 物料 料
器件 元件 元器件 封装 引脚 兼容 替代 替代料 变体 版本 系列 精度 功率 耐压 总线 网络 信号 时钟 通信 板子 板上 同封装 同型号 同系列 同位置
"""
# 改动说完之后的补充，多认一些「为什么、有什么好处」的词；放在改动那句里它们更像评价。
_AFTER = """
更 太 慢 快 稳 陡 亮 暗 热 强 弱 缓 贵 便宜 省 省点 成本 功耗 发热 温升 噪声 纹波 干扰 边沿 上升沿 上升 下降沿 波形 速度 时序 起振 掉线
改善 加快 增强 缩短 为了 因为 原因 方便 多谢 辛苦 抓紧 缺货 断货 停产 涨价 交期 拉长 太长 库存 现货
"""
_ENGLISH = set("""
to from with and the a an of for in on at by please kindly change replace swap set switch update make use increase decrease
reduce raise lower both also resistor resistors capacitor capacitors cap caps pull up pullup pullups value values part parts ohm ohms
regulator connector crystal only now new old current existing them it all same footprint package thanks asap
usb usb-c type-c typec sda scl spi uart gpio io vcc vdd vbus gnd ldo led mcu imu oled lcd rgb mos dc ac rc adc pwm esd emi bom pcb smd smt nrst boot osc
""".split())


def _words(text: str) -> re.Pattern:
    return re.compile("|".join(sorted(map(re.escape, text.split()), key=len, reverse=True)))


_CORE_RE, _AFTER_RE = _words(_CORE), _words(_CORE + _AFTER)
_TOKEN_RE = re.compile(r"[A-Za-z0-9.\-+_%℃Ωµμ]+")
_KEPT = r"别的|其他|其它|其余|剩下|封装|位置|布局|走线|丝印|供电|供电电压|电源"
_KEEP_RE = re.compile(  # 「其他不要改」「封装不变」「不要改供电电压」说的是别处不动，不是这处不改
    rf"(?:{_KEPT})(?:器件|元件|地方|部分|参数|东西|[\s的都全也先])*(?:(?:不要|不用|别|不)再?(?:改|动|换|变)|保持(?:不变|原样)|照旧)|"
    rf"(?:不要|不用|别|不)(?:改|动|换)(?:{_KEPT})|"
    r"(?:keep|leave) (?:everything else|the rest|the others?)(?: as is| unchanged| alone| the same)?", re.I)
_POLITE_RE = re.compile(r"(?:能不能|可不可以|能否|可以)(?=帮|把|请|麻烦)|(?:can|could|would) you(?: please)?\b", re.I)
_SPLIT_RE = re.compile(r"[，,。；;！!？?（）()\n]+")
_DO_RE = re.compile(r"[换改调降减升设]|提高|加大|增大|变成|变为|定为|顶上|[用上]|→|->|=|"
                    r"\b(?:change|replace|swap|set|switch|update|use|increase|decrease|reduce|raise|lower|to)\b", re.I)
# 说到目标器件的分句里出现这些，就不是执行指令
_NOT_NOW_RE = re.compile(
    r"不要|不用|不需|不必|不建议|不能|不可|不得|不许|不换|不改|不宜|没必要|没有必要|无需|别[换改动给]|千万别|甭|暂不|暂时不|"
    r"拒绝|否决|停止|禁止|勿|要不要|是否|会怎样|怎么办|评估|仿真|模拟|上一版|上次|昨天|原来想|保持|维持|"
    r"don'?t|do not|never|won'?t|should (?:we|i)", re.I)
# 出现在哪一句都算：整件事是假设的、没定的、撤回的
_HOLD_RE = re.compile(
    r"算了|撤销|撤回|取消|暂缓|先别|先不|先放|再说|不改了|不换了|下一版|作废|驳回|搁置|待定|未定|没定|没想好|犹豫|"
    r"(?:没|未|不)(?:同意|批|点头|确认|答应|签字)|等.{0,10}(?:确认|批准|通知|回复|回来|到货|同意|签字|再)|"
    r"如果|假如|假设|假使|倘若|若(?!干)|要是|万一|除非|一旦|设想|举.{0,2}例|例子|比方|比如|譬如|玩笑|随口|瞎猜|(?:写|说|搞|弄|发)错|"
    r"\b(?:if|unless|maybe|later|cancel|hold off|not yet|pending|tbd|suppose|kidding|for example)\b", re.I)


def clauses(text: str) -> list:
    """[(起, 止, 分句)]，分句里「别处不动」和客套话已换成等长空格，位置与原文一致。"""
    text = text or ""
    for pat in (_POLITE_RE, _KEEP_RE):
        text = pat.sub(lambda m: " " * len(m.group(0)), text)
    out, pos = [], 0
    for m in list(_SPLIT_RE.finditer(text)) + [None]:
        end = m.start() if m else len(text)
        if text[pos:end].strip():
            out.append((pos, end, text[pos:end]))
        pos = m.end() if m else end
    return out


def unread(clause: str, after: bool = False) -> str:
    """剥掉认识的词，返回没看懂的部分（空串 = 全看懂了）。"""
    rest = _TOKEN_RE.sub(lambda m: " " if any(ch.isdigit() for ch in m.group(0))
                         or m.group(0).strip(".-+_%").lower() in _ENGLISH | {""} else m.group(0), clause)
    rest = (_AFTER_RE if after else _CORE_RE).sub(" ", rest)
    return " ".join(re.sub(r"[^A-Za-z\u3400-\u9fff]+", " ", rest).split())


def unread_lead(text: str) -> list:
    """没有逐词核过的铺垫（READY 时改动那句和后面的话都已看懂），落板确认表原样列给人看。"""
    return [c.strip() for _, _, c in clauses(text) if unread(c, after=True)]


def tone_errors(text: str, is_target, has_value=None) -> list:
    """is_target(起, 止)：这一句提到了要改的器件；has_value(起, 止)：这一句写了新值。

    has_value 不给时（变更单是人写的，没有模型意图）只查语气，不逐词核。
    """
    errors, changing = [], False
    parts = clauses(text)
    if re.search(r"[?？]", text or "") and not _POLITE_RE.search(text):
        errors.append("分句核对：这是问句，不是执行指令，停手待签核")
    anywhere = not any(is_target(a, b) for a, b, _ in parts)
    for a, b, c in parts:
        value = bool(has_value and has_value(a, b))
        if _HOLD_RE.search(c) or (_NOT_NOW_RE.search(c) and (value or anywhere or is_target(a, b))):
            errors.append(f"分句核对：分句 {c.strip()!r} 不是执行指令（否定/假设/疑问/撤回），停手待签核")
        elif has_value and (value or changing) and unread(c, after=not value):
            errors.append(f"分句核对：{c.strip()!r} 里「{unread(c, after=not value)}」没看懂，停手。"
                          "请直说，例如：把R3从4.7kΩ换成2.2kΩ；理由写在前面")
        changing = changing or value
    if has_value and changing and not any(_DO_RE.search(c) for _, _, c in parts):
        errors.append("分句核对：没看到「换成/改为」这类动作，停手待签核")
    return errors

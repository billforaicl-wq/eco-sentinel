"""听懂再动手：改动那句话和它后面的话，每个词、每个数字、每个符号都要认识。

逐词剥掉有人认领的位号、量值、料号和下面登记过的词，剩下任何东西就是没看懂，停手请人直说。
这样不用穷举「不想改」有多少种说法。改动之前的铺垫（为什么改）不逐词要求，但要看得出
是理由（_REASON_RE），看不出就停手；这一段仍可能漏，没核过的原话会列在屏幕和落板确认表上
给人看，最后一道是落板前的人工确认（tools/eda_gate.py）。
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
一 两 二 三 四 五 六 个 颗 只 枚 处 路 组 对 点 些 一点 一些 大 小 高 低
左边 右边 旁边 附近 左侧 右侧 上面 下面 中间 左半屏 右半屏 左 右 原来的 原先的 原有的 现在的 目前的 旧的 新的 原 现 新
各 你 您 它 它们 还有 同样 我要 我想 我们要 我们想 想把 想要 需求 任务 改动
电阻 电容 电感 磁珠 二极管 三极管 稳压器 稳压 芯片 主控 单片机 驱动 传感器 晶振 连接器 接口 接插件 排针 按键 开关 口子 口 座子 保险丝 灯
上拉 下拉 限流 去耦 旁路 滤波 负载 匹配 反馈 分压 输出 输入 阻值 容值 感值 数值 值 电压 电流 供电 电源 电源轨 型号 规格 料号 位号 物料 料
器件 元件 元器件 封装 引脚 兼容 替代 替代料 变体 版本 系列 精度 功率 耐压 总线 网络 信号 时钟 通信 板子 板上 同封装 同型号 同系列 同位置
"""
# 改动说完之后的补充，多认一些「为什么、有什么好处」的词；放在改动那句里它们更像评价。
_AFTER = """
更 太 慢 快 稳 陡 亮 暗 热 强 弱 缓 贵 便宜 省 省点 成本 功耗 发热 温升 噪声 纹波 干扰 边沿 上升沿 上升 下降沿 波形 速度 时序 起振 掉线
改善 加快 增强 缩短 为了 因为 方便 多谢 啦 辛苦 抓紧 缺货 断货 停产 涨价 交期 拉长 太长 库存 现货
这样 能 会 好 以 解决 问题 避免 防止 优化 满足 保证
"""
# 改动之前的话，说到电路、供货、谁同意，才算「为什么改」；跟这些都不沾边的（念给你听、报个价）停手。
_REASON = """
太 偏 过大 过小 过高 过低 过热 过流 过冲 不够 不足 不稳 不良 不好 不佳 不亮 不通 不上 不出 不到 不了 不对 不行 不起振 超标 超限 超差 超时 困难
抖 闪 掉 断 松 坏 烧 糊 热 烫 响 吵 啸叫 弱 慢 缓 差 陡 暗 黑 跌落 花屏 刺眼 高温 低温 延迟 失真 振铃 毛刺 丢 误码 错码 出错 报错 画错 选错 用错 标错 选大 选小 升级
复位 死机 卡 没反应 没信号 异常 故障 失败 问题 虚焊 偶尔 偶发 总线 从机 通信 波形 眼图 示波器 上升沿 边沿 上升时间 时序 频率 速率 提速 跑 屏 噪声 纹波 干扰 规格书 手册 长
缺 停产 没货 用完 用光 交期 涨价 降本 省钱 便宜 贵 到货 回来 库存 仓库 急
同意 批准 批了 通过 确认 定了 定下 决定 拍板 要求 反馈 客户要 老板让 领导让
为了 因为 由于 考虑到 根据 按照 既然 改善 提升 提高 降低 加快 减小 增强 优化 解决 防止 避免 满足 保证 锁
你好 您好 好的 辛苦 麻烦 谢谢 帮忙 首先 第一 第二 另外 还有 对了 接下来 最后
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
_REASON_RE = re.compile(
    _words(_REASON).pattern + r"|\b(?:i2c|spi|uart|usb|rise|edges?|timing|too|slow|weak|strong|hot|nois[ey]|bright|dim|unstable|"
    r"fail\w*|drop\w*|not enough|out of stock|obsolete|eol|shortage|approved|agreed|hi|hello|ok|okay|because|since|due to)\b",
    re.I | re.A)  # 汉字紧挨着英文时，\b 要按 ASCII 才认得出词边界，下面几条同理
# 看着像理由，其实在交代别的事：算、问、翻译、转述、拿不准，或者明说不换
_ELSE_RE = re.compile(
    r"(?:算|估|评估|分析|对比|比较|总结|解释|说明|查|核对|检查|讨论|商量|研究|问|写|讲|试)"
    r"(?:一下|下(?!来|去|降|拉)|个|份|问|看|算)|先(?:评估|算|问|写|查|想|讨论|记|听|发)|问[我过了]|提到?过|不让|"
    r"翻译|润色|教程|文章|据说|听说|记录|这[么样]改|转发|转述|发来|备选|不确定|不知道该|拿不准|假装|假定|猜|"
    r"(?:他们|别人|人家|竞品|隔壁|另一|别的|上一)(?:家|块|个|张)?的?(?:板|项目|产品)|"
    r"(.)不\1|谁|吗|呢|^\s*为什么|(?:不|别|不要|不用|不需要?|没必要|无需|甭)再?[换改动调降升]")
# 改动说完又说坏处：是反对，不是补充。讲的是旧料（原型号停产）、写明因为，或者说能解决什么，才算理由
_REGRET_RE = re.compile(r"贵|缺货|断货|停产|涨价|交期|拉长|太长|掉线|更(?:慢|弱|热|暗|差|高|大)|"
                        r"(?:成本|功耗|发热|温升|噪声|纹波|干扰).{0,3}[大高强]")
_WHY_RE = re.compile(r"原|旧|现在|目前|因为|为了|解决|避免|防止|改善|优化|降低|减小|减少|省")
_BACK_RE = re.compile(r"还是.{0,3}(?:原来|原先|原有|现在|目前|旧)")
# 新值后面只能跟器件名和客气话：「换成 2.2kΩ 的板子」「换成 2.2kΩ 还要再试试」不是执行指令
_TAIL_RE = re.compile(r"还|再|要|先|从|由|板|原|旧|现在的|目前的|信号|通信|网络|(?<![Vv伏])的?(?:那个|这个)?版本")
_HARMLESS_RE = re.compile(r"[\s、/\\:：~～—–\-_=→⇒>“”\"'‘’「」『』《》【】\[\]·.…*&+|±🙏👍👌✅]+")
_TOKEN_RE = re.compile(r"[A-Za-z0-9.\-+_%℃Ωµμ]+")
_KEPT = r"别的|其他|其它|其余|剩下|封装|位置|布局|走线|丝印|供电|供电电压|电源"
_KEEP_RE = re.compile(  # 「其他不要改」「封装不变」「不要改供电电压」说的是别处不动，不是这处不改
    rf"(?:{_KEPT})(?:器件|元件|地方|部分|参数|东西|[\s的都全也先])*(?:(?:不要|不用|别|不)再?(?:改|动|换|变)|保持(?:不变|原样)|照旧)|"
    rf"(?:不要|不用|别|不)(?:改|动|换)(?:{_KEPT})|"
    r"(?:keep|leave) (?:everything else|the rest|the others?)(?: as is| unchanged| alone| the same)?", re.I)
_POLITE_RE = re.compile(r"(?:能不能|可不可以|能否|可以)(?=帮|把|请|麻烦)|(?:can|could|would) you(?: please)?\b", re.I)
_SPLIT_RE = re.compile(r"[，,。；;！!？?（）()\n]+")
_DO_RE = re.compile(r"[换改调降减升设]|加到|提高|加大|增大|变成|变为|定为|顶上|[用上]|→|->|=|"
                    r"\b(?:change|replace|swap|set|switch|update|use|increase|decrease|reduce|raise|lower|to)\b", re.I | re.A)
# 说到目标器件的分句里出现这些，就不是执行指令
_NOT_NOW_RE = re.compile(
    r"不要|不用|不需|不必|不建议|不能|不可|不得|不许|不换|不改|不宜|没必要|没有必要|无需|别[换改动给]|千万别|甭|暂不|暂时不|"
    r"拒绝|否决|停止|禁止|勿|要不要|是否|会怎样|怎么办|评估|仿真|模拟|上一版|上次|昨天|原来想|保持|维持|"
    r"don'?t|do not|never|won'?t|should (?:we|i)", re.I | re.A)
# 出现在哪一句都算：整件事是假设的、没定的、撤回的
_HOLD_RE = re.compile(
    r"算了|撤销|撤回|取消|暂缓|先别|先不|先放|再说|不改了|不换了|[不别]着?急|下(?:一|个)?版|作废|驳回|搁置|待定|未定|没定|没想好|犹豫|"
    r"(?:没|未|不)有?(?:同意|批|点头|确认|答应|签字|通过|过审|决定|松口)|(?:还没|没有?|未)过$|存疑|[没未](?:查|搞|弄|想)清|"
    r"还在(?:看|想|谈|走|等|考虑|讨论|评估)|~~|^\s*>|等.{0,10}(?:确认|批准|通知|回复|回来|到货|同意|签字|再)|"
    r"如果|假如|假设|假使|倘若|若(?!干)|要是|万一|除非|一旦|设想|举.{0,2}例|例子|比方|比如|譬如|玩笑|随口|瞎猜|(?:写|说|搞|弄|发)错|"
    r"\b(?:if|unless|maybe|later|cancel|hold off|not yet|pending|tbd|suppose|kidding|for example)\b", re.I | re.A)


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


def unread(clause: str, after: bool = False, claimed=None) -> str:
    """剥掉认识的词，返回没看懂的部分（空串 = 全看懂了）。

    claimed(词, 后文)：这个带数字的词有没有人认领；不给就当都认领了。"""
    def token(m):
        t = m.group(0)
        if any(ch.isdigit() for ch in t):
            return " " if claimed is None or claimed(t, clause[m.end():]) else t
        return " " if t.strip(".-+_%").lower() in _ENGLISH | {""} else t
    words = _AFTER_RE if after else _CORE_RE
    rest = re.sub(r"(?:原来|现在)是(?=\s*\d)" + (r"|(?<=太.)了|原因是?(?=[:：]?\s*\S)" if after else ""), " ", clause)
    out, pos = [], 0
    for m in _TOKEN_RE.finditer(rest):  # 数字和英文按整词认，其余按登记的词认
        out += [words.sub(" ", rest[pos:m.start()]), token(m)]; pos = m.end()
    return " ".join(_HARMLESS_RE.sub(" ", "".join(out) + words.sub(" ", rest[pos:])).split())


def unread_lead(text: str) -> list:
    """没有逐词核过的铺垫（READY 时改动那句和后面的话都已看懂），屏幕和落板确认表原样列给人看。"""
    return [c.strip() for _, _, c in clauses(text) if unread(c, after=True)]


def tone_errors(text: str, is_target, values=None, claimed=None) -> list:
    """is_target(起, 止)：这一句提到了要改的器件；values：[(起, 止)] 新值写在哪。

    values 不给时（变更单是人写的，没有模型意图）只查语气，不逐词核。
    """
    errors, changing = [], False
    parts = clauses(text)
    if re.search(r"[?？]", text or "") and not _POLITE_RE.search(text):
        errors.append("分句核对：这是问句，不是执行指令，停手待签核")
    anywhere = not any(is_target(a, b) for a, b, _ in parts)
    hint = "请直说，例如：把R3从4.7kΩ换成2.2kΩ；理由写在前面"
    for a, b, c in parts:
        ends = [e - a for s, e in values or [] if a <= s < b]
        left = unread(c, after=not ends, claimed=claimed)
        if _HOLD_RE.search(c) or (_NOT_NOW_RE.search(c) and (ends or anywhere or is_target(a, b))):
            errors.append(f"分句核对：分句 {c.strip()!r} 不是执行指令（否定/假设/疑问/撤回），停手待签核")
        elif not values:
            pass
        elif (ends or changing) and left:
            errors.append(f"分句核对：{c.strip()!r} 里「{left}」" + (
                "没有对应的改动，怕漏掉你的要求，停手。" if re.search(r"\d", left) else "没看懂，停手。") + hint)
        elif ends and _TAIL_RE.search(c[max(ends):]):
            errors.append(f"分句核对：{c.strip()!r} 新值后面还有「{c[max(ends):].strip()}」，"
                          f"听不出是要换，还是在说这个方案，停手。{hint}")
        elif changing and not ends and (_BACK_RE.search(c) or (_REGRET_RE.search(c) and not _WHY_RE.search(c))):
            errors.append(f"分句核对：{c.strip()!r} 听着像反对，停手。{hint}")
        elif not (ends or changing) and (
                _ELSE_RE.search(c) or (left and not is_target(a, b) and not _REASON_RE.search(c))):
            errors.append(f"分句核对：{c.strip()!r} 听不出是改动的理由，停手。{hint}")
        changing = changing or bool(ends)
    if values and not any(_DO_RE.search(c) for _, _, c in parts):
        errors.append("分句核对：没看到「换成/改为」这类动作，停手待签核")
    return errors

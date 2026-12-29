"""把一次真实判定打印成人能一眼看懂的终端画面。

只读 run_case 的返回值与设计里的验证项名称，不参与任何判定；画面上的每个
数字都来自当次回执，换一句话、换一次模型输出，画面跟着变。
"""
from __future__ import annotations

import re
import unicodedata

from .speech import unread_lead

RED, GREEN, GOLD, DIM, BOLD, END = "\033[31m", "\033[32m", "\033[33m", "\033[2m", "\033[1m", "\033[0m"


def plain(x):
    """换行、终端隐藏码、双向控制符写成看得见的转义：一句话或一个模型回答不许把屏幕改成别的样子。"""
    if isinstance(x, str):
        return "".join(ch if ch.isprintable() or unicodedata.category(ch) == "Zs"
                       else ch.encode("unicode_escape").decode() for ch in x)
    if isinstance(x, dict):
        return {plain(k): plain(v) for k, v in x.items()}
    return [plain(v) for v in x] if isinstance(x, (list, tuple)) else x


def _short(name: str) -> str:
    """「I2C1 总线上拉（R3/R4→U2 左半屏）」→「I2C1 总线上拉」。"""
    return re.split(r"[（(]", name, maxsplit=1)[0].strip()


def _brief(text: str) -> str:
    """一长串网名只留前三个：「COL0、COL1、…共 24 个」。全名在回执里。"""
    def cut(m):
        names = m.group(0).split("、")
        return f"{'、'.join(names[:3])} 等 {len(names)} 个"
    return re.sub(r"[^\s、，]+(?:、[^\s、，]+){4,}", cut, text)


def lines(result: dict, design, color: bool = True) -> list:
    c = (lambda code, text: f"{code}{text}{END}") if color else (lambda code, text: text)
    result = plain(result)
    r, names = result["receipt"], {v.id: _short(plain(v.name)) for v in design.verifications}
    show = lambda ids: " · ".join(names.get(i, i) for i in ids)
    out = [f"{c(DIM, '原话' if 'heard' in result else '你说')}      {c(BOLD, result['utterance'])}"]
    intent = result["intent"] if isinstance(result.get("intent"), dict) else {}  # 模型可能吐出列表或一段话
    if intent.get("intent_type") == "INSUFFICIENT_EVIDENCE":
        lack = intent.get("missing_info")
        out.append(f"{c(DIM, '模型听懂')}  信息不足，缺：{'、'.join(map(str, lack)) if isinstance(lack, list) else lack}")
    else:
        got = " ｜ ".join(f"{t.get('refdes')} {t.get('from_val')} → {t.get('to_val')}"
                         for t in (intent.get("targets") if isinstance(intent.get("targets"), list) else [])
                         if isinstance(t, dict))
        src = result["mode"] + "".join(f" · {x}" for x in (
            result.get("model_version"), f"{result['elapsed_s']:.1f}s" if result.get("elapsed_s") else None) if x)
        out.append(f"{c(DIM, result.get('heard', '模型听懂'))}  {got or '没有可执行的意图'}   {c(DIM, src)}")
    blocked = (r.get("signoff_sheet") or {}).get("blocked_by") or []
    # 输出门写明了哪句话没看懂，先给人看这个；「熔断」「漏项」是它带出来的后果
    invalid = result.get("gate_errors") or [b["detail"] for b in blocked if b["constraint_id"] == "VALIDATION"]
    locks = [b for b in blocked if b["constraint_id"] != "VALIDATION"]
    if invalid:
        out.append(f"{c(DIM, '本地核对')}  {c(RED, '✗')} {invalid[0]}")
        out += [f"          {c(RED, '✗')} {x}" for x in invalid[1:3]]
    elif "heard" in result:
        out.append(f"{c(DIM, '本地核对')}  变更单通过校验 {c(GREEN, '✓')}")
    else:
        ok = c(GREEN, "✓")
        out.append(f"{c(DIM, '本地核对')}  位号在板上 {ok}  原值=现值 {ok}  新值出自原话 {ok}  没有漏项 {ok}")
        if lead := unread_lead(result["utterance"]):
            out.append(f"{c(DIM, '没核的话')}  {c(GOLD, ' ｜ '.join(lead))}   {c(DIM, '只当理由听，落板前请人看一眼')}")
    for b in locks:
        out.append(f"{c(DIM, '触到的锁')}  {c(RED, b['constraint_id'])}  {_short(b['description'])}")
    if not invalid and not locks:  # 没有锁、变更单也合法，还是没放行：原因在这里
        stuck = not r["status"].startswith("READY")
        for i, w in enumerate(r.get("warnings") or []):
            label = ("停手原因" if stuck else "请先看  ") if i == 0 else " " * 8
            out.append(f"{c(DIM, label)}  {c(RED if stuck else GOLD, w)}")
    total = len(design.verifications)
    basis = r.get("coverage_basis") or {}
    if not r["impacted"] and r["model_outside"] and not r["retained"]:
        out.append(f"{c(DIM, '旧结论')}    共 {total} 条，影响面没有计算，一条都不能算沿用")
    elif r["impacted"] or r["retained"]:
        redo, done = c(RED, f"要重签 {len(r['pending_signoff'])}"), c(GREEN, f"已复验 {len(r['reverified'])}")
        out.append(f"{c(DIM, '旧结论')}    共 {total} 条：{redo} ｜ {done} ｜ "
                   f"未判定 {len(r['model_outside'])} ｜ 沿用 {len(r['retained'])}"
                   + (f" ｜ 人工豁免 {len(r['waived'])}" if r["waived"] else ""))
        read = r.get("reverify_details") or {}
        if rest := [i for i in r["pending_signoff"] if not read.get(i)]:
            out.append(f"  {c(RED, '要重签')}  {show(rest)}")
        for i in r["pending_signoff"]:
            if read.get(i):
                out.append(f"  {c(RED, '要重签')}  {names.get(i, i)}   没过：{read[i]}")
        for i in r["reverified"]:
            out.append(f"  {c(GREEN, '已复验')}  {names.get(i, i)}   {c(DIM, r['reverify_details'].get(i, ''))}")
        unknown = [i for i in r["model_outside"] if "账本" in basis.get(i, "")]
        if near := [i for i in r["model_outside"] if i not in unknown]:
            out.append(f"  {c(GOLD, '未判定')}  {show(near)}   {c(DIM, '走得到但没复算')}")
        for i in unknown:
            out.append(f"  {c(GOLD, '未判定')}  {names.get(i, i)}   {c(DIM, _brief(basis[i].removeprefix('未判定：')))}")
        for i in r["retained"]:
            out.append(f"  沿用    {names.get(i, i)}   {c(DIM, _brief(basis.get(i, '').removeprefix('沿用：')))}")
    verdict = {"READY": c(GREEN, "READY"), "READY_WITH_WAIVER": c(GOLD, "READY（有人工豁免）")}.get(r["status"], c(RED, "BLOCKED"))
    out.append(f"{c(DIM, '回执')}      {verdict}  "
               f"{r['equation']}   哈希 {r['hash'][:12]}   投板闸门 {c(GOLD, r['fab_gate'])}")
    if result.get("replacements"):
        out.append(f"{c(DIM, '换料清单')}  " + "   ".join(f"{k} → {v}" for k, v in result["replacements"].items()))
    else:
        only_value = r["status"] == "READY" and any(
            ch.get("type") != "part_replace" for ch in (result.get("order") or {}).get("changes") or [])
        out.append(f"{c(DIM, '换料清单')}  没有。" + (
            "工程没有被改动" if not r["applied"] else "只核了数值，新料号推不出来，落板前要在变更单里写明" if only_value else ""))
    return out

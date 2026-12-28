#!/usr/bin/env python3
"""落板前后的硬闸（Claude 终审第三轮，2026-12-28）。

四道闸，任一不过就停手：
1. 重算：不信回执自报。用同一份设计与变更单现场重跑引擎，结论对不上
   就拒绝。回执哈希是公开算法，改完状态重算一遍哈希就能骗过只验哈希
   的闸门，所以必须重算结论本身。
2. 换料白名单：变更单里有换料以外的改动就拒绝，不静默丢弃。
3. 人工确认：屏幕列出「哪几颗、从什么换成什么、其余不动」，由人输入
   带回执哈希的确认语。自然语言的否定、转述、假设列不完词表，要不要
   真的执行只能由人定。确认语防误读与误操作，不防有权限的恶意改写。
4. 现场绑定：写入前，EDA 现场导出的器件表与网名须与回执所依据的设计
   快照逐件一致。.eprj3 只是约 2.5KB 的索引文件，改了板子它的哈希也
   不变，只哈希它等于没绑定；这里同时给出工程目录内容哈希留痕。

落板后的对账也在这里：重开工程再导出，只允许换料清单内的器件变料号。
"""
from __future__ import annotations

import hashlib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from eco_sentinel.engine import Sentinel
from eco_sentinel.model import ChangeOrder

_CONTENT = {".eprj3", ".epcb2", ".esch2", ".ecfg", ".epan2"}
_SET_FIELDS = ("impacted", "reverified", "pending_signoff", "waived")


def recheck_receipt(design, order: dict, receipt: dict) -> None:
    """现场重算结论，与回执自报不一致即拒绝（伪造/过期回执）。"""
    again = Sentinel().process(design, ChangeOrder.from_dict(order),
                               case=receipt.get("case", "")).to_dict()
    diff = [k for k in ("status", "applied") if again[k] != receipt.get(k)]
    diff += [k for k in _SET_FIELDS if sorted(again[k]) != sorted(receipt.get(k) or [])]
    if diff:
        raise ValueError(
            f"现场重算结论为 {again['status']}（{again['equation']}），与回执自报的 "
            f"{receipt.get('status')} 不一致（{'、'.join(diff)}），拒绝落板")


def project_tree_hash(project) -> str:
    """工程目录内容哈希：相对路径与内容逐文件入哈希，改任何一页都会变。"""
    root = Path(project).expanduser()
    root = root.parent if root.is_file() else root
    files = sorted(p for p in root.rglob("*") if p.is_file() and p.suffix in _CONTENT)
    if not any(p.suffix == ".epcb2" for p in files):
        raise ValueError(f"{root} 下没有 PCB 文档（.epcb2），不是可落板的工程")
    h = hashlib.sha256()
    for p in files:
        h.update(p.relative_to(root).as_posix().encode("utf-8") + b"\0")
        h.update(hashlib.sha256(p.read_bytes()).digest())
    return h.hexdigest()


def live_binding_diff(design, export: dict, pcb_only=("U6",)) -> list:
    """EDA 现场导出 与 设计快照 逐件对账，返回差异（空=同一块板、未被改过）。"""
    comps = export.get("comps")
    if not isinstance(comps, dict) or not comps:
        return ["现场导出没有器件表，无法确认是哪块板"]
    want = {c.ref: c.part for c in design.components}
    diffs = [f"{r} 快照有、现场没有" for r in sorted(set(want) - set(comps))]
    diffs += [f"{r} 现场有、快照没有" for r in sorted(set(comps) - set(want))]
    for ref in sorted(set(want) & set(comps)):
        got = comps[ref].get("mpn")
        if got is None and ref in pcb_only:
            continue  # 二维码这类 PCB-only 件没有料号，只核在不在位
        if got != want[ref]:
            diffs.append(f"{ref} 料号 快照={want[ref]} 现场={got}")
    if sorted(export.get("nets") or []) != sorted(n.name for n in design.nets):
        diffs.append("网络名集合不一致")
    return diffs


def confirm_phrase(receipt: dict, order: dict) -> str:
    refs = " ".join(c["ref"] for c in order.get("changes", []))
    return f"确认 {refs} {receipt['hash'][:6]}"


def confirm_table(receipt: dict, order: dict, design) -> str:
    changes = order.get("changes", [])
    lines = [f"原话  {order.get('description') or '（变更单没有原话）'}", "将要改动"]
    for c in changes:
        lines.append(f"  {c['ref']}  {design.component(c['ref']).part} → {c.get('new_part')}")
    lines.append(f"  其余 {len(design.components) - len(changes)} 个器件不动")
    lines.append(f"同意请输入：{confirm_phrase(receipt, order)}")
    return "\n".join(lines)


def check_confirmation(receipt: dict, order: dict, answer) -> str:
    """确认语须逐字一致（含位号与回执哈希前 6 位），缺失或不符即拒绝。"""
    phrase = confirm_phrase(receipt, order)
    if (answer or "").strip() != phrase:
        raise ValueError("没有取得人工确认（确认语不符），拒绝落板")
    return phrase


def reconcile_exports(before: dict, after: dict, replacements: dict, pcb_only=("U6",)) -> dict:
    """落板前后两次现场导出对账：只许换料清单内的器件变料号，其余逐字段不变。"""
    b, a = before.get("comps") or {}, after.get("comps") or {}
    problems, changed = [], []
    if not b or not a:
        problems.append("缺落板前或落板后的器件表，不能出对账结论")
    problems += [f"{r} 落板后消失" for r in sorted(set(b) - set(a))]
    problems += [f"{r} 落板后多出" for r in sorted(set(a) - set(b))]
    for ref in sorted(set(b) & set(a)):
        fields = sorted(k for k in set(b[ref]) | set(a[ref]) if b[ref].get(k) != a[ref].get(k))
        if ref in replacements:
            if a[ref].get("mpn") != replacements[ref]:
                problems.append(f"{ref} 没换上：应为 {replacements[ref]}，实为 {a[ref].get('mpn')}")
            else:
                changed.append(ref)
            fields = [k for k in fields if k not in ("mpn", "name")]
        if fields:
            problems.append(f"{ref} 出现清单外改动：{fields}")
    problems += [f"{r} 不在位" for r in pcb_only if r in b and r not in a and f"{r} 落板后消失" not in problems]
    if sorted(before.get("nets") or []) != sorted(after.get("nets") or []):
        problems.append("网络名集合有变化")
    netlist = "未导出，只核了网络名"
    if before.get("netlist") and after.get("netlist"):
        same = before["netlist"] == after["netlist"]
        netlist = "网表文本一致" if same else "网表文本有差异（换料会改料号字段，须人工看）"
    db, da = before.get("drc") or {}, after.get("drc") or {}
    if da.get("state") != "passed":
        problems.append(f"落板后 DRC 状态 {da.get('state')!r}，不是 passed")
    return {"ok": not problems, "changed": changed, "problems": problems,
            "count": [len(b), len(a)],
            "nets": [len(before.get("nets") or []), len(after.get("nets") or [])],
            "drc": [db.get("total"), da.get("total")], "netlist": netlist}

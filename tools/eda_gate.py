#!/usr/bin/env python3
"""落板前后的硬闸（Claude 终审第三轮，2026-12-28）。

四道闸，任一不过就停手：
1. 重算：不信回执自报。用同一份设计与变更单现场重跑引擎，除模型来源外
   每个字段都要对上，对不上就拒绝。回执哈希是公开算法，改完再算一遍哈希
   就能骗过只验哈希的闸门，所以必须重算内容本身。模型来源（LIVE/REPLAY、
   哪家模型）引擎算不出来，照抄进落板回执并注明是自报。
2. 换料白名单：变更单里有换料以外的改动就拒绝，不静默丢弃。
3. 人工确认：屏幕列出「哪几颗、从什么换成什么、其余不动、锁着哪些约束、
   哪几条旧结论没复算」，由人输入带回执哈希的确认语。自然语言的否定、
   转述、假设列不完词表，要不要真的执行只能由人定。约束账本由人维护，
   删掉一把锁引擎就看不见它，所以确认表把锁和账本指纹列出来给人核。
   确认语防误读与误操作，不防有权限的恶意改写；从命令行参数代签的，
   落板回执会照实写明。
4. 现场绑定：写入前，EDA 现场导出的器件表和逐脚接线须与回执所依据的设计
   快照完全一致。.eprj3 只是约 2.5KB 的索引文件，改了板子它的哈希也
   不变，只哈希它等于没绑定；这里同时给出工程目录内容哈希留痕。

落板后的对账也在这里：重开工程再导出，逐脚核对接线，只允许换料清单内的
器件变料号。公开证据可以自己复算，不需要装 EDA：
  python3 tools/eda_gate.py docs/evidence/acceptance-20261228
"""
from __future__ import annotations

import gzip
import hashlib
import json
import sys
from dataclasses import asdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from eco_sentinel.engine import Sentinel
from eco_sentinel.model import ChangeOrder
from eco_sentinel.receipt import _canonical_hash
from eco_sentinel.speech import unread_lead

_CONTENT = {".eprj3", ".epcb2", ".esch2", ".ecfg", ".epan2"}
_SELF_REPORTED = ("model_entry", "model_output_hash", "hash")  # 引擎重算不出来的字段
# 逐件核对的网表属性：换料以外的器件一个都不许变，换料的器件封装不许变
_PART_FIELDS = ("Footprint", "Supplier Part", "Manufacturer Part", "Add into BOM")


def recheck_receipt(design, order: dict, receipt: dict) -> None:
    """现场重算结论，与回执自报不一致即拒绝（伪造/过期回执）。"""
    again = json.loads(json.dumps(Sentinel().process(
        design, ChangeOrder.from_dict(order), case=receipt.get("case", "")).to_dict()))
    diff = [k for k in again if k not in _SELF_REPORTED and again[k] != receipt.get(k)]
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


def _netlist(export: dict) -> list:
    """getNetlist() 返回的 JSON 网表里的器件；没有或解不开返回空表。"""
    try:
        return list(json.loads(export.get("netlist") or "")["components"].values())
    except (ValueError, KeyError, TypeError, AttributeError):
        return []


def pins_of(export: dict) -> dict:
    """{位号.脚号: 网名}，没接网络的脚记空串。"""
    return {f"{c['props'].get('Designator')}.{p.get('number', k)}": p.get("net") or ""
            for c in _netlist(export) for k, p in (c.get("pinInfoMap") or {}).items()}


def _rewired(before: dict, after: dict) -> list:
    return [f"{p} {before.get(p) or '悬空'} → {after.get(p) or '悬空'}"
            for p in sorted(set(before) | set(after)) if (before.get(p) or "") != (after.get(p) or "")]


def part_of(export: dict) -> dict:
    """{位号: 料号}。没有厂家料号的件（二维码、安装孔、测试点）用器件名，与 import_board 同一口径。"""
    props = {c["props"].get("Designator"): c["props"] for c in _netlist(export)}
    return {r: c.get("mpn") or props.get(r, {}).get("Manufacturer Part") or props.get(r, {}).get("DeviceName")
            for r, c in (export.get("comps") or {}).items()}


def live_binding_diff(design, export: dict, pcb_only=("U6",), need_pins: bool = True) -> list:
    """EDA 现场导出 与 设计快照 逐件逐脚对账，返回差异（空=同一块板、未被改过）。

    need_pins=False 只给 2026-12-22 那批没带网表的历史导出用，执行器一律要网表。"""
    comps = export.get("comps")
    if not isinstance(comps, dict) or not comps:
        return ["现场导出没有器件表，无法确认是哪块板"]
    want = {c.ref: c.part for c in design.components}
    diffs = [f"{r} 快照有、现场没有" for r in sorted(set(want) - set(comps))]
    diffs += [f"{r} 现场有、快照没有" for r in sorted(set(comps) - set(want))]
    parts = part_of(export)
    for ref in sorted(set(want) & set(comps)):
        got = parts[ref]
        if got is None and ref in pcb_only:
            continue  # 旧导出没带网表，二维码件没有料号可核，只核在不在位
        if got != want[ref]:
            diffs.append(f"{ref} 料号 快照={want[ref]} 现场={got}")
    if sorted(export.get("nets") or []) != sorted(n.name for n in design.nets):
        diffs.append("网络名集合不一致")
    pins = pins_of(export)
    if pins:
        want_pins = {f"{p['ref']}.{p['pin']}": n.name for n in design.nets for p in n.pins}
        diffs += [f"接线 快照与现场不同：{x}" for x in _rewired(want_pins, pins)]
    elif need_pins:
        diffs.append("现场导出没有网表，不能逐脚核对接线")
    return diffs


def ledger_of(design) -> dict:
    """约束与结论账本的指纹和锁定清单，给人核、也写进落板回执。"""
    body = asdict(design)
    return {"fingerprint": _canonical_hash([body["constraints"], body["verifications"]])[:12],
            "locked": [c.id for c in design.constraints if c.level == "locked"],
            "conclusions": len(design.verifications)}


def confirm_phrase(receipt: dict, order: dict) -> str:
    refs = " ".join(c["ref"] for c in order.get("changes", []))
    return f"确认 {refs} {receipt['hash'][:6]}"


def confirm_table(receipt: dict, order: dict, design) -> str:
    changes = order.get("changes", [])
    lines = [f"原话  {order.get('description') or '（变更单没有原话）'}"]
    lead = unread_lead(order.get("description", ""))
    if lead:
        lines.append("  这几句机器没逐词核，请你自己看：" + " ｜ ".join(lead))
    lines.append("将要改动")
    for c in changes:
        lines.append(f"  {c['ref']}  {design.component(c['ref']).part} → {c.get('new_part')}")
    lines.append(f"  其余 {len(design.components) - len(changes)} 个器件不动")
    book, unjudged = ledger_of(design), receipt.get("model_outside") or []
    lines.append(f"锁着的约束  {' '.join(book['locked']) or '一把锁都没有'}（账本指纹 {book['fingerprint']}）")
    if unjudged:
        lines.append(f"没有复算的旧结论 {len(unjudged)} 条  {' '.join(unjudged)}")
    lines.append(f"同意请输入：{confirm_phrase(receipt, order)}")
    return "\n".join(lines)


def check_confirmation(receipt: dict, order: dict, answer) -> str:
    """确认语须逐字一致（含位号与回执哈希前 6 位），缺失或不符即拒绝。"""
    phrase = confirm_phrase(receipt, order)
    if (answer or "").strip() != phrase:
        raise ValueError("没有取得人工确认（确认语不符），拒绝落板")
    return phrase


def reconcile_exports(before: dict, after: dict, replacements: dict, pcb_only=("U6",),
                      need_pins: bool = True) -> dict:
    """落板前后两次现场导出对账：只许换料清单内的器件变料号，其余逐字段、逐脚不变。"""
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
    pb, pa = pins_of(before), pins_of(after)
    rewired = _rewired(pb, pa)
    if pb and pa:
        netlist = f"逐脚核对 {len(pa)} 脚，接线变化 {len(rewired)} 处"
        problems += [f"接线变了：{x}" for x in rewired]
        cb, ca = ({c["props"].get("Designator"): c["props"] for c in _netlist(e)} for e in (before, after))
        for ref in sorted(set(cb) & set(ca)):
            fields = _PART_FIELDS[:1] if ref in replacements else _PART_FIELDS
            bad = [k for k in fields if cb[ref].get(k) != ca[ref].get(k)]
            if bad:
                problems.append(f"{ref} 网表属性出现清单外改动：{bad}")
    else:
        netlist = "没有网表，只核了网络名"
        if need_pins:
            problems.append("缺落板前或落板后的网表，不能证明接线没有变")
    db, da = before.get("drc") or {}, after.get("drc") or {}
    if da.get("state") != "passed":
        problems.append(f"落板后 DRC 状态 {da.get('state')!r}，不是 passed")
    return {"ok": not problems, "changed": changed, "problems": problems,
            "count": [len(b), len(a)], "pins": [len(pb), len(pa)], "pins_rewired": len(rewired),
            "nets": [len(before.get("nets") or []), len(after.get("nets") or [])],
            "drc": [db.get("total"), da.get("total")],
            "drc_before": [f"{v.get('ruleName')}：{str(v.get('explanation') or '').split('. ')[0]}" for v in db.get("violations") or []],
            "netlist": netlist}


def read_export(path) -> dict:
    """读一次导出（.log 或公开证据里的 .json.gz）。"""
    raw = Path(path).read_bytes()
    return json.loads((gzip.decompress(raw) if str(path).endswith(".gz") else raw).decode("utf-8"))["value"]


def main(folder: str) -> int:
    """复算公开证据：设计快照 ↔ 改前真机 ↔ 改后真机，三份逐脚对账。"""
    from eco_sentinel.io import load_design
    d = Path(folder)
    meta = json.loads((d / "evidence.json").read_text(encoding="utf-8"))
    design = load_design(ROOT / meta["design"])
    want = {f"{p['ref']}.{p['pin']}" for n in design.nets for p in n.pins}
    failed = 0
    for run in meta["runs"]:
        for name, digest in run["sha256"].items():
            if hashlib.sha256(gzip.decompress((d / name).read_bytes())).hexdigest() != digest:
                print(f"{run['name']}：{name} 与登记的哈希不符"); failed += 1
        before, after = read_export(d / run["before"]), read_export(d / run["after"])
        snap, rec = live_binding_diff(design, before), reconcile_exports(before, after, meta["replacements"])
        print(f"{run['name']}（{meta['where']}）")
        print(f"  设计快照 ↔ 改前真机  {len(design.components)} 件、{len(want)} 个接了网络的脚，差异 {len(snap)} 处")
        print(f"  改前 ↔ 改后重开      器件 {rec['count'][0]} → {rec['count'][1]}，引脚 {rec['pins'][0]} → {rec['pins'][1]}，"
              f"接线变化 {rec['pins_rewired']} 处，料号变化 {' '.join(rec['changed']) or '无'}")
        print(f"  嘉立创EDA 自带 DRC   {rec['drc'][0]} → {rec['drc'][1]}  改前那几项：{'；'.join(rec['drc_before']) or '无'}")
        for p in snap[:5] + rec["problems"][:5]:
            print(f"  ✗ {p}")
        failed += bool(snap) + (not rec["ok"])
    print("复算通过：除换料清单外零差异" if not failed else "复算不通过")
    return 1 if failed else 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print("用法: python3 tools/eda_gate.py <证据目录>")
        sys.exit(2)
    sys.exit(main(sys.argv[1]))

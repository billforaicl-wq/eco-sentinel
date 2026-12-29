#!/usr/bin/env python3
"""用自己的板子：嘉立创EDA 工程 → 设计快照 + 约束与旧结论账本。

  不开 EDA，直接读工程文件（只读，不改工程；工程要存成 .eprj3 文件夹格式）：
    python3 tools/import_board.py --epcb2 我的板子/pcb/PCB1.epcb2 --out boards/mine --by 张工
  要落板的，从 EDA 现场导出一次（只读），和落板前核对用的是同一份数据：
    python3 tools/import_board.py --project ~/my-board/board.eprj3 --out boards/mine --by 张工
  然后就能问：
    python3 tools/demo_live.py --live --design boards/mine/design.json --say "把R3从4.7kΩ换成2.2kΩ"

器件和接线照抄工程。阻值、容值、稳压输出电压取 EDA 库属性，库里没写就空着，不猜。
哪些锁死、哪些结论以前验证过，只有你知道：工具按网表起草一份、逐条写明依据，
你点了头的才写进账本，没选的一条都不写。
"""
from __future__ import annotations

import argparse
import collections
import json
import re
import shutil
import subprocess
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
import eda_apply
import eda_executor
import eda_gate
from build_real_case import parse_docs
from eco_sentinel.adapters import _parse_quantity
from eco_sentinel.constraints import validate_constraint_ledger
from eco_sentinel.graph import net_class
from eco_sentinel.model import Design
from eco_sentinel.term_view import plain


def params_of(ref: str, props: dict) -> dict:
    """只收库属性里明写的数值。"""
    value = str(props.get("Value") or "").strip()
    number = _parse_quantity(value)
    if re.match(r"R\d", ref) and number is not None and value.endswith("Ω"):
        return {"resistance_ohm": float(f"{number:.6g}")}
    if re.match(r"C\d", ref) and number and value.endswith("F"):
        if number < 1e-9:
            return {"capacitance_pf": float(f"{number * 1e12:.6g}")}
        return {"capacitance_nf": float(f"{number * 1e9:.6g}")}
    if props.get("Output Type") == "固定" and _parse_quantity(str(props.get("Output Voltage") or "")):
        return {"voltage_v": _parse_quantity(str(props["Output Voltage"]))}
    hold = re.fullmatch(r"([\d.]+)(m?)A", str(props.get("Hold Current") or ""))
    if hold:
        return {"hold_current_a": float(hold[1]) / (1000 if hold[2] else 1)}
    return {}


def _component(ref: str, part: str, props: dict, footprint: str) -> dict:
    return {"ref": ref, "part": part, "value": props.get("Value") or part, "footprint": footprint,
            "cost": 0.0, "params": params_of(ref, props)}


def from_export(export: dict) -> tuple[list, list]:
    """EDA 现场导出（落板执行器第一步的输出）→ (器件, 网络)。"""
    parts, comps, nets = eda_gate.part_of(export), [], collections.defaultdict(list)
    for c in eda_gate._netlist(export):
        props = c["props"]
        ref = props.get("Designator") or ""
        comps.append(_component(ref, parts.get(ref) or "", props, props.get("Footprint") or ""))
        for number, pin in (c.get("pinInfoMap") or {}).items():
            if pin.get("net"):
                nets[pin["net"]].append({"ref": ref, "pin": str(pin.get("number", number))})
    if not comps:
        raise ValueError("导出里没有网表，建不了图")
    return comps, [{"name": n, "pins": nets[n]} for n in sorted(nets)]


def from_epcb2(path: Path) -> tuple[list, list]:
    """工程文件 pcb/*.epcb2 → (器件, 网络)。库属性写在同一个文件的 DEVICE 段。没收进来的、对不上的，当场说出来。"""
    docs = parse_docs(path)
    library = {d["head"]["uuid"]: body.get("attributes") or {} for d in docs
               if d["head"].get("docType") == "DEVICE" for head, body in d["records"] if head.get("type") == "META"}
    pcb = next((d["records"] for d in docs if d["head"].get("docType") == "PCB"), None)
    if pcb is None:
        raise ValueError(f"{path} 里没有 PCB 文档段")
    attrs, comps, nets, ref_of = collections.defaultdict(dict), [], collections.defaultdict(list), {}
    for head, body in pcb:
        if head["type"] == "ATTR":
            attrs[body.get("parentId")][body.get("key")] = body.get("value")
    for head, body in pcb:
        if head["type"] == "COMPONENT":
            own = attrs[head["id"]]
            ref = ref_of[head["id"]] = own.get("Designator") or ""
            # 件上的属性盖过库属性；「={Value}」是引用写法，不是值
            props = {**library.get(own.get("Device"), {}),
                     **{k: v for k, v in own.items() if not str(v).startswith("={")}}
            device = json.loads((body.get("attrs") or {}).get("DeviceName") or "{}").get("name", "")
            comps.append(_component(ref, props.get("Manufacturer Part") or device, props, own.get("Footprint") or ""))
    loose, named = collections.Counter(), {json.loads(h["id"])[1] for h, _ in pcb if h["type"] == "NET"} - {""}
    for head, body in pcb:
        if head["type"] == "PAD_NET" and body.get("padNet"):
            _, comp_id, pad = json.loads(head["id"])[:3]
            pin = {"ref": ref_of.get(comp_id), "pin": str(pad)}
            if not pin["ref"]:
                loose[body["padNet"]] += 1
            elif pin not in nets[body["padNet"]]:
                nets[body["padNet"]].append(pin)
    if loose:
        print(f"注意：{sum(loose.values())} 个焊盘找不到所属器件，没收进来，在这些网上：{' '.join(sorted(loose)[:8])}")
    if empty := sorted(named - set(nets)):
        print(f"注意：文件里登记了 {len(named)} 个网络，其中 {len(empty)} 个没有接任何器件：{' '.join(empty[:8])}。"
              "要是它们本来有接，就是文件没拷完整，别用这份结果")
    return comps, [{"name": n, "pins": nets[n]} for n in sorted(nets)]


def volts_of(net: str) -> float | None:
    """网名里写着的电压：3V3、+3.3V、VCC_3V3、5V、1V25；没写就是 None。"""
    m = re.search(r"(?<!\d)(\d+)(?:V(\d+)|\.(\d+)V|V(?!\d))", net.upper())
    return float(f"{m[1]}.{m[2] or m[3] or 0}") if m else None


def show(value: float, param: str) -> str:
    if param == "resistance_ohm":
        return f"{value / 1000:g}kΩ" if value >= 1000 else f"{value:g}Ω"
    return f"{value:g}{'pF' if param == 'capacitance_pf' else 'nF'}"


def draft(comps: list, nets: list) -> list:
    """按网表起草账本：[(说明, 约束或 None, 旧结论或 None)]。只起草能写出检查式的，别的你自己加。"""
    by = {c["ref"]: c for c in comps}
    on = {n["name"]: sorted({p["ref"] for p in n["pins"]}) for n in nets}
    of = collections.defaultdict(list)
    for net, refs in on.items():
        for ref in refs:
            of[ref].append(net)

    def is_a(ref, prefixes):
        return re.match(rf"(?:{prefixes})\d", ref)

    def param(ref, key):
        return by[ref]["params"].get(key)

    items = []

    def ranged(cid, name, refs, key, low, high, on_nets, adjustable=False, basis=""):
        rule = {"type": "param_range", "ref": refs[0], "refs": refs, "param": key, "min": low, "max": high}
        text = f"{name}（{' '.join(refs)}，{show(low, key)} 到 {show(high, key)}{basis}）"
        con = {"id": f"C-{cid}", "level": "adjustable", "description": text, "rule": rule} if adjustable else None
        items.append((text, con, {"id": f"V-{cid}", "name": name, "check": rule,
                                  "depends_on": {"components": refs, "nets": on_nets}}))

    for ref in sorted(by):
        part, volts = by[ref]["part"], param(ref, "voltage_v")
        rail = next((n for n in of[ref] if volts and volts_of(n) == volts), None)
        if rail:
            rule = {"ref": ref, "param": "voltage_v", "value": volts, "tol": round(volts * 0.05, 4)}
            text, cid = f"{rail} 电源轨 {volts:g}V±5%（{ref} {part}）", f"PWR-{rail.strip('+')}"
            items.append((text, {"id": f"C-{cid}", "level": "locked", "description": text,
                                 "rule": {"type": "param_equals", **rule}},
                          {"id": f"V-{cid}", "name": f"{rail} 电源轨稳压（{ref} {part}）",
                           "check": {"type": "rail_voltage", **rule},
                           "depends_on": {"components": [ref] + [r for r in on[rail] if is_a(r, "C")], "nets": [rail]}}))
        for prefixes, cid, what in (("J|CN|USB|P|CON", "IF", "连接器"), ("F", "FUSE", "保险丝")):
            if is_a(ref, prefixes):
                text = f"{ref} {what}型号不许换（{part}）"
                items.append((text, {"id": f"C-{cid}-{ref}", "level": "locked", "description": text,
                                     "rule": {"type": "part_locked", "ref": ref, "part": part}}, None))
        if is_a(ref, "U|IC") and not volts and of[ref]:
            by[ref]["params"].setdefault("pin_compatible", True)
            items.append((f"{ref} 各信号脚接法（{part}，换料须同引脚）", None,
                          {"id": f"V-{ref}", "name": f"{ref} 接口与引脚（{part}）",
                           "check": {"type": "pin_compatible", "ref": ref},
                           "depends_on": {"components": [ref], "nets": [n for n in of[ref] if net_class(n) == "signal"]}}))

    pulls = collections.defaultdict(list)  # {(用途, 拉到哪条网): [(电阻, 信号网)]}
    for ref in sorted(by):
        if is_a(ref, "R") and len(of[ref]) == 2 and param(ref, "resistance_ohm"):
            for signal, other in (of[ref], of[ref][::-1]):
                i2c = re.search(r"(?:SDA|SCL)_?(\w*)$", signal, re.I)
                if i2c and volts_of(other):
                    pulls["I2C" + i2c[1], other].append((ref, signal))
                elif re.search(r"CC[12]$", signal, re.I) and net_class(other) == "ground":
                    pulls["USB-CC", other].append((ref, signal))
                elif re.search(r"BOOT|STRAP", signal, re.I) and net_class(other) in ("power", "ground"):
                    pulls["BOOT", other].append((ref, signal))
    for (use, other), found in sorted(pulls.items()):
        refs, signals = [r for r, _ in found], sorted({s for _, s in found})
        cid, names = f"{use}-{other.strip('+')}", "/".join(signals)
        if use.startswith("I2C"):
            top = round(volts_of(other) * 1.1, 3)
            ranged(cid, f"{names} 上拉到 {other}", refs, "resistance_ohm", round((top - 0.4) / 0.003), 10000, signals,
                   adjustable=True, basis=f"；下限按 ({top:g}V−0.4V)/3mA")
        else:
            now = param(refs[0], "resistance_ohm")
            ranged(cid, f"{names} {'下拉' if net_class(other) == 'ground' else '上拉'} {show(now, 'resistance_ohm')}",
                   refs, "resistance_ohm", round(now * 0.9), round(now * 1.1), signals)

    for ref in sorted(r for r in by if is_a(r, "Y|X")):
        osc = sorted(n for n in of[ref] if net_class(n) != "ground")
        caps = sorted({r for n in osc for r in on[n] if param(r, "capacitance_pf")})
        if caps:
            now = param(caps[0], "capacitance_pf")
            ranged(f"OSC-{ref}", f"{ref} 晶振负载电容", caps, "capacitance_pf", now * 0.75, now * 1.25, osc, adjustable=True)
    for net in sorted(on):
        caps = [r for r in on[net] if param(r, "capacitance_nf") == 100 and any(net_class(n) == "ground" for n in of[r])]
        if net_class(net) == "power" and caps:
            ranged(f"DECOUPLE-{net.strip('+')}", f"{net} 去耦电容 100nF", caps, "capacitance_nf", 47, 1000, [net])
    return items


def pick(text: str, total: int) -> list:
    """「1 3 5-8」→ 下标；all 全要；回车或 0 都不要。"""
    text = text.strip()
    if text == "all":
        return list(range(total))
    chosen = set()
    for token in re.split(r"[\s,，、]+", "" if text == "0" else text):
        m = re.fullmatch(r"(\d+)(?:-(\d+))?", token)
        if token and not (m and 1 <= int(m[1]) <= int(m[2] or m[1]) <= total):
            raise ValueError(f"没看懂「{token}」，请写 1 到 {total} 的编号，例如：1 3 5-8")
        if token:
            chosen |= set(range(int(m[1]) - 1, int(m[2] or m[1])))
    return sorted(chosen)


def build(comps: list, nets: list, keep: list, by: str, name: str) -> dict:
    today = date.today().isoformat()
    signed = [(c, v, f"按网表起草，{by} {today} 确认：{text}") for text, c, v in keep]
    return {"approvers": [by], "name": name, "version": today, "components": comps, "nets": nets,
            "constraints": [{**c, "evidence": why} for c, _, why in signed if c],
            "verifications": [{**v, "status": "pass", "evidence": why} for _, v, why in signed if v]}


def live_export(cli: str, project: Path, out: Path) -> dict:
    """开 EDA 只读导出一次，然后关掉。"""
    plan = eda_apply.ApplyPlan(str(project), {})
    js = next(s["js"] for s in eda_apply.build_js_steps(plan) if s["step"] == "baseline_export")
    out.mkdir(parents=True, exist_ok=True)
    (out / "export.js").write_text(js, encoding="utf-8")
    cli = shutil.which(cli) or cli
    session = eda_executor.open_project(cli, project, out, "open")
    try:
        return eda_executor.call_cli(
            cli, ["invoke", "--session", session, "--code-file", str(out / "export.js")], out / "export.log")
    finally:
        eda_executor.call_cli(cli, ["session", "close", "--session", session, "--destroy"], out / "close.log")


def main() -> int:
    ap = argparse.ArgumentParser(description="自己的嘉立创EDA 板子 → 设计快照 + 账本")
    source = ap.add_mutually_exclusive_group(required=True)
    source.add_argument("--epcb2", metavar="FILE", help="工程文件夹里的 pcb/*.epcb2，不用开 EDA")
    source.add_argument("--project", metavar="FILE", help=".eprj3 副本，开 EDA 只读导出一次")
    source.add_argument("--export", metavar="FILE", help="已有的现场导出（baseline_export.log）")
    ap.add_argument("--out", required=True, metavar="DIR")
    ap.add_argument("--by", required=True, metavar="姓名", help="谁确认的，写进每条账本")
    ap.add_argument("--accept", metavar="编号", help="不现场问，直接给编号：all 或 1 3 5-8")
    ap.add_argument("--lceda-pro", default="lceda-pro")
    a = ap.parse_args()
    a.by = a.by.strip()
    if not a.by or plain(a.by) != a.by:
        ap.error("--by 写清楚是谁确认的，一行字：账本每一条都记在这个人名下")
    out, path = Path(a.out), Path(a.epcb2 or a.project or a.export).expanduser()
    try:
        if a.epcb2 and path.suffix != ".epcb2":
            raise ValueError(f"{path.name} 不是 .epcb2：工程先存成 .eprj3 文件夹格式，再指到里面 pcb 目录下的 .epcb2 文件")
        if a.epcb2:
            comps, nets = from_epcb2(path)
        else:
            comps, nets = from_export(eda_gate.read_export(path) if a.export else live_export(a.lceda_pro, path, out))
        bad = [ref or "（空）" for ref, n in collections.Counter(c["ref"] for c in comps).items() if n > 1 or not ref]
        if bad:
            raise ValueError(f"位号为空或重复：{' '.join(bad[:8])}，请先在 EDA 里改好")
        items = draft(comps, nets)
        print(f"读到 {len(comps)} 个器件、{len(nets)} 个网络。")
        blank = [c["ref"] for c in comps if re.match(r"[RC]\d", c["ref"]) and not c["params"]]
        if blank:
            print(f"{len(blank)} 颗电阻电容在库里没写数值，问到它们会停手：{' '.join(blank[:10])}")
        print(f"下面 {len(items)} 条是按网表起草的。只留你以前真验证过、现在仍然成立的：")
        for i, (text, con, _) in enumerate(items, 1):
            print(f"  {i:>2}  {'锁定' if con and con['level'] == 'locked' else '    '}  {text}")
        answer = a.accept if a.accept is not None else input("要哪几条（例 1 3 5-8；全要写 all；回车=都不要）：")
        design = build(comps, nets, [items[i] for i in pick(answer, len(items))], a.by, path.stem.split(".")[0])
        errors = validate_constraint_ledger(Design.from_dict(design))
        if errors:
            raise ValueError("；".join(errors[:3]))
    except EOFError:
        print("没有生成设计快照：没有收到选择。请在终端里运行，或加 --accept", file=sys.stderr)
        return 1
    except (KeyError, TypeError, AttributeError, IndexError) as e:
        print(f"没有生成设计快照：{path.name} 里有的内容不是预期的格式（{type(e).__name__}：{e}）", file=sys.stderr)
        return 1
    except (ValueError, OSError, subprocess.TimeoutExpired, eda_executor.StepFailed) as e:
        print(f"没有生成设计快照：{e}", file=sys.stderr)
        return 1
    out.mkdir(parents=True, exist_ok=True)
    (out / "design.json").write_text(json.dumps(design, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"已写出 {out / 'design.json'}：约束 {len(design['constraints'])} 条、旧结论 {len(design['verifications'])} 条，"
          f"都记在 {a.by} 名下")
    return 0


if __name__ == "__main__":
    sys.exit(main())

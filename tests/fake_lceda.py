#!/usr/bin/env python3
"""lceda-pro 的最小桩，只供测试执行器的停手与对账逻辑，不执行步骤里的 JS。

板子初始数据取自 docs/evidence/b0b1 里 2026-12-22 Mac 真机导出的 295 件；那次没导
网表，这里按设计快照拼一份（12-28 真机网表与快照逐脚一致，见 acceptance-20261228）。
FAKE_BOARD 指向另一份导出时，桩里装的就是那块板。
故障由环境变量 FAKE_FAULT 注入。真机行为以 Mac 实跑为准。
"""
import copy, hashlib, json, os, pathlib, sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.stdout.reconfigure(encoding="utf-8")  # 真的 lceda-pro 输出 UTF-8，Windows 上也一样
state, fault, a = pathlib.Path(os.environ["FAKE_STATE"]), os.environ.get("FAKE_FAULT", ""), sys.argv[1:]


def rewire(board, ref, pin, net):
    n = json.loads(board["netlist"])
    n["components"][ref]["pinInfoMap"][pin]["net"] = net
    board["netlist"] = json.dumps(n, ensure_ascii=False)


def fresh():
    if os.environ.get("FAKE_BOARD"):
        return json.loads(pathlib.Path(os.environ["FAKE_BOARD"]).read_text(encoding="utf-8"))["value"]
    d = json.loads((ROOT / "docs/evidence/b0b1/eda-b0-run1.json").read_text(encoding="utf-8"))
    b = next(s for s in d["value"]["steps"] if s["name"] == "baseline")["value"]
    parts = {ref: {"props": {"Designator": ref, "Manufacturer Part": c.get("mpn")}, "pinInfoMap": {}}
             for ref, c in b["map"].items()}
    for net in json.loads((ROOT / "tests/cases/case6_real_rev3_reverify/design.json").read_text(encoding="utf-8"))["nets"]:
        for p in net["pins"]:
            parts[p["ref"]]["pinInfoMap"][p["pin"]] = {"number": p["pin"], "net": net["name"]}
    board = {"comps": b["map"], "nets": b["nets"], "drc": {"state": "failed", "total": 1, "violations": []},
             "netlist": json.dumps({"components": parts}, ensure_ascii=False)}
    if fault == "rewired_before":
        rewire(board, "R3", "1", "GND")
    if fault == "no_netlist":
        board["netlist"] = ""
    return board


st = json.loads(state.read_text(encoding="utf-8")) if state.exists() else {"live": fresh(), "disk": fresh()}


def reply(value, ok=True, code=0):
    state.write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({"ok": ok, "value": value}, ensure_ascii=False)); sys.exit(code)


def write_file(parts):
    """存盘：换过料的件在工程文件里换成新料号，其余一个字不动。"""
    pcb = next((pathlib.Path(st["path"]).parent / "pcb").glob("*.epcb2"))
    text = pcb.read_text(encoding="utf-8").rstrip("\n") + "\n"  # 真的工程文件末尾没有换行
    for ref, part in parts.items():
        text += (f'{{"type":"ATTR","id":"{ref}-d"}}||{{"parentId":"{ref}","key":"Designator","value":"{ref}"}}|\n'
                 f'{{"type":"COMPONENT","id":"{ref}"}}||{{"attrs":{{"DeviceName":"{part}"}}}}|\n')
    if fault == "copper":
        text = text.replace('"endX":10', '"endX":99')
    pcb.write_text(text, encoding="utf-8")


if a[0] == "open":
    st["live"] = copy.deepcopy(st["disk"]); st["path"] = a[2]
    if st["live"]["netlist"]:  # 真机的导出里，每份副本有自己的工程编号
        st["live"]["netlist"] = json.dumps({**json.loads(st["live"]["netlist"]), "projectId": hashlib.sha256(a[2].encode()).hexdigest()}, ensure_ascii=False)
    reply({"sessionId": "S1", "path": a[2]})
if a[:2] == ["session", "list"]:
    reply([{"sessionId": "S1", "status": "alive", "path": os.environ.get("FAKE_OPENED") or None}])
if a[:2] == ["session", "close"]:
    reply({"status": "closed"})
step = pathlib.Path(a[a.index("--code-file") + 1]).stem
if fault == f"text:{step}":
    print("Error: session not found"); sys.exit(0)
if fault == f"false:{step}":
    reply(False)
live, plan = st["live"], json.loads((pathlib.Path(a[a.index("--code-file") + 1]).parent / "plan.json").read_text(encoding="utf-8"))
if step in ("baseline_export", "reopen_verify_export"):
    reply(live)
if step == "backup_pcb_only":
    reply({"backup": {"U6": live["comps"]["U6"]}})
if step == "import_changes":
    for ref, part in plan["replacements"].items():
        live["comps"][ref]["mpn"] = part
    if fault == "rewired":
        rewire(live, "R3", "1", "GND")
    if fault == "collateral":
        live["comps"]["R5"]["mpn"] = "0402WGF2201TCE"
    if fault == "lost_u6":
        del live["comps"]["U6"]
    live["drc"] = {"state": "passed", "total": 0, "violations": []}
if step == "save" and fault not in ("not_saved", "wrote_elsewhere"):
    write_file(plan["replacements"] or {"U6": "二维码"})
if step == "save" and fault != "not_saved":
    st["disk"] = copy.deepcopy(live)
reply(True)

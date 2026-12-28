#!/usr/bin/env python3
"""lceda-pro 的最小桩，只供测试执行器的停手与对账逻辑，不执行步骤里的 JS。

板子初始数据取自 docs/evidence/b0b1 里 2026-12-22 Mac 真机导出的 295 件。
故障由环境变量 FAKE_FAULT 注入。真机行为以 Mac 实跑为准。
"""
import copy, json, os, pathlib, sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
state, fault, a = pathlib.Path(os.environ["FAKE_STATE"]), os.environ.get("FAKE_FAULT", ""), sys.argv[1:]


def fresh():
    d = json.loads((ROOT / "docs/evidence/b0b1/eda-b0-run1.json").read_text(encoding="utf-8"))
    b = next(s for s in d["value"]["steps"] if s["name"] == "baseline")["value"]
    return {"comps": b["map"], "nets": b["nets"], "drc": {"state": "failed", "total": 1, "violations": []}}


st = json.loads(state.read_text(encoding="utf-8")) if state.exists() else {"live": fresh(), "disk": fresh()}


def reply(value, ok=True, code=0):
    state.write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({"ok": ok, "value": value}, ensure_ascii=False)); sys.exit(code)


if a[0] == "open":
    st["live"] = copy.deepcopy(st["disk"]); reply({"sessionId": "S1", "path": a[2]})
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
    if fault == "collateral":
        live["comps"]["R5"]["mpn"] = "0402WGF2201TCE"
    if fault == "lost_u6":
        del live["comps"]["U6"]
    live["drc"] = {"state": "passed", "total": 0, "violations": []}
if step == "save" and fault != "not_saved":
    st["disk"] = copy.deepcopy(live)
reply(True)

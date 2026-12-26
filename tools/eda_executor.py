#!/usr/bin/env python3
"""落板执行器（终审P0-2）：一条命令从READY回执跑到重开对账。

用法（Mac，嘉立创EDA专业版已开副本工程）：
  python3 tools/eda_executor.py --project ~/lceda-record/prompt-badge-4layer.eprj3 \
    --receipt receipt.json --change change.json --design tests/cases/case6_real_rev3_reverify/design.json \
    --session <SID> --b1 --out docs/evidence/apply-YYYYMMDD
  --dry-run 只生成步骤JS与计划，不调用EDA（云端可验）。
闸门：回执READY+哈希+设计快照绑定+工程文件哈希；任一步失败立即停；
对账只变目标器件才出 apply_receipt.json（eda_applied=true，fab_gate恒HOLD）。
"""
from __future__ import annotations
import argparse, hashlib, json, pathlib, subprocess, sys
from dataclasses import asdict
ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "tools"))
import eda_apply
from eco_sentinel.io import load_design
from eco_sentinel.receipt import _canonical_hash

def sha256_file(p): return hashlib.sha256(pathlib.Path(p).read_bytes()).hexdigest()

def main():
    ap = argparse.ArgumentParser(description="READY回执→EDA副本落板→重开对账")
    ap.add_argument("--project", required=True); ap.add_argument("--receipt", required=True)
    ap.add_argument("--change", required=True); ap.add_argument("--design", required=True)
    ap.add_argument("--session", default=""); ap.add_argument("--project-id", default="")
    ap.add_argument("--lceda-pro", default="lceda-pro"); ap.add_argument("--b1", action="store_true",
                    help="B1基线（U6已补进原理图，不再add）")
    ap.add_argument("--dry-run", action="store_true"); ap.add_argument("--out", default="apply-evidence")
    a = ap.parse_args()
    proj = pathlib.Path(a.project).expanduser()
    if not a.dry_run and not proj.exists():
        print(f"工程副本不存在: {proj}"); return 2
    receipt = json.loads(pathlib.Path(a.receipt).read_text(encoding="utf-8"))
    order = json.loads(pathlib.Path(a.change).read_text(encoding="utf-8"))
    design_hash = _canonical_hash(asdict(load_design(a.design)))
    try:
        plan = eda_apply.plan_from_receipt(str(proj), receipt, order,
            expected_design_snapshot_hash=design_hash,
            project_file_hash=sha256_file(proj) if proj.exists() else None)
    except ValueError as e:
        print("落板闸门拒绝:", e); return 1
    out = pathlib.Path(a.out); out.mkdir(parents=True, exist_ok=True)
    steps = eda_apply.build_js_steps(plan, project_id=a.project_id,
                                     schematic_has_pcb_only=a.b1)
    (out / "plan.json").write_text(json.dumps(
        {"project": str(proj), "project_sha256_before": sha256_file(proj) if proj.exists() else "",
         "design_snapshot_hash": design_hash, "replacements": plan.replacements,
         "b1": a.b1, "steps": [s["step"] for s in steps]},
        ensure_ascii=False, indent=2), encoding="utf-8")
    for s in steps:
        (out / f"{s['step']}.js").write_text(s["js"], encoding="utf-8")
    if a.dry_run:
        print(f"DRY-RUN 计划就绪: {plan.replacements} 步骤 {[s['step'] for s in steps]} -> {out}")
        return 0
    if not a.session:
        print("缺 --session（lceda-pro 会话ID），停手"); return 2
    results = {}
    backup = {}
    idx = 0
    while idx < len(steps):
        s = steps[idx]; idx += 1
        if s["step"] == "reopen_verify_export":
            print("请关会话重开副本后按 reopen_verify_export.js 复导出，再跑对账（见证据目录）")
            break
        proc = subprocess.run([a.lceda_pro, "invoke", "--session", a.session,
                               "--code-file", str(out / f"{s['step']}.js")],
                              capture_output=True, text=True, timeout=300)
        (out / f"{s['step']}.log").write_text(proc.stdout + proc.stderr, encoding="utf-8")
        payload = None
        try:
            payload = json.loads(proc.stdout)
        except Exception:
            pass
        inner = payload.get("value", payload) if isinstance(payload, dict) else None
        js_failed = (isinstance(payload, dict) and payload.get("ok") is False) or \
            (isinstance(inner, dict) and inner.get("ok") is False)
        if proc.returncode != 0 or js_failed:
            print(f"步骤 {s['step']} 失败 exit={proc.returncode} ok_false={js_failed}，立即停，日志 {out}")
            return 1
        results[s["step"]] = proc.stdout[-2000:]
        print(f"步骤 {s['step']} ok")
        if s["step"] == "backup_pcb_only":
            # 备份真正串回：解析实际返回，喂给 sch_add/modify 两步重生成 JS
            backup = (inner or {}).get("backup") or {}
            missing = [d for d in plan.pcb_only_designators if d not in backup]
            if missing:
                print(f"备份缺 {missing}，停手不猜（日志 {out}）"); return 1
            (out / "backup.json").write_text(json.dumps(backup, ensure_ascii=False, indent=2),
                                             encoding="utf-8")
            steps = eda_apply.build_js_steps(plan, project_id=a.project_id,
                                             backup=backup,
                                             schematic_has_pcb_only=a.b1)
            for s2 in steps:
                (out / f"{s2['step']}.js").write_text(s2["js"], encoding="utf-8")
            idx = [x["step"] for x in steps].index("backup_pcb_only") + 1
            print(f"备份已串回 {sorted(backup)}，后续步骤 JS 已按备份重生成")
    apply_receipt = {"eda_applied": False, "fab_gate": "HOLD",
        "note": "重开对账通过后由 reconcile 写 eda_applied=true；本文件为执行日志索引",
        "project_sha256_after": sha256_file(proj), "steps_ok": list(results)}
    (out / "apply_receipt.json").write_text(json.dumps(apply_receipt, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"执行完成，证据 {out}；重开对账后确认 eda_applied")
    return 0

if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""落板执行器：READY 回执 → 人工确认 → EDA 副本换料 → 关掉重开 → 对账。

用法（Mac，嘉立创EDA专业版）：
  python3 tools/eda_executor.py --project ~/lceda-record/prompt-badge-4layer.eprj3 \\
    --receipt out/receipt.json --change out/change.json \\
    --design tests/cases/case6_real_rev3_reverify/design.json --out out/apply
  receipt.json / change.json 由 tools/demo_live.py --emit out 生成。

  --session <SID>   接管已打开的会话（打开的必须就是 --project 这一份）；不给就自己打开工程
  --b1              底板原理图里已经有 U6（见 --prep-base），不再补 U6
  --prep-base       只补 U6、不换料，用来做录制底板；不算落板
  --dry-run         只过闸门并生成步骤 JS，不调用 EDA（云端可验）
  --no-reopen       落板后不自动关掉重开（手动重开时用 --reconcile 收尾）
  --reconcile DIR   只收尾：闸门重过一遍，每一步的日志要和落板当时记下的一样，再对账
  --confirm 确认语  不在终端里现场输入；落板回执会写明是命令行代填的

任何一步没有明确返回成功就停。只有重开后逐件逐脚对账通过、整份 PCB 文件里清单外
的记录一条没变，apply_receipt.json 才写 eda_applied=true；fab_gate 恒 HOLD，落板对账
通过不等于可以投板。同一个 --out 再跑一次，上次的日志挪进 old-N/，不会混着用。落板
回执记下全部日志的 SHA-256，但没有签名：防误操作，不防有权限的人伪造整套日志。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import pathlib
import shutil
import subprocess
import sys
import time
import uuid
from dataclasses import asdict

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
import eda_apply
import eda_gate
from eco_sentinel.io import load_design
from eco_sentinel.model import Design
from eco_sentinel.receipt import _canonical_hash

LABELS = {"baseline_export": "导出落板前的器件表、网络、DRC", "backup_pcb_only": "备份二维码件的位置",
          "replace_parts": "原理图换料", "sch_add_pcb_only": "原理图补上二维码件",
          "import_changes": "变更导入 PCB", "modify_restore_pose": "二维码件放回原位",
          "save": "保存工程", "reopen_verify_export": "重开后再导出一遍"}


class StepFailed(RuntimeError):
    pass


def ok_value(text: str, where: str):
    """一段 CLI 输出里取成功返回值。只认 {"ok": true, ...}，其余都算失败。"""
    try:
        reply = json.loads(text)
    except ValueError:
        try:
            reply = json.loads(text.strip().splitlines()[-1])
        except (ValueError, IndexError):
            reply = None
    if not isinstance(reply, dict) or reply.get("ok") is not True:
        raise StepFailed(f"{where}，返回 {text.strip()[:160]!r}")
    value = reply.get("value")
    if value is False or (isinstance(value, dict) and value.get("ok") is False):
        raise StepFailed(f"返回值表示失败：{value!r}")
    return value


def call_cli(cli: str, args: list, log: pathlib.Path, timeout: int = 300):
    """调一次 CLI。退出码非 0、非 JSON、ok 不为 true 都算失败。"""
    proc = subprocess.run([cli, *args], capture_output=True, text=True, encoding="utf-8", timeout=timeout)
    log.write_text(proc.stdout + proc.stderr, encoding="utf-8")
    if proc.returncode != 0:
        raise StepFailed(f"exit={proc.returncode}，返回 {(proc.stdout + proc.stderr).strip()[:160]!r}")
    return ok_value(proc.stdout, "exit=0")


def open_project(cli: str, project: pathlib.Path, out: pathlib.Path, name: str) -> str:
    value = call_cli(cli, ["open", "--path", str(project), "--headless", "false"], out / f"{name}.log")
    sid = (value or {}).get("sessionId") if isinstance(value, dict) else None
    if not sid:
        raise StepFailed(f"打开工程没有返回 sessionId：{value!r}")
    return sid


def write_apply_receipt(out: pathlib.Path, plan: dict, rec: dict | None, extra: dict) -> dict:
    logs = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(out.glob("*.log"))}
    body = {"eda_applied": bool(rec and rec["ok"] and plan["replacements"]), "fab_gate": "HOLD",
            "note": "落板对账通过不等于可以投板，投板闸门恒 HOLD" if plan["replacements"] else "只补了二维码件，没有换料，不算落板",
            "run_id": plan.get("run_id"),
            "source_receipt_hash": plan.get("receipt_hash"), "model_source": plan.get("model_source"),
            "confirmation": plan.get("confirmation"), "confirmation_source": plan.get("confirmation_source"),
            "ledger": plan.get("ledger"), "replacements": plan["replacements"], "reconcile": rec,
            "log_sha256": logs, **extra}
    body["hash"] = _canonical_hash(body)
    (out / "apply_receipt.json").write_text(json.dumps(body, ensure_ascii=False, indent=2), encoding="utf-8")
    return body


def print_reconcile(rec: dict, body: dict) -> None:
    print("对账（落板前 → 重开后）")
    print(f"  器件  {rec['count'][0]} → {rec['count'][1]}")
    print(f"  引脚  {rec['pins'][0]} → {rec['pins'][1]}，接线变化 {rec['pins_rewired']} 处")
    print(f"  网络  {rec['nets'][0]} → {rec['nets'][1]}")
    print(f"  改动  {' '.join(rec['changed']) or '无'}")
    eda_gate.print_file_diff(rec["pcb_file"])
    print(f"  DRC   {rec['drc'][0]} → {rec['drc'][1]}（嘉立创EDA 自带检查）")
    for p in rec["problems"]:
        print(f"  ✗ {p}")
    print(f"落板回执  {'通过' if rec['ok'] else '不通过'}  哈希 {body['hash'][:12]}  投板闸门 HOLD")


def finish(out: pathlib.Path, pcb_only: list, extra: dict) -> int:
    plan = json.loads((out / "plan.json").read_text(encoding="utf-8"))
    project, before = pathlib.Path(plan["project_path"]), plan["project_tree_sha256_before"]
    rec = eda_gate.reconcile_exports(eda_gate.read_export(out / "baseline_export.log"),
                                     eda_gate.read_export(out / "reopen_verify_export.log"), plan["replacements"], pcb_only)
    try:
        rec["pcb_file"] = eda_gate.pcb_file_diff(eda_gate.pcb_records(out / "before"), eda_gate.pcb_records(project),
                                                 {*plan["replacements"], *pcb_only})
    except ValueError as e:
        rec["pcb_file"] = {"ok": False, "compared": False, "problems": [f"整份 PCB 文件没法比：{e}"], "note": str(e)}
    after = eda_gate.project_tree_hash(project)
    rec["problems"] += rec["pcb_file"]["problems"]
    if after == before:
        rec["problems"].append("工程文件一个字都没变，改动没有写进 --project 这份副本")
    rec["ok"] = not rec["problems"]
    body = write_apply_receipt(out, plan, rec, {**extra, "project_tree_sha256_before": before,
                                                "project_tree_sha256_after": after})
    print_reconcile(rec, body)
    return 0 if rec["ok"] else 1


def reconcile_by_hand(out: pathlib.Path) -> int:
    """手动重开后的收尾：回执、确认语、现场绑定重核一遍，日志要和落板当时记下的一样。"""
    try:
        plan, used, prior = (json.loads((out / f"{n}.json").read_text(encoding="utf-8"))
                             for n in ("plan", "gate_inputs", "apply_receipt"))
        steps = plan.get("steps") or []
        if "replace_parts" not in steps or not plan.get("run_id") or plan["run_id"] != prior.get("run_id"):
            raise StepFailed("plan.json 不是执行器真正落板时写下的换料计划")
        design = Design.from_dict(used["design"])
        again = eda_apply.plan_from_receipt(plan["project_path"], used["receipt"], used["change"], design=design,
                                            expected_design_snapshot_hash=_canonical_hash(asdict(design)))
        eda_gate.check_confirmation(used["receipt"], used["change"], plan.get("confirmation"))
        if again.replacements != plan["replacements"]:
            raise StepFailed("plan.json 里的换料清单和回执对不上")
        for name in steps:
            log = out / f"{name}.log"
            if not log.exists():
                raise StepFailed(f"缺 {name}.log（{LABELS[name]}）")
            ok_value(log.read_text(encoding="utf-8"), f"{name}.log")
            if name != "reopen_verify_export" and hashlib.sha256(log.read_bytes()).hexdigest() != prior["log_sha256"].get(log.name):
                raise StepFailed(f"{name}.log 和落板当时记下的不一样")
        diffs = eda_gate.live_binding_diff(design, eda_gate.read_export(out / "baseline_export.log"), again.pcb_only_designators)
        if diffs:
            raise StepFailed(f"落板前的导出和回执依据的设计对不上：{diffs[0]}")
    except (StepFailed, OSError, ValueError, KeyError, TypeError) as e:
        print(f"不出对账结论：{'缺文件 ' + pathlib.Path(e.filename).name if isinstance(e, FileNotFoundError) and e.filename else e}")
        return 1
    return finish(out, again.pcb_only_designators,
                  {"steps_ok": steps, "collected_by": "手动重开，最后一次导出由人保存"})


def set_aside(out: pathlib.Path) -> None:
    """同一个目录再跑一次：上次留下的东西挪进 old-N/，不删，也不和这次的混着用。"""
    ours = {f"{n}.{x}" for n in (*LABELS, "open", "close", "reopen", "session") for x in ("log", "js")}
    old = [p for p in out.iterdir() if p.name in ours | {
        "plan.json", "gate_inputs.json", "backup.json", "apply_receipt.json", "before"}]
    if old:
        n = 1 + max([int(p.name[4:]) for p in out.glob("old-*") if p.name[4:].isdigit()], default=0)
        (out / f"old-{n}").mkdir()
        for p in old:
            p.rename(out / f"old-{n}" / p.name)
        print(f"{out} 里有上次的记录，已经挪进 old-{n}/")


def main() -> int:
    ap = argparse.ArgumentParser(description="READY 回执 → EDA 副本落板 → 重开对账")
    ap.add_argument("--project"); ap.add_argument("--receipt"); ap.add_argument("--change")
    ap.add_argument("--design"); ap.add_argument("--session", default="")
    ap.add_argument("--lceda-pro", default="lceda-pro")
    ap.add_argument("--b1", action="store_true"); ap.add_argument("--prep-base", action="store_true")
    ap.add_argument("--dry-run", action="store_true"); ap.add_argument("--no-reopen", action="store_true")
    ap.add_argument("--confirm", help="人工确认语；不给则在终端里现场输入")
    ap.add_argument("--reconcile", metavar="DIR"); ap.add_argument("--out", default="apply-evidence")
    a = ap.parse_args()
    if a.reconcile:
        return reconcile_by_hand(pathlib.Path(a.reconcile).expanduser())
    if not a.project or not a.design or (not a.prep_base and not (a.receipt and a.change)):
        ap.error("需要 --project 和 --design；换料还需要 --receipt 和 --change")
    proj, design = pathlib.Path(a.project).expanduser().absolute(), load_design(a.design)
    out = pathlib.Path(a.out).expanduser().absolute()
    a.lceda_pro = shutil.which(a.lceda_pro) or a.lceda_pro  # Windows 上是 .cmd/.exe，要先找到全路径
    confirmation, source, note, receipt, order = None, None, None, {}, {}
    try:
        if not proj.exists():
            raise ValueError(f"工程副本不存在: {proj}")
        if proj.parent.resolve() in (out.resolve(), *out.resolve().parents):
            raise ValueError("--out 不能放在工程目录里面，会把日志混进工程")
        tree_before, sheet = eda_gate.project_tree_hash(proj), eda_apply.only_sheet(proj)
        if a.prep_base:
            errs = eda_apply.validate_english_path(str(proj))
            if errs:
                raise ValueError("；".join(errs))
            plan = eda_apply.ApplyPlan(str(proj), {}, eda_apply.pcb_only_of(design))
        else:
            receipt = json.loads(pathlib.Path(a.receipt).read_text(encoding="utf-8"))
            order = json.loads(pathlib.Path(a.change).read_text(encoding="utf-8"))
            plan = eda_apply.plan_from_receipt(
                str(proj), receipt, order, design=design,
                expected_design_snapshot_hash=_canonical_hash(asdict(design)))
            note, edits = eda_gate.ledger_edits(a.design)
            if edits:
                raise ValueError(f"账本和版本库里上次提交的不一样：{'、'.join(edits[:5])}。先提交、留下是谁改的，再落板")
            print(eda_gate.confirm_table(receipt, order, design, proj, note))
            answer = a.confirm
            if answer is None and sys.stdin.isatty():
                answer = input("> ")
            confirmation = eda_gate.check_confirmation(receipt, order, answer)
            source = "从终端输入（程序分不出是人敲的还是脚本敲的）" if a.confirm is None else "命令行参数 --confirm（不能证明有人看过上面这张表）"
            print(f"确认语来源  {source}")
    except (ValueError, OSError) as e:
        print("落板闸门拒绝:", e)
        return 1
    plan.sheet = sheet
    out.mkdir(parents=True, exist_ok=True); set_aside(out)

    def build(backup=None):
        steps = eda_apply.build_js_steps(plan, backup=backup,
                                         schematic_has_pcb_only=a.b1 and not a.prep_base)
        if a.prep_base:
            steps = [s for s in steps if s["step"] != "replace_parts"]
        for s in steps:
            (out / f"{s['step']}.js").write_text(s["js"], encoding="utf-8")
        return [s["step"] for s in steps]

    names, model = build(), receipt.get("model_entry") or {}
    record = {"run_id": uuid.uuid4().hex, "project": proj.name, "project_path": str(proj),
              "project_tree_sha256_before": tree_before,
              "design_snapshot_hash": _canonical_hash(asdict(design)),
              "ledger": {**eda_gate.ledger_of(design), "against_last_commit": note},
              "receipt_hash": receipt.get("hash"),
              "model_source": f"{model.get('mode') or '离线规则'} {model.get('model') or ''}（回执自报，执行器核实不了）",
              "confirmation": confirmation, "confirmation_source": source,
              "replacements": plan.replacements, "b1": a.b1, "steps": names}
    (out / "plan.json").write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    (out / "gate_inputs.json").write_text(json.dumps(
        {"receipt": receipt, "change": order, "design": asdict(design)}, ensure_ascii=False), encoding="utf-8")
    for f in sorted((proj.parent / "pcb").glob("*.epcb2")):  # 落板前的 PCB 文件留一份，收尾时逐条比
        (out / "before/pcb").mkdir(parents=True, exist_ok=True); shutil.copy(f, out / "before/pcb" / f.name)
    if a.dry_run:
        print(f"DRY-RUN 闸门已过，步骤 {names} -> {out}")
        return 0

    done, session, total = [], a.session, len(names)
    try:
        if session:  # 接管别人开的会话：打开的得就是这一份，不能写进原工程
            opened = call_cli(a.lceda_pro, ["session", "list"], out / "session.log") or []
            path = next((s.get("path") for s in opened if s.get("sessionId") == session), None)
            if not path or pathlib.Path(path).resolve() != proj.resolve():
                print(f"落板闸门拒绝: 会话 {session} 里打开的是 {path or '没有工程'}，不是 --project 这一份，还没有写入任何改动")
                return 1
        else:
            session = open_project(a.lceda_pro, proj, out, "open")
        for i, name in enumerate(names, 1):
            if name == "reopen_verify_export":
                if a.no_reopen:
                    print(f"请手动关掉工程再打开，跑 {name}.js 存成 {name}.log，然后 --reconcile {out}")
                    write_apply_receipt(out, record, None, {"steps_ok": done})
                    return 0
                call_cli(a.lceda_pro, ["session", "close", "--session", session, "--destroy"], out / "close.log")
                print("  工程已关闭，重新打开")
                session = open_project(a.lceda_pro, proj, out, "reopen")
            t0 = time.time()
            value = call_cli(a.lceda_pro, ["invoke", "--session", session,
                                           "--code-file", str(out / f"{name}.js")], out / f"{name}.log")
            print(f"[{i}/{total}] {LABELS[name]}  完成 {time.time() - t0:.1f}s")
            done.append(name)
            if name == "baseline_export":
                diffs = eda_gate.live_binding_diff(design, value or {}, plan.pcb_only_designators)
                if diffs:
                    print(f"落板闸门拒绝: 打开的板子与回执依据的设计不一致（{len(diffs)} 处，"
                          f"如 {'；'.join(diffs[:3])}），还没有写入任何改动")
                    return 1
            if name == "backup_pcb_only":
                backup = (value or {}).get("backup") or {}
                missing = [d for d in plan.pcb_only_designators if d not in backup]
                if missing:
                    raise StepFailed(f"备份缺 {missing}，停手不猜")
                (out / "backup.json").write_text(json.dumps(backup, ensure_ascii=False, indent=2), encoding="utf-8")
                build(backup)  # 备份串回，后续步骤 JS 按实际位姿重生成
    except (StepFailed, OSError, subprocess.TimeoutExpired) as e:
        print(f"停手：{(LABELS.get(names[len(done)]) if len(done) < total else '收尾')}没有成功，{e}")
        print(f"已完成 {done or '无'}；日志在 {out}。副本可能已被部分改动，请从干净副本重来")
        return 1
    return finish(out, plan.pcb_only_designators, {"steps_ok": done, "collected_by": "执行器现场采集"})


if __name__ == "__main__":
    sys.exit(main())

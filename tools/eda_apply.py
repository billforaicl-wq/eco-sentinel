#!/usr/bin/env python3
"""EDA 副本落板闭环固化（探针三问实测后固化，2026-12-22）。

探针实测结论（Mac 嘉立创EDA专业版 4.1.128，rev3-4layer 副本）：
1. sch_SourcePrimitiveComponent.replace 换料通：R3/R4 4.7k(0402WGF4701TCE)
   → 2.2k(0402WGF2201TCE，系统库 C25879) 成功；
2. pcb_Document.importChanges(force=true) 会删 U6——U6 二维码只在 PCB、
   原理图无此器件，导入按原理图同步即被删（存量「网表不一致」疑因）；
3. 保存关会话重开，改动持久。

U6 处理选定方案：导入前备份 U6 全部属性 → 导入后核查 → 缺失则按备份
在 PCB 层重建 → 重建后再次对账；重建失败则失败关闭（回执 BLOCKED、
fab_gate 恒 HOLD），绝不静默丢件。重建一步待 Mac 实跑验证（见 README G8），
在此之前本脚本的对账逻辑以 mock 导出数据测试覆盖，驱动部分生成
CLI invoke 的 JS 步骤，Mac 实跑另行执行。

闭环步骤：副本英文无空格路径 → 基线导出(BOM/网表/DRC) → 备份 U6 →
replace 换料 → importChanges → U6 恢复核查 → 保存 → 关会话重开 →
重新导出 → BOM/网表对账（只变目标器件）→ DRC 差分展示。

DRC 差分口径（Claude 终审定版）：身份键 = 规则 + 层 + 位号/焊盘，
多重集合（Counter）差分，不用坐标分桶、不用 globalIndex 序号；
checkDetailed 结果不完整（截断/未完成标志）判失败，不出差分结论；
差分只作展示证据，fab_gate 恒 HOLD，不解锁投板。
"""
from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass, field


# ---------- 路径与计划校验 ----------

def validate_english_path(path: str) -> list[str]:
    """副本必须纯英文无空格路径（中文路径官方已知写入失败）。"""
    errs = []
    if not path or any(ord(c) > 127 for c in path):
        errs.append(f"副本路径含非 ASCII 字符: {path!r}")
    if " " in path:
        errs.append(f"副本路径含空格: {path!r}")
    return errs


@dataclass
class ApplyPlan:
    project_copy: str                      # 副本 .eprj3 英文路径
    replacements: dict                     # {位号: 新料号} 如 {"R3": "0402WGF2201TCE"}
    pcb_only_designators: list = field(default_factory=lambda: ["U6"])  # 原理图无、PCB 有


def validate_plan(plan: ApplyPlan) -> list[str]:
    errs = validate_english_path(plan.project_copy)
    if not plan.replacements:
        errs.append("换料清单为空，不执行落板")
    for des, part in plan.replacements.items():
        if not re.fullmatch(r"[A-Z]+\d+", des or ""):
            errs.append(f"位号非法: {des!r}")
        if not part or not str(part).strip():
            errs.append(f"{des} 新料号为空")
    overlap = set(plan.replacements) & set(plan.pcb_only_designators)
    if overlap:
        errs.append(f"PCB-only 器件不许进换料清单: {sorted(overlap)}")
    return errs


# ---------- BOM / 网表对账（只变目标） ----------

def _bom_index(bom: list[dict]) -> dict:
    return {row["designator"]: row for row in bom}


def reconcile_bom(baseline: list[dict], after: list[dict], plan: ApplyPlan,
                  restored: set | None = None) -> dict:
    """对账：目标器件料号变为新料号；其余器件逐字段不变；
    PCB-only 器件（如 U6）导入后缺失且未恢复 = 失败关闭。"""
    restored = restored or set()
    base, aft = _bom_index(baseline), _bom_index(after)
    problems, changed = [], []
    for des in sorted(set(base) | set(aft)):
        if des not in aft:
            if des in plan.pcb_only_designators and des in restored:
                continue
            problems.append(f"{des} 导入后消失且未恢复")
            continue
        if des not in base:
            problems.append(f"{des} 导入后新增（基线无此器件）")
            continue
        if des in plan.replacements:
            if aft[des].get("part") != plan.replacements[des]:
                problems.append(
                    f"{des} 料号未落板: 期望 {plan.replacements[des]}，实际 {aft[des].get('part')}")
            else:
                changed.append(des)
            for k in set(base[des]) | set(aft[des]):
                if k in ("part", "value"):
                    continue
                if base[des].get(k) != aft[des].get(k):
                    problems.append(f"{des} 非目标字段 {k} 被改动")
        elif base[des] != aft[des]:
            problems.append(f"{des} 非目标器件被改动: {base[des]} -> {aft[des]}")
    return {"ok": not problems, "changed": changed, "problems": problems}


def reconcile_netlist(baseline: dict, after: dict) -> dict:
    """网表对账：换料不改连接，网络→引脚集合须完全一致。"""
    def norm(nl):
        return {net: sorted(pins) for net, pins in nl.items()}
    b, a = norm(baseline), norm(after)
    problems = []
    for net in sorted(set(b) | set(a)):
        if b.get(net) != a.get(net):
            problems.append(f"网络 {net} 连接变化: {b.get(net)} -> {a.get(net)}")
    return {"ok": not problems, "problems": problems}


# ---------- DRC 差分（展示证据，fab_gate 恒 HOLD） ----------

def drc_identity_key(violation: dict) -> tuple:
    """身份键：规则 + 层 + 位号/焊盘。不用坐标、不用 globalIndex。"""
    objs = violation.get("objects") or []
    obj_key = tuple(sorted(
        f"{o.get('designator','')}.{o.get('pad','')}" if isinstance(o, dict) else str(o)
        for o in objs))
    return (violation.get("rule", ""), violation.get("layer", ""), obj_key)


def drc_diff(baseline_report: dict, after_report: dict) -> dict:
    """多重集合差分。任一报告 checkDetailed 不完整 → 判失败、不出结论。"""
    for name, rep in (("基线", baseline_report), ("改版后", after_report)):
        if not rep.get("check_detailed_complete"):
            return {"ok": False, "fab_gate": "HOLD",
                    "problems": [f"{name} DRC checkDetailed 结果不完整，差分判失败"],
                    "new": [], "resolved": [], "unchanged_count": 0}
    base = Counter(drc_identity_key(v) for v in baseline_report.get("violations", []))
    aft = Counter(drc_identity_key(v) for v in after_report.get("violations", []))
    new = sorted((aft - base).elements())
    resolved = sorted((base - aft).elements())
    return {"ok": True, "fab_gate": "HOLD", "problems": [],
            "new": [list(k[:2]) + [list(k[2])] for k in new],
            "resolved": [list(k[:2]) + [list(k[2])] for k in resolved],
            "unchanged_count": sum((base & aft).values()),
            "note": "DRC 差分只作展示证据，fab_gate 恒 HOLD 待人工签核"}


# ---------- CLI invoke JS 步骤生成（Mac 实跑） ----------

def build_js_steps(plan: ApplyPlan) -> list[dict]:
    """生成有序步骤；每步 JS 经 `lceda-pro invoke --session <SID> --code-file` 执行。
    顺序即闭环：基线 → 备份U6 → 换料 → 导入 → U6恢复核查 → 保存 → (重开后)复导出。"""
    targets = json.dumps(sorted(plan.replacements))
    pcb_only = json.dumps(plan.pcb_only_designators)
    repl = json.dumps(plan.replacements)
    return [
        {"step": "baseline_export", "js": f"""
const bom = await eda.pcb_ManufactureData.getBomFile();
const nets = await eda.pcb_Net.getAllNets();
const drc = await eda.pcb_Drc.checkDetailed();
return {{bom: String(bom), nets, drc}};
"""},
        {"step": "backup_pcb_only", "js": f"""
const want = {pcb_only};
const pc = await eda.pcb_PrimitiveComponent.getAll();
return {{backup: pc.filter(c => want.includes(c.designator))}};
"""},
        {"step": "replace_parts", "js": f"""
const repl = {repl};
const comps = await eda.sch_PrimitiveComponent.getAll();
const out = {{}};
for (const [des, part] of Object.entries(repl)) {{
  const c = comps.find(x => x.designator === des);
  if (!c) {{ out[des] = 'NOT_FOUND'; continue; }}
  const found = await eda.lib_Device.search(part);
  if (!found || !found.length) {{ out[des] = 'LIB_NOT_FOUND'; continue; }}
  out[des] = await eda.sch_SourcePrimitiveComponent.replace({{
    primitiveId: c.primitiveId, libraryUuid: found[0].libraryUuid, name: part}});
}}
return out;
"""},
        {"step": "import_changes", "js": """
return await eda.pcb_Document.importChanges(true);
"""},
        {"step": "restore_pcb_only_check", "js": f"""
const want = {pcb_only};
const pc = await eda.pcb_PrimitiveComponent.getAll();
const present = pc.map(c => c.designator);
return {{missing: want.filter(d => !present.includes(d))}};
// missing 非空时按 backup_pcb_only 备份属性在 PCB 层重建，重建后重跑本步核查；
// 重建失败 → 失败关闭，不保存为已落板。
"""},
        {"step": "save", "js": """
return await eda.dmt_EditorControl.save();
"""},
        {"step": "reopen_verify_export", "js": f"""
// 关会话重开副本后执行：复导出与基线对账（只变 {targets}）
const bom = await eda.pcb_ManufactureData.getBomFile();
const nets = await eda.pcb_Net.getAllNets();
const drc = await eda.pcb_Drc.checkDetailed();
return {{bom: String(bom), nets, drc}};
"""},
    ]


def summarize(plan: ApplyPlan, bom_rec: dict, net_rec: dict, drc: dict) -> dict:
    ok = bom_rec["ok"] and net_rec["ok"] and drc["ok"] and not drc["new"]
    return {"applied": ok, "fab_gate": "HOLD",
            "changed": bom_rec.get("changed", []),
            "problems": bom_rec["problems"] + net_rec["problems"] + drc["problems"]
                        + ([f"DRC 新增违规 {len(drc['new'])} 项"] if drc["new"] else []),
            "note": "落板闭环对账通过不等于可投板，fab_gate 恒 HOLD 待人工签核"}


if __name__ == "__main__":
    import sys
    plan = ApplyPlan(project_copy=sys.argv[1] if len(sys.argv) > 1 else "",
                     replacements={"R3": "0402WGF2201TCE", "R4": "0402WGF2201TCE"})
    errs = validate_plan(plan)
    if errs:
        print("计划校验失败:", errs); raise SystemExit(1)
    for s in build_js_steps(plan):
        print(f"=== {s['step']} ==={s['js']}")

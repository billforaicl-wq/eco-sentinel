#!/usr/bin/env python3
"""EDA 副本落板闭环固化（探针三问实测后固化，2026-12-22）。

探针实测结论（Mac 嘉立创EDA专业版 4.1.128，rev3-4layer 副本）：
1. sch_SourcePrimitiveComponent.replace 换料通：R3/R4 4.7k(0402WGF4701TCE)
   → 2.2k(0402WGF2201TCE，系统库 C25879) 成功；
2. pcb_Document.importChanges(force=true) 会删 U6——U6 二维码只在 PCB、
   原理图无此器件，导入按原理图同步即被删（存量「网表不一致」疑因）；
3. 保存关会话重开，改动持久。

U6 处理方案（分步实跑，干净基线未一次跑通，见 docs/eda-apply-b0b1.md）：
导入前备份 U6
全部属性（位姿/层/料号）→ 在原理图用系统库 libraryUuid add 同器件 →
importChanges 同步到 PCB（U6 不再被删）→ modify 把 PCB 上 U6 位姿改回
备份值 → 对账。任一步失败失败关闭（ok:false 立即停），绝不静默丢件。
分步实跑记录：full1 干净副本导入丢 U6，full6 脏副本补回 U6 后 295 件、
网络 74、DRC 1→0；尚未从干净基线一次跑通，不称一键已验证。B0/B1
干净基线方案见 docs/eda-apply-b0b1.md。DRC 1→0 不证明 U6 恢复
（294 件 DRC 也为 0），U6 在位须 BOM 对账单独证明。

闭环步骤：副本英文无空格路径 → 基线导出(BOM/网表/DRC) → 备份 U6 →
replace 换料 → 原理图 add U6（系统库 libraryUuid）→ importChanges →
modify 回备份位姿 → 保存 → 关会话重开 → 重新导出 →
BOM/网表对账（只变目标器件）→ DRC 差分展示。

DRC 差分口径（Claude 终审定版）：身份键 = 规则 + 层 + 位号/焊盘，
多重集合（Counter）差分，不用坐标分桶、不用 globalIndex 序号；
checkDetailed 结果不完整（截断/未完成标志）判失败，不出差分结论；
差分只作展示证据，fab_gate 恒 HOLD，不解锁投板。
"""
from __future__ import annotations

import json
import pathlib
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



# ---------- 落板闸门：只接受 READY+哈希+part_replace 回执 ----------

def plan_from_receipt(project_copy: str, receipt: dict, order: dict,
                      pcb_only_designators: list | None = None,
                      expected_design_snapshot_hash: str | None = None,
                      project_file_hash: str | None = None) -> ApplyPlan:
    """换料清单只由回执驱动生成（Opus5.6 P0-3，写死 R3/R4 已删）。

    闸门：receipt.status 须 READY、applied、方程闭合；receipt.hash 须
    与核心字段复算一致；order 全文哈希须等于 receipt.change_order_hash
    （改单即拒）；换料清单只取 order 中 part_replace 条目，非空。
    任一不过抛 ValueError，不生成计划、不落板。"""
    import hashlib
    def canon(o):
        return hashlib.sha256(json.dumps(o, ensure_ascii=False, sort_keys=True)
                              .encode("utf-8")).hexdigest()
    if receipt.get("status") != "READY" or not receipt.get("applied"):
        raise ValueError(f"回执非 READY/applied（{receipt.get('status')}），拒绝落板")
    if expected_design_snapshot_hash and receipt.get("design_snapshot_hash") != expected_design_snapshot_hash:
        raise ValueError("回执绑定的设计快照与目标工程不一致（无关工程），拒绝落板")
    if receipt.get("project_snapshot_hash") and project_file_hash \
            and receipt["project_snapshot_hash"] != project_file_hash:
        raise ValueError("回执绑定的工程文件哈希与副本不一致，拒绝落板")
    if receipt.get("eda_applied"):
        raise ValueError("回执已标记落板，禁止重复落板")
    if receipt.get("pending_signoff") or receipt.get("waived"):
        raise ValueError("回执有待签核/豁免项，拒绝落板")
    core_keys = ("case", "change_id", "status", "incremental_status", "fab_gate",
                 "fab_gate_reasons", "impacted", "reverified", "pending_signoff",
                 "waived", "model_outside", "retained", "applied", "eda_applied", "project_snapshot_hash",
                 "design_snapshot_hash", "drc_report_snapshot_hash", "rules_version",
                 "engine_version", "model_output_hash", "change_order_hash",
                 "signoff_sheet", "waivers_used", "impact_paths", "reverify_details",
                 "warnings", "model_entry")
    core = {k: receipt.get(k) for k in core_keys}
    for k in ("impacted", "reverified", "pending_signoff", "waived",
              "model_outside", "retained"):
        core[k] = sorted(core[k] or [])
    if canon(core) != receipt.get("hash"):
        raise ValueError("回执哈希复算不一致（篡改或过期），拒绝落板")
    import sys
    from dataclasses import asdict
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
    from eco_sentinel.model import ChangeOrder
    if canon(asdict(ChangeOrder.from_dict(order))) != receipt.get("change_order_hash"):
        raise ValueError("变更单哈希与回执绑定不一致（改单），拒绝落板")
    replacements = {}
    for ch in order.get("changes", []):
        if ch.get("type") == "part_replace":
            if ch["ref"] in replacements:
                raise ValueError(f"{ch['ref']} 重复 part_replace 条目，拒绝落板")
            replacements[ch["ref"]] = ch.get("new_part", "")
    if not replacements:
        raise ValueError("回执无 part_replace 条目，无换料清单，拒绝落板")
    plan = ApplyPlan(project_copy, replacements,
                     pcb_only_designators or ["U6"])
    errs = validate_plan(plan)
    if errs:
        raise ValueError(f"落板计划校验失败: {errs}")
    return plan

# ---------- BOM / 网表对账（只变目标） ----------

def _bom_index(bom: list[dict]) -> dict:
    return {row["designator"]: row for row in bom}


def reconcile_bom(baseline: list[dict], after: list[dict], plan: ApplyPlan) -> dict:
    """对账：目标器件料号变为新料号；其余器件逐字段不变；
    PCB-only 器件（如 U6）导入后缺失 = 失败关闭（无 restored 豁免，
    U6 真丢也判通的豁免已删，Opus5.6）。"""
    base, aft = _bom_index(baseline), _bom_index(after)
    problems, changed = [], []
    for des in sorted(set(base) | set(aft)):
        if des not in aft:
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

def build_js_steps(plan: ApplyPlan, project_id: str = "", backup: dict | None = None,
                   schematic_has_pcb_only: bool = False) -> list[dict]:
    """生成有序步骤；每步 JS 经 `lceda-pro invoke --session <SID> --code-file` 执行。
    顺序即闭环：基线 → 备份U6 → 换料 → 原理图add U6 → 导入 → modify回位姿 → 保存 → (重开后)复导出。"""
    targets = json.dumps(sorted(plan.replacements))
    pcb_only = json.dumps(plan.pcb_only_designators)
    repl = json.dumps(plan.replacements)
    header = f"const projectId = {json.dumps(project_id)};\nconst BACKUP = {json.dumps(backup or {})};\n"
    steps = [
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
// 与 full6 实跑一致：Source 接口 + projectId/schematicName/pageName；
// ok:false 立即停（full3 add 失败仍记已添加的教训）。
const repl = {repl};
const src = await eda.sch_SourcePrimitiveComponent.getAll({{projectId, schematicName: 'Schematic1', pageName: 'P1'}});
const out = {{}};
for (const [des, part] of Object.entries(repl)) {{
  const c = src.find(x => x.designator === des);
  if (!c) throw new Error(des + ' NOT_FOUND');
  const found = await eda.lib_Device.search(part);
  if (!found || !found.length) throw new Error(des + ' LIB_NOT_FOUND ' + part);
  const r = await eda.sch_SourcePrimitiveComponent.replace({{
    projectId, schematicName: 'Schematic1', pageName: 'P1',
    primitiveId: c.primitiveId, libraryUuid: found[0].libraryUuid, name: part}});
  if (!r || r.ok === false) throw new Error(des + ' replace failed: ' + JSON.stringify(r));
  out[des] = r;
}}
await eda.sch_Document.waitForAllDocsConsistent();
return out;
"""},
        {"step": "sch_add_pcb_only", "js": f"""
// B0 方案：原理图 add 同系统库器件（full6 路径），不用 PCB create。
const want = {pcb_only};
const out = {{}};
for (const des of want) {{
  const part = BACKUP[des] && BACKUP[des].part;
  const found = await eda.lib_Device.search(part);
  if (!found || !found.length) throw new Error(des + ' LIB_NOT_FOUND ' + part);
  const r = await eda.sch_SourcePrimitiveComponent.add({{
    projectId, schematicName: 'Schematic1', pageName: 'P1',
    libraryUuid: found[0].libraryUuid, name: part,
    x: 2000, y: 2000, designator: des}});
  if (!r || r.ok === false) throw new Error(des + ' add failed: ' + JSON.stringify(r));
  out[des] = r;
}}
await eda.sch_Document.waitForAllDocsConsistent();
return out;
"""},
        {"step": "import_changes", "js": """
const r = await eda.pcb_Document.importChanges(undefined, true);
if (r && r.ok === false) throw new Error('importChanges failed: ' + JSON.stringify(r));
return r;
"""},
        {"step": "modify_restore_pose", "js": f"""
const want = {pcb_only};
const pc = await eda.pcb_PrimitiveComponent.getAll();
const out = {{}};
for (const des of want) {{
  const c = pc.find(x => x.designator === des);
  if (!c) throw new Error(des + ' MISSING_AFTER_IMPORT');
  const b = BACKUP[des];
  out[des] = await eda.pcb_PrimitiveComponent.modify(c.primitiveId,
    {{x: b.x, y: b.y, rotation: b.rotation, layer: b.layer}});
}}
return out;
"""},
        {"step": "save", "js": """
// full6 实跑接口：PCB 与原理图分别保存
const savePcb = await eda.pcb_Document.save();
const saveSch = await eda.sch_Document.save();
if (!savePcb || !saveSch) throw new Error('save failed pcb=' + savePcb + ' sch=' + saveSch);
return {savePcb, saveSch};
"""},
        {"step": "reopen_verify_export", "js": f"""
// 关会话重开副本后执行：复导出与基线对账（只变 {targets}）
const bom = await eda.pcb_ManufactureData.getBomFile();
const nets = await eda.pcb_Net.getAllNets();
const drc = await eda.pcb_Drc.checkDetailed();
return {{bom: String(bom), nets, drc}};
"""},
    ]
    if schematic_has_pcb_only:  # B1：U6已在原理图，不再add一次
        steps = [x for x in steps if x["step"] != "sch_add_pcb_only"]
    for x in steps:
        x["js"] = header + x["js"]
    return steps


def summarize(plan: ApplyPlan, bom_rec: dict, net_rec: dict, drc: dict) -> dict:
    ok = bom_rec["ok"] and net_rec["ok"] and drc["ok"] and not drc["new"]
    return {"applied": ok, "fab_gate": "HOLD",
            "changed": bom_rec.get("changed", []),
            "problems": bom_rec["problems"] + net_rec["problems"] + drc["problems"]
                        + ([f"DRC 新增违规 {len(drc['new'])} 项"] if drc["new"] else []),
            "note": "落板闭环对账通过不等于可投板，fab_gate 恒 HOLD 待人工签核"}


if __name__ == "__main__":
    # 用法: eda_apply.py <副本.eprj3> <receipt.json> <change.json>
    # 换料清单只由 READY+哈希回执生成，不接受手工写死位号。
    import sys
    if len(sys.argv) != 4:
        print("用法: eda_apply.py <副本.eprj3> <receipt.json> <change.json>")
        raise SystemExit(2)
    receipt = json.loads(pathlib.Path(sys.argv[2]).read_text(encoding="utf-8"))
    order = json.loads(pathlib.Path(sys.argv[3]).read_text(encoding="utf-8"))
    try:
        plan = plan_from_receipt(sys.argv[1], receipt, order)
    except ValueError as e:
        print("落板闸门拒绝:", e); raise SystemExit(1)
    print("换料清单（回执驱动）:", plan.replacements)
    for s_ in build_js_steps(plan):
        print(f"=== {s_['step']} ==={s_['js']}")

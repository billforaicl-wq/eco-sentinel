#!/usr/bin/env python3
"""EDA 副本落板闭环固化（探针三问实测后固化，2026-12-22）。

探针实测结论（Mac 嘉立创EDA专业版 4.1.128，rev3-4layer 副本）：
1. sch_SourcePrimitiveComponent.replace 换料通：R3/R4 4.7k(0402WGF4701TCE)
   → 2.2k(0402WGF2201TCE，系统库 C25879) 成功；
2. pcb_Document.importChanges(force=true) 会删 U6——U6 二维码只在 PCB、
   原理图无此器件，导入按原理图同步即被删（存量「网表不一致」疑因）；
3. 保存关会话重开，改动持久。

U6 处理方案（B0/B1 干净基线 2026-12-22 连跑两次通过，证据见
docs/evidence/b0b1/）：导入前备份 U6 位姿 → 原理图用系统库 libraryUuid
add 同器件 → importChanges 同步到 PCB（U6 不再被删）→ modify 把 U6 位姿
改回备份值 → 对账。任一步失败立即停，绝不静默丢件。DRC 1→0 不证明 U6
恢复（294 件 DRC 也为 0），U6 在位须由器件表对账单独证明。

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
import sys
from collections import Counter
from dataclasses import asdict, dataclass, field

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from eco_sentinel.adapters import unsaid
from eco_sentinel.engine import order_targets
from eco_sentinel.model import ChangeOrder
from eco_sentinel.receipt import _canonical_hash, hash_of_saved


# ---------- 路径与计划校验 ----------

def validate_english_path(path: str) -> list[str]:
    """副本必须纯英文无空格路径（中文路径官方已知写入失败）。"""
    errs = []
    if not path or any(ord(c) > 127 for c in path):
        errs.append(f"副本路径含非 ASCII 字符: {path!r}")
    if " " in path:
        errs.append(f"副本路径含空格: {path!r}")
    return errs


# 只在 PCB 里、原理图里没有的件：导入变更时会被 EDA 删掉，要先备份再补回来
PCB_ONLY_PARTS = {"嘉立创二维码5x5"}


def pcb_only_of(design) -> dict:
    return {c.ref: c.part for c in design.components if c.part in PCB_ONLY_PARTS}


def only_sheet(project) -> tuple:
    """工程里唯一一页原理图的 (原理图名, 页名)。多页写入没在真机上验证过，直接停手。"""
    pages = sorted((pathlib.Path(project).parent / "sch").glob("*/*.esch2"))
    if len(pages) != 1:
        raise ValueError(f"落板目前只支持一页原理图的工程，这个工程有 {len(pages)} 页；影响分析和回执不受影响")
    return pages[0].parent.name, pages[0].stem


@dataclass
class ApplyPlan:
    project_copy: str                      # 副本 .eprj3 英文路径
    replacements: dict                     # {位号: 新料号} 如 {"R3": "0402WGF2201TCE"}
    pcb_only: dict = field(default_factory=lambda: {"U6": "嘉立创二维码5x5"})  # {位号: 料号名}
    sheet: tuple = ("Schematic1", "P1")    # (原理图名, 页名)，执行器按工程目录填

    @property
    def pcb_only_designators(self) -> list:
        return sorted(self.pcb_only)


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
                      expected_design_snapshot_hash: str | None = None,
                      project_file_hash: str | None = None, design=None) -> ApplyPlan:
    """换料清单只由回执驱动生成（Opus5.6 P0-3，写死 R3/R4 已删）。

    闸门：receipt.status 须 READY、applied、方程闭合；receipt.hash 须
    与核心字段复算一致；order 全文哈希须等于 receipt.change_order_hash
    （改单即拒）；order 只许有 part_replace 条目，非空。传入 design 时现场
    重算结论（eda_gate.recheck_receipt），不信回执自报的 READY。
    任一不过抛 ValueError，不生成计划、不落板。"""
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
    if hash_of_saved(receipt) != receipt.get("hash"):
        raise ValueError("回执哈希复算不一致（篡改或过期），拒绝落板")
    if _canonical_hash(asdict(ChangeOrder.from_dict(order))) != receipt.get("change_order_hash"):
        raise ValueError("变更单哈希与回执绑定不一致（改单），拒绝落板")
    if design is not None:
        from eda_gate import recheck_receipt
        recheck_receipt(design, order, receipt)
    replacements = {}
    for ch in order.get("changes", []):
        if ch.get("type") != "part_replace":
            raise ValueError(f"{ch.get('ref')} 是 {ch.get('type')}，执行器只会换料，"
                             "不静默丢弃，拒绝落板")
        if ch["ref"] in replacements:
            raise ValueError(f"{ch['ref']} 重复 part_replace 条目，拒绝落板")
        if ch.get("new_position"):
            raise ValueError(f"{ch['ref']} 还要挪位，执行器只会换料，不静默丢弃，拒绝落板")
        if design is not None and ch.get("new_footprint", "") != design.component(ch["ref"]).footprint:
            raise ValueError(f"{ch['ref']} 换了封装，执行器只做同封装换料，拒绝落板")
        replacements[ch["ref"]] = ch.get("new_part", "")
    if not replacements:
        raise ValueError("回执无 part_replace 条目，无换料清单，拒绝落板")
    if design is not None and not order.get("intent"):  # 手写的变更单：确认表上的原话得真说过这几处
        lost = unsaid(order_targets(design, ChangeOrder.from_dict(order)), order.get("description", ""),
                      {c.ref: c.part for c in design.components})
        if lost:
            raise ValueError(f"原话里找不到 {'、'.join(lost)} 的这处改动，不知道是谁要改的，拒绝落板")
    plan = ApplyPlan(project_copy, replacements, *([] if design is None else [pcb_only_of(design)]))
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

# 刚开工程时 PCB/原理图列表可能没就绪，或带 {ok,value} 包装（2026-12-28 真机验收
# baseline_export、12-29 画框脚本都在这里报过错）；解包后重试等待，最多 15 秒。
WAIT_LIST_JS = (
    "const __sleep = ms => new Promise(r => setTimeout(r, ms));\n"
    "const __unwrap = r => { const v = typeof r === 'string' ? JSON.parse(r) : r;"
    " return (v && !Array.isArray(v) && Array.isArray(v.value)) ? v.value : v; };\n"
    "async function __list(fn, what) { for (let i = 0; i < 15; i++) {"
    " const v = __unwrap(await fn().catch(() => null));"
    " if (Array.isArray(v) && v.length) return v; await __sleep(1000); }"
    " throw new Error(what + ' 列表为空（工程未就绪）'); }\n")


def build_js_steps(plan: ApplyPlan, project_id: str = "", backup: dict | None = None,
                   schematic_has_pcb_only: bool = False) -> list[dict]:
    """生成有序步骤；每步 JS 经 `lceda-pro invoke --session <SID> --code-file` 执行。

    写法只用真机已验证接口（B0/B1 连跑两次 + 写探针 wp4，2026-12-22）：
    逐位号 sch_PrimitiveComponent.getAll() 取 primitiveId（Source 接口无
    getAll，2026-12-26 验收实测报错）+ lib_LibrariesList.getSystemLibraryUuid()
    + sch_SourcePrimitiveComponent.replace/add(name=料号名)；projectId 从
    dmt_Pcb.getAllPcbsInfo()[0].parentProjectUuid 推导，不靠外部传入；
    PCB 器件经 getAllPrimitiveId()+get(ids)+getState_* 读取。
    backup 为 backup_pcb_only 步的实际返回（执行器串回），sch_add 与
    modify_restore_pose 只认这份备份，备份缺失即停手。"""
    pcb_only = json.dumps(plan.pcb_only_designators)
    repl = json.dumps(plan.replacements)
    sch, page = (json.dumps(x, ensure_ascii=False) for x in plan.sheet)
    header = (
        f"const PROJECT_ID_INPUT = {json.dumps(project_id)};\n"
        f"const BACKUP = {json.dumps(backup or {}, ensure_ascii=False)};\n"
        + WAIT_LIST_JS +
        "const __pcbs = await __list(() => eda.dmt_Pcb.getAllPcbsInfo(), 'PCB');\n"
        "const projectId = PROJECT_ID_INPUT || __pcbs[0].parentProjectUuid;\n"
        "const __pages = await __list(() => eda.dmt_Schematic.getAllSchematicPagesInfo(), '原理图');\n"
        "async function __openSch() { const t = await eda.dmt_EditorControl.openDocument(__pages[0].uuid);"
        " await eda.dmt_EditorControl.waitForDocumentReady(t); return t; }\n"
        "async function __openPcb() { const t = await eda.dmt_EditorControl.openDocument(__pcbs[0].uuid);"
        " await eda.dmt_EditorControl.waitForDocumentReady(t);"
        " await eda.dmt_EditorControl.activateDocument(t); return t; }\n"
        "async function __pcbComps() { const ids = await eda.pcb_PrimitiveComponent.getAllPrimitiveId();"
        " const comps = await eda.pcb_PrimitiveComponent.get(ids);"
        " return Array.isArray(comps) ? comps : Object.values(comps); }\n"
        "const __des = c => { try { return c.getState_Designator(); } catch (e) { return c.designator; } };\n"
        # 源数据接口返回 {ok, value|error}；12-22 实跑里见过返回 JSON 字符串，两种都认
        "const __must = (r, what) => { const v = typeof r === 'string' ? JSON.parse(r) : r;"
        " if (!v || v.ok !== true) throw new Error(what + ' failed: ' + JSON.stringify(v)); return v; };\n"
    )
    # 现场导出走 B0/B1 证据同款字段（mpn/name/x/y/layer/rot）。getBomFile 返回
    # File 对象，String() 后只剩 "[object File]"，不能拿来对账，故不用。
    export_js = """
await __openPcb();
const comps = {};
const __get = (c, f) => { try { return c[f](); } catch (e) { return undefined; } };
for (const c of await __pcbComps()) {
  comps[__des(c)] = {mpn: __get(c, 'getState_ManufacturerId'), name: __get(c, 'getState_Name'),
    x: __get(c, 'getState_X'), y: __get(c, 'getState_Y'),
    layer: __get(c, 'getState_Layer'), rot: __get(c, 'getState_Rotation')};
}
const nets = (await eda.pcb_Net.getAllNets()).map(n => typeof n === 'string' ? n : (n.net || n.name)).sort();
const d = await eda.pcb_Drc.checkDetailed();
const drc = {state: d.state, total: d.totalCount ?? d.total, violations: d.violations || []};
let netlist = ''; try { netlist = await eda.pcb_Net.getNetlist(); } catch (e) {}
return {comps, nets, drc, netlist};
"""
    steps = [
        {"step": "baseline_export", "js": export_js},
        {"step": "backup_pcb_only", "js": f"""
await __openPcb();
const want = {pcb_only};
const arr = await __pcbComps();
const backup = {{}};
for (const c of arr) {{
  const des = __des(c);
  if (!want.includes(des)) continue;
  backup[des] = {{designator: des, primitiveId: c.primitiveId,
    part: (() => {{ try {{ return c.getState_Name(); }} catch (e) {{ return ''; }} }})(),
    mpn: (() => {{ try {{ return c.getState_ManufacturerId(); }} catch (e) {{ return ''; }} }})(),
    x: c.getState_X(), y: c.getState_Y(),
    layer: c.getState_Layer(), rotation: c.getState_Rotation()}};
}}
for (const des of want) if (!backup[des]) throw new Error(des + ' BACKUP_NOT_FOUND');
return {{backup}};
"""},
        {"step": "replace_parts", "js": f"""
// B1 已验证写法：sch_PrimitiveComponent.getAll 取 primitiveId +
// 系统库 libraryUuid + replace(name=新料号)；ok:false 立即停。
await __openSch();
const repl = {repl};
const src = await eda.sch_PrimitiveComponent.getAll();
const sysLib = await eda.lib_LibrariesList.getSystemLibraryUuid();
const out = {{}};
for (const [des, part] of Object.entries(repl)) {{
  const c = src.find(x => x.designator === des);
  if (!c) throw new Error(des + ' NOT_FOUND');
  out[des] = __must(await eda.sch_SourcePrimitiveComponent.replace({{
    projectId, schematicName: {sch}, pageName: {page},
    primitiveId: c.primitiveId, libraryUuid: sysLib, name: part}}), des + ' replace');
}}
await __sleep(2000);
__must(await eda.sch_Document.waitForAllDocsConsistent(), 'waitForAllDocsConsistent');
return out;
"""},
        {"step": "sch_add_pcb_only", "js": f"""
// B0 已验证写法：原理图 add 同系统库器件（name=料号名），不用 PCB create。
// 料号名优先备份 part，U6 二维码备份 name 为空时用已知料号名。
await __openSch();
const want = {pcb_only};
const KNOWN_PART_NAME = {json.dumps(plan.pcb_only, ensure_ascii=False)};
const src = await eda.sch_PrimitiveComponent.getAll();
const sysLib = await eda.lib_LibrariesList.getSystemLibraryUuid();
const out = {{}};
for (const des of want) {{
  if (src.find(x => x.designator === des)) {{ out[des] = 'already_in_schematic'; continue; }}
  const b = BACKUP[des];
  if (!b) throw new Error(des + ' BACKUP_MISSING，停手不猜');
  const part = (b.part && b.part !== '={{Value}}' && b.part !== '={{Manufacturer Part}}')
    ? b.part : KNOWN_PART_NAME[des];
  if (!part) throw new Error(des + ' PART_NAME_UNKNOWN，停手不猜');
  out[des] = __must(await eda.sch_SourcePrimitiveComponent.add({{
    projectId, schematicName: {sch}, pageName: {page},
    libraryUuid: sysLib, name: part, x: 2000, y: 2000, designator: des}}), des + ' add');
}}
await __sleep(2000);
__must(await eda.sch_Document.waitForAllDocsConsistent(), 'waitForAllDocsConsistent');
return out;
"""},
        {"step": "import_changes", "js": """
await __openPcb();
const r = await eda.pcb_Document.importChanges(undefined, true);
// 官方接口返回布尔值，失败就是 false（@jlceda/pro-api-types PCB_Document.importChanges）
if (r !== true) throw new Error('importChanges failed: ' + JSON.stringify(r));
await __sleep(2000);
return r;
"""},
        {"step": "modify_restore_pose", "js": f"""
// 备份位姿串回：位姿已一致不调用 modify；不一致才 modify 并复读校验，
// 两种字段写法依次试（rotation/rot），都对不上位姿即抛错停手。
await __openPcb();
const want = {pcb_only};
const out = {{}};
for (const des of want) {{
  const b = BACKUP[des];
  if (!b) throw new Error(des + ' BACKUP_MISSING，停手不猜');
  const poseOf = c => ({{x: c.getState_X(), y: c.getState_Y(),
    layer: c.getState_Layer(), rotation: c.getState_Rotation()}});
  const same = p => p.x === b.x && p.y === b.y && p.layer === b.layer
    && ((p.rotation - b.rotation) % 360 + 360) % 360 === 0;
  let c = (await __pcbComps()).find(x => __des(x) === des);
  if (!c) throw new Error(des + ' MISSING_AFTER_IMPORT');
  if (same(poseOf(c))) {{ out[des] = 'pose_already_restored'; continue; }}
  let done = false;
  for (const arg of [{{x: b.x, y: b.y, rotation: b.rotation, layer: b.layer}},
                     {{x: b.x, y: b.y, rot: b.rotation, layer: b.layer}}]) {{
    try {{ await eda.pcb_PrimitiveComponent.modify(c.primitiveId, arg); }} catch (e) {{ continue; }}
    await __sleep(1000);
    c = (await __pcbComps()).find(x => __des(x) === des);
    if (c && same(poseOf(c))) {{ done = true; break; }}
  }}
  if (!done) throw new Error(des + ' POSE_RESTORE_FAILED ' + JSON.stringify(poseOf(c)));
  out[des] = poseOf(c);
}}
return out;
"""},
        {"step": "save", "js": """
// B0/B1 实跑接口：PCB 与原理图分别保存
const savePcb = await eda.pcb_Document.save();
const saveSch = await eda.sch_Document.save();
if (!savePcb || !saveSch) throw new Error('save failed pcb=' + savePcb + ' sch=' + saveSch);
await __sleep(2000);
return {savePcb, saveSch};
"""},
        # 关会话重开后执行，与基线同一段导出，交 eda_gate.reconcile_exports 对账
        {"step": "reopen_verify_export", "js": export_js},
    ]
    skip = set()
    if schematic_has_pcb_only:  # B1：U6已在原理图，不再add、位姿不动（B1实跑无此两步）
        skip = {"sch_add_pcb_only", "modify_restore_pose"}
    if not plan.pcb_only:  # 板上没有二维码这类件，备份和补回都不用做
        skip = {"backup_pcb_only", "sch_add_pcb_only", "modify_restore_pose"}
    steps = [x for x in steps if x["step"] not in skip]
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
    # 这个入口以前只验回执哈希就吐落板 JS：触锁回执改成 READY 再重算一遍哈希就能骗过。
    print("这个入口已关闭。落板请用 tools/eda_executor.py：现场重算结论、要人工确认、重开后逐脚对账。")
    raise SystemExit(2)

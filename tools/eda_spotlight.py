#!/usr/bin/env python3
"""在真 EDA 画布上逐个框出「哪些旧结论要重签」（只看不改）。

读一张真实回执，用嘉立创EDA 官方接口 zoomToRegion / generateIndicatorMarkers 在
打开的 PCB 上画指示框：改动的器件 → 它挂的锁定轨 → 要重签的结论逐条变红 →
走得到但没复算的（未判定）框成蓝色 → 可以沿用的框成白色。每个框都来自当次
回执，换一张回执画面就变；回执被改过、和设计不是一套，就不画。
只调用缩放和指示标记接口，不改图元、不保存。

  python3 tools/eda_spotlight.py --receipt out/c10/receipt.json \\
    --design tests/cases/case7_real_rev3_chain_lock/design.json --session <SID>
  --pace 0.35   每条结论之间停多久（秒）   --mono  只用一种颜色
  --clear       清掉所有指示标记           --print-js  只打印脚本，不调用 EDA

接口签名核对自 @jlceda/pro-api-types；显示效果须在 Mac 真机上先看一遍。
"""
from __future__ import annotations

import argparse
import json
import pathlib
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
from eco_sentinel.graph import constraint_rail_nets
from eco_sentinel.io import load_design, load_json
from eco_sentinel.model import ChangeOrder
from eco_sentinel.receipt import _canonical_hash, hash_of_saved
from eda_apply import WAIT_LIST_JS
from eda_executor import StepFailed, call_cli
from eco_sentinel.term_view import _short

RED, GOLD, WHITE, BLUE = (255, 45, 45), (214, 168, 78), (235, 235, 230), (70, 150, 255)

HEADER = WAIT_LIST_JS + """
const __pcbs = await __list(() => eda.dmt_Pcb.getAllPcbsInfo(), 'PCB');
const __tab = await eda.dmt_EditorControl.openDocument(__pcbs[0].uuid);
await eda.dmt_EditorControl.waitForDocumentReady(__tab);
await eda.dmt_EditorControl.activateDocument(__tab);
const __ids = await eda.pcb_PrimitiveComponent.getAllPrimitiveId();
const __all = await eda.pcb_PrimitiveComponent.get(__ids);
const __by = {};
for (const c of (Array.isArray(__all) ? __all : Object.values(__all))) {
  const d = (() => { try { return c.getState_Designator(); } catch (e) { return c.designator; } })();
  __by[d] = c;
}
const __box = async (refs, pad) => {
  const out = [];
  for (const r of refs) {
    const c = __by[r]; if (!c) throw new Error(r + ' NOT_FOUND');
    const id = c.primitiveId || (c.getState_PrimitiveId && c.getState_PrimitiveId());
    const b = await eda.pcb_Primitive.getPrimitivesBBox([id]);
    if (!b) throw new Error(r + ' NO_BBOX');
    out.push({type: 'rectangle', left: b.minX - pad, right: b.maxX + pad, top: b.maxY + pad, bottom: b.minY - pad});
  }
  return out;
};
const __mark = async (shapes, rgb, width) => {
  const ok = await eda.dmt_EditorControl.generateIndicatorMarkers(
    shapes, {r: rgb[0], g: rgb[1], b: rgb[2], alpha: 255}, width, false, __tab);
  if (ok !== true) throw new Error('generateIndicatorMarkers returned ' + ok);
};
"""


def anchors(design, receipt: dict) -> dict:
    """每条结论在板上框哪几颗：一颗器件只归一条结论，先满足沿用、未判定和依赖少的。"""
    deps = {v.id: sorted(v.dep_components) for v in design.verifications}
    taken, out = set(), {}
    order = [i for group in ("retained", "model_outside", "pending_signoff")
             for i in sorted((i for i in deps if i in set(receipt[group])), key=lambda i: len(deps[i]))]
    for vid in order:
        refs = [r for r in deps[vid] if r not in taken]
        out[vid] = refs or deps[vid]
        taken |= set(refs)
    return out


def storyboard(design, receipt: dict, order: dict | None = None) -> list:
    """[(终端上打印的一行, 这一步的 JS)]，全部由回执与设计数据推出。"""
    names = {v.id: _short(v.name) for v in design.verifications}
    where = anchors(design, receipt)
    detail = next((b["detail"] for b in (receipt.get("signoff_sheet") or {}).get("blocked_by", [])
                   if "->" in b["detail"]), "")
    seeds = [c["ref"] for c in (order or {}).get("changes", [])] or [detail.split(" ")[0]]
    lock = next((c for c in design.constraints if c.id in {
        b["constraint_id"] for b in (receipt.get("signoff_sheet") or {}).get("blocked_by", [])}), None)
    steps = [(f"改动  {' '.join(seeds)}", f"""
const s = await __box({json.dumps(seeds)}, 14); const f = s[0];
await eda.dmt_EditorControl.zoomToRegion(f.left - 260, f.right + 260, f.top + 160, f.bottom - 160, __tab);
await __mark(s, {list(RED)}, 6); return true;""")]
    if lock:
        rail = sorted(constraint_rail_nets(design, lock))
        steps.append((f"锁定  {'/'.join(rail)} → {lock.rule['ref']}（{_short(lock.description)}）", f"""
await eda.dmt_EditorControl.zoomToRegion(-60, 3860, 60, -2010, __tab);
const a = (await __box({json.dumps(seeds)}, 0))[0], b = (await __box([{json.dumps(lock.rule['ref'])}], 22))[0];
const mid = r => [(r.left + r.right) / 2, (r.top + r.bottom) / 2], p = mid(a), q = mid(b);
await __mark([{{type: 'line', startX: p[0], startY: p[1], endX: q[0], endY: q[1]}}, b], {list(GOLD)}, 8); return true;"""))
    redo = [i for i in names if i in set(receipt["pending_signoff"])]
    for n, vid in enumerate(redo, 1):
        steps.append((f"要重签 {n:>2}/{len(redo)}  {names[vid]}   {' '.join(where[vid])}",
                      f"await __mark(await __box({json.dumps(where[vid])}, 20), {list(RED)}, 8); return true;"))
    for vid in [i for i in names if i in set(receipt["model_outside"])]:
        steps.append((f"未判定      {names[vid]}   {' '.join(where[vid])}",
                      f"await __mark(await __box({json.dumps(where[vid])}, 20), {list(BLUE)}, 5); return true;"))
    for vid in [i for i in names if i in set(receipt["retained"])]:
        steps.append((f"沿用        {names[vid]}   {' '.join(where[vid])}",
                      f"await __mark(await __box({json.dumps(where[vid])}, 20), {list(WHITE)}, 5); return true;"))
    return steps


def check(design, receipt: dict, order: dict | None = None) -> None:
    """要画的是这张回执说的事：没被改过，就是这份设计、这张变更单出的。"""
    if not isinstance(receipt, dict) or not receipt.get("hash") or hash_of_saved(receipt) != receipt["hash"]:
        raise ValueError("回执被改过，或者不是一张回执")
    if receipt.get("design_snapshot_hash") != _canonical_hash(asdict(design)):
        raise ValueError("回执不是这份设计出的")
    if order is not None and _canonical_hash(asdict(ChangeOrder.from_dict(order))) != receipt.get("change_order_hash"):
        raise ValueError("变更单和回执不是一套")


def main() -> int:
    ap = argparse.ArgumentParser(description="在真 EDA 画布上逐个框出要重签的结论（只看不改）")
    ap.add_argument("--receipt"); ap.add_argument("--change"); ap.add_argument("--design")
    ap.add_argument("--session", default=""); ap.add_argument("--lceda-pro", default="lceda-pro")
    ap.add_argument("--pace", type=float, default=0.35); ap.add_argument("--mono", action="store_true")
    ap.add_argument("--clear", action="store_true"); ap.add_argument("--print-js", action="store_true")
    a = ap.parse_args()
    clear = ("清掉指示标记", "return await eda.dmt_EditorControl.removeIndicatorMarkers(__tab);")
    if a.clear:
        steps = [clear]
    else:
        if not (a.receipt and a.design):
            ap.error("需要 --receipt 和 --design")
        try:
            design, receipt, order = load_design(a.design), load_json(a.receipt), load_json(a.change) if a.change else None
            check(design, receipt, order)
        except (OSError, ValueError) as e:
            print(f"不画：{'找不到 ' + pathlib.Path(e.filename).name if isinstance(e, FileNotFoundError) else e}", file=sys.stderr)
            return 1
        steps = storyboard(design, receipt, order)
    if a.print_js:
        print("\n".join(f"// {title}\n{HEADER}{js}" for title, js in steps))
        return 0
    if not a.session:
        ap.error("需要 --session（lceda-pro open 返回的 sessionId）")
    out = pathlib.Path(tempfile.mkdtemp(prefix="spotlight-"))
    for i, (title, js) in enumerate(steps):
        if a.mono:
            for color in (GOLD, WHITE, BLUE):
                js = js.replace(str(list(color)), str(list(RED)))
        (out / f"{i:02d}.js").write_text(HEADER + js, encoding="utf-8")
        print(title, flush=True)
        try:
            call_cli(a.lceda_pro, ["invoke", "--session", a.session, "--code-file", str(out / f"{i:02d}.js")],
                     out / f"{i:02d}.log", timeout=60)
        except (StepFailed, subprocess.TimeoutExpired) as e:
            print(f"停在这一步：{e}")
            return 1
        time.sleep(a.pace if i > 1 else 1.0)
    return 0


if __name__ == "__main__":
    sys.exit(main())

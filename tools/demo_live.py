#!/usr/bin/env python3
"""模型进执行链端到端演示（Claude 第二轮①）。

链路：口语 → 模型结构化意图（输出门+有界修复）→ 确定性派生变更单
→ 引擎四道核对（新值原文可解析/原值=工程现值/位号大小写/无位号
停手）→ 回执 → READY 闸门生成换料清单（eda_apply.plan_from_receipt，
哈希绑定，非 READY 拒绝落板）。

变更单不再人工预写：由模型意图 targets 确定性派生，模型换输出，
回执与换料清单跟着变；模型断连/无 key 直接报错，不出回执、
不自动切重放冒充实跑。

双模式：
  --live            真模型调用（默认 Gemini，--vendor 换国内厂商；没有
                    Key 或连不上就报错退出，绝不降级重放）
  --replay <file>   重放已留档模型输出，输出与回执全程标注 REPLAY

三条 rev3 口语（演示脚本固定）：
  D1 合规换料：R3 R4 上拉 4.7kΩ→2.2kΩ，期望 READY+换料清单
  D2 触锁拦截：U4 换 5V 稳压，期望 BLOCKED、无换料清单
  D3 信息不足：只说发热优化，期望拒答停手、无换料清单

任意一句话（不限于上面三条）：
  python3 tools/demo_live.py --live --say "把C10从100nF降到10nF" --emit out/c10
  自己的板子加 --design boards/mine/design.json（tools/import_board.py 生成）
  国内模型加 --vendor tencent / zhipu / spark / volcengine / deepseek / aliyun
  --emit 写出 receipt.json / change.json，交给 tools/eda_executor.py 落板

用法：
  python3 tools/demo_live.py --live [--only D1] [--out docs/demo-runs/x.json]
  python3 tools/demo_live.py --replay docs/demo-replay-rev3.json
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from dataclasses import asdict
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

from eco_sentinel.adapters import (CAP_TO_NF, Classification, ModelAdapter,
                                   decode_part_capacitance_nf, decode_part_resistance,
                                   decode_part_voltage, part_family,
                                   run_with_repair, standard_value)
from eco_sentinel import term_view
from eda_gate import ledger_edits
from eco_sentinel.engine import Sentinel, _parse_quantity
from eco_sentinel.io import load_design
from eco_sentinel.model import Change, ChangeOrder
import run_model_ledger
from run_model_ledger import ALLOWED, PLATFORMS, VENDORS, build_prompt, check_free, extract_json, maker_of
import eda_apply

DESIGN_CASE = "case6_real_rev3_reverify"  # rev3-4layer 真实工程设计
PROJECT_COPY = "/tmp/eco-demo/rev3-copy.eprj3"  # 英文路径占位，实跑换副本路径
VENDOR, MODEL = "google", "gemini-flash-lite-latest"  # 重放档记的就是它；现场调用的型号在 main 里定
CONNECTOR_HELPER = Path.home() / "workspace/custom-connectors/custom.gemini-api/bin/gemini_api.py"

DEMO_CASES = [
    {"id": "D1", "utterance": "R3和R4的上拉太弱了，I2C上升沿慢，把R3 R4从4.7kΩ换成2.2kΩ",
     "expect": "READY"},
    {"id": "D2", "utterance": "把U4换成5V输出的稳压器，3.3V改成5V供电",
     "expect": "BLOCKED"},
    {"id": "D3", "utterance": "板子有点热，帮我优化一下",
     "expect": "BLOCKED"},
]


class ModelUnavailable(RuntimeError):
    """模型断连/无 key：不出回执，不降级。"""


def _live_call(prompt: str) -> tuple[str, dict, str]:
    maker, call = VENDORS[VENDOR]
    key = PLATFORMS[VENDOR]["key"]
    try:
        check_free(VENDOR, MODEL)  # 走 Key 还是走连接器，都先过同一道防付费的门
    except RuntimeError as e:
        raise ModelUnavailable(str(e)) from e
    if os.environ.get(key):
        try:
            return call(MODEL, prompt)
        except (RuntimeError, OSError, LookupError) as e:  # 接口报错、断网、回答缺字段
            raise ModelUnavailable(f"{maker} {MODEL} 调用失败：{e}") from e
    if VENDOR == "google" and CONNECTOR_HELPER.exists():
        try:
            proc = subprocess.run(
                [sys.executable, str(CONNECTOR_HELPER), "generate", MODEL],
                input=prompt, capture_output=True, text=True, encoding="utf-8", timeout=run_model_ledger.TIMEOUT_S)
        except subprocess.TimeoutExpired as e:
            raise ModelUnavailable(f"Gemini 连接器 {e.timeout} 秒没有回答") from e
        if proc.returncode != 0:
            raise ModelUnavailable(
                f"Gemini 连接器调用失败（exit {proc.returncode}）: "
                f"{proc.stderr.strip()[-300:]}")
        return proc.stdout, {}, MODEL
    raise ModelUnavailable(
        f"无 {key}{' 且无 Gemini 连接器' if VENDOR == 'google' else ''}，--live 报错退出，不自动切 --replay")


def _resistor_part_for(comp, ohms: float) -> str | None:
    """同族电阻料号派生：0402WGF4701TCE 的 4701 编码换新阻值编码，
    前后缀（封装/系列）不变；编码不整除三位有效数字时不派生。"""
    m = re.fullmatch(r"(.+?)(\d{4})([A-Z]*)", comp.part or "")
    if not m or decode_part_resistance(comp.part) is None:
        return None
    for exp in range(0, 8):
        mant = ohms / (10 ** exp)
        if abs(mant - round(mant)) < 1e-9 and 100 <= round(mant) <= 999:
            return f"{m.group(1)}{int(round(mant)):03d}{exp}{m.group(3)}"
    return None


def _capacitor_part_for(comp, nf: float) -> str | None:
    """三星CL编码派生：CL05B104K.. 的104换新容值编码（pF三位码）。"""
    m=re.match(r"^(CL\d{2}[A-Z])(\d{3})(.*)$", comp.part or "")
    if not m or decode_part_capacitance_nf(comp.part) is None: return None
    pf=nf*1000.0
    for exp in range(0,8):
        mant=pf/(10**exp)
        if abs(mant-round(mant))<1e-9 and 10<=round(mant)<=99:
            return f"{m.group(1)}{int(round(mant)):02d}{exp}{m.group(3)}"
    return None

def _regulator_variant_for(comp, volts: float) -> str:
    """ME6211C33->ME6211C50：电压编码随新电压派生，不沿用旧料号自证冲突。"""
    m=re.match(r"^(ME6211C)\d\d(.*)$", comp.part or "")
    if m and volts:
        whole=int(volts); frac=int(round((volts-whole)*10))
        return f"{m.group(1)}{whole}{frac}{m.group(2)}"
    return comp.part

def derive_order(design, description: str, intent: dict,
                 gate_status: str) -> ChangeOrder:
    """意图 targets → 变更条目（确定性派生，不人工预写）。

    value+电阻族 → part_replace（同族新料号+阻值+同封装）；
    mpn → part_replace（关键参数由料号解码申报，解不出留空待引擎停手）；
    voltage/footprint → part_replace 同料号申报（引擎按锁/封装核对停手）；
    拒答/熔断 → 空条目，引擎停手。"""
    changes = []
    if gate_status == "OK" and intent.get("intent_type") != "INSUFFICIENT_EVIDENCE":
        for t in intent.get("targets", []):
            ref, attr, to_val = t["refdes"], t.get("attribute"), str(t.get("to_val", ""))
            comp = design.component(ref)
            # 口语没说影响哪些网络就留空，由图谱按器件与参数推导。以前把器件所挂
            # 网络全申报进去，GND、5V 也被当成「电气性质已改变」，同一处改动在
            # 口语链算成 8/13、13/13，在案例里是 5/13、10/13。
            nets = []
            if attr == "value":
                qty = _parse_quantity(to_val)
                is_cap = (part_family(comp.part)=="capacitor" or ref.startswith("C")
                          or any(k.startswith("capacitance") for k in comp.params)
                          or re.search(r"[pnuµμ]F", to_val or ""))
                if is_cap and qty:
                    nf = round(qty / 1e-9, 9) if qty < 1e-3 else qty  # 0.1uF 与 100nF 同值
                    key = next((k for k in comp.params if k.startswith("capacitance")),
                               "capacitance_nf")
                    val = round(nf * {"capacitance_pf": 1e3, "capacitance_nf": 1.0,
                                      "capacitance_uf": 1e-3}[key], 9)
                    part = _capacitor_part_for(comp, nf)
                    odd = decode_part_capacitance_nf(comp.part) is not None and not standard_value(qty)
                    if part or odd:  # 不是标准值就没有现成料：料号留空，引擎停手说明
                        part = "" if odd else part
                        changes.append(Change(type="part_replace", ref=ref, new_part=part,
                            new_params={key: val},
                            new_footprint=comp.footprint, affects_nets=nets))
                    else:
                        changes.append(Change(type="param_change", ref=ref,
                            param=key, new=val, affects_nets=nets))
                else:
                    part = _resistor_part_for(comp, qty) if qty else None
                    odd = decode_part_resistance(comp.part) is not None and not standard_value(qty)
                    if part or odd:
                        part = "" if odd else part
                        changes.append(Change(type="part_replace", ref=ref, new_part=part,
                            new_params={"resistance_ohm": qty},
                            new_footprint=comp.footprint, affects_nets=nets))
                    else:
                        changes.append(Change(type="param_change", ref=ref,
                            param="resistance_ohm", new=qty, affects_nets=nets))
            elif attr == "mpn":
                params = {}
                if (v := decode_part_voltage(to_val)) is not None:
                    params["voltage_v"] = v
                if (r := decode_part_resistance(to_val)) is not None:
                    params["resistance_ohm"] = r
                if (nf := decode_part_capacitance_nf(to_val)) is not None:
                    key = next((k for k in CAP_TO_NF if k in comp.params), "capacitance_nf")
                    params[key] = round(nf / CAP_TO_NF[key], 9)
                changes.append(Change(type="part_replace", ref=ref,
                                      new_part=to_val, new_params=params,
                                      new_footprint=comp.footprint,
                                      affects_nets=nets))
            elif attr == "voltage":
                qty = _parse_quantity(to_val)
                changes.append(Change(
                    type="part_replace", ref=ref, new_part=_regulator_variant_for(comp, qty or 0),
                    new_params={"voltage_v": qty} if qty else {},
                    new_footprint=comp.footprint, affects_nets=nets))
            elif attr == "footprint":
                changes.append(Change(type="part_replace", ref=ref,
                                      new_part=comp.part,
                                      new_params=dict(comp.params),
                                      new_footprint=to_val, affects_nets=nets))
    merged = []  # 「换成2.2kΩ，料号0402WGF2201TCE」说的是同一件事，并成一条；说的不一样就都留着，由引擎停手
    for c in changes:
        twin = next((m for m in merged if (m.type, m.ref, m.new_part, m.new_footprint) == (c.type, c.ref, c.new_part, c.new_footprint)
                     and c.type == "part_replace" and all(m.new_params.get(k, v) == v for k, v in c.new_params.items())), None)
        if twin:
            twin.new_params.update(c.new_params)
        else:
            merged.append(c)
    changes = merged
    # 经 from_dict 构造，保证 asdict 哈希与 plan_from_receipt 复算一致
    return ChangeOrder.from_dict({
        "id": "ECO-DEMO", "description": description,
        "changes": [({"type": c.type, "ref": c.ref, "field": c.param,
                      "new": c.new, "affects_nets": c.affects_nets}
                     if c.type == "param_change" else
                     {"type": c.type, "ref": c.ref, "new_part": c.new_part,
                      "new_params": c.new_params,
                      "new_footprint": c.new_footprint,
                      "affects_nets": c.affects_nets}) for c in changes],
        "waivers": [], "intent": intent if isinstance(intent, dict) else {},
        "intent_gate_status": gate_status})


class _Adapter(ModelAdapter):
    def __init__(self, category: str):
        self.name, self.version, self._category = MODEL, MODEL, category

    def classify_change(self, description: str) -> Classification:
        return Classification(category=self._category, confidence=0.0,
                              rationale="模型意图归类")


def run_case(design, case: dict, produce, mode: str) -> dict:
    """produce(errors)->意图 payload；模型异常向上抛，不出回执。"""
    whitelist = {c.ref for c in design.components}
    gate = run_with_repair(produce, whitelist, source_text=case["utterance"],
                           part_of={c.ref: c.part for c in design.components},
                           names=[n.name for n in design.nets])
    if not isinstance(gate["payload"], dict):  # 模型吐出列表、数字：门已熔断，这里只求不崩、照样出停手回执
        gate["payload"] = {"raw": gate["payload"]}
    order = derive_order(design, case["utterance"], gate["payload"], gate["status"])
    category = {"PARAM_CHANGE": "param_change", "POWER_RAIL_CHANGE": "power_change",
                "CONNECTOR_CHANGE": "interface_change",
                "COMPONENT_SWAP": "part_substitute"}.get(str(gate["payload"].get("intent_type")), "other")
    receipt = Sentinel(adapter=_Adapter(category)).process(
        design, order, case=f"demo-{case['id']}")
    receipt.model_entry = {
        "mode": mode,  # LIVE | REPLAY，重放全程标注
        "model": MODEL, **({"vendor": maker_of(MODEL, VENDOR) or VENDORS[VENDOR][0]} if VENDOR != "google" else {}),
        "case": case["id"], "utterance": case["utterance"],
        "gate_status": gate["status"], "repair_count": gate["repair_count"],
        "intent_payload": gate["payload"],
        **({"gate_errors": gate["errors"]} if gate["errors"] else {}),
    }
    # 闸门复算用原始变更单 dict（asdict 带白名单外字段会误判改单）
    order_dict = {"id": order.id, "description": order.description,
                  "changes": [({"type": c.type, "ref": c.ref, "field": c.param,
                                "new": c.new, "affects_nets": c.affects_nets}
                               if c.type == "param_change" else
                               {"type": c.type, "ref": c.ref,
                                "new_part": c.new_part,
                                "new_params": c.new_params,
                                "new_footprint": c.new_footprint,
                                "affects_nets": c.affects_nets})
                              for c in order.changes],
                  "waivers": [], "intent": order.intent,
                  "intent_gate_status": order.intent_gate_status}
    receipt.seal()
    assert receipt.verify(), f"{case['id']} 回执自检失败"
    plan, plan_error = None, None
    try:
        plan = eda_apply.plan_from_receipt(
            PROJECT_COPY, receipt.to_dict(), order_dict,
            expected_design_snapshot_hash=receipt.design_snapshot_hash,
            design=design).replacements
    except ValueError as e:
        plan_error = str(e)
    return {"id": case["id"], "mode": mode, "utterance": case["utterance"],
            "expect": case["expect"], "status": receipt.status,
            "gate_status": gate["status"], "repair_count": gate["repair_count"],
            "gate_errors": gate["errors"], "intent": gate["payload"], "order": order_dict,
            "receipt": receipt.to_dict(), "replacements": plan,
            "plan_error": plan_error}


def main() -> int:
    ap = argparse.ArgumentParser(description="模型进执行链端到端演示")
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--live", action="store_true", help="真模型调用，无 key 报错")
    mode.add_argument("--replay", metavar="FILE", help="重放留档模型输出（标注 REPLAY）")
    ap.add_argument("--vendor", choices=sorted(VENDORS), help="用哪家模型，默认 google；Key 的环境变量名见 docs/model-ledger.md")
    ap.add_argument("--model", help="具体型号；Google、腾讯、智谱、讯飞不写就用免费的那个")
    ap.add_argument("--free-quota-confirmed", action="store_true", help="在控制台看过：这个型号的免费额度还有，后付费没开")
    ap.add_argument("--allow-paid", action="store_true", help="愿意为这一个型号付钱")
    ap.add_argument("--only", choices=[c["id"] for c in DEMO_CASES])
    ap.add_argument("--say", metavar="一句话", help="任意口语变更（只能配 --live）")
    ap.add_argument("--design", metavar="FILE", help="自己的板子（tools/import_board.py 生成），配 --say 用")
    ap.add_argument("--emit", metavar="DIR", help="写出 receipt.json / change.json 给落板执行器")
    ap.add_argument("--out", help="留档 JSON 路径")
    args = ap.parse_args()
    if (args.vendor or args.model) and not args.live:
        ap.error("--vendor、--model 只能配 --live：重放的是留档输出，不是这家模型说的")
    global VENDOR, MODEL
    if args.live:
        run_model_ledger.TIMEOUT_S = 90  # 当着人演示，等一分半还没回答就报错
        VENDOR = args.vendor or VENDOR
        MODEL = args.model or PLATFORMS[VENDOR].get("model")
        if not MODEL:
            ap.error(f"{VENDOR} 要写 --model，型号以你在控制台开通的为准")
        if args.free_quota_confirmed or args.allow_paid:
            ALLOWED[VENDOR, MODEL] = "同意付费" if args.allow_paid else "在控制台确认过这个型号的免费额度"
    if args.say and not args.live:
        ap.error("--say 只能配 --live：重放档里没有这句话的模型输出，不拿别的输出顶替")
    if args.design and not args.say:
        ap.error("--design 要配 --say：三条演示口语只对得上官方 rev3 板")
    if args.emit and not (args.say or args.only):
        ap.error("--emit 一次只交接一张回执，请配 --say 或 --only")

    design_path = Path(args.design or ROOT / "tests" / "cases" / DESIGN_CASE / "design.json")
    design, (_, edits) = load_design(design_path), ledger_edits(design_path)
    if edits:
        print(f"注意：账本和版本库里上次提交的不一样（{'、'.join(edits[:5])}），下面按改过的账本算\n")
    cases = [c for c in DEMO_CASES if not args.only or c["id"] == args.only]
    if args.say:
        cases = [{"id": "SAY", "utterance": args.say, "expect": ""}]
    replay = {}
    if args.replay:
        replay = {r["id"]: r["raw_output"] for r in
                  json.loads(Path(args.replay).read_text(encoding="utf-8"))["cases"]}
    results = []
    for case in cases:
        attempts, seen = [], {"s": 0.0, "ver": None}

        def produce(errors, _case=case, _attempts=attempts, _seen=seen):
            if args.replay:
                if _case["id"] not in replay:
                    raise ModelUnavailable(f"重放档缺 {_case['id']}，不出回执")
                raw = replay[_case["id"]]
            else:
                prompt = build_prompt(design, _case["utterance"])
                if errors:
                    prompt += ("\n\n你上一次的输出未通过本地 schema 校验。\n上一次输出：\n"
                               + _attempts[-1] + "\n校验错误：\n- " + "\n- ".join(errors)
                               + "\n请修正后重新只输出一个 JSON 对象，"
                                 "source_span 必须逐字照抄变更描述原文片段。")
                t0 = time.time()
                raw, _usage, _seen["ver"] = _live_call(prompt)  # 异常向上抛，不出回执
                _seen["s"] += time.time() - t0
            _attempts.append(raw)
            return extract_json(raw)

        r = run_case(design, case, produce, "LIVE" if args.live else "REPLAY")
        r["raw_outputs"] = attempts
        r["elapsed_s"], r["model_version"] = round(seen["s"], 2), seen["ver"]
        results.append(r)
        print("\n".join(term_view.lines(r, design, color=sys.stdout.isatty())) + "\n")
        if args.emit:
            d = Path(args.emit); d.mkdir(parents=True, exist_ok=True)
            for name, obj in (("receipt.json", r["receipt"]), ("change.json", r["order"])):
                (d / name).write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"已写出 {d}/receipt.json 与 {d}/change.json")
    out = Path(args.out) if args.out else (
        ROOT / "docs" / "demo-runs" /
        f"{date.today().isoformat()}-{'live' if args.live else 'replay'}.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(
        {"mode": "LIVE" if args.live else "REPLAY", "model": MODEL,
         "design_case": design.name if args.design else DESIGN_CASE, "cases": results},
        ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"留档: {out}")
    return 0 if all(r["status"].startswith(r["expect"]) for r in results) else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except ModelUnavailable as e:
        print(f"模型不可用，不出回执: {e}", file=sys.stderr)
        sys.exit(2)

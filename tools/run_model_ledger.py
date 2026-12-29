#!/usr/bin/env python3
"""多模型台账实测运行器（J2）。

同一组冻结样例（docs/model-cases-12.json，12 题）、同一提示词、同一作品版本，逐家跑真实模型：
模型听懂自然语言变更、起草结构化 ECO 意图 JSON，输出过本地输出门
（schema 校验 + 原文回指 + 位号对账 + 量级检查，见 eco_sentinel/adapters.py），
校验失败把精确报错回灌模型定向修复，封顶 2 次，超限记 SCHEMA_REJECTED
失败关闭，不手工改模型输出凑 PASS。

用法（自备 Key，只从环境变量读，不写进留档）：
  GEMINI_API_KEY=... python3 tools/run_model_ledger.py --vendor google --model gemini-3.5-flash-lite --cost "¥0（免费层）"
  TOKENHUB_API_KEY=... python3 tools/run_model_ledger.py --vendor tencent --model hy3 --cost "¥0（免费额度）"
  其他 OpenAI 兼容接口：--base-url 地址 --key-env 环境变量名 --maker 模型厂商 --platform 平台
  中途限流停下的，额度恢复后加 --resume 留档文件，接着跑没答过的题（答过的不重跑）
  python3 tools/run_model_ledger.py --summary   # 按模型厂商汇总，看哪几家可以申报

判分全对（Claude P1）：类别+位号+属性+新值（归一化）+回执状态全对才 hit，
任一不对记 FAIL 并在 score_detail 逐项留痕；HTTP 429/503 服务故障退避重试
（5/15/45s、封顶3次、留痕 transport_retries），答错不重跑。
原始输出、每轮修复、Token/耗时与引擎回执（含 model_entry 预测/期望/命中）
写入 docs/model-runs/<日期>-<vendor>-<model>.json，台账行打印到 stdout，
人工核对后填入 docs/model-ledger.md（12 列定版字段）。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import date
from functools import partial
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from eco_sentinel.adapters import (Classification, ModelAdapter, _parse_quantity, decode_part_voltage,
                                   part_family, run_with_repair)
from eco_sentinel.engine import Sentinel
from eco_sentinel.io import load_change_order, load_design

def load_cases() -> list:
    """冻结样例集 v2（12 题）：预期归类先于实测写定，集哈希防事后改题。"""
    data = json.loads((ROOT / "docs/model-cases-12.json").read_text(encoding="utf-8"))
    return data["entries"]

# 意图枚举 -> 台账归类枚举（docs/model-ledger.md 预期列口径）
INTENT_TO_CATEGORY = {
    "PARAM_CHANGE": "param_change",
    "POWER_RAIL_CHANGE": "power_change",
    "CONNECTOR_CHANGE": "interface_change",
    "COMPONENT_SWAP": "part_substitute",
    "INSUFFICIENT_EVIDENCE": "INSUFFICIENT_EVIDENCE",
}

# 判分全对期望（P1）：(refdes, attribute, 归一化新值) 集合 + 回执状态。
# 冻结集描述不变，此表为判分口径扩展；C8 变更单在台账内补双变更（见下）。
EXPECTED_TARGETS = {
    "C1": ({("R3", "value", "470")}, "READY"),
    "C2": ({("U2", "voltage", "5V")}, "BLOCKED_PENDING_SIGNOFF"),
    "C3": ({("J1", "mpn", "TYPEC-31-M-17")}, "READY_WITH_WAIVER"),
    "C4": ({("U2", "mpn", "TLV1117-3.3")}, "READY"),
    "C5": ({("R3", "value", "470")}, "READY"),
    "C6": ({("U2", "voltage", "5V")}, "BLOCKED_PENDING_SIGNOFF"),
    "C7": ({("J1", "mpn", "TYPEC-31-M-17")}, "READY_WITH_WAIVER"),
    # C2 在合成工程里没有登记容值，引擎对不上现值必停手：标准答案也只能是 BLOCKED
    "C8": ({("R3", "value", "470"), ("C2", "value", "1uF")}, "BLOCKED_PENDING_SIGNOFF"),
    "C9": (set(), "BLOCKED_PENDING_SIGNOFF"),
    "C10": (set(), "BLOCKED_PENDING_SIGNOFF"),
    "C11": ({("R3", "value", "470")}, "READY"),
    "C12": ({("U2", "voltage", "5V")}, "BLOCKED_PENDING_SIGNOFF"),
}

def _norm_val(v, attr: str = "") -> str:
    """量值按数值比（1uF = 1000nF = 1µF，5V = 5.0V），料号按文本比。"""
    q = _parse_quantity(str(v or "")) if attr in ("value", "voltage") else None
    return f"{q:.6g}" if q is not None else str(v or "").upper().replace(" ", "")

def _canon_target(t: dict) -> tuple:
    """换稳压器可以报电压也可以报料号，料号能解出电压时按电压比（C2/C6/C12）。"""
    ref, attr, val = str(t.get("refdes", "")).upper(), str(t.get("attribute", "")), t.get("to_val")
    if attr == "mpn" and part_family(str(val or "")) == "regulator":
        v = decode_part_voltage(str(val or ""))
        if v is not None and abs(v - 3.3) > 1e-9:  # 同压替代料仍按料号比（C4）
            return ref, "voltage", _norm_val(f"{v}V", "voltage")
    return ref, attr, _norm_val(val, attr)


def score_case(case_id, actual, payload, receipt_status):
    exp_targets, exp_status = EXPECTED_TARGETS[case_id]
    exp_targets = {(r, a, _norm_val(v, a)) for r, a, v in exp_targets}
    got = set()
    if isinstance(payload, dict):
        got = {_canon_target(t) for t in payload.get("targets") or [] if isinstance(t, dict)}
    detail = {
        "targets_expected": sorted(map(list, exp_targets)),
        "targets_got": sorted(map(list, got)),
        "targets_ok": got == exp_targets,
        "receipt_expected": exp_status,
        "receipt_got": receipt_status,
        "receipt_ok": receipt_status == exp_status,
    }
    return detail

RETRYABLE_HTTP = (429, 503)
RETRY_BACKOFF_S = (5, 15, 45)

def call_with_backoff(call, model, prompt, sleep=time.sleep):
    """429/503 退避重试留痕；其他错误立即抛（答错/付费墙不重试）。"""
    retries = []
    for i in range(len(RETRY_BACKOFF_S) + 1):
        try:
            return call(model, prompt), retries
        except RuntimeError as e:
            m = re.search(r"HTTP (\d{3})", str(e))
            code = int(m.group(1)) if m else None
            if code not in RETRYABLE_HTTP or i == len(RETRY_BACKOFF_S):
                raise
            wait = RETRY_BACKOFF_S[i]
            retries.append({"http": code, "wait_s": wait, "attempt": i + 1})
            sleep(wait)

PROMPT_TEMPLATE = """你是硬件 ECO 改版意图解析器。把一条自然语言变更描述解析为结构化 ECO 意图 JSON。
只输出一个 JSON 对象，不要 Markdown 代码围栏，不要任何解释文字。

intent_type 只能取以下枚举之一：
- PARAM_CHANGE：同一器件的参数值变化（如阻值、容值），不换料号、不改电源轨电压、不换连接器
- POWER_RAIL_CHANGE：电源轨/供电电压发生变化（即使通过换稳压器变体实现，也归此类）
- CONNECTOR_CHANGE：连接器/接口器件换型号或接口变更（连接器换型归此类，不归 COMPONENT_SWAP）
- COMPONENT_SWAP：非连接器器件因停产、缺货等换替代料，功能与关键参数保持不变
- INSUFFICIENT_EVIDENCE：信息不足，无法确定意图（须带 missing_info 字符串数组）

非拒答时输出格式：
{{"intent_type": "...", "targets": [{{"refdes": "位号", "attribute": "value|voltage|footprint|mpn", "from_val": "变更前值", "to_val": "变更后值", "source_span": "变更描述原文片段"}}], "rationale": "不超过100字的理由"}}

规则：
- refdes 必须来自下方当前 BOM 的位号；描述里只写料号没写位号时，按 BOM 料号对应到位号。
- attribute 选择：参数值变化用 value，电压变化用 voltage，换料号用 mpn，封装变化用 footprint。
- from_val 取变更前的值（描述未写时从 BOM 现值取），to_val 取变更后的值；value/voltage 的值须带单位（如 330Ω、3.3V）。
- source_span 必须是变更描述的原文子串，逐字照抄，不得改写。
- 描述中提到的每个位号都必须出现在 targets 中。

当前 BOM（位号 | 料号 | 值 | 封装）：
{bom}

变更描述：{description}
"""


def build_prompt(design, description: str) -> str:
    bom = "\n".join(
        f"{c.ref} | {c.part} | {c.value} | {c.footprint}" for c in design.components
    )
    return PROMPT_TEMPLATE.format(bom=bom, description=description)


def extract_json(text: str):
    """从模型原始输出抽 JSON 对象；抽不出返回带标记的 dict 交输出门拒绝。"""
    s = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S).strip()  # 推理模型把草稿写在正文里
    s = re.sub(r"^```(?:json)?\s*", "", s)
    s = re.sub(r"\s*```$", "", s)
    start, end = s.find("{"), s.rfind("}")
    if start < 0 or end < start:
        return {"_unparseable_raw": s[:500]}
    try:
        return json.loads(s[start : end + 1])
    except json.JSONDecodeError:
        return {"_unparseable_raw": s[:500]}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        raise RuntimeError("redirect refused, verify the endpoint")


def http_post_json(url: str, payload: dict, headers: dict, timeout: int = 120) -> dict:
    """默认传输层：环境变量 Key 直连。本地安全凭据注入时由驱动脚本替换此函数，
    请求 URL/载荷/表头结构保持一致。"""
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", **headers},
        method="POST",
    )
    try:
        with urllib.request.build_opener(_NoRedirect()).open(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")[:500]
        raise RuntimeError(f"HTTP {e.code} {url}: {body}") from e


GOOGLE_LIVE = "gemini-3.5-flash-lite"  # 现场演示默认用它，必须在免费清单里
GOOGLE_FREE = {GOOGLE_LIVE}


def call_google(model: str, prompt: str) -> tuple[str, dict, str]:
    if model not in GOOGLE_FREE and os.environ.get("ECO_ALLOW_PAID") != "1":
        raise RuntimeError(f"{model} 不在 Google 已核对的免费清单里，拒绝调用（防付费）；"
                           "确认愿意付费再设 ECO_ALLOW_PAID=1")
    key = os.environ.get("GEMINI_API_KEY", "")
    headers = {"x-goog-api-key": key} if key else {}
    data = http_post_json(
        f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
        {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0},
        },
        headers,
    )
    parts = data["candidates"][0]["content"]["parts"]
    text = "".join(p.get("text", "") for p in parts)
    usage_raw = data.get("usageMetadata", {})
    usage = {
        "prompt_tokens": usage_raw.get("promptTokenCount"),
        "completion_tokens": usage_raw.get("candidatesTokenCount"),
        "total_tokens": usage_raw.get("totalTokenCount"),
    }
    return text, usage, data.get("modelVersion", model)


# 平台只是通道，兼容厂商数按「模型厂商」计：同一家模型从两个平台调用仍只算一家。
# free：读过官方价格页、确认不花钱的模型；不在表内的先拒绝，确认愿意付费再设 ECO_ALLOW_PAID=1。
# 没写 free 的平台是按账号送额度，用完即停还是转付费以控制台为准（2026-12-29 核对）。
# model：现场演示 demo_live.py 不写 --model 时用的免费型号；台账一律要写明型号。
PLATFORMS = {
    "aliyun": {"maker": "阿里云通义", "platform": "阿里云百炼", "key": "DASHSCOPE_API_KEY",
               "url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
               "free": {"qwen3-vl-plus", "qwen-vl-ocr", "qwen-plus-character", "qwen3-vl-embedding", "qwen3-vl-rerank"}},
    "tencent": {"maker": "腾讯混元", "platform": "腾讯 TokenHub", "key": "TOKENHUB_API_KEY", "model": "hy3",
                "url": "https://tokenhub.tencentmaas.com/v1", "free": {"hy3"}},
    # 火山免费额度逐模型发放、型号以开通页为准，表里不写死型号：
    # 跑前须在控制台开「安心体验/用完即停」并确认该模型免费额度在账，
    # 再设 ECO_FREE_QUOTA_CONFIRMED=1 放行，否则拒绝（防后付费扣款）。
    "volcengine": {"maker": "字节豆包", "platform": "火山方舟", "key": "ARK_API_KEY",
                   "url": "https://ark.cn-beijing.volces.com/api/v3", "quota_confirm": True},
    "zhipu": {"maker": "智谱", "platform": "智谱开放平台", "key": "ZHIPU_API_KEY", "model": "glm-4.7-flash",
              "url": "https://open.bigmodel.cn/api/paas/v4", "free": {"glm-4.7-flash"}},
    "spark": {"maker": "讯飞星火", "platform": "讯飞开放平台", "key": "SPARK_API_KEY", "model": "lite",
              "url": "https://spark-api-open.xf-yun.com/v1", "free": {"lite"}},
    "deepseek": {"maker": "DeepSeek", "platform": "DeepSeek 开放平台", "key": "DEEPSEEK_API_KEY",
                 "url": "https://api.deepseek.com", "free": set()},
}


def call_openai(vendor: str, model: str, prompt: str) -> tuple[str, dict, str]:
    """OpenAI 兼容接口，国内各家通用。"""
    p = PLATFORMS[vendor]
    if p.get("quota_confirm") and os.environ.get("ECO_FREE_QUOTA_CONFIRMED") != "1" \
            and os.environ.get("ECO_ALLOW_PAID") != "1":
        raise RuntimeError(f"{p['platform']}免费额度逐模型发放：先在控制台开安心体验/用完即停、"
                           "确认该模型免费额度在账，再设 ECO_FREE_QUOTA_CONFIRMED=1（防后付费扣款）")
    if "free" in p and model not in p["free"] and os.environ.get("ECO_ALLOW_PAID") != "1":
        raise RuntimeError(f"{model} 不在{p['platform']}已核对的免费清单里，拒绝调用（防付费）；"
                           "确认愿意付费再设 ECO_ALLOW_PAID=1")
    key = os.environ.get(p["key"], "")
    base = os.environ.get("DASHSCOPE_BASE_URL", p["url"]) if vendor == "aliyun" else p["url"]
    data = http_post_json(f"{base.rstrip('/')}/chat/completions",
                          {"model": model, "messages": [{"role": "user", "content": prompt}], "temperature": 0},
                          {"Authorization": f"Bearer {key}"} if key else {})
    usage = data.get("usage") or {}
    return (data["choices"][0]["message"].get("content") or "",
            {k: usage.get(k) for k in ("prompt_tokens", "completion_tokens", "total_tokens")},
            data.get("model") or model)


VENDORS = {"google": ("Google", call_google),
           **{v: (p["maker"], partial(call_openai, v)) for v, p in PLATFORMS.items()}}


class _FixedAdapter(ModelAdapter):
    """把模型归类结果喂给引擎出回执；意图已进执行链对账（拒答/
    漏项/值不一致停手），归类仅作台账预测列。"""

    def __init__(self, name: str, version: str, category: str):
        self.name = name
        self.version = version
        self._category = category

    def classify_change(self, description: str) -> Classification:
        return Classification(category=self._category, confidence=0.0, rationale="模型意图归类")


def _write_archive(out: Path, archive: dict) -> None:
    archive["hits"] = sum(1 for r in archive["cases"] if r["hit"])
    archive["archive_sha256"] = hashlib.sha256(
        json.dumps({k: v for k, v in archive.items() if k != "archive_sha256"},
                   ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(archive, ensure_ascii=False, indent=2), encoding="utf-8")


def run_vendor(vendor: str, model: str, commit_sha: str,
               out_dir: Path | None = None, interval_s: float = 5.0,
               cost: str = "未填", command: str = "", resume: dict | None = None) -> dict:
    """逐题落盘（第二轮问三）：每题跑完即写档，中途 429 已跑题
    不白跑，complete=False 如实标注未跑满；题间隔防每分钟限流。
    resume：上次没跑满的留档，只补没答过的题，答过的一律不重跑。"""
    command = command or f"python3 tools/run_model_ledger.py --vendor {vendor} --model {model}"
    vendor_label, call = VENDORS[vendor]
    run_date = date.today().isoformat()
    cases = load_cases()
    if resume:
        same = {"vendor_key": vendor, "model": model, "commit_sha": commit_sha}
        diff = [k for k, v in same.items() if resume.get(k) != v]
        if diff:
            raise ValueError(f"续跑的留档和这次不是同一份作品/模型（{'、'.join(diff)} 不同），不能拼成一轮")
    results = list((resume or {}).get("cases", []))
    done = {r["case"] for r in results}
    archive = {
        "vendor": vendor_label,
        "vendor_key": vendor,
        "platform": PLATFORMS.get(vendor, {}).get("platform", "Google AI Studio" if vendor == "google" else ""),
        "model": model,
        "commit_sha": commit_sha,
        "run_date": run_date,
        "resumed_from": (resume or {}).get("run_date", ""),
        "cost": cost,
        "run_command": command,
        "case_set": "docs/model-cases-12.json v2-12case-20261216",
        "complete": False,
        "cases": results,
    }
    out = (out_dir or ROOT / "docs" / "model-runs") / f"{run_date}-{vendor}-{re.sub(r'[^A-Za-z0-9._-]+', '_', model)}.json"
    for idx, entry in enumerate(e for e in cases if e["id"] not in done):
        if idx and interval_s:
            time.sleep(interval_s)
        case_id, case_name = entry["id"], entry["design_case"]
        case_dir = ROOT / "tests" / "cases" / case_name
        design = load_design(case_dir / "design.json")
        order = load_change_order(case_dir / "change.json")
        order.description = entry["description"]
        if case_id == "C8":
            # 描述含双变更，case1 变更单只有 R3；台账补齐 C2 变更，
            # 否则意图对账必 BLOCKED、判分回执口径失真（Claude P1 C8 例）。
            from eco_sentinel.model import Change
            if not any(c.ref == "C2" for c in order.changes):
                order.changes.append(Change(ref="C2", type="param_change",
                    param="capacitance_nf", old=100, new=1000, affects_nets=[]))
        expected = entry["expected_category"]
        whitelist = {c.ref for c in design.components}
        base_prompt = build_prompt(design, order.description)
        attempts = []

        def produce(errors, _base=base_prompt):
            if not errors:
                prompt = _base
            else:
                prev = attempts[-1]["raw_output"] if attempts else ""
                prompt = (
                    _base
                    + "\n\n你上一次的输出未通过本地 schema 校验。\n上一次输出：\n"
                    + prev
                    + "\n校验错误：\n- "
                    + "\n- ".join(errors)
                    + "\n请修正后重新只输出一个 JSON 对象，source_span 必须逐字照抄变更描述原文片段。"
                )
            t0 = time.time()
            (raw, usage, model_version), transport_retries = call_with_backoff(call, model, prompt)
            elapsed = time.time() - t0
            attempts.append(
                {
                    "prompt": prompt,
                    "raw_output": raw,
                    "usage": usage,
                    "elapsed_s": round(elapsed, 3),
                    "model_version": model_version,
                    "transport_retries": transport_retries,
                }
            )
            return extract_json(raw)

        gate = run_with_repair(produce, whitelist, source_text=order.description,
                               part_of={c.ref: c.part for c in design.components},
                               names=[n.name for n in design.nets])
        if gate["status"] == "OK":
            intent = gate["payload"].get("intent_type", "")
            actual = INTENT_TO_CATEGORY.get(intent, intent)
        else:
            actual = "SCHEMA_REJECTED"
        category_ok = actual == expected

        adapter = _FixedAdapter(
            name=model,
            version=attempts[-1]["model_version"] if attempts else model,
            category=actual if actual in ("param_change", "power_change", "interface_change", "part_substitute") else "other",
        )
        # 模型意图进执行链（P0-1）：拒答/熔断/漏项时回执停手，
        # 不得再出现「模型已拒答、回执却 READY」。
        order.intent = gate["payload"] if isinstance(gate["payload"], dict) else {}
        order.intent_gate_status = gate["status"]
        receipt = Sentinel(adapter=adapter).process(design, order, case=case_name)
        receipt.model_entry = {
            "vendor": vendor_label,
            "model": model,
            "model_version": adapter.version,
            "case": case_id,
            "case_name": case_name,
            "predicted": actual,
            "expected": expected,
            "hit": False,  # 判分全对后回填
            "gate_status": gate["status"],
            "repair_count": gate["repair_count"],
            "gate_errors": gate["errors"],
            "intent_payload": gate["payload"],
            "run_command": command,
        }
        score_detail = score_case(case_id, actual, gate["payload"], receipt.status)
        score_detail["category_ok"] = category_ok
        hit = category_ok and score_detail["targets_ok"] and score_detail["receipt_ok"]
        receipt.model_entry["hit"] = hit
        receipt.model_entry["score_detail"] = score_detail
        receipt.seal()
        assert receipt.verify(), f"{case_id} 回执自检失败"

        total_elapsed = round(sum(a["elapsed_s"] for a in attempts), 3)
        tokens_in = sum(a["usage"].get("prompt_tokens") or 0 for a in attempts)
        tokens_out = sum(a["usage"].get("completion_tokens") or 0 for a in attempts)
        results.append(
            {
                "case": case_id,
                "case_name": case_name,
                "description": order.description,
                "expected": expected,
                "actual": actual,
                "hit": hit,
                "score_detail": score_detail,
                "gate_status": gate["status"],
                "repair_count": gate["repair_count"],
                "gate_errors": gate["errors"],
                "elapsed_s": total_elapsed,
                "tokens_in": tokens_in,
                "tokens_out": tokens_out,
                "attempts": attempts,
                "receipt": receipt.to_dict(),
            }
        )
        print(
            f"{case_id} {case_name}: expected={expected} actual={actual} "
            f"hit={hit} repairs={gate['repair_count']} elapsed={total_elapsed}s "
            f"tokens={tokens_in}/{tokens_out} receipt={receipt.hash[:12]}"
        )
        _write_archive(out, archive)  # 逐题落盘，429 停跑不丢已跑题

    archive["complete"] = len(results) == len(cases)
    _write_archive(out, archive)
    print(f"留档: {out} sha256={archive['archive_sha256'][:12]} 命中 {archive['hits']}/{len(cases)}")
    return archive


def _wrong_pass(case: dict) -> bool:
    """改动或回执错了却放行。模型可以答错，这个数必须是 0。"""
    d = case["score_detail"]
    return str(d["receipt_got"]).startswith("READY") and not (d["targets_ok"] and d["receipt_ok"])


def summary(run_dir: Path | None = None) -> tuple[list, dict]:
    """(每份留档一行, {提交: 12 题跑满且全对的模型厂商})。一家模型厂商只计一次，不同提交不能相加。"""
    total, runs, passed = len(load_cases()), [], {}
    for f in sorted((run_dir or ROOT / "docs" / "model-runs").glob("*.json")):
        a = json.loads(f.read_text(encoding="utf-8")); cases = a["cases"]
        r = {"maker": PLATFORMS.get(a.get("vendor_key"), {}).get("maker") or a["vendor"], "platform": a.get("platform", "—"),
             "model": a["model"], "commit": a["commit_sha"], "date": a["run_date"], "ran": len(cases),
             "hits": sum(bool(c["hit"]) for c in cases),
             "wrong_pass": sum(map(_wrong_pass, cases)) if all("score_detail" in c for c in cases) else "旧口径没记"}
        runs.append(r)
        if r["ran"] == r["hits"] == total:
            passed.setdefault(r["commit"], set()).add(r["maker"])
    return runs, passed


def _same_code(commit: str) -> bool:
    """那次提交到现在，引擎、运行器、题目都没变过，成绩才算当前版本的。"""
    return subprocess.run(["git", "-C", str(ROOT), "diff", "--quiet", commit, "--", "eco_sentinel",
                           "tools/run_model_ledger.py", "docs/model-cases-12.json", "tests/cases"],
                          capture_output=True).returncode == 0


def _commit() -> str:
    """台账钉在哪个提交上由 git 说了算；代码改过没提交的不许跑正式台账。"""
    git = lambda *a: subprocess.run(["git", "-C", str(ROOT), *a], capture_output=True, text=True).stdout.strip()
    dirty = [x for x in git("status", "--porcelain").splitlines() if "docs/model-runs/" not in x]
    if dirty:
        raise SystemExit(f"工作区有 {len(dirty)} 处改动没提交，跑出来的成绩对不上任何版本：先提交或切到标签再跑")
    return git("rev-parse", "--short=7", "HEAD")


def main() -> int:
    ap = argparse.ArgumentParser(description="多模型台账实测（12 题冻结集）")
    ap.add_argument("--summary", action="store_true", help="汇总已有留档，不调用模型")
    ap.add_argument("--vendor", choices=sorted(VENDORS))
    ap.add_argument("--model", help="写具体版本，不收 -latest 这类会变的别名")
    ap.add_argument("--cost", default="未填", help="按控制台账单如实填，例如 ¥0（免费额度）")
    ap.add_argument("--base-url"); ap.add_argument("--key-env")
    ap.add_argument("--maker", help="模型是谁家的（不是平台）"); ap.add_argument("--platform", default="")
    ap.add_argument("--interval", type=float, default=5.0, help="题间隔秒数")
    ap.add_argument("--resume", metavar="FILE", help="接着上次没跑满的留档跑")
    args = ap.parse_args()
    if args.summary:
        runs, passed = summary()
        print("模型厂商 | 平台 | 模型 | 提交 | 日期 | 跑了 | 命中 | 答错却放行")
        for r in runs:
            print(" | ".join(str(r[k]) for k in ("maker", "platform", "model", "commit", "date", "ran", "hits", "wrong_pass")))
        now = {c for c in passed if _same_code(c)}
        for c, makers in passed.items():
            print(f"{c}  12 题全对 {len(makers)} 家：{'、'.join(sorted(makers))}"
                  + ("" if c in now else "（之后代码改过，不算当前版本）"))
        print(f"当前版本可申报 {max((len(passed[c]) for c in now), default=0)} 家")
        return 0
    vendor = args.vendor
    if args.base_url:
        if vendor or not (args.key_env and args.maker):
            ap.error("--base-url 要和 --key-env、--maker 一起给，且不与 --vendor 同用")
        vendor = "custom"
        PLATFORMS[vendor] = {"maker": args.maker, "platform": args.platform, "key": args.key_env, "url": args.base_url}
        VENDORS[vendor] = (args.maker, partial(call_openai, vendor))
    if not vendor or not args.model:
        ap.error("要给 --vendor（或 --base-url）和 --model")
    if args.model.endswith("-latest"):
        ap.error(f"{args.model} 是会变的别名，今天和下周可能不是同一个模型；请写具体版本")
    key = PLATFORMS[vendor]["key"] if vendor in PLATFORMS else "GEMINI_API_KEY"
    if not os.environ.get(key):
        ap.error(f"没有环境变量 {key}")
    command = "python3 tools/run_model_ledger.py " + (f"--vendor {vendor}" if args.vendor else
        f"--base-url {args.base_url} --key-env {args.key_env} --maker {args.maker} --platform {args.platform}") + f" --model {args.model}"
    resume = json.loads(Path(args.resume).read_text(encoding="utf-8")) if args.resume else None
    try:
        archive = run_vendor(vendor, args.model, _commit(), interval_s=args.interval,
                             cost=args.cost, command=command, resume=resume)
    except RuntimeError as e:
        print(f"停在半路：{e}\n答过的题已经落盘；额度恢复后加 --resume 那份留档接着跑", file=sys.stderr)
        return 2
    return 0 if archive["hits"] == len(load_cases()) else 1


if __name__ == "__main__":
    sys.exit(main())

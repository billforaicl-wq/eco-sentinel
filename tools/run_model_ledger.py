#!/usr/bin/env python3
"""多模型台账实测运行器（J2）。

同一组冻结样例（docs/model-cases-12.json，12 题）、同一提示词、同一作品版本，逐家跑真实模型：
模型听懂自然语言变更、起草结构化 ECO 意图 JSON，输出过本地输出门
（schema 校验 + 原文回指 + 位号对账 + 量级检查，见 eco_sentinel/adapters.py），
校验失败把精确报错回灌模型定向修复，封顶 2 次，超限记 SCHEMA_REJECTED
失败关闭，不手工改模型输出凑 PASS。

用法（自备 Key，只从环境变量读，不写进留档）：
  GEMINI_API_KEY=... python3 tools/run_model_ledger.py --vendor google --model gemini-3.5-flash-lite --cost "¥0（免费层）"
  TOKENHUB_API_KEY=... python3 tools/run_model_ledger.py --vendor tencent --model hy4 --free-quota-confirmed --cost "¥0（免费额度）"
  其他 OpenAI 兼容接口：--base-url 地址 --key-env 环境变量名 --maker 模型厂商 --platform 平台
  中途停下的，再跑一遍同一条命令：接着跑没答过的题，答过的不重跑；跑满过的不许再跑
  python3 tools/run_model_ledger.py --summary   # 从原始输出重新判分，按模型厂商汇总，看哪几家可以申报

花不花钱：官方页写明免费的型号直接跑。按账号送额度的平台，先在控制台看过这个型号的额度、
后付费没开，再加 --free-quota-confirmed。要付钱的加 --allow-paid。两个开关只管这一条命令、
这一个型号，不会带着别家一起放行。

判分全对（Claude P1）：类别+位号+属性+新值（归一化）+回执状态全对才 hit，
任一不对记 FAIL 并在 score_detail 逐项留痕；HTTP 429/503 服务故障退避重试
（5/15/45s、封顶3次、留痕 transport_retries），答错不重跑。
原始输出、每轮修复、Token/耗时与引擎回执（含 model_entry 预测/期望/命中）
写入 docs/model-runs/<日期>-<vendor>-<model>-<提交>.json，人工核对后填进 docs/model-ledger.md。
"""
from __future__ import annotations

import argparse
import hashlib
import http.client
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

CASES_SHA256 = "eee943eb305960d1698580fa6a2b6134a7ecb2076be672a22f1d1765442be260"  # 2026-12-16 冻结时写下的


def _sha(obj) -> str:
    return hashlib.sha256(json.dumps(obj, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def load_cases() -> list:
    """冻结样例集 v2（12 题）：预期归类先于实测写定，集哈希防事后改题。"""
    data = json.loads((ROOT / "docs/model-cases-12.json").read_text(encoding="utf-8"))
    if _sha({k: v for k, v in data.items() if k != "set_sha256"}) != CASES_SHA256:
        raise SystemExit("docs/model-cases-12.json 和冻结时的哈希对不上：题目被改过，成绩不能跟以前的比，不跑")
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
OUT_OF_QUOTA = re.compile(r"\b1113\b|insufficient_quota|FreeTierOnly|Arrear|欠费|余额不足", re.I)  # 也用 429 回，等多久都没用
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
            if code not in RETRYABLE_HTTP or i == len(RETRY_BACKOFF_S) or OUT_OF_QUOTA.search(str(e)):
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


TIMEOUT_S = 300  # 会先思考再回答的模型要等得久；现场演示 demo_live.py 改成 90


def http_post_json(url: str, payload: dict, headers: dict) -> dict:
    """默认传输层：环境变量 Key 直连。本地安全凭据注入时由驱动脚本替换此函数，
    请求 URL/载荷/表头结构保持一致。"""
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", **headers},
        method="POST",
    )
    try:
        with urllib.request.build_opener(_NoRedirect()).open(req, timeout=TIMEOUT_S) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")[:500]
        raise RuntimeError(f"HTTP {e.code} {url}: {body}") from e
    except (OSError, http.client.HTTPException, ValueError) as e:  # 断网、断线、超时、回了个网页
        raise RuntimeError(f"没拿到能读的回答（{type(e).__name__}：{str(e)[:120]}）{url}") from e


GOOGLE_LIVE = "gemini-3.5-flash-lite"  # 现场演示默认用它，必须在免费清单里

# free：官方页写明免费的型号，直接能跑。quota：按账号送额度的平台，写的是额度用完会怎样。两样都没写的要付钱。
# model：现场演示 demo_live.py 不写 --model 时用的型号；台账一律要写明型号。2026-12-29 读官方页核对。
PLATFORMS = {
    "google": {"maker": "Google", "platform": "Google AI Studio", "key": "GEMINI_API_KEY", "model": GOOGLE_LIVE,
               "free": {GOOGLE_LIVE}},
    "tencent": {"maker": "腾讯混元", "platform": "腾讯 TokenHub", "key": "TOKENHUB_API_KEY", "model": "hy3",
                "url": "https://tokenhub.tencentmaas.com/v1", "quota": "没开后付费时用完自动停，开了就按量扣钱"},
    "volcengine": {"maker": "字节豆包", "platform": "火山方舟", "key": "ARK_API_KEY",
                   "url": "https://ark.cn-beijing.volces.com/api/v3", "quota": "没开通付费时用完报错，开通了就按量扣钱"},
    "aliyun": {"maker": "阿里云通义", "platform": "阿里云百炼", "key": "DASHSCOPE_API_KEY",
               "url": "https://dashscope.aliyuncs.com/compatible-mode/v1", "quota": "默认用完就转按量付费，要先打开「免费额度用完即停」"},
    "zhipu": {"maker": "智谱", "platform": "智谱开放平台", "key": "ZHIPU_API_KEY", "model": "glm-4.7-flash",
              "url": "https://open.bigmodel.cn/api/paas/v4", "free": {"glm-4.7-flash"}},
    "spark": {"maker": "讯飞星火", "platform": "讯飞开放平台", "key": "SPARK_API_KEY", "model": "lite",
              "url": "https://spark-api-open.xf-yun.com/v1", "free": {"lite"}},
    "deepseek": {"maker": "DeepSeek", "platform": "DeepSeek 开放平台", "key": "DEEPSEEK_API_KEY",
                 "url": "https://api.deepseek.com"},
}
ALLOWED = {}  # {(平台, 型号): 谁怎么同意的}。只由这一条命令的开关写入，不读环境变量

# 模型是谁家的看型号，不看平台，也不看 --maker 怎么写：从腾讯 TokenHub 调 GLM，算智谱，不算腾讯。
MAKERS = {
    "腾讯混元": r"hy(?=[\d-])|hunyuan", "DeepSeek": r"deepseek", "智谱": r"(?:chat)?glm", "月之暗面 Kimi": r"kimi|moonshot",
    "MiniMax": r"minimax|abab", "小米 MiMo": r"mimo", "阶跃星辰": r"step(?:fun|-)", "阿里云通义": r"qwen|qwq|qvq",
    "字节豆包": r"doubao|seed-", "百度文心": r"ernie", "讯飞星火": r"spark|generalv3|4\.0ultra", "百川": r"baichuan",
    "零一万物": r"yi-", "商汤": r"sense(?:nova|chat)", "上海人工智能实验室": r"intern", "蚂蚁": r"[lr]ing-", "美团": r"longcat",
    "华为": r"pangu", "360": r"360", "昆仑万维": r"skywork", "Google": r"gemini|gemma", "OpenAI": r"(?:chat)?gpt|o[1-9](?:-|$)",
    "Anthropic": r"claude", "Meta": r"llama", "Mistral": r"(?:mi|mini|codes|magis|dev)stral|mixtral", "xAI": r"grok",
    "Microsoft": r"phi-", "NVIDIA": r"nemotron", "Cohere": r"command-", "Amazon": r"nova-",
}


def maker_of(model: str, vendor: str = "") -> str:
    """认得出、而且只认出一家才算数。认不出（或蒸馏模型带着两家的名字）返回空串：成绩照列，不计入可申报。"""
    found = [m for m, pat in MAKERS.items() if re.search(rf"(?<![a-z0-9])(?:{pat})", (model or "").lower())]
    if not found and vendor == "spark":
        return PLATFORMS["spark"]["maker"]  # 讯飞的型号就叫 lite
    return found[0] if len(found) == 1 else ""


def check_free(vendor: str, model: str) -> str:
    """每次真调用之前都过这一道，返回凭什么放行（写进留档）；不能确定不花钱就不发请求。"""
    p = PLATFORMS[vendor]
    if model in p.get("free", ()):
        return "官方页写明免费的型号"
    if (vendor, model) in ALLOWED:
        return ALLOWED[vendor, model]
    if p.get("quota"):
        raise RuntimeError(f"{p['platform']} 的免费额度按账号、按型号送，{p['quota']}。先在控制台看过 {model} 的额度还有、"
                           "后付费没开，再加 --free-quota-confirmed（防付费，只对这一个型号有效）")
    raise RuntimeError(f"{model} 不在 {p['platform'] or p['maker']} 已核对的免费清单里，拒绝调用（防付费）；"
                       "愿意付钱就加 --allow-paid，只对这一个型号有效")


def _first(data, key: str) -> dict:
    """取第一条回答；接口用 200 回了错误体、或者没有回答，就把它说的话原样报出来。"""
    rows = data.get(key) if isinstance(data, dict) else None
    if not isinstance(rows, list) or not rows or not isinstance(rows[0], dict):
        raise RuntimeError(f"接口没有给出回答：{json.dumps(data, ensure_ascii=False)[:300]}")
    return rows[0]


def call_google(model: str, prompt: str) -> tuple[str, dict, str]:
    check_free("google", model)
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
    top = _first(data, "candidates")
    text = "".join(p.get("text", "") for p in (top.get("content") or {}).get("parts") or [])
    usage_raw = data.get("usageMetadata", {})
    usage = {
        "prompt_tokens": usage_raw.get("promptTokenCount"),
        "completion_tokens": usage_raw.get("candidatesTokenCount"),
        "total_tokens": usage_raw.get("totalTokenCount"),
        "response_id": data.get("responseId"), "finish_reason": top.get("finishReason"), "temperature": 0,
    }
    return text, usage, data.get("modelVersion", model)


def call_openai(vendor: str, model: str, prompt: str) -> tuple[str, dict, str]:
    """OpenAI 兼容接口，国内各家通用。"""
    p = PLATFORMS[vendor]
    check_free(vendor, model)
    key = os.environ.get(p["key"], "")
    base = os.environ.get("DASHSCOPE_BASE_URL", p["url"]) if vendor == "aliyun" else p["url"]
    body = {"model": model, "messages": [{"role": "user", "content": prompt}], "temperature": 0}
    post = lambda: http_post_json(f"{base.rstrip('/')}/chat/completions", body, {"Authorization": f"Bearer {key}"} if key else {})
    try:
        data = post()
    except RuntimeError as e:
        if not re.search(r"HTTP 4(?:00|22)\b", str(e)) or "temperature" not in str(e).lower():
            raise
        del body["temperature"]  # 有的模型（如 Kimi K3 系列）只收固定温度，填 0 直接报错
        data = post()
    top, usage = _first(data, "choices"), data.get("usage") or {}
    return ((top.get("message") or {}).get("content") or "",
            {**{k: usage.get(k) for k in ("prompt_tokens", "completion_tokens", "total_tokens")},
             "response_id": data.get("id") or data.get("sid"), "finish_reason": top.get("finish_reason"),
             "temperature": body.get("temperature", "接口不收 0，用它自己的默认值")},
            data.get("model") or model)


VENDORS = {v: (p["maker"], call_google if v == "google" else partial(call_openai, v)) for v, p in PLATFORMS.items()}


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
    archive["archive_sha256"] = _sha({k: v for k, v in archive.items() if k != "archive_sha256"})
    out.parent.mkdir(parents=True, exist_ok=True)
    half = out.with_suffix(".tmp")
    half.write_text(json.dumps(archive, ensure_ascii=False, indent=2), encoding="utf-8")
    half.replace(out)  # 写到一半断电也不留半截文件


def judge(entry: dict, ask, vendor_label: str, model: str, command: str) -> dict:
    """一道题：ask(提示词) 给出一次模型回答，过输出门、进引擎、判分。现场跑和事后复算走的是这同一段。"""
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
    base_prompt = build_prompt(design, order.description)
    attempts = []

    def produce(errors):
        prompt = base_prompt if not errors else (
            base_prompt
            + "\n\n你上一次的输出未通过本地 schema 校验。\n上一次输出：\n"
            + (attempts[-1]["raw_output"] if attempts else "")
            + "\n校验错误：\n- "
            + "\n- ".join(errors)
            + "\n请修正后重新只输出一个 JSON 对象，source_span 必须逐字照抄变更描述原文片段。"
        )
        attempts.append(ask(prompt))
        return extract_json(attempts[-1]["raw_output"])

    gate = run_with_repair(produce, {c.ref for c in design.components}, source_text=order.description,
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
    return {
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
        "elapsed_s": round(sum(a.get("elapsed_s") or 0 for a in attempts), 3),
        "tokens_in": sum((a.get("usage") or {}).get("prompt_tokens") or 0 for a in attempts),
        "tokens_out": sum((a.get("usage") or {}).get("completion_tokens") or 0 for a in attempts),
        "attempts": attempts,
        "receipt": receipt.to_dict(),
    }


def _archives(run_dir: Path | None = None) -> list:
    found = []
    for f in sorted((run_dir or ROOT / "docs" / "model-runs").glob("*.json")):
        try:
            found.append((f, json.loads(f.read_text(encoding="utf-8"))))
        except ValueError as e:
            raise SystemExit(f"留档 {f.name} 读不出来（{e}），先处理它再跑") from e
    return found


def run_vendor(vendor: str, model: str, commit_sha: str,
               out_dir: Path | None = None, interval_s: float = 5.0,
               cost: str = "未填", command: str = "") -> dict:
    """逐题落盘（第二轮问三）：每题跑完即写档，中途 429 已跑题
    不白跑，complete=False 如实标注未跑满；题间隔防每分钟限流。
    同一个型号在同一份代码上只有一份成绩：没跑满的接着跑没答过的题，跑满的不许再跑。"""
    command = command or f"python3 tools/run_model_ledger.py --vendor {vendor} --model {model}"
    platform_maker, call = VENDORS[vendor]
    maker, today, cases = maker_of(model, vendor), date.today().isoformat(), load_cases()
    out_dir = out_dir or ROOT / "docs" / "model-runs"
    out = out_dir / f"{today}-{vendor}-{re.sub(r'[^A-Za-z0-9._-]+', '_', model)}-{commit_sha}.json"
    archive = {
        "vendor": maker or platform_maker,
        "vendor_key": vendor,
        "platform": PLATFORMS.get(vendor, {}).get("platform", ""),
        "model": model,
        "commit_sha": commit_sha,
        "run_date": today,
        "cost": cost,
        "billing": ALLOWED.get((vendor, model)) or (
            "官方页写明免费的型号" if model in PLATFORMS.get(vendor, {}).get("free", ()) else ""),
        "run_command": command,
        "case_set": "docs/model-cases-12.json v2-12case-20261216",
        "complete": False,
        "cases": [],
    }
    for f, old in _archives(out_dir):
        if (old.get("vendor_key"), old.get("model")) != (vendor, model) or not (
                old["commit_sha"] == commit_sha or _same_code(old["commit_sha"])):
            continue
        if old.get("complete"):
            raise ValueError(f"{model} 在这个版本上已经跑满过，命中 {old['hits']}/{len(cases)}，留档 {f.name}。答错不重跑")
        out, archive = f, old
        archive.setdefault("resumed_on", []).append(today)
        print(f"接着上次的跑：{f.name} 已经答过 {len(old['cases'])} 题，答过的不重跑")
    results, heard = archive["cases"], []

    def ask(prompt):
        t0 = time.time()
        (raw, usage, model_version), transport_retries = call_with_backoff(call, model, prompt)
        back = maker_of(model_version, vendor)
        if maker and back and back != maker:
            raise RuntimeError(f"请求的是 {maker} 的 {model}，接口回的却是 {back} 的 {model_version}，这份成绩不能算")
        usage = dict(usage)
        heard.append({
            "prompt": prompt,
            "raw_output": raw,
            "usage": usage,
            "elapsed_s": round(time.time() - t0, 3),
            "model_version": model_version,
            "transport_retries": transport_retries,
            **{k: usage.pop(k) for k in ("response_id", "finish_reason", "temperature") if k in usage},
        })
        return heard[-1]

    done = {r["case"] for r in results}
    for idx, entry in enumerate(e for e in cases if e["id"] not in done):
        if idx and interval_s:
            time.sleep(interval_s)
        heard.clear()
        try:
            r = judge(entry, ask, archive["vendor"], model, command)
        except BaseException:
            if heard:  # 这题已经拿到过回答、修到一半断了：下次从头答，但这几次回答照样留痕
                archive.setdefault("interrupted", []).append({"case": entry["id"], "attempts": list(heard)})
                _write_archive(out, archive)
            raise
        results.append(r)
        print(
            f"{r['case']} {r['case_name']}: expected={r['expected']} actual={r['actual']} "
            f"hit={r['hit']} repairs={r['repair_count']} elapsed={r['elapsed_s']}s "
            f"tokens={r['tokens_in']}/{r['tokens_out']} receipt={r['receipt']['hash'][:12]}"
        )
        _write_archive(out, archive)  # 逐题落盘，429 停跑不丢已跑题

    archive["complete"] = len(results) == len(cases)
    _write_archive(out, archive)
    print(f"留档: {out} sha256={archive['archive_sha256'][:12]} 命中 {archive['hits']}/{len(cases)}")
    return archive


def recount(archive: dict) -> int:
    """不信留档自己写的 hit：拿原始输出重新过门、进引擎、判分，返回对了几题。
    提示词和现在的不一样、或者夹着没用上的回答，那一题都不算。"""
    said, right = {c.get("case"): c for c in archive["cases"]}, 0
    for entry in load_cases():
        rows = iter((said.get(entry["id"]) or {}).get("attempts") or [])

        def ask(prompt):
            a = next(rows, None)
            if a is None or a.get("prompt") != prompt:
                raise LookupError(entry["id"])
            return a
        try:
            right += judge(entry, ask, archive["vendor"], archive["model"], "")["hit"] and next(rows, None) is None
        except LookupError:
            pass
    return right


def _wrong_pass(case: dict) -> bool:
    """改动或回执错了却放行。模型可以答错，这个数必须是 0。"""
    d = case["score_detail"]
    return str(d["receipt_got"]).startswith("READY") and not (d["targets_ok"] and d["receipt_ok"])


def summary(run_dir: Path | None = None) -> tuple[list, dict]:
    """(每份留档一行, {提交: 能算数的模型厂商})。一家模型厂商只计一次，不同版本的代码不能相加。"""
    ids, runs, passed, archives = sorted(e["id"] for e in load_cases()), [], {}, [a for _, a in _archives(run_dir)]
    same = {c: _same_code(c) for c in {a["commit_sha"] for a in archives}}
    version = lambda a: "当前" if same[a["commit_sha"]] else a["commit_sha"]
    flunked = {(version(a), a["model"]) for a in archives if len(a["cases"]) >= len(ids) and not all(c["hit"] for c in a["cases"])}
    for a in archives:
        cases, versions = a["cases"], [t.get("model_version") for c in a["cases"] for t in c.get("attempts") or []]
        maker = maker_of(a["model"], a.get("vendor_key")) or maker_of(versions[0] if versions else "")
        if a.get("archive_sha256") != _sha({k: v for k, v in a.items() if k != "archive_sha256"}):
            why = "留档改过，哈希对不上"
        elif sorted(c["case"] for c in cases) != ids:
            why = f"没跑满，或者题目有重复（{len({c['case'] for c in cases} & set(ids))}/{len(ids)} 题）"
        elif not maker:
            why = "看型号认不出是谁家的模型，厂商名是手填的"
        elif (version(a), a["model"]) in flunked:
            why = "这个型号在这个版本上有一次没全对"
        elif (n := recount(a)) != len(ids):
            why = f"用原始输出复算只对 {n}/{len(ids)}"
        else:
            why = ""
            passed.setdefault(a["commit_sha"], set()).add(maker)
        runs.append({"maker": maker or a["vendor"], "platform": a.get("platform", "—"), "model": a["model"], "commit": a["commit_sha"],
                     "date": a["run_date"], "cost": a.get("cost", "未填"), "ran": len(cases), "hits": sum(bool(c["hit"]) for c in cases),
                     "wrong_pass": sum(map(_wrong_pass, cases)) if all("score_detail" in c for c in cases) else "旧口径没记",
                     "why": why or ("算一家" if same[a["commit_sha"]] else "旧版本的成绩")})
    return runs, passed


def _git(*args) -> subprocess.CompletedProcess | None:
    try:
        return subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True, encoding="utf-8")
    except OSError:  # 没装 git
        return None


def _same_code(commit: str) -> bool:
    """那次提交到现在，引擎、运行器、题目都没变过，成绩才算当前版本的。"""
    p = _git("diff", "--quiet", commit, "--", "eco_sentinel", "tools/run_model_ledger.py", "docs/model-cases-12.json", "tests/cases")
    return p is not None and p.returncode == 0


def _commit() -> str:
    """台账钉在哪个提交上由 git 说了算；代码改过没提交的不许跑正式台账。"""
    head, state = _git("rev-parse", "--short=7", "HEAD"), _git("status", "--porcelain")
    if head is None or head.returncode or state.returncode:
        raise SystemExit("这份代码没有 git 记录（是下载的 ZIP？），跑出来的成绩对不上任何版本：请用 git clone 下来的仓库跑")
    dirty = [x for x in state.stdout.splitlines() if "docs/model-runs/" not in x]
    if dirty:
        raise SystemExit(f"工作区有 {len(dirty)} 处改动没提交，跑出来的成绩对不上任何版本：先提交或切到标签再跑")
    return head.stdout.strip()


def main() -> int:
    ap = argparse.ArgumentParser(description="多模型台账实测（12 题冻结集）")
    ap.add_argument("--summary", action="store_true", help="汇总已有留档，不调用模型")
    ap.add_argument("--vendor", choices=sorted(VENDORS))
    ap.add_argument("--model", help="写具体版本，不收 -latest 这类会变的别名")
    ap.add_argument("--free-quota-confirmed", action="store_true", help="在控制台看过：这个型号的免费额度还有，后付费没开")
    ap.add_argument("--allow-paid", action="store_true", help="愿意为这一个型号付钱")
    ap.add_argument("--cost", default="未填", help="按控制台账单如实填，例如 ¥0（免费额度）")
    ap.add_argument("--base-url"); ap.add_argument("--key-env")
    ap.add_argument("--maker", default="没写", help="模型是谁家的；以型号认出来的为准，认不出的不计入可申报")
    ap.add_argument("--platform", default="")
    ap.add_argument("--interval", type=float, default=5.0, help="题间隔秒数")
    args = ap.parse_args()
    if args.summary:
        runs, passed = summary()
        print("模型厂商 | 平台 | 模型 | 提交 | 日期 | 费用 | 跑了 | 命中 | 答错却放行 | 算不算数")
        for r in runs:
            print(" | ".join(str(r[k]) for k in ("maker", "platform", "model", "commit", "date", "cost", "ran", "hits", "wrong_pass", "why")))
        now = sorted(set().union(*(makers for c, makers in passed.items() if _same_code(c))))
        print(f"当前版本可申报 {len(now)} 家" + (f"：{'、'.join(now)}" if now else ""))
        return 0
    vendor = args.vendor
    if args.base_url:
        if vendor or not args.key_env:
            ap.error("--base-url 要和 --key-env 一起给，且不与 --vendor 同用")
        vendor = "custom"
        PLATFORMS[vendor] = {"maker": args.maker, "platform": args.platform, "key": args.key_env, "url": args.base_url}
        VENDORS[vendor] = (args.maker, partial(call_openai, vendor))
    if not vendor or not args.model:
        ap.error("要给 --vendor（或 --base-url）和 --model")
    if re.search(r"latest|evolving", args.model):
        ap.error(f"{args.model} 是会变的别名，今天和下周可能不是同一个模型；请写具体版本")
    key = PLATFORMS[vendor]["key"]
    if not os.environ.get(key):
        ap.error(f"没有环境变量 {key}")
    if args.free_quota_confirmed or args.allow_paid:
        ALLOWED[vendor, args.model] = "同意付费" if args.allow_paid else "在控制台确认过这个型号的免费额度"
    command = "python3 tools/run_model_ledger.py " + (f"--vendor {vendor}" if args.vendor else
        f"--base-url {args.base_url} --key-env {args.key_env} --maker {args.maker} --platform {args.platform}") + f" --model {args.model}" \
        + " --free-quota-confirmed" * args.free_quota_confirmed + " --allow-paid" * args.allow_paid
    maker = maker_of(args.model, vendor)
    try:
        check_free(vendor, args.model)
    except RuntimeError as e:
        print(e, file=sys.stderr)
        return 2
    print(f"模型厂商：{maker}" if maker else f"看型号认不出 {args.model} 是谁家的模型：成绩照记，不计入可申报")
    try:
        archive = run_vendor(vendor, args.model, _commit(), interval_s=args.interval, cost=args.cost, command=command)
    except ValueError as e:
        print(e, file=sys.stderr)
        return 2
    except RuntimeError as e:
        print(f"停在半路：{e}\n答过的题已经落盘，问题解决后再跑一遍同一条命令，会接着没答过的题跑", file=sys.stderr)
        return 2
    return 0 if archive["hits"] == len(load_cases()) else 1


if __name__ == "__main__":
    sys.exit(main())

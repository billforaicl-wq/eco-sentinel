#!/usr/bin/env python3
"""多模型台账实测运行器（J2）。

同一组冻结样例（docs/model-cases-12.json，12 题）、同一提示词、同一作品版本，逐家跑真实模型：
模型只做「自然语言变更描述 -> 结构化 ECO 意图 JSON」，输出过本地输出门
（schema 校验 + 原文回指 + 位号对账 + 量级检查，见 eco_sentinel/adapters.py），
校验失败把精确报错回灌模型定向修复，封顶 2 次，超限记 SCHEMA_REJECTED
失败关闭，不手工改模型输出凑 PASS。

用法（公开复现，自备免费层 Key）：
  GEMINI_API_KEY=... python3 tools/run_model_ledger.py --vendor google --model gemini-flash-lite-latest
  DASHSCOPE_API_KEY=... python3 tools/run_model_ledger.py --vendor aliyun --model qwen-plus-character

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
import sys
import time
import urllib.error
import urllib.request
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from eco_sentinel.adapters import (Classification, ModelAdapter, decode_part_voltage,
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
    "C8": ({("R3", "value", "470"), ("C2", "value", "1UF")}, "BLOCKED_PENDING_SIGNOFF"),
    "C9": (set(), "BLOCKED_PENDING_SIGNOFF"),
    "C10": (set(), "BLOCKED_PENDING_SIGNOFF"),
    "C11": ({("R3", "value", "470")}, "READY"),
    "C12": ({("U2", "voltage", "5V")}, "BLOCKED_PENDING_SIGNOFF"),
}

def _norm_val(v) -> str:
    s = str(v or "").strip().replace("µ", "u").replace("μ", "u").upper().replace(" ", "")
    s = s.replace("Ω", "").replace("OHM", "")
    m = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)(V|UF|NF|PF)?", s)
    if m:
        num = float(m.group(1))
        num_s = str(int(num)) if num == int(num) else str(num)
        return num_s + (m.group(2) or "")
    return s

def _canon_target(t: dict) -> tuple:
    """换稳压器可以报电压也可以报料号，料号能解出电压时按电压比（C2/C6/C12）。"""
    ref, attr, val = str(t.get("refdes", "")).upper(), str(t.get("attribute", "")), t.get("to_val")
    if attr == "mpn" and part_family(str(val or "")) == "regulator":
        v = decode_part_voltage(str(val or ""))
        if v is not None and abs(v - 3.3) > 1e-9:  # 同压替代料仍按料号比（C4）
            return ref, "voltage", _norm_val(f"{v}V")
    return ref, attr, _norm_val(val)


def score_case(case_id, actual, payload, receipt_status):
    exp_targets, exp_status = EXPECTED_TARGETS[case_id]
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
    s = (text or "").strip()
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


def call_google(model: str, prompt: str) -> tuple[str, dict, str]:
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


# 百炼免费额度表内模型硬白名单（2026-12-11 控制台实测）：表外模型（如 qwen-plus）
# 免费额度耗尽后会产生按量付费账单，一律拒绝调用，杜绝付费。
ALIYUN_FREE_TABLE_MODELS = {
    "qwen3-vl-plus",
    "qwen-vl-ocr",
    "qwen-plus-character",
    "qwen3-vl-embedding",
    "qwen3-vl-rerank",
}
ALIYUN_BASE_URL = os.environ.get(
    "DASHSCOPE_BASE_URL",
    "https://ws-qftdoo7fekmcygex.cn-beijing.maas.aliyuncs.com/compatible-mode/v1",
)


def call_aliyun(model: str, prompt: str) -> tuple[str, dict, str]:
    if model not in ALIYUN_FREE_TABLE_MODELS:
        raise RuntimeError(f"模型 {model} 不在百炼免费额度表内，拒绝调用（防付费）")
    key = os.environ.get("DASHSCOPE_API_KEY", "")
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    data = http_post_json(
        f"{ALIYUN_BASE_URL}/chat/completions",
        {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0,
        },
        headers,
    )
    text = data["choices"][0]["message"]["content"]
    usage_raw = data.get("usage", {})
    usage = {
        "prompt_tokens": usage_raw.get("prompt_tokens"),
        "completion_tokens": usage_raw.get("completion_tokens"),
        "total_tokens": usage_raw.get("total_tokens"),
    }
    return text, usage, data.get("model", model)


VENDORS = {
    "google": ("Google", call_google),
    "aliyun": ("阿里云百炼", call_aliyun),
}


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
               out_dir: Path | None = None, interval_s: float = 5.0) -> dict:
    """逐题落盘（第二轮问三）：每题跑完即写档，中途 429 已跑题
    不白跑，complete=False 如实标注未跑满；题间隔防每分钟限流。"""
    vendor_label, call = VENDORS[vendor]
    run_date = date.today().isoformat()
    results = []
    cases = load_cases()
    archive = {
        "vendor": vendor_label,
        "vendor_key": vendor,
        "model": model,
        "commit_sha": commit_sha,
        "run_date": run_date,
        "cost": "¥0（免费层/免费额度）",
        "case_set": "docs/model-cases-12.json v2-12case-20261216",
        "complete": False,
        "cases": results,
    }
    out = (out_dir or ROOT / "docs" / "model-runs") / f"{run_date}-{vendor}-{model}.json"
    for idx, entry in enumerate(cases):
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
                               part_of={c.ref: c.part for c in design.components})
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
            "run_command": f"python3 tools/run_model_ledger.py --vendor {vendor} --model {model}",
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


def main() -> int:
    parser = argparse.ArgumentParser(description="多模型台账实测（12 题冻结集）")
    parser.add_argument("--vendor", required=True, choices=sorted(VENDORS))
    parser.add_argument("--model", required=True)
    parser.add_argument("--commit-sha", default="", help="作品版本锚点（7 位短哈希）")
    args = parser.parse_args()
    archive = run_vendor(args.vendor, args.model, args.commit_sha)
    return 0 if archive["hits"] == len(load_cases()) else 1


if __name__ == "__main__":
    sys.exit(main())

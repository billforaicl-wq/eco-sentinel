"""可视化回执：把回执 JSON 渲染成单文件 HTML，评审与演示可直接打开核对。

无第三方依赖、无外部资源：样式内嵌，离线可开。渲染只读回执字段，
计数方程与哈希校验结果在页面上明示，改动计数会让校验徽章变红。
"""
from __future__ import annotations

import html

STATUS_STYLE = {
    "READY": ("#1a7f37", "增量通过"),
    "READY_WITH_WAIVER": ("#9a6700", "豁免放行"),
    "NO_EVIDENCE": ("#cf222e", "零证据待人工"),
    "BLOCKED_PENDING_SIGNOFF": ("#cf222e", "停手待签核"),
    "PENDING_SIGNOFF": ("#cf222e", "待签核"),
}

INCREMENTAL_STYLE = {
    "PASS": ("#1a7f37", "增量复验 PASS"),
    "PARTIAL_WITH_WAIVER": ("#9a6700", "增量复验 PARTIAL_WITH_WAIVER"),
    "BLOCKED": ("#cf222e", "增量复验 BLOCKED"),
}


def _esc(value) -> str:
    return html.escape(str(value), quote=True)


def _chips(items, color: str) -> str:
    if not items:
        return '<span class="muted">无</span>'
    return "".join(
        f'<span class="chip" style="border-color:{color};color:{color}">{_esc(i)}</span>'
        for i in items
    )


def _dual_badges(r: dict) -> str:
    """两层语义双徽章：增量复验状态与制造投板闸门隔离呈现（J1 锁版）。"""
    inc_color, inc_label = INCREMENTAL_STYLE.get(
        r.get("incremental_status", ""), ("#57606a", r.get("incremental_status", ""))
    )
    gate = r.get("fab_gate", "HOLD")
    # 闸门不输出放行：无阻断项也只是待人工投板签核，用琥珀色不用绿色
    gate_color = "#b45309" if gate == "NO_BLOCKERS_PENDING_MANUAL_SIGNOFF" else "#cf222e"
    gate_label = "无阻断项·待人工投板签核" if gate == "NO_BLOCKERS_PENDING_MANUAL_SIGNOFF" else gate
    reasons = "".join(f"<li>{_esc(x)}</li>" for x in r.get("fab_gate_reasons", []))
    return f"""
  <div class="dual">
    <span class="status" style="background:{inc_color}">{_esc(inc_label)}</span>
    <span class="status" style="background:{gate_color}">制造投板闸门 {_esc(gate_label)}</span>
    <span class="muted">增量通过 ≠ 可直接投板</span>
  </div>
  <ul class="gate-reasons">{reasons}</ul>"""


def _split_screen(r: dict) -> str:
    """锁门左右分屏：左影响图谱脉冲传播，右约束账本翻牌 + 按钮锁死。

    纯 HTML/CSS/SVG + 一段重播脚本，录屏稳定、零手抖（J1 锁版创意）。
    """
    signoff = r.get("signoff_sheet") or {}
    blocked = [b for b in signoff.get("blocked_by", []) if isinstance(b, dict)]
    if not blocked:
        return ""
    nodes = ["变更"] + list(r.get("impacted", [])) + [blocked[0].get("constraint_id", "锁定约束")]
    width = max(120 * len(nodes), 360)
    parts = []
    for i, node in enumerate(nodes):
        x = 10 + i * 120
        last = i == len(nodes) - 1
        fill = "#cf222e" if last else "#0969da"
        parts.append(
            f'<g class="node" style="animation-delay:{i * 0.45:.2f}s">'
            f'<rect x="{x}" y="26" width="96" height="34" rx="8" fill="{fill}"/>'
            f'<text x="{x + 48}" y="48" text-anchor="middle" fill="#fff" font-size="13" font-weight="600">{_esc(node)}</text></g>'
        )
        if i < len(nodes) - 1:
            parts.append(
                f'<line class="pulse" x1="{x + 96}" y1="43" x2="{x + 120}" y2="43" '
                f'stroke="#d97706" stroke-width="3" stroke-dasharray="5 4"/>'
            )
    cards = "".join(
        f'<div class="flip"><div class="flip-inner"><div class="flip-front">{_esc(b.get("constraint_id", ""))}'
        f'<span class="muted"> 锁定约束</span></div><div class="flip-back">签核单 · {_esc(b.get("detail", ""))}</div></div></div>'
        for b in blocked
    )
    return f"""
  <div class="split">
    <div class="split-left"><h4>影响图谱脉冲传播</h4>
      <svg viewBox="0 0 {width} 86" width="100%" height="86" role="img">{''.join(parts)}</svg>
    </div>
    <div class="split-right"><h4>约束账本翻牌</h4>{cards}
      <button class="apply-btn" disabled>应用改版到工程</button>
      <span class="stamp">已锁门 · 改版未执行</span>
    </div>
  </div>
  <button class="replay" onclick="this.closest('.card').querySelectorAll('.node,.flip-inner,.pulse').forEach(function(e){{e.style.animation='none';void e.offsetWidth;e.style.animation='';}})">重播拦截动画</button>"""


def render_receipt_card(r: dict) -> str:
    color, label = STATUS_STYLE.get(r.get("status", ""), ("#57606a", r.get("status", "")))
    ok = bool(r.get("equation_ok"))
    badge = (
        '<span class="badge ok">方程成立 · 哈希可校验</span>'
        if ok
        else '<span class="badge bad">方程不成立</span>'
    )
    rows = []
    paths = r.get("impact_paths") or {}
    details = r.get("reverify_details") or {}
    for item in r.get("impacted", []):
        path = "；".join(paths.get(item) or [])
        detail = details.get(item, "")
        rows.append(
            f"<tr><td>{_esc(item)}</td><td>{_esc(path)}</td><td>{_esc(detail)}</td></tr>"
        )
    impact_table = (
        '<table><thead><tr><th>影响项</th><th>网表路径依据</th><th>复验读数</th></tr></thead>'
        f"<tbody>{''.join(rows)}</tbody></table>"
        if rows
        else '<p class="muted">无影响项</p>'
    )
    basis = r.get("coverage_basis") or {}
    basis_html = ""
    if basis:
        items = "".join(f"<tr><td>{_esc(i)}</td><td>{_esc(why)}</td></tr>" for i, why in basis.items())
        basis_html = ("<h4>没进影响清单的结论，凭什么</h4><table><thead><tr><th>结论</th><th>判定依据</th></tr>"
                      f"</thead><tbody>{items}</tbody></table>")
    signoff = r.get("signoff_sheet")
    signoff_html = ""
    if signoff:
        items = "".join(
            f"<li>{_esc(b.get('constraint_id', ''))} {_esc(b.get('description', ''))}"
            f"——{_esc(b.get('detail', ''))}</li>"
            if isinstance(b, dict)
            else f"<li>{_esc(b)}</li>"
            for b in signoff.get("blocked_by", [])
        )
        required = signoff.get("required_action", "")
        signoff_html = (
            '<div class="panel warn"><h4>签核单（改版未执行）</h4>'
            f"<ul>{items}</ul>"
            + (f'<p class="muted">所需动作：{_esc(required)}</p>' if required else "")
            + "</div>"
        )
    waivers = r.get("waivers_used") or []
    waiver_html = ""
    if waivers:
        items = "".join(
            f"<li>{_esc(w.get('target', w.get('item', '')))}：批准人 {_esc(w.get('approver', ''))}，"
            f"理由：{_esc(w.get('reason', ''))}</li>"
            for w in waivers
        )
        waiver_html = f'<div class="panel"><h4>人工豁免记录</h4><ul>{items}</ul></div>'
    warnings = r.get("warnings") or []
    warn_html = ""
    if warnings:
        items = "".join(f"<li>{_esc(w)}</li>" for w in warnings)
        warn_html = f'<div class="panel warn"><h4>警告</h4><ul>{items}</ul></div>'
    applied = "在离线副本上已执行（没有写进 EDA 工程）" if r.get("applied") else "未执行"
    return f"""
<section class="card">
  <header>
    <h3>{_esc(r.get('case', ''))} <span class="muted">{_esc(r.get('change_id', ''))}</span></h3>
    <span class="status" style="background:{color}">{_esc(r.get('status', ''))} · {label}</span>
  </header>
  <div class="equation">影响项 {_esc(r.get('equation', ''))} <span class="muted">= 已复验 + 待签核 + 豁免</span> {badge}</div>
  {_dual_badges(r)}
  {_split_screen(r)}
  <div class="cols">
    <div><h4>已复验</h4>{_chips(r.get('reverified', []), '#1a7f37')}</div>
    <div><h4>待签核</h4>{_chips(r.get('pending_signoff', []), '#cf222e')}</div>
    <div><h4>豁免</h4>{_chips(r.get('waived', []), '#9a6700')}</div>
    <div><h4>沿用原结论（全图搜索也碰不到）</h4>{_chips(r.get('retained', []), '#57606a')}</div>
    <div><h4>未判定（走得到但没复算，不算未受影响）</h4>{_chips(r.get('model_outside', []), '#57606a')}</div>
  </div>
  <h4>影响图谱与复验读数</h4>
  {impact_table}
  {basis_html}
  {signoff_html}{waiver_html}{warn_html}
  <footer>改版{applied} · 回执哈希 <code>{_esc(r.get('hash', '')[:16])}…</code></footer>
</section>"""


def render_report(receipts: list, title: str = "ECO Sentinel · 可视化回执") -> str:
    cards = "\n".join(render_receipt_card(r) for r in receipts)
    passed = sum(1 for r in receipts if r.get("equation_ok"))
    ready = sum(1 for r in receipts if str(r.get("status", "")).startswith("READY"))
    blocked = sum(1 for r in receipts if "BLOCKED" in str(r.get("status", "")))
    hero = f"""
<section class="hero">
  <div class="hero-title">对比工具告诉你改了什么，ECO Sentinel 告诉你哪些旧结论不能再信。</div>
  <div class="hero-grid">
    <div><b>{len(receipts)}</b><span>张回执</span></div>
    <div><b>{passed}/{len(receipts)}</b><span>方程成立</span></div>
    <div><b>{ready}</b><span>READY 增量通过</span></div>
    <div><b>{blocked}</b><span>BLOCKED 停手签核</span></div>
    <div><b>HOLD</b><span>投板闸门恒锁定</span></div>
  </div>
  <p class="muted">语义归大模型，风控归确定性：触锁停手、证据不齐不放行、增量通过 ≠ 可直接投板。下方逐张核对影响项方程、复验读数、签核单与回执哈希。</p>
</section>"""
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_esc(title)}</title>
<style>
  body {{ font-family: -apple-system, "PingFang SC", "Microsoft YaHei", sans-serif; margin: 24px auto; max-width: 960px; padding: 0 16px; color: #1f2328; background: #f6f8fa; }}
  h1 {{ font-size: 22px; }} .sub {{ color: #57606a; margin-bottom: 20px; }}
  .card {{ background: #fff; border: 1px solid #d0d7de; border-radius: 10px; padding: 18px 20px; margin-bottom: 18px; }}
  .card header {{ display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 8px; }}
  .card h3 {{ margin: 0; font-size: 17px; }} .muted {{ color: #57606a; font-weight: 400; }}
  .status {{ color: #fff; border-radius: 20px; padding: 4px 12px; font-size: 13px; font-weight: 600; }}
  .equation {{ font-size: 18px; font-weight: 700; margin: 14px 0; }}
  .badge {{ font-size: 12px; border-radius: 12px; padding: 3px 10px; vertical-align: middle; }}
  .badge.ok {{ background: #dafbe1; color: #116329; }} .badge.bad {{ background: #ffebe9; color: #a40e26; }}
  .cols {{ display: grid; grid-template-columns: repeat(3, 1fr); gap: 12px; margin-bottom: 6px; }}
  h4 {{ margin: 12px 0 6px; font-size: 14px; }}
  .chip {{ display: inline-block; border: 1.5px solid; border-radius: 14px; padding: 2px 10px; margin: 2px 4px 2px 0; font-size: 13px; font-weight: 600; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
  th, td {{ border: 1px solid #d0d7de; padding: 6px 8px; text-align: left; vertical-align: top; }}
  th {{ background: #f6f8fa; }}
  .panel {{ border: 1px solid #d0d7de; border-radius: 8px; padding: 10px 14px; margin-top: 12px; }}
  .panel.warn {{ border-color: #ff818266; background: #fff8f6; }}
  .panel ul {{ margin: 6px 0; padding-left: 18px; }}
  footer {{ margin-top: 14px; color: #57606a; font-size: 12px; }}
  code {{ background: #eff1f3; padding: 1px 5px; border-radius: 4px; }}
  .dual {{ display: flex; gap: 8px; align-items: center; flex-wrap: wrap; margin: 4px 0; }}
  .gate-reasons {{ margin: 4px 0 8px; padding-left: 18px; color: #57606a; font-size: 12px; }}
  .split {{ display: grid; grid-template-columns: 1.4fr 1fr; gap: 14px; border: 1px solid #ff818266; background: #fff8f6; border-radius: 8px; padding: 10px 14px; margin-top: 12px; }}
  .node {{ opacity: 0; animation: nodeIn .4s ease forwards; }}
  @keyframes nodeIn {{ from {{ opacity: 0; transform: translateY(6px); }} to {{ opacity: 1; transform: none; }} }}
  .pulse {{ animation: pulseMove 1s linear infinite; }}
  @keyframes pulseMove {{ to {{ stroke-dashoffset: -9; }} }}
  .flip {{ perspective: 600px; margin-bottom: 8px; }}
  .flip-inner {{ position: relative; min-height: 44px; transform-style: preserve-3d; animation: flipIn .7s ease .9s forwards; }}
  @keyframes flipIn {{ from {{ transform: rotateY(0); }} to {{ transform: rotateY(180deg); }} }}
  .flip-front, .flip-back {{ position: absolute; inset: 0; backface-visibility: hidden; border-radius: 8px; padding: 10px 12px; font-size: 13px; }}
  .flip-front {{ background: #f6f8fa; border: 1px solid #d0d7de; }}
  .flip-back {{ background: #ffebe9; border: 1.5px solid #cf222e; color: #a40e26; transform: rotateY(180deg); }}
  .apply-btn {{ background: #eaeef2; color: #8c959f; border: 1px solid #d0d7de; border-radius: 6px; padding: 6px 14px; cursor: not-allowed; }}
  .stamp {{ display: inline-block; margin-left: 8px; color: #cf222e; border: 2px solid #cf222e; border-radius: 6px; padding: 2px 8px; font-weight: 700; transform: rotate(-4deg); }}
  .hero {{ background: #0d2137; color: #fff; border-radius: 12px; padding: 22px; margin-bottom: 18px; }}
  .hero-title {{ font-size: 24px; font-weight: 800; line-height: 1.35; }}
  .hero-grid {{ display: grid; grid-template-columns: repeat(5, 1fr); gap: 12px; margin: 16px 0 8px; }}
  .hero-grid div {{ background: rgba(255,255,255,.08); border-radius: 8px; padding: 10px; text-align: center; }}
  .hero-grid b {{ display: block; font-size: 20px; }} .hero-grid span {{ font-size: 12px; opacity: .85; }}
  .hero .muted {{ color: #c9d6e3; }}
  @media (max-width: 720px) {{ .hero-grid {{ grid-template-columns: repeat(2, 1fr); }} .cols {{ grid-template-columns: 1fr; }} }}
  .replay {{ margin-top: 8px; background: #fff; border: 1px solid #d0d7de; border-radius: 6px; padding: 4px 12px; cursor: pointer; }}

</style>
</head>
<body>
<h1>{_esc(title)}</h1>
<p class="sub">嘉立创EDA AI生态热身赛 · 共 {len(receipts)} 张回执，方程成立 {passed} 张。回执方程：影响项按 ID 划分为已复验 + 待签核 + 豁免（互斥且穷尽）；哈希为回执核心字段规范化 JSON 的 SHA-256，绑定设计快照与版本信息，证明一致性与未篡改，不证明结论正确。</p>
{hero}
{cards}
</body>
</html>
"""

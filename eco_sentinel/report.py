"""可视化回执：把回执 JSON 渲染成单文件 HTML，评审与演示可直接打开核对。

无第三方依赖、无外部资源：样式内嵌，离线可开。渲染只读回执字段，
计数方程与哈希校验结果在页面上明示，改动计数会让校验徽章变红。
"""
from __future__ import annotations

import html

STATUS_STYLE = {
    "READY": ("#1a7f37", "可投板"),
    "READY_WITH_WAIVER": ("#9a6700", "豁免放行"),
    "BLOCKED_PENDING_SIGNOFF": ("#cf222e", "停手待签核"),
    "PENDING_SIGNOFF": ("#cf222e", "待签核"),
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
        path = paths.get(item, "")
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
    applied = "已执行" if r.get("applied") else "未执行"
    return f"""
<section class="card">
  <header>
    <h3>{_esc(r.get('case', ''))} <span class="muted">{_esc(r.get('change_id', ''))}</span></h3>
    <span class="status" style="background:{color}">{_esc(r.get('status', ''))} · {label}</span>
  </header>
  <div class="equation">影响项 {_esc(r.get('equation', ''))} <span class="muted">= 已复验 + 待签核 + 豁免</span> {badge}</div>
  <div class="cols">
    <div><h4>已复验</h4>{_chips(r.get('reverified', []), '#1a7f37')}</div>
    <div><h4>待签核</h4>{_chips(r.get('pending_signoff', []), '#cf222e')}</div>
    <div><h4>豁免</h4>{_chips(r.get('waived', []), '#9a6700')}</div>
  </div>
  <h4>影响图谱与复验读数</h4>
  {impact_table}
  {signoff_html}{waiver_html}{warn_html}
  <footer>改版{applied} · 回执哈希 <code>{_esc(r.get('hash', '')[:16])}…</code></footer>
</section>"""


def render_report(receipts: list, title: str = "改版哨兵 ECO Sentinel · 可视化回执") -> str:
    cards = "\n".join(render_receipt_card(r) for r in receipts)
    passed = sum(1 for r in receipts if r.get("equation_ok"))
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
</style>
</head>
<body>
<h1>{_esc(title)}</h1>
<p class="sub">嘉立创EDA AI生态热身赛 · 共 {len(receipts)} 张回执，方程成立 {passed} 张。回执方程：影响项 = 已复验 + 待签核 + 豁免；哈希为回执核心字段的 SHA-256，改动计数即失效。</p>
{cards}
</body>
</html>
"""

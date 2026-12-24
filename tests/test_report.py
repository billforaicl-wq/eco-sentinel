"""可视化回执渲染测试：直接运行 `python3 tests/test_report.py`，全过打印 PASS。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from eco_sentinel.cli import run_case
from eco_sentinel.report import render_report

CASES = Path(__file__).resolve().parent / "cases"


def main() -> int:
    receipts = [run_case(p) for p in sorted(CASES.iterdir()) if p.is_dir()]
    assert len(receipts) == 7, f"应有 7 个案例（4 合成 + 3 真实工程），实际 {len(receipts)}"
    page = render_report(receipts)
    # 每张回执的方程、状态与哈希都必须出现在页面上
    for r in receipts:
        assert r["equation"] in page, f"{r['case']} 方程未渲染"
        assert r["status"] in page, f"{r['case']} 状态未渲染"
        assert r["hash"][:16] in page, f"{r['case']} 哈希未渲染"
    # 锁门案例必须显示签核单，豁免案例必须显示批准人
    assert "签核单（改版未执行）" in page, "锁门案例签核单未渲染"
    assert "C-PWR-01" in page, "签核单未渲染被触碰的锁定约束"
    assert "批准人" in page, "豁免记录未渲染"
    assert "V-003：批准人" in page, "豁免记录未渲染豁免目标"
    # 两层语义双徽章：增量状态与投板闸门必须隔离呈现，豁免案例闸门 HOLD
    assert "制造投板闸门 HOLD" in page, "投板闸门徽章未渲染"
    assert "增量通过 ≠ 可直接投板" in page, "两层语义说明未渲染"
    assert "增量复验 PASS" in page, "增量 PASS 徽章未渲染"
    # 锁门分屏：脉冲图谱 + 翻牌 + 按钮锁死
    assert "影响图谱脉冲传播" in page, "锁门分屏未渲染"
    assert "已锁门 · 改版未执行" in page, "锁门印章未渲染"
    # 方程不成立的回执必须亮红徽章（防篡改可见性）
    tampered = dict(receipts[0])
    tampered["equation_ok"] = False
    assert "方程不成立" in render_report([tampered]), "篡改徽章未渲染"
    # HTML 转义：案例名注入不得原样进入页面
    evil = dict(receipts[0])
    evil["case"] = "<script>alert(1)</script>"
    assert "<script>alert(1)</script>" not in render_report([evil]), "HTML 未转义"
    assert "哨兵管你改版先过锁" in page, "报告首屏未渲染"
    assert "投板闸门恒锁定" in page, "报告首屏闸门未渲染"
    print("PASS test_report：7 张回执渲染、签核单/豁免/篡改徽章/转义全过")
    return 0


if __name__ == "__main__":
    sys.exit(main())

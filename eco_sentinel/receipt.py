"""改版回执：ID 集合方程自检 + 内容哈希，评审可复算核验。

回执方程：影响项按 ID 完全划分为已复验、待签核、豁免三类
（互斥且穷尽，集合校验而非仅计数相等）。方程证明回执内部账目
闭合，不证明影响集本身完整——完整性由影响图谱与扰动基准另行论证。
哈希为回执核心字段规范化 JSON（sort_keys、UTF-8）的 SHA-256，
绑定输入设计快照哈希、规则集与引擎版本、模型输出哈希；哈希证明
回执与输入快照的一致性与未篡改，不证明结论正确，不含签名身份。
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field

from . import __version__

ENGINE_VERSION = __version__  # 只有一个版本号，与 pyproject、标签一致
RULES_VERSION = "2026.12"


def _canonical_hash(obj) -> str:
    canonical = json.dumps(obj, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


_SET_FIELDS = ("impacted", "reverified", "pending_signoff", "waived", "model_outside", "retained")


def hash_of_saved(saved: dict) -> str:
    """按同一套核心字段复算一张已写成 JSON 的回执；字段表只在 Receipt._core 维护一处。"""
    core = {k: saved.get(k) for k in Receipt(case="", change_id="", status="")._core()}
    for k in _SET_FIELDS:  # 被改坏的回执里什么类型都可能有：照样算得出一个对不上的哈希，不在这里报错
        core[k] = sorted(core[k] or [], key=str) if isinstance(core[k] or [], list) else core[k]
    return _canonical_hash(core)


@dataclass
class Receipt:
    case: str
    change_id: str
    status: str  # READY | READY_WITH_WAIVER | BLOCKED_PENDING_SIGNOFF | PENDING_SIGNOFF
    # 两层语义（J1 锁版）：增量复验状态只表征本次 ECO 波及项是否闭环，
    # 制造投板闸门与之隔离——有豁免或未接入全量 DRC/DFM 时强制 HOLD，
    # 增量通过不等于可直接投板。
    incremental_status: str = ""  # PASS | BLOCKED | PARTIAL_WITH_WAIVER
    # 投板闸门恒 HOLD（Claude 终审 P0-9）：参赛版删 NO_BLOCKERS 输出，
    # DRC 差分只作展示证据、不解锁闸门；增量通过 ≠ 可投板。
    fab_gate: str = "HOLD"
    fab_gate_reasons: list = field(default_factory=list)
    impacted: list = field(default_factory=list)
    reverified: list = field(default_factory=list)
    pending_signoff: list = field(default_factory=list)
    waived: list = field(default_factory=list)
    # 传播边界外验证项：模型外·未覆盖，不计为未受影响（不入方程分母）
    model_outside: list = field(default_factory=list)
    # 全图搜索也碰不到、沿用原结论的验证项
    retained: list = field(default_factory=list)
    # model_outside 与 retained 逐项的判定依据和最近几跳可达（进哈希）
    coverage_basis: dict = field(default_factory=dict)
    design_snapshot_hash: str = ""
    drc_report_snapshot_hash: str = ""
    rules_version: str = RULES_VERSION
    engine_version: str = ENGINE_VERSION
    model_output_hash: str = ""
    change_order_hash: str = ""  # 绑定变更单全文（改单即改哈希）
    applied: bool = False  # 增量模拟已执行，不等于已落板EDA
    eda_applied: bool = False  # 落板执行器对账后另出apply回执才为True
    project_snapshot_hash: str = ""
    signoff_sheet: dict | None = None
    waivers_used: list = field(default_factory=list)
    impact_paths: dict = field(default_factory=dict)
    reverify_details: dict = field(default_factory=dict)
    warnings: list = field(default_factory=list)
    model_entry: dict = field(default_factory=dict)
    hash: str = ""

    def equation_ok(self) -> bool:
        impacted = set(self.impacted)
        parts = [set(self.reverified), set(self.pending_signoff), set(self.waived)]
        union = set().union(*parts) if parts else set()
        disjoint = sum(len(p) for p in parts) == len(union)
        return disjoint and union == impacted

    def _derive_two_layer(self) -> None:
        """由单层状态与计数派生两层语义（封印前调用，保证哈希覆盖）。"""
        if self.status == "READY":
            self.incremental_status = "PASS"
        elif self.status == "READY_WITH_WAIVER":
            self.incremental_status = "PARTIAL_WITH_WAIVER"
        else:
            self.incremental_status = "BLOCKED"
        reasons = []
        if not self.applied:
            reasons.append("改版未执行（锁定约束待签核）")
        if self.pending_signoff:
            reasons.append(f"待签核项未闭环: {sorted(self.pending_signoff)}")
        if self.waived:
            reasons.append(f"存在豁免项待台架/人工补测: {sorted(self.waived)}")
        if not self.drc_report_snapshot_hash:
            reasons.append("未接入全量 DRC/DFM 检查（增量验收 ≠ 制造投板闸门）")
        else:
            # DRC 快照无论绑改版前/后都不解锁：差分只作展示证据（P0-9）
            reasons.append("DRC 差分只作展示证据，投板闸门恒 HOLD 待人工签核")
        self.fab_gate_reasons = reasons
        self.fab_gate = "HOLD"

    def _core(self) -> dict:
        return {
            "case": self.case,
            "change_id": self.change_id,
            "status": self.status,
            "incremental_status": self.incremental_status,
            "fab_gate": self.fab_gate,
            "fab_gate_reasons": list(self.fab_gate_reasons),
            "impacted": sorted(self.impacted),
            "reverified": sorted(self.reverified),
            "pending_signoff": sorted(self.pending_signoff),
            "waived": sorted(self.waived),
            "model_outside": sorted(self.model_outside),
            "retained": sorted(self.retained),
            "coverage_basis": self.coverage_basis,
            "applied": self.applied,
            "eda_applied": self.eda_applied,
            "project_snapshot_hash": self.project_snapshot_hash,
            "design_snapshot_hash": self.design_snapshot_hash,
            "drc_report_snapshot_hash": self.drc_report_snapshot_hash,
            "rules_version": self.rules_version,
            "engine_version": self.engine_version,
            "model_output_hash": self.model_output_hash,
            "change_order_hash": self.change_order_hash,
            # 关键内容全绑定：篡改读数/路径/签核/豁免/模型记录任一字段，
            # verify() 必须失败（2026-12-16 Claude 复盘 P0-3 修复）
            "signoff_sheet": self.signoff_sheet,
            "waivers_used": self.waivers_used,
            "impact_paths": self.impact_paths,
            "reverify_details": self.reverify_details,
            "warnings": list(self.warnings),
            "model_entry": self.model_entry,
        }

    def seal(self) -> "Receipt":
        self._derive_two_layer()
        if self.model_entry:
            self.model_output_hash = _canonical_hash(self.model_entry)
        self.hash = _canonical_hash(self._core())
        return self

    def verify(self) -> bool:
        if not self.equation_ok():
            return False
        return _canonical_hash(self._core()) == self.hash

    def equation_str(self) -> str:
        return (
            f"{len(self.impacted)} = {len(self.reverified)} + "
            f"{len(self.pending_signoff)} + {len(self.waived)}"
        )

    def to_dict(self) -> dict:
        d = self._core()
        d.update(
            {
                "equation": self.equation_str(),
                "equation_ok": self.equation_ok(),
                "signoff_sheet": self.signoff_sheet,
                "waivers_used": self.waivers_used,
                "impact_paths": self.impact_paths,
                "reverify_details": self.reverify_details,
                "warnings": self.warnings,
                "model_entry": self.model_entry,
                "hash": self.hash,
            }
        )
        return d

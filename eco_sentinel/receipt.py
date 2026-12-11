"""改版回执：计数方程自检 + 内容哈希，评审可独立校验。

回执方程：影响项 = 已复验 + 待签核 + 豁免（三类互斥且并集等于影响集）。
哈希为回执核心字段规范化 JSON 的 SHA-256，改动任何一项计数都会使哈希失效。
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field


@dataclass
class Receipt:
    case: str
    change_id: str
    status: str  # READY | READY_WITH_WAIVER | BLOCKED_PENDING_SIGNOFF | PENDING_SIGNOFF
    # 两层语义（J1 锁版）：增量复验状态只表征本次 ECO 波及项是否闭环，
    # 制造投板闸门与之隔离——有豁免或未接入全量 DRC/DFM 时强制 HOLD，
    # 增量通过不等于可直接投板。
    incremental_status: str = ""  # PASS | BLOCKED | PARTIAL_WITH_WAIVER
    fab_gate: str = "HOLD"  # HOLD | RELEASED
    fab_gate_reasons: list = field(default_factory=list)
    impacted: list = field(default_factory=list)
    reverified: list = field(default_factory=list)
    pending_signoff: list = field(default_factory=list)
    waived: list = field(default_factory=list)
    applied: bool = False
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
        reasons.append("未接入全量 DRC/DFM 检查（增量验收 ≠ 制造投板闸门）")
        self.fab_gate_reasons = reasons
        self.fab_gate = "RELEASED" if not reasons else "HOLD"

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
            "applied": self.applied,
        }

    def seal(self) -> "Receipt":
        self._derive_two_layer()
        canonical = json.dumps(self._core(), ensure_ascii=False, sort_keys=True)
        self.hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        return self

    def verify(self) -> bool:
        if not self.equation_ok():
            return False
        canonical = json.dumps(self._core(), ensure_ascii=False, sort_keys=True)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest() == self.hash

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

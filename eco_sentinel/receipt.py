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

    def _core(self) -> dict:
        return {
            "case": self.case,
            "change_id": self.change_id,
            "status": self.status,
            "impacted": sorted(self.impacted),
            "reverified": sorted(self.reverified),
            "pending_signoff": sorted(self.pending_signoff),
            "waived": sorted(self.waived),
            "applied": self.applied,
        }

    def seal(self) -> "Receipt":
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

"""Risk scorer — Tier 0–3 + blast-radius evaluator."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass
class RiskAssessment:
    tier: int
    files: int
    lines: int
    fan_out: int
    new_functions: int
    force_approval: bool
    reason: str


class RiskScorer:
    def __init__(self, blast_radius: dict):
        self.blast = blast_radius

    def assess(
        self,
        files: int,
        lines: int,
        fan_out: int,
        new_functions: int,
        domain: str,
        locked_symbols_touched: bool = False,
        requires_approval: bool = False,
        blocked_domain: bool = False,
    ) -> RiskAssessment:
        max_files = self.blast.get("max_files", self.blast.get("max_files_changed_per_ticket", 5))
        max_lines = self.blast.get("max_lines", self.blast.get("max_lines_changed_per_ticket", 120))
        max_fan_out = self.blast.get(
            "max_fan_out",
            self.blast.get("max_caller_fan_out_for_tier_1", 4),
        )
        max_new_functions = self.blast.get(
            "max_new_functions",
            self.blast.get("max_new_functions_per_ticket", 3),
        )
        force_approval = files > 2 or lines > 40

        if locked_symbols_touched:
            tier = 3
            reason = "locked symbol touched"
        elif blocked_domain or domain in ("payments", "migrations", "infra", "deps", "security"):
            tier = 3
            reason = "blocked domain"
        elif files > max_files or lines > max_lines or fan_out > max_fan_out or new_functions > max_new_functions:
            tier = 2
            reason = "blast radius exceeded"
        elif force_approval or requires_approval or domain in ("backend", "api", "deploy", "mail", "auth"):
            tier = 2
            reason = (
                "approval-required domain"
                if requires_approval or domain in ("backend", "api", "deploy", "mail", "auth")
                else "force approval (>2 files or >40 lines)"
            )
        elif files <= 2 and lines <= 40 and fan_out <= 4:
            tier = 1
            reason = "autonomous canary"
        else:
            tier = 0
            reason = "clarify/dedupe"

        return RiskAssessment(tier, files, lines, fan_out, new_functions, force_approval, reason)

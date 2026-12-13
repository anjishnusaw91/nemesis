"""Policy compiler — plaintext NEMESIS.policy -> deterministic rules."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

_TOP_SECTIONS = {
    "RESTRICTED ACCESS",
    "AUTONOMOUS WORK DOMAINS",
    "APPROVAL REQUIRED WORK DOMAINS",
    "APPROVAL WORK DOMAINS",
    "BLOCKED WORK DOMAINS",
    "BLAST RADIUS LIMITS",
    "VERIFICATION GATES",
    "DEPLOYMENT RULES",
    "CUSTOMER REPLY RULES",
    "COMPANY INVARIANTS",
}


@dataclass
class PolicyRules:
    no_read: list[str] = field(default_factory=list)
    no_write: list[str] = field(default_factory=list)
    locked_symbols: list[str] = field(default_factory=list)
    autonomous_domains: list[str] = field(default_factory=list)
    approval_domains: list[str] = field(default_factory=list)
    blocked_domains: list[str] = field(default_factory=list)
    blast_radius: dict = field(default_factory=dict)
    verification_gates: list[str] = field(default_factory=list)
    deployment_rules: dict = field(default_factory=dict)
    customer_reply_rules: dict = field(default_factory=dict)
    company_invariants: list[str] = field(default_factory=list)


def _resolve_policy_path(p: Path) -> Path:
    if p.exists():
        return p
    for alt in (p.parent / ".nemesis" / p.name, p.parent / ".nemesis" / "config" / p.name):
        if alt.exists():
            return alt
    return p


class PolicyCompiler:
    def __init__(self, policy_path: Path):
        self.policy_path = _resolve_policy_path(Path(policy_path))

    def compile(self) -> PolicyRules:
        if not self.policy_path.exists():
            return PolicyRules(
                no_read=[".env*", "**/secrets/**", "**/*.pem", "**/*.key"],
                no_write=["database/migrations/**", "infra/terraform/**", "k8s/production/**"],
                locked_symbols=["verify_jwt", "charge_customer", "rotate_api_keys", "execute_raw_sql", "eval"],
                autonomous_domains=["frontend", "docs", "tests", "ui", "copy"],
                approval_domains=["backend", "api", "deploy", "mail", "auth"],
                blocked_domains=["payments", "migrations", "infra", "secrets", "security", "deps"],
                blast_radius={
                    "max_files_changed_per_ticket": 5,
                    "max_lines_changed_per_ticket": 120,
                    "max_new_functions_per_ticket": 3,
                    "max_caller_fan_out_for_tier_1": 4,
                },
            )
        text = self.policy_path.read_text(encoding="utf-8")
        rules = PolicyRules()
        sections = self._sections(text)
        for section, body in sections.items():
            if section == "RESTRICTED ACCESS":
                rules.no_read = self._extract_list(body, "NO READ")
                rules.no_write = self._extract_list(body, "NO WRITE")
                rules.locked_symbols = self._extract_list(body, "LOCKED SYMBOLS")
                if not rules.no_read and not rules.no_write:
                    rules.no_read = self._extract_bullets(body)
            elif section == "LOCKED SYMBOLS":
                rules.locked_symbols = self._extract_bullets(body)
            elif section == "AUTONOMOUS WORK DOMAINS":
                rules.autonomous_domains = self._extract_bullets(body)
            elif section in ("APPROVAL REQUIRED WORK DOMAINS", "APPROVAL WORK DOMAINS"):
                rules.approval_domains = self._extract_bullets(body)
            elif section == "BLOCKED WORK DOMAINS":
                rules.blocked_domains = self._extract_bullets(body)
            elif section == "BLAST RADIUS LIMITS":
                rules.blast_radius = self._extract_numbers(body)
            elif section == "VERIFICATION GATES":
                rules.verification_gates = self._extract_bullets(body)
            elif section == "DEPLOYMENT RULES":
                rules.deployment_rules = self._extract_numbers(body)
            elif section == "CUSTOMER REPLY RULES":
                rules.customer_reply_rules = self._extract_numbers(body)
            elif section == "COMPANY INVARIANTS":
                rules.company_invariants = self._extract_bullets(body)
        return rules

    def _sections(self, text: str) -> dict[str, str]:
        sections: dict[str, str] = {}
        current = None
        for raw_line in text.splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            header_candidate = line.split("(")[0].strip().rstrip(":").upper()
            if ":" in line and line.upper() == line and header_candidate in _TOP_SECTIONS | {"LOCKED SYMBOLS"}:
                current = header_candidate
                sections[current] = ""
            elif current:
                sections[current] += line + "\n"
        return sections

    def _extract_list(self, body: str, marker: str) -> list[str]:
        items = []
        in_marker = False
        for line in body.splitlines():
            line = line.strip()
            if not line:
                continue
            if line.upper().endswith(":"):
                in_marker = marker in line.upper()
                continue
            if in_marker and line.startswith("-"):
                items.append(line[1:].strip())
        return items

    def _extract_bullets(self, body: str) -> list[str]:
        items = []
        for line in body.splitlines():
            line = line.strip()
            if line.startswith("-"):
                items.append(line[1:].strip())
        return items

    def _extract_numbers(self, body: str) -> dict:
        out = {}
        for line in body.splitlines():
            line = line.strip()
            if not line:
                continue
            m = re.search(r"(\d+(?:\.\d+)?)", line)
            if m:
                key = line.split(":")[0].strip().lower().replace("-", "_").replace(" ", "_")
                out[key] = float(m.group(1))
        return out

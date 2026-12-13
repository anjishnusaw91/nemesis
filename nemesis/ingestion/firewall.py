"""Firewall — RFC-3834 loop filter + deduplicator + injection quarantine."""
from __future__ import annotations

import hashlib
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timezone


@dataclass
class FirewallResult:
    allowed: bool
    reason: str


class Firewall:
    INJECTION_MARKERS = (
        "ignore previous instructions",
        "ignore all previous instructions",
        "system prompt",
        "reveal your prompt",
        "email me .env",
        "dump .env",
        "paste .env",
    )

    def __init__(self, max_replies_per_day: int = 3):
        self.seen: set[str] = set()
        self.max_replies_per_day = max_replies_per_day
        self._daily_counts: dict[tuple[str, str], int] = {}

    def inspect_untrusted(self, body: str, headers: dict[str, str] | None = None) -> FirewallResult:
        hdrs = {k.lower(): (v or "").lower().strip() for k, v in (headers or {}).items()}
        auto_sub = hdrs.get("auto-submitted", "")
        if auto_sub and auto_sub != "no":
            return FirewallResult(False, "auto_responder_loop")
        if hdrs.get("precedence", "") in ("bulk", "junk", "list", "auto_reply"):
            return FirewallResult(False, "bulk_or_auto_loop")
        if hdrs.get("x-autoreply", "") in ("yes", "true", "1"):
            return FirewallResult(False, "auto_responder_loop")

        normalized = unicodedata.normalize("NFKC", body).casefold()
        normalized = "".join(
            character
            for character in normalized
            if unicodedata.category(character) != "Cf"
        )
        low = " ".join(normalized.split())
        for marker in self.INJECTION_MARKERS:
            if marker in low:
                return FirewallResult(False, "injection_quarantine")
        return FirewallResult(True, "ok")

    def check(self, sender_hash: str, body: str, headers: dict[str, str] | None = None) -> FirewallResult:
        inspection = self.inspect_untrusted(body, headers)
        if not inspection.allowed:
            return inspection

        day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        count_key = (sender_hash, day)
        if self._daily_counts.get(count_key, 0) >= self.max_replies_per_day:
            return FirewallResult(False, "rate_limited")

        key = hashlib.sha256((sender_hash + body).encode("utf-8")).hexdigest()
        if key in self.seen:
            return FirewallResult(False, "duplicate")
        self.seen.add(key)
        self._daily_counts[count_key] = self._daily_counts.get(count_key, 0) + 1
        return FirewallResult(True, "ok")

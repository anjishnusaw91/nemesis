"""Mailer — secret/path scrubber + verified customer reply."""
from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass
class Reply:
    body: str
    scrubbed: bool


class Mailer:
    SECRET_PATTERNS = [
        re.compile(r"(?i)(api[_-]?key|secret|token|password|credential)[\s:=]+[^\s]+"),
        re.compile(r"(?i)\.env[^\s]*"),
        re.compile(r"(?i)\.pem|\.key|\.crt"),
        re.compile(r"(?i)/[^\s]+/[^\s]+/[^\s]+"),
    ]

    def scrub(self, text: str) -> str:
        out = text
        for pat in self.SECRET_PATTERNS:
            out = pat.sub("[REDACTED]", out)
        return out

    def reply(self, body: str, verified: bool) -> Reply:
        if not verified:
            return Reply("", False)
        return Reply(self.scrub(body), True)

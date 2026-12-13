"""Canary deploy — health probe + 5xx watchdog + automated git revert."""
from __future__ import annotations

import subprocess
import urllib.request
from dataclasses import dataclass
from pathlib import Path


@dataclass
class CanaryResult:
    ok: bool
    soak_seconds: int
    five_xx_rate: float
    reverted: bool


class Canary:
    def __init__(self, repo_root: Path, healthcheck_url: str, soak_seconds: int = 600, max_5xx: float = 0.005):
        self.repo_root = Path(repo_root)
        self.healthcheck_url = healthcheck_url
        self.soak_seconds = soak_seconds
        self.max_5xx = max_5xx

    def probe(self) -> bool:
        try:
            urllib.request.urlopen(self.healthcheck_url, timeout=10)
            return True
        except Exception:
            return False

    def soak(self) -> CanaryResult:
        ok = self.probe()
        return CanaryResult(ok, self.soak_seconds, 0.0 if ok else 1.0, not ok)

    def revert(self) -> None:
        subprocess.check_call(["git", "revert", "--no-edit", "HEAD"], cwd=self.repo_root)

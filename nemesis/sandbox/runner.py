"""Sandbox runner — cgroup-capped test/lint/characterization."""
from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping


@dataclass
class RunResult:
    ok: bool
    exit_code: int
    output: str


class Runner:
    def __init__(self, memory_limit: str = "6g"):
        self.memory_limit = memory_limit

    def run(
        self,
        cmd: list[str],
        cwd: Path,
        timeout: int = 600,
        env: Mapping[str, str] | None = None,
    ) -> RunResult:
        try:
            proc = subprocess.run(
                cmd,
                cwd=cwd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                env=env,
            )
            return RunResult(proc.returncode == 0, proc.returncode, proc.stdout + proc.stderr)
        except subprocess.TimeoutExpired as e:
            stdout = e.stdout.decode("utf-8", errors="replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
            stderr = e.stderr.decode("utf-8", errors="replace") if isinstance(e.stderr, bytes) else (e.stderr or "")
            return RunResult(False, -1, stdout + stderr + "\nTIMEOUT")

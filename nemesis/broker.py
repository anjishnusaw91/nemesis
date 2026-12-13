"""Phase Resource Broker — mutual exclusion of LLM vs sandbox phases."""
from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path


@dataclass
class BrokerState:
    phase: str = "idle"  # idle | llm | sandbox
    llm_pid: int | None = None
    sandbox_pid: int | None = None


class ResourceBroker:
    """Enforces Phase A (LLM) / Phase B (sandbox) mutual exclusion on a 16 GB host."""

    def __init__(self, config):
        self.config = config
        self.state = BrokerState()

    def _ram_gb(self) -> float:
        try:
            out = subprocess.check_output(
                ["wmic", "memphysical", "get", "capacity"],
                text=True,
                errors="replace",
            )
            for line in out.splitlines():
                line = line.strip()
                if line.isdigit():
                    return int(line) / (1024 ** 3)
        except Exception:
            pass
        return 16.0

    def check_budget(self) -> dict:
        total = self._ram_gb()
        ceiling = self.config.runtime.max_total_ram_gb
        return {
            "total_ram_gb": total,
            "ceiling_gb": ceiling,
            "ok": total >= ceiling,
            "sandbox_limit": self.config.runtime.sandbox_memory_limit,
        }

    def enter_llm(self) -> None:
        if self.state.phase == "sandbox":
            raise RuntimeError("Sandbox phase active; cannot enter LLM phase")
        self.state.phase = "llm"

    def enter_sandbox(self) -> None:
        if self.config.runtime.model.unload_during_sandbox and self.state.phase == "llm":
            self._unload_llm()
        self.state.phase = "sandbox"

    def exit_phase(self) -> None:
        self.state.phase = "idle"
        self.state.llm_pid = None
        self.state.sandbox_pid = None

    def _unload_llm(self) -> None:
        # llama-server is expected to be stopped by the caller; broker records the intent.
        self.state.llm_pid = None

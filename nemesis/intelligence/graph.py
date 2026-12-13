"""Cross-stack route/caller fan-out analyzer."""
from __future__ import annotations

import re
from pathlib import Path


class GraphAnalyzer:
    def __init__(self, root: Path):
        self.root = Path(root)

    def fan_out(self, symbol: str) -> dict:
        callers = []
        for path in self.root.rglob("*"):
            if path.is_file() and path.suffix in (".py", ".ts", ".js", ".go", ".rs", ".java", ".cs"):
                try:
                    content = path.read_text(encoding="utf-8", errors="replace")
                except Exception:
                    continue
                if re.search(rf"\b{re.escape(symbol)}\b", content):
                    callers.append(str(path.relative_to(self.root)))
        return {"symbol": symbol, "callers": callers, "fan_out": len(callers)}

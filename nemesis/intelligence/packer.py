"""Progressive skeleton + slice packer."""
from __future__ import annotations

from pathlib import Path


class Packer:
    def __init__(self, root: Path):
        self.root = Path(root)

    def skeleton(self, path: Path, max_lines: int = 200) -> str:
        content = path.read_text(encoding="utf-8", errors="replace")
        lines = content.splitlines()
        out = []
        for i, line in enumerate(lines, start=1):
            stripped = line.strip()
            if stripped.startswith(("def ", "class ", "function ", "export ", "import ", "from ")):
                out.append(f"{i}: {stripped}")
            if len(out) >= max_lines:
                break
        return "\n".join(out)

    def slice(self, path: Path, start: int, end: int) -> str:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        return "\n".join(lines[start - 1:end])

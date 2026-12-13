"""Anchored line-hunk patch engine with CRLF/LF preservation."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass
class PatchResult:
    applied: bool
    diff: str
    errors: list[str]
    lines_changed: int = 0


class Patcher:
    def apply(self, path: Path, hunks: list[dict]) -> PatchResult:
        raw = path.read_bytes()
        eol = "\r\n" if b"\r\n" in raw else "\n"
        text = raw.decode("utf-8", errors="replace")
        lines = text.splitlines(keepends=True)
        errors: list[str] = []
        diff_parts: list[str] = []
        lines_changed = 0
        for hunk in hunks:
            start = hunk.get("start")
            end = hunk.get("end")
            new_text = hunk.get("new_text", "")
            if start is None or end is None or start < 1 or end < start or start > len(lines) + 1:
                errors.append("hunk invalid start/end")
                continue
            if eol == "\r\n" and "\r\n" not in new_text and "\n" in new_text:
                new_text = new_text.replace("\n", "\r\n")
            old = "".join(lines[start - 1:end])
            lines[start - 1:end] = [new_text]
            lines_changed += max(end - start + 1, len(new_text.splitlines()))
            diff_parts.append(f"@@ {start}-{end} @@\n-{old}\n+{new_text}")
        if errors:
            return PatchResult(False, "\n".join(diff_parts), errors, lines_changed)
        path.write_bytes("".join(lines).encode("utf-8"))
        return PatchResult(True, "\n".join(diff_parts), [], lines_changed)

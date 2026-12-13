"""Ephemeral git worktree + CRLF/encoding preservation."""
from __future__ import annotations

import subprocess
from pathlib import Path


class Worktree:
    def __init__(self, repo_root: Path, worktree_root: Path):
        self.repo_root = Path(repo_root)
        self.worktree_root = Path(worktree_root)

    def create(self, branch: str, base_sha: str) -> Path:
        wt = self.worktree_root / branch
        wt.parent.mkdir(parents=True, exist_ok=True)
        subprocess.check_call(["git", "worktree", "add", str(wt), branch, "--detach"], cwd=self.repo_root)
        return wt

    def remove(self, wt: Path) -> None:
        subprocess.check_call(["git", "worktree", "remove", str(wt), "--force"], cwd=self.repo_root)

    def detect_encoding(self, path: Path) -> str:
        raw = path.read_bytes()
        if raw.startswith(b"\xff\xfe"):
            return "utf-16-le"
        if raw.startswith(b"\xef\xbb\xbf"):
            return "utf-8-sig"
        return "utf-8"

    def read_text(self, path: Path) -> str:
        enc = self.detect_encoding(path)
        return path.read_text(encoding=enc)

    def write_text(self, path: Path, content: str) -> None:
        enc = self.detect_encoding(path)
        path.write_text(content, encoding=enc)

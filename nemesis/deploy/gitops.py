"""GitOps — push/PR/git pre-commit hook."""
from __future__ import annotations

import subprocess
from pathlib import Path


class GitOps:
    def __init__(self, repo_root: Path):
        self.repo_root = Path(repo_root)

    def push_branch(self, branch: str) -> str:
        subprocess.check_call(["git", "push", "origin", branch], cwd=self.repo_root)
        return branch

    def create_pr(self, title: str, body: str, branch: str) -> str:
        subprocess.check_call(["gh", "pr", "create", "--title", title, "--body", body, "--head", branch], cwd=self.repo_root)
        return title

    def pre_commit_hook(self, message: str) -> None:
        hook = self.repo_root / ".git" / "hooks" / "pre-commit"
        hook.parent.mkdir(parents=True, exist_ok=True)
        hook.write_text(f"#!/bin/sh\n# NEMESIS pre-commit: {message}\n", encoding="utf-8")

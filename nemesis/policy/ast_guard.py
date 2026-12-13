"""AST guard — locked-symbol, glob ACL, and forbidden-construct enforcement."""
from __future__ import annotations

import fnmatch
import re
from pathlib import Path


def _glob_match(path_str: str, pattern: str) -> bool:
    norm_path = path_str.replace("\\", "/").lstrip("./")
    norm_pat = pattern.replace("\\", "/").lstrip("./")
    if fnmatch.fnmatch(norm_path, norm_pat):
        return True
    if norm_pat.startswith("**/") and fnmatch.fnmatch(norm_path, norm_pat[3:]):
        return True
    if norm_pat.endswith("/**") and norm_path.startswith(norm_pat[:-3].rstrip("/") + "/"):
        return True
    return False


class ASTGuard:
    FORBIDDEN_TEST_SKIP_PATTERNS = (
        r"@pytest\.mark\.skip",
        r"@unittest\.skip",
        r"\b(it|test|describe)\.skip\s*\(",
    )

    def __init__(self, rules):
        self.rules = rules

    def check_file(self, path: Path, content: str) -> list[str]:
        violations = []
        for sym in self.rules.locked_symbols:
            if re.search(rf"\b{re.escape(sym)}\b", content):
                violations.append(f"locked symbol '{sym}' referenced")
        path_str = str(path).replace("\\", "/")
        for pattern in self.rules.no_write:
            if _glob_match(path_str, pattern):
                violations.append(f"restricted write path '{path}'")
        for pattern in self.rules.no_read:
            if _glob_match(path_str, pattern):
                violations.append(f"restricted read path '{path}'")
        return violations

    def check_diff(self, diff: str) -> list[str]:
        violations = []
        for sym in self.rules.locked_symbols:
            if re.search(rf"\b{re.escape(sym)}\b", diff):
                violations.append(f"locked symbol '{sym}' in diff")
        for pat in self.FORBIDDEN_TEST_SKIP_PATTERNS:
            if re.search(pat, diff):
                violations.append("forbidden test-skipping annotation in diff")
        return violations

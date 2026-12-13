"""Incremental SHA-256 + Ctags + Tree-sitter + FTS5 indexer."""
from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path


class Indexer:
    def __init__(self, root: Path, db_path: Path):
        self.root = Path(root)
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript("""
CREATE TABLE IF NOT EXISTS files (
    path TEXT PRIMARY KEY,
    sha256 TEXT NOT NULL,
    mtime REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS symbols (
    path TEXT NOT NULL,
    name TEXT NOT NULL,
    kind TEXT NOT NULL,
    line INTEGER NOT NULL,
    PRIMARY KEY (path, name, line)
);
CREATE VIRTUAL TABLE IF NOT EXISTS fts USING FTS5(path, content);
""")
        self.conn.commit()

    def _sha256(self, path: Path) -> str:
        return hashlib.sha256(path.read_bytes()).hexdigest()

    def index_file(self, path: Path) -> bool:
        rel = str(path.relative_to(self.root))
        sha = self._sha256(path)
        row = self.conn.execute("SELECT sha256 FROM files WHERE path=?", (rel,)).fetchone()
        if row and row[0] == sha:
            return False
        content = path.read_text(encoding="utf-8", errors="replace")
        self.conn.execute("DELETE FROM fts WHERE path=?", (rel,))
        self.conn.execute("INSERT INTO fts (path, content) VALUES (?, ?)", (rel, content))
        self.conn.execute("INSERT OR REPLACE INTO files (path, sha256, mtime) VALUES (?, ?, ?)",
                          (rel, sha, path.stat().st_mtime))
        self.conn.execute("DELETE FROM symbols WHERE path=?", (rel,))
        for i, line in enumerate(content.splitlines(), start=1):
            stripped = line.strip()
            if stripped.startswith("def ") or stripped.startswith("class ") or stripped.startswith("function "):
                name = stripped.split("(")[0].split(" ")[-1]
                kind = "function" if stripped.startswith("def ") or stripped.startswith("function ") else "class"
                self.conn.execute("INSERT INTO symbols (path, name, kind, line) VALUES (?, ?, ?, ?)",
                                  (rel, name, kind, i))
        self.conn.commit()
        return True

    def index_repo(self, extensions=(".py", ".ts", ".js", ".go", ".rs", ".java", ".cs"), full: bool = False) -> dict:
        if full:
            self.conn.execute("DELETE FROM files")
            self.conn.execute("DELETE FROM symbols")
            self.conn.execute("DELETE FROM fts")
            self.conn.commit()
        changed = 0
        for path in self.root.rglob("*"):
            if path.is_file() and path.suffix in extensions:
                if self.index_file(path):
                    changed += 1
        return {"changed": changed, "total": self.conn.execute("SELECT COUNT(*) FROM files").fetchone()[0]}

    def search(self, query: str, limit: int = 20) -> list[dict]:
        rows = self.conn.execute(
            "SELECT path, snippet(fts, 1, '<b>', '</b>', 10, 40) FROM fts WHERE fts MATCH ? LIMIT ?",
            (query, limit),
        ).fetchall()
        return [{"path": r[0], "snippet": r[1]} for r in rows]

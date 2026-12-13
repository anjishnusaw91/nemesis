"""Append-only SQLite + hash-chained JSONL ledger."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS work_items (
    work_item_id     TEXT PRIMARY KEY,
    email_message_id TEXT NOT NULL UNIQUE,
    thread_root_id   TEXT NOT NULL,
    sender_hash      TEXT NOT NULL,
    work_domain      TEXT NOT NULL,
    risk_tier        INTEGER NOT NULL,
    status           TEXT NOT NULL,
    base_commit_sha  TEXT,
    target_commit_sha TEXT,
    created_at_utc   TEXT NOT NULL,
    updated_at_utc   TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ledger_events (
    seq_id           INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id         TEXT NOT NULL UNIQUE,
    work_item_id     TEXT NOT NULL,
    timestamp_utc    TEXT NOT NULL,
    event_type       TEXT NOT NULL,
    actor            TEXT NOT NULL,
    file_path        TEXT,
    old_start_line   INTEGER,
    old_end_line     INTEGER,
    new_start_line   INTEGER,
    new_end_line     INTEGER,
    before_sha256    TEXT,
    after_sha256     TEXT,
    before_content   TEXT,
    after_content    TEXT,
    unified_diff     TEXT,
    metadata_json    TEXT NOT NULL,
    prev_chain_hash  TEXT NOT NULL,
    chain_hash       TEXT NOT NULL,
    FOREIGN KEY (work_item_id) REFERENCES work_items(work_item_id)
);
CREATE TRIGGER IF NOT EXISTS prevent_ledger_update
BEFORE UPDATE ON ledger_events
BEGIN
    SELECT RAISE(ABORT, 'ledger_events is strictly append-only');
END;
CREATE TRIGGER IF NOT EXISTS prevent_ledger_delete
BEFORE DELETE ON ledger_events
BEGIN
    SELECT RAISE(ABORT, 'ledger_events is strictly append-only');
END;
"""


def _utcnow() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _canonical(payload: dict) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _chain_hash(prev: str, payload: dict) -> str:
    return hashlib.sha256((prev + _canonical(payload)).encode("utf-8")).hexdigest()


class LedgerStore:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.db_path = self.root / "ledger.db"
        self.jsonl_path = self.root / "ledger.jsonl"
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    def close(self) -> None:
        with self._lock:
            self.conn.close()

    def create_work_item(
        self,
        work_item_id: str,
        email_message_id: str,
        thread_root_id: str,
        sender_hash: str,
        work_domain: str,
        risk_tier: int,
        status: str,
        base_commit_sha: str | None = None,
    ) -> bool:
        now = _utcnow()
        with self._lock:
            cursor = self.conn.execute(
                "INSERT INTO work_items VALUES (?,?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(email_message_id) DO NOTHING",
                (
                    work_item_id,
                    email_message_id,
                    thread_root_id,
                    sender_hash,
                    work_domain,
                    risk_tier,
                    status,
                    base_commit_sha,
                    None,
                    now,
                    now,
                ),
            )
            self.conn.commit()
            return cursor.rowcount == 1

    def update_status(
        self,
        work_item_id: str,
        status: str,
        target_commit_sha: str | None = None,
        risk_tier: int | None = None,
    ) -> None:
        with self._lock:
            if risk_tier is None:
                self.conn.execute(
                    "UPDATE work_items SET status=?, target_commit_sha=COALESCE(?, target_commit_sha), updated_at_utc=? WHERE work_item_id=?",
                    (status, target_commit_sha, _utcnow(), work_item_id),
                )
            else:
                self.conn.execute(
                    "UPDATE work_items SET status=?, risk_tier=?, target_commit_sha=COALESCE(?, target_commit_sha), updated_at_utc=? WHERE work_item_id=?",
                    (status, risk_tier, target_commit_sha, _utcnow(), work_item_id),
                )
            self.conn.commit()

    def append_event(
        self,
        work_item_id: str,
        event_type: str,
        actor: str,
        file_path: str | None = None,
        old_start: int | None = None,
        old_end: int | None = None,
        new_start: int | None = None,
        new_end: int | None = None,
        before_sha256: str | None = None,
        after_sha256: str | None = None,
        before_content: str | None = None,
        after_content: str | None = None,
        unified_diff: str | None = None,
        metadata: dict | None = None,
    ) -> dict:
        with self._lock:
            prev = self._last_chain_hash()
            event_id = f"evt_{uuid.uuid4().hex[:20]}"
            ts = _utcnow()
            payload = {
                "event_id": event_id,
                "work_item_id": work_item_id,
                "timestamp_utc": ts,
                "event_type": event_type,
                "actor": actor,
                "file_path": file_path,
                "old_start_line": old_start,
                "old_end_line": old_end,
                "new_start_line": new_start,
                "new_end_line": new_end,
                "before_sha256": before_sha256,
                "after_sha256": after_sha256,
                "before_content": before_content,
                "after_content": after_content,
                "unified_diff": unified_diff,
                "metadata_json": json.dumps(metadata or {}, sort_keys=True),
                "prev_chain_hash": prev,
            }
            chain = _chain_hash(prev, payload)
            payload["chain_hash"] = chain
            self.conn.execute(
                "INSERT INTO ledger_events (event_id, work_item_id, timestamp_utc, event_type, actor, file_path, old_start_line, old_end_line, new_start_line, new_end_line, before_sha256, after_sha256, before_content, after_content, unified_diff, metadata_json, prev_chain_hash, chain_hash) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    event_id,
                    work_item_id,
                    ts,
                    event_type,
                    actor,
                    file_path,
                    old_start,
                    old_end,
                    new_start,
                    new_end,
                    before_sha256,
                    after_sha256,
                    before_content,
                    after_content,
                    unified_diff,
                    payload["metadata_json"],
                    prev,
                    chain,
                ),
            )
            self.conn.commit()
            with self.jsonl_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(payload, sort_keys=True) + "\n")
            return payload

    def _last_chain_hash(self) -> str:
        row = self.conn.execute("SELECT chain_hash FROM ledger_events ORDER BY seq_id DESC LIMIT 1").fetchone()
        return row[0] if row else "0" * 64

    def verify(self) -> dict:
        with self._lock:
            prev = "0" * 64
            rows = self.conn.execute(
                "SELECT seq_id, event_id, work_item_id, timestamp_utc, event_type, actor, file_path, old_start_line, old_end_line, new_start_line, new_end_line, before_sha256, after_sha256, before_content, after_content, unified_diff, metadata_json, prev_chain_hash, chain_hash FROM ledger_events ORDER BY seq_id"
            ).fetchall()
            errors = []
            for r in rows:
                seq_id, event_id, wi_id, ts, et, actor, fp, os_, oe, ns, ne, bs, as_, bc, ac, ud, mj, prev_chain, chain = r
                payload = {
                    "event_id": event_id,
                    "work_item_id": wi_id,
                    "timestamp_utc": ts,
                    "event_type": et,
                    "actor": actor,
                    "file_path": fp,
                    "old_start_line": os_,
                    "old_end_line": oe,
                    "new_start_line": ns,
                    "new_end_line": ne,
                    "before_sha256": bs,
                    "after_sha256": as_,
                    "before_content": bc,
                    "after_content": ac,
                    "unified_diff": ud,
                    "metadata_json": mj,
                    "prev_chain_hash": prev_chain,
                }
                if prev_chain != prev:
                    errors.append(f"seq {seq_id}: prev_chain_hash mismatch")
                expected = _chain_hash(prev, payload)
                if expected != chain:
                    errors.append(f"seq {seq_id}: chain_hash mismatch")
                prev = chain
            return {"ok": not errors, "events": len(rows), "errors": errors, "head_hash": prev}

    def inspect(self, work_item_id: str) -> list[dict]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT seq_id, event_id, timestamp_utc, event_type, actor, file_path, old_start_line, old_end_line, new_start_line, new_end_line, before_sha256, after_sha256, before_content, after_content, unified_diff, metadata_json, prev_chain_hash, chain_hash FROM ledger_events WHERE work_item_id=? ORDER BY seq_id",
                (work_item_id,),
            ).fetchall()
            return [
                {
                    "seq_id": r[0],
                    "event_id": r[1],
                    "work_item_id": work_item_id,
                    "timestamp_utc": r[2],
                    "event_type": r[3],
                    "actor": r[4],
                    "file_path": r[5],
                    "old_start": r[6],
                    "old_end": r[7],
                    "new_start": r[8],
                    "new_end": r[9],
                    "before_sha256": r[10],
                    "after_sha256": r[11],
                    "before_content": r[12],
                    "after_content": r[13],
                    "unified_diff": r[14],
                    "metadata": json.loads(r[15]),
                    "prev_chain_hash": r[16],
                    "chain_hash": r[17],
                }
                for r in rows
            ]

    def list_work_items(self, status: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock:
            if status:
                rows = self.conn.execute(
                    "SELECT work_item_id, email_message_id, thread_root_id, sender_hash, work_domain, risk_tier, status, base_commit_sha, target_commit_sha, created_at_utc, updated_at_utc FROM work_items WHERE status=? ORDER BY updated_at_utc DESC LIMIT ?",
                    (status, limit),
                ).fetchall()
            else:
                rows = self.conn.execute(
                    "SELECT work_item_id, email_message_id, thread_root_id, sender_hash, work_domain, risk_tier, status, base_commit_sha, target_commit_sha, created_at_utc, updated_at_utc FROM work_items ORDER BY updated_at_utc DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            return [
                {
                    "work_item_id": r[0],
                    "email_message_id": r[1],
                    "thread_root_id": r[2],
                    "sender_hash": r[3],
                    "work_domain": r[4],
                    "risk_tier": r[5],
                    "status": r[6],
                    "base_commit_sha": r[7],
                    "target_commit_sha": r[8],
                    "created_at_utc": r[9],
                    "updated_at_utc": r[10],
                }
                for r in rows
            ]

    def get_work_item(self, work_item_id: str) -> dict[str, Any] | None:
        with self._lock:
            r = self.conn.execute(
                "SELECT work_item_id, email_message_id, thread_root_id, sender_hash, work_domain, risk_tier, status, base_commit_sha, target_commit_sha, created_at_utc, updated_at_utc FROM work_items WHERE work_item_id=?",
                (work_item_id,),
            ).fetchone()
            if not r:
                return None
            return {
                "work_item_id": r[0],
                "email_message_id": r[1],
                "thread_root_id": r[2],
                "sender_hash": r[3],
                "work_domain": r[4],
                "risk_tier": r[5],
                "status": r[6],
                "base_commit_sha": r[7],
                "target_commit_sha": r[8],
                "created_at_utc": r[9],
                "updated_at_utc": r[10],
            }

    def get_work_item_by_message_id(self, message_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self.conn.execute(
                "SELECT work_item_id FROM work_items WHERE email_message_id=?",
                (message_id,),
            ).fetchone()
            return self.get_work_item(row[0]) if row else None

    def list_events(self, work_item_id: str | None = None, event_type: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
        with self._lock:
            clauses = []
            params: list[Any] = []
            if work_item_id:
                clauses.append("work_item_id=?")
                params.append(work_item_id)
            if event_type:
                clauses.append("event_type=?")
                params.append(event_type)
            where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
            params.append(limit)
            rows = self.conn.execute(
                f"SELECT seq_id, event_id, work_item_id, timestamp_utc, event_type, actor, file_path, old_start_line, old_end_line, new_start_line, new_end_line, before_sha256, after_sha256, unified_diff, metadata_json, prev_chain_hash, chain_hash FROM ledger_events {where} ORDER BY seq_id DESC LIMIT ?",
                params,
            ).fetchall()
            return [
                {
                    "seq_id": r[0],
                    "event_id": r[1],
                    "work_item_id": r[2],
                    "timestamp_utc": r[3],
                    "event_type": r[4],
                    "actor": r[5],
                    "file_path": r[6],
                    "old_start": r[7],
                    "old_end": r[8],
                    "new_start": r[9],
                    "new_end": r[10],
                    "before_sha256": r[11],
                    "after_sha256": r[12],
                    "unified_diff": r[13],
                    "metadata": json.loads(r[14]),
                    "prev_chain_hash": r[15],
                    "chain_hash": r[16],
                }
                for r in rows
            ]

    def stats(self) -> dict[str, Any]:
        with self._lock:
            total_tickets = self.conn.execute("SELECT COUNT(*) FROM work_items").fetchone()[0]
            total_events = self.conn.execute("SELECT COUNT(*) FROM ledger_events").fetchone()[0]
            by_status = dict(self.conn.execute("SELECT status, COUNT(*) FROM work_items GROUP BY status").fetchall())
            by_tier = dict(self.conn.execute("SELECT risk_tier, COUNT(*) FROM work_items GROUP BY risk_tier").fetchall())
            return {
                "total_tickets": total_tickets,
                "total_events": total_events,
                "by_status": by_status,
                "by_tier": by_tier,
            }

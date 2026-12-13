"""SQLite-backed RBAC with scrypt password hashing and HMAC session tokens."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

ROLE_PERMISSIONS: dict[str, list[str]] = {
    "admin": ["*"],
    "devops": [
        "overview:read",
        "pipeline:read",
        "tickets:read",
        "canary:read",
        "canary:write",
        "deploy:write",
        "approvals:decide",
        "sandbox:read",
        "broker:read",
    ],
    "systems_engineer": [
        "overview:read",
        "pipeline:read",
        "broker:read",
        "broker:write",
        "indexer:read",
        "indexer:write",
        "slm:read",
        "slm:write",
        "canary:read",
        "sandbox:read",
        "worktrees:read",
    ],
    "developer": [
        "overview:read",
        "pipeline:read",
        "tickets:read",
        "diffs:read",
        "approvals:decide",
        "sandbox:read",
        "policy:read",
    ],
    "security_auditor": [
        "overview:read",
        "ledger:read",
        "ledger:verify",
        "policy:read",
        "firewall:read",
        "tickets:read",
    ],
    "support_lead": [
        "overview:read",
        "pipeline:read",
        "tickets:read",
        "tickets:create",
        "replies:read",
    ],
}

ROLE_SECTIONS: dict[str, list[str]] = {
    "admin": ["live", "tickets", "diffs", "ledger", "canary", "systems", "policy", "support", "rbac", "settings"],
    "devops": ["live", "tickets", "canary", "systems"],
    "systems_engineer": ["live", "systems", "canary"],
    "developer": ["live", "tickets", "diffs", "policy"],
    "security_auditor": ["live", "tickets", "ledger", "policy"],
    "support_lead": ["live", "tickets", "support"],
}

RBAC_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    username      TEXT PRIMARY KEY,
    display_name  TEXT NOT NULL,
    role          TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    salt_hex      TEXT NOT NULL,
    active        INTEGER NOT NULL DEFAULT 1,
    extra_perms   TEXT NOT NULL DEFAULT '[]',
    created_at    INTEGER NOT NULL
);
"""


def _hash_password(password: str, salt: bytes) -> str:
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=16384, r=8, p=1, dklen=32)
    return dk.hex()


class RBACStore:
    def __init__(self, db_path: Path, session_secret: str | None = None):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._secret = (session_secret or os.environ.get("NEMESIS_SESSION_SECRET") or "nemesis-local-rbac-secret").encode("utf-8")
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(RBAC_SCHEMA)
        self.conn.commit()

    def close(self) -> None:
        with self._lock:
            self.conn.close()

    def ensure_bootstrap_admin(self, username: str = "admin", password: str = "nemesis-admin") -> bool:
        with self._lock:
            count = self.conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
            if count == 0:
                self.create_user(username, "System Administrator", "admin", password)
                return True
            return False

    def create_user(
        self,
        username: str,
        display_name: str,
        role: str,
        password: str,
        extra_perms: list[str] | None = None,
    ) -> dict[str, Any]:
        if role not in ROLE_PERMISSIONS:
            raise ValueError(f"Unknown role '{role}'. Valid: {', '.join(ROLE_PERMISSIONS)}")
        salt = secrets.token_bytes(16)
        pw_hash = _hash_password(password, salt)
        now = int(time.time())
        with self._lock:
            self.conn.execute(
                "INSERT INTO users (username, display_name, role, password_hash, salt_hex, active, extra_perms, created_at) VALUES (?,?,?,?,?,1,?,?)",
                (username, display_name, role, pw_hash, salt.hex(), json.dumps(extra_perms or []), now),
            )
            self.conn.commit()
        return self.get_user(username)  # type: ignore[return-value]

    def get_user(self, username: str) -> dict[str, Any] | None:
        with self._lock:
            row = self.conn.execute(
                "SELECT username, display_name, role, active, extra_perms, created_at FROM users WHERE username=?",
                (username,),
            ).fetchone()
            if not row:
                return None
            role = row[2]
            extra = json.loads(row[4])
            perms = list(dict.fromkeys(ROLE_PERMISSIONS.get(role, []) + extra))
            return {
                "username": row[0],
                "display_name": row[1],
                "role": role,
                "active": bool(row[3]),
                "permissions": perms,
                "sections": ROLE_SECTIONS.get(role, ["live"]),
                "created_at": row[5],
            }

    def list_users(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT username, display_name, role, active, extra_perms, created_at FROM users ORDER BY created_at ASC"
            ).fetchall()
            out = []
            for r in rows:
                extra = json.loads(r[4])
                out.append({
                    "username": r[0],
                    "display_name": r[1],
                    "role": r[2],
                    "active": bool(r[3]),
                    "permissions": list(dict.fromkeys(ROLE_PERMISSIONS.get(r[2], []) + extra)),
                    "sections": ROLE_SECTIONS.get(r[2], ["live"]),
                    "created_at": r[5],
                })
            return out

    def set_role(self, username: str, role: str) -> bool:
        if role not in ROLE_PERMISSIONS:
            raise ValueError(f"Unknown role '{role}'")
        with self._lock:
            cur = self.conn.execute("UPDATE users SET role=? WHERE username=?", (role, username))
            self.conn.commit()
            return cur.rowcount > 0

    def set_active(self, username: str, active: bool) -> bool:
        with self._lock:
            cur = self.conn.execute("UPDATE users SET active=? WHERE username=?", (1 if active else 0, username))
            self.conn.commit()
            return cur.rowcount > 0

    def authenticate(self, username: str, password: str) -> dict[str, Any] | None:
        with self._lock:
            row = self.conn.execute(
                "SELECT password_hash, salt_hex, active FROM users WHERE username=?",
                (username,),
            ).fetchone()
            if not row or not row[2]:
                return None
            expected = row[0]
            salt = bytes.fromhex(row[1])
            actual = _hash_password(password, salt)
            if not hmac.compare_digest(actual, expected):
                return None
            return self.get_user(username)

    def issue_token(self, user: dict[str, Any], ttl_seconds: int = 43200) -> str:
        payload = {
            "u": user["username"],
            "r": user["role"],
            "exp": int(time.time()) + ttl_seconds,
        }
        raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
        body = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
        sig = hmac.new(self._secret, body.encode("ascii"), hashlib.sha256).hexdigest()
        return f"{body}.{sig}"

    def verify_token(self, token: str) -> dict[str, Any] | None:
        try:
            body, sig = token.rsplit(".", 1)
            expected = hmac.new(self._secret, body.encode("ascii"), hashlib.sha256).hexdigest()
            if not hmac.compare_digest(sig, expected):
                return None
            padded = body + "=" * (-len(body) % 4)
            payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
            if payload["exp"] < int(time.time()):
                return None
            user = self.get_user(payload["u"])
            if not user or not user["active"]:
                return None
            return user
        except Exception:
            return None

    @staticmethod
    def has_permission(user: dict[str, Any] | None, permission: str) -> bool:
        if not user:
            return False
        perms = user.get("permissions", [])
        return "*" in perms or permission in perms

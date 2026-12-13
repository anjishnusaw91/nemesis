"""Approval gate — HMAC-SHA256 1-click single-use tokens + base-commit drift check."""
from __future__ import annotations

import hashlib
import hmac
import json
import time
import uuid
from dataclasses import dataclass


@dataclass
class ApprovalToken:
    token: str
    expires_at: int
    payload: dict


class ApprovalGate:
    def __init__(self, secret: str, ttl_seconds: int = 86400):
        self.secret = secret
        self.ttl = ttl_seconds
        self._consumed_nonces: set[str] = set()

    def issue(self, work_item_id: str, base_commit_sha: str) -> ApprovalToken:
        payload = {
            "work_item_id": work_item_id,
            "base_commit_sha": base_commit_sha,
            "expires_at": int(time.time()) + self.ttl,
            "nonce": uuid.uuid4().hex[:16],
        }
        body = json.dumps(payload, sort_keys=True)
        sig = hmac.new(self.secret.encode(), body.encode(), hashlib.sha256).hexdigest()
        return ApprovalToken(f"{body}.{sig}", payload["expires_at"], payload)

    def verify(self, token: str, current_base_sha: str, consume: bool = False) -> bool:
        try:
            body, sig = token.rsplit(".", 1)
            expected = hmac.new(self.secret.encode(), body.encode(), hashlib.sha256).hexdigest()
            if not hmac.compare_digest(sig, expected):
                return False
            payload = json.loads(body)
            if payload["expires_at"] < int(time.time()):
                return False
            if payload["base_commit_sha"] != current_base_sha:
                return False
            nonce = payload.get("nonce")
            if nonce and nonce in self._consumed_nonces:
                return False
            if consume and nonce:
                self._consumed_nonces.add(nonce)
            return True
        except Exception:
            return False

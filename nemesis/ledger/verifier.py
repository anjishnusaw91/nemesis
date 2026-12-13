"""Ledger verifier — tamper detection over the hash chain."""
from __future__ import annotations

from .store import LedgerStore


class LedgerVerifier:
    def __init__(self, store: LedgerStore):
        self.store = store

    def verify(self) -> dict:
        return self.store.verify()

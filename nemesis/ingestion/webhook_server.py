"""Webhook server — Resend/Postmark/Mailgun/SES adapter."""
from __future__ import annotations

import json
from dataclasses import dataclass


@dataclass
class WebhookEvent:
    provider: str
    event_type: str
    payload: dict


class WebhookServer:
    def parse(self, provider: str, body: bytes) -> WebhookEvent:
        try:
            payload = json.loads(body)
        except Exception:
            payload = {}
        return WebhookEvent(provider, payload.get("event_type", "unknown"), payload)

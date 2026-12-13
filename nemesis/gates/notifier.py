"""Notifier — Slack/Teams/Email/GitHub PR cards."""
from __future__ import annotations

import json
import urllib.request
from dataclasses import dataclass


@dataclass
class Notification:
    channel: str
    title: str
    body: str


class Notifier:
    def __init__(self, slack_webhook: str | None = None):
        self.slack_webhook = slack_webhook

    def send_slack(self, title: str, body: str) -> bool:
        if not self.slack_webhook:
            return False
        payload = json.dumps({"text": f"{title}\n{body}"}).encode()
        req = urllib.request.Request(self.slack_webhook, data=payload, method="POST", headers={"Content-Type": "application/json"})
        try:
            urllib.request.urlopen(req, timeout=10)
            return True
        except Exception:
            return False

    def send(self, notification: Notification) -> bool:
        if notification.channel == "slack":
            return self.send_slack(notification.title, notification.body)
        return False

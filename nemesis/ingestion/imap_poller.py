"""IMAP poller — IDLE + RFC-5322 thread parser."""
from __future__ import annotations

import email
import hashlib
import imaplib
from dataclasses import dataclass, field
from typing import Callable


@dataclass
class InboundMessage:
    message_id: str
    thread_root_id: str
    sender_hash: str
    subject: str
    body: str
    sender: str = ""
    headers: dict[str, str] = field(default_factory=dict)


def _extract_body(msg: email.message.Message) -> str:
    if msg.is_multipart():
        for part in msg.walk():
            ctype = part.get_content_type()
            disp = str(part.get("Content-Disposition", ""))
            if ctype == "text/plain" and "attachment" not in disp:
                payload = part.get_payload(decode=True)
                if payload is not None:
                    charset = part.get_content_charset() or "utf-8"
                    return payload.decode(charset, errors="replace")
        for part in msg.walk():
            if part.get_content_type() == "text/html":
                payload = part.get_payload(decode=True)
                if payload is not None:
                    charset = part.get_content_charset() or "utf-8"
                    return payload.decode(charset, errors="replace")
    payload = msg.get_payload(decode=True)
    if isinstance(payload, bytes):
        charset = msg.get_content_charset() or "utf-8"
        return payload.decode(charset, errors="replace")
    return str(msg.get_payload() or "")


class IMAPPoller:
    def __init__(self, host: str, port: int = 993, username: str = "", password: str = "", folder: str = "INBOX"):
        self.host = host
        self.port = port
        self.username = username
        self.password = password
        self.folder = folder

    def fetch_unseen(
        self,
        on_ingested: Callable[[InboundMessage], object] | None = None,
    ) -> list[InboundMessage]:
        out: list[InboundMessage] = []
        if not self.host:
            raise ValueError("IMAP host is required.")
        with imaplib.IMAP4_SSL(self.host, self.port) as imap:
            status, _ = imap.login(self.username, self.password)
            if status != "OK":
                raise imaplib.IMAP4.error("IMAP login failed.")
            status, _ = imap.select(self.folder)
            if status != "OK":
                raise imaplib.IMAP4.error(f"Could not select IMAP folder '{self.folder}'.")
            status, data = imap.search(None, "UNSEEN")
            if status != "OK":
                raise imaplib.IMAP4.error("Could not search for unseen IMAP messages.")
            for num in data[0].split():
                status, msg_data = imap.fetch(num, "(RFC822)")
                if status != "OK" or not msg_data:
                    raise imaplib.IMAP4.error(f"Could not fetch IMAP message {num.decode('ascii', errors='replace')}.")
                raw = msg_data[0][1] if isinstance(msg_data[0], tuple) else msg_data[0]
                msg = email.message_from_bytes(raw)
                sender = msg.get("From", "")
                sender_hash = hashlib.sha256(sender.strip().lower().encode("utf-8")).hexdigest()[:16]
                headers = {
                    "Auto-Submitted": msg.get("Auto-Submitted", ""),
                    "Precedence": msg.get("Precedence", ""),
                    "X-Autoreply": msg.get("X-Autoreply", ""),
                }
                message = InboundMessage(
                    message_id=msg.get("Message-ID", ""),
                    thread_root_id=msg.get("In-Reply-To", msg.get("References", msg.get("Message-ID", ""))),
                    sender_hash=sender_hash,
                    subject=msg.get("Subject", ""),
                    body=_extract_body(msg),
                    sender=sender,
                    headers=headers,
                )
                if on_ingested:
                    on_ingested(message)
                out.append(message)
                if on_ingested:
                    status, _ = imap.store(num, "+FLAGS", "\\Seen")
                    if status != "OK":
                        raise imaplib.IMAP4.error("Could not mark processed IMAP message as seen.")
        return out

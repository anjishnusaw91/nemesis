"""Project registration, verification, encrypted credentials, and mailbox monitoring."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from nemesis.daemon import NemesisDaemon
from nemesis.ingestion.imap_poller import IMAPPoller
from nemesis.installer import install

IGNORED_DIRECTORIES = {
    ".git",
    ".hg",
    ".svn",
    ".nemesis",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".next",
    "dist",
    "build",
    "target",
}
MAX_PROJECT_FILES = 100_000
MAX_TREE_FILES = 20_000


class ProjectUnavailableError(Exception):
    pass


class MailMonitor:
    def __init__(self, daemon: NemesisDaemon, settings: dict[str, Any], password: str):
        self.daemon = daemon
        self.settings = settings
        self.password = password
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="nemesis-imap-monitor", daemon=True)
        self._lock = threading.Lock()
        self._state: dict[str, Any] = {
            "running": True,
            "last_checked": None,
            "last_error": None,
            "received": 0,
        }

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(timeout=3)

    def status(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._state)

    def _run(self) -> None:
        interval = max(10, int(self.settings.get("imap_poll_interval_sec", 30)))
        while not self._stop.is_set():
            try:
                poller = IMAPPoller(
                    self.settings["imap_host"],
                    port=int(self.settings.get("imap_port", 993)),
                    username=self.settings["imap_username"],
                    password=self.password,
                    folder=self.settings.get("imap_folder") or "INBOX",
                )
                messages = poller.fetch_unseen(on_ingested=self.daemon.ingest_email)
                state = {
                    "running": True,
                    "last_checked": int(time.time()),
                    "last_error": None,
                    "received": len(messages),
                }
            except Exception as exc:
                state = {
                    "running": True,
                    "last_checked": int(time.time()),
                    "last_error": str(exc),
                    "received": 0,
                }
            with self._lock:
                self._state.update(state)
            self._stop.wait(interval)
        with self._lock:
            self._state["running"] = False


class ProjectManager:
    def __init__(self, data_dir: Path):
        self.data_dir = Path(data_dir).expanduser().resolve()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._connection = sqlite3.connect(self.data_dir / "dashboard.db", check_same_thread=False)
        self._connection.execute("PRAGMA journal_mode=WAL")
        self._connection.executescript("""
CREATE TABLE IF NOT EXISTS projects (
    project_id TEXT PRIMARY KEY,
    project_path TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    added_at INTEGER NOT NULL,
    settings_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS project_secrets (
    project_id TEXT NOT NULL,
    secret_name TEXT NOT NULL,
    encrypted_value TEXT NOT NULL,
    PRIMARY KEY (project_id, secret_name)
);
""")
        self._connection.commit()
        self._cipher = AESGCM(self._load_encryption_key())
        self._daemons: dict[str, NemesisDaemon] = {}
        self._mail_monitors: dict[str, MailMonitor] = {}
        self._errors: dict[str, str] = {}
        for project in self.list_projects():
            try:
                self.get_daemon(project["id"])
            except Exception as exc:
                self._errors[project["id"]] = str(exc)

    def _load_encryption_key(self) -> bytes:
        key_path = self.data_dir / "credentials.key"
        if key_path.exists():
            key = key_path.read_bytes()
            if len(key) != 32:
                raise RuntimeError(f"Invalid dashboard encryption key: {key_path}")
            return key
        key = secrets.token_bytes(32)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        descriptor = os.open(key_path, flags, 0o600)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(key)
        try:
            os.chmod(key_path, 0o600)
        except OSError:
            pass
        return key

    @staticmethod
    def _normalize_path(raw_path: str) -> Path:
        value = raw_path.strip()
        path = Path(value).expanduser()
        if not path.is_absolute() and re.match(r"^[A-Za-z]:[\\/]", value):
            drive = value[0].lower()
            remainder = value[2:].replace("\\", "/")
            path = Path(f"/mnt/{drive}{remainder}")
        if not path.is_absolute():
            raise ValueError("Enter an absolute project directory path.")
        return path.resolve(strict=True)

    @staticmethod
    def _walk(root: Path):
        count = 0
        log_files: list[str] = []
        truncated = False
        for current, directories, filenames in os.walk(root, followlinks=False):
            current_path = Path(current)
            directories[:] = sorted(
                name for name in directories
                if name.lower() not in IGNORED_DIRECTORIES
                and not (current_path / name).is_symlink()
            )
            for name in sorted(filenames):
                file_path = current_path / name
                if file_path.is_symlink():
                    continue
                count += 1
                if file_path.suffix.lower() == ".log" and len(log_files) < 50:
                    log_files.append(file_path.relative_to(root).as_posix())
                if count >= MAX_PROJECT_FILES:
                    truncated = True
                    return count, log_files, truncated
        for candidate in (root / "logs", root / "log", root / ".nemesis" / "logs"):
            if candidate.is_dir():
                rel = candidate.relative_to(root).as_posix()
                if rel not in log_files:
                    log_files.append(rel)
        return count, log_files, truncated

    def verify_project(self, raw_path: str) -> dict[str, Any]:
        path = self._normalize_path(raw_path)
        if not path.is_dir():
            raise ValueError("The selected path is not a directory.")
        if not os.access(path, os.R_OK | os.X_OK):
            raise ValueError("The project directory is not readable.")
        count, logs, truncated = self._walk(path)
        project_id = hashlib.sha256(str(path).casefold().encode("utf-8")).hexdigest()[:16]
        return {
            "id": project_id,
            "name": path.name or str(path),
            "path": str(path),
            "files": count,
            "files_truncated": truncated,
            "git_repository": (path / ".git").exists(),
            "logs": logs,
            "already_added": self._get_project_row(project_id) is not None,
        }

    def list_projects(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._connection.execute(
                "SELECT project_id, project_path, name, added_at FROM projects ORDER BY added_at DESC"
            ).fetchall()
        return [
            {
                "id": row[0],
                "path": row[1],
                "name": row[2],
                "added_at": row[3],
                "available": Path(row[1]).is_dir(),
                "error": self._errors.get(row[0]),
            }
            for row in rows
        ]

    def add_project(self, raw_path: str) -> dict[str, Any]:
        verified = self.verify_project(raw_path)
        project_id = verified["id"]
        if verified["already_added"]:
            return verified
        project_path = Path(verified["path"])
        install(
            project_path,
            skip_models=True,
            skip_rbac=True,
            skip_ui=True,
            skip_hooks=True,
        )
        daemon = NemesisDaemon(project_path)
        endpoint = daemon.slm.active_endpoint()
        settings = self._default_settings()
        settings.update({
            "llm_provider": endpoint.get("provider", ""),
            "llm_endpoint_url": endpoint.get("url", ""),
            "llm_model_id": endpoint.get("model_id", ""),
        })
        with self._lock:
            self._connection.execute(
                "INSERT INTO projects (project_id, project_path, name, added_at, settings_json) VALUES (?, ?, ?, ?, ?)",
                (project_id, str(project_path), verified["name"], int(time.time()), json.dumps(settings)),
            )
            if endpoint.get("api_key"):
                self._save_secret_locked(project_id, "llm_api_key", endpoint["api_key"])
            self._connection.commit()
            self._daemons[project_id] = daemon
        self._apply_model_settings(daemon, settings, self._get_secret(project_id, "llm_api_key") or "")
        self._start_mail_monitor(project_id, daemon, settings)
        return {**verified, "already_added": False}

    def register_existing_project(self, project_path: Path, install_dir: Path | None = None) -> str:
        path = Path(project_path).expanduser().resolve(strict=True)
        project_id = hashlib.sha256(str(path).casefold().encode("utf-8")).hexdigest()[:16]
        if self._get_project_row(project_id):
            return project_id
        daemon = NemesisDaemon(path, install_dir=install_dir)
        endpoint = daemon.slm.active_endpoint()
        settings = self._default_settings()
        settings.update({
            "llm_provider": endpoint.get("provider", ""),
            "llm_endpoint_url": endpoint.get("url", ""),
            "llm_model_id": endpoint.get("model_id", ""),
        })
        with self._lock:
            self._connection.execute(
                "INSERT INTO projects (project_id, project_path, name, added_at, settings_json) VALUES (?, ?, ?, ?, ?)",
                (project_id, str(path), path.name or str(path), int(time.time()), json.dumps(settings)),
            )
            if endpoint.get("api_key"):
                self._save_secret_locked(project_id, "llm_api_key", endpoint["api_key"])
            self._connection.commit()
            self._daemons[project_id] = daemon
        self._apply_model_settings(daemon, settings, self._get_secret(project_id, "llm_api_key") or "")
        self._start_mail_monitor(project_id, daemon, settings)
        return project_id

    @staticmethod
    def _default_settings() -> dict[str, Any]:
        return {
            "llm_provider": "customendpoint",
            "llm_endpoint_url": "",
            "llm_model_id": "",
            "imap_enabled": False,
            "imap_host": "",
            "imap_port": 993,
            "imap_username": "",
            "imap_folder": "INBOX",
            "imap_poll_interval_sec": 30,
        }

    def _get_project_row(self, project_id: str):
        with self._lock:
            return self._connection.execute(
                "SELECT project_id, project_path, name, added_at, settings_json FROM projects WHERE project_id=?",
                (project_id,),
            ).fetchone()

    def _save_secret_locked(self, project_id: str, secret_name: str, value: str) -> None:
        nonce = secrets.token_bytes(12)
        ciphertext = self._cipher.encrypt(nonce, value.encode("utf-8"), project_id.encode("utf-8"))
        token = base64.urlsafe_b64encode(nonce + ciphertext).decode("ascii")
        self._connection.execute(
            "INSERT OR REPLACE INTO project_secrets (project_id, secret_name, encrypted_value) VALUES (?, ?, ?)",
            (project_id, secret_name, token),
        )

    def _get_secret(self, project_id: str, secret_name: str) -> str | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT encrypted_value FROM project_secrets WHERE project_id=? AND secret_name=?",
                (project_id, secret_name),
            ).fetchone()
        if not row:
            return None
        raw = base64.urlsafe_b64decode(row[0].encode("ascii"))
        return self._cipher.decrypt(raw[:12], raw[12:], project_id.encode("utf-8")).decode("utf-8")

    def get_daemon(self, project_id: str) -> NemesisDaemon:
        with self._lock:
            daemon = self._daemons.get(project_id)
            row = self._connection.execute(
                "SELECT project_path, settings_json FROM projects WHERE project_id=?",
                (project_id,),
            ).fetchone()
            if not row:
                raise KeyError("project not found")
            if daemon is None:
                path = Path(row[0])
                if not path.is_dir():
                    raise ProjectUnavailableError(f"Project directory is unavailable: {path}")
                daemon = NemesisDaemon(path)
                self._daemons[project_id] = daemon
            settings = json.loads(row[1])
        self._apply_model_settings(daemon, settings, self._get_secret(project_id, "llm_api_key") or "")
        self._start_mail_monitor(project_id, daemon, settings)
        return daemon

    @staticmethod
    def _apply_model_settings(daemon: NemesisDaemon, settings: dict[str, Any], api_key: str) -> None:
        daemon.slm.endpoint_override = {
            "provider": settings["llm_provider"],
            "provider_name": settings["llm_provider"],
            "url": settings["llm_endpoint_url"],
            "model_id": settings["llm_model_id"],
            "model_name": settings["llm_model_id"],
        }
        daemon.slm.api_key_override = api_key

    def project_tree(self, project_id: str) -> dict[str, Any]:
        row = self._get_project_row(project_id)
        if not row:
            raise KeyError("project not found")
        root = Path(row[1])
        if not root.is_dir():
            raise ProjectUnavailableError(f"Project directory is unavailable: {root}")
        tree: dict[str, Any] = {"name": row[2], "path": "", "type": "directory", "children": []}
        nodes = {"": tree}
        count = 0
        truncated = False
        for current, directories, filenames in os.walk(root, followlinks=False):
            current_path = Path(current)
            relative = current_path.relative_to(root).as_posix()
            parent = nodes.get("" if relative == "." else relative)
            if parent is None:
                continue
            directories[:] = sorted(
                name for name in directories
                if name.lower() not in IGNORED_DIRECTORIES
                and not (current_path / name).is_symlink()
            )
            for name in directories:
                rel = (current_path / name).relative_to(root).as_posix()
                node = {"name": name, "path": rel, "type": "directory", "children": []}
                parent["children"].append(node)
                nodes[rel] = node
            for name in sorted(filenames):
                file_path = current_path / name
                if file_path.is_symlink():
                    continue
                count += 1
                if count > MAX_TREE_FILES:
                    truncated = True
                    break
                parent["children"].append({
                    "name": name,
                    "path": file_path.relative_to(root).as_posix(),
                    "type": "file",
                })
            if truncated:
                break
        return {"tree": tree, "files": min(count, MAX_TREE_FILES), "truncated": truncated}

    def get_settings(self, project_id: str) -> dict[str, Any]:
        row = self._get_project_row(project_id)
        if not row:
            raise KeyError("project not found")
        settings = json.loads(row[4])
        settings["llm_api_key_configured"] = bool(self._get_secret(project_id, "llm_api_key"))
        settings["imap_password_configured"] = bool(self._get_secret(project_id, "imap_password"))
        monitor = self._mail_monitors.get(project_id)
        settings["mail_monitor"] = monitor.status() if monitor else {
            "running": False,
            "last_checked": None,
            "last_error": None,
            "received": 0,
        }
        return settings

    def save_settings(
        self,
        project_id: str,
        settings: dict[str, Any],
        secrets_to_save: dict[str, str],
    ) -> dict[str, Any]:
        daemon = self.get_daemon(project_id)
        row = self._get_project_row(project_id)
        if not row:
            raise KeyError("project not found")
        existing = json.loads(row[4])
        merged = dict(existing)
        merged.update(settings)
        with self._lock:
            if self._provider_family(merged.get("llm_provider")) != self._provider_family(existing.get("llm_provider")):
                self._connection.execute(
                    "DELETE FROM project_secrets WHERE project_id=? AND secret_name='llm_api_key'",
                    (project_id,),
                )
            for name, value in secrets_to_save.items():
                if value:
                    self._save_secret_locked(project_id, name, value)
            self._connection.execute(
                "UPDATE projects SET settings_json=? WHERE project_id=?",
                (json.dumps(merged), project_id),
            )
            self._connection.commit()
        self._apply_model_settings(daemon, merged, self._get_secret(project_id, "llm_api_key") or "")
        self._start_mail_monitor(project_id, daemon, merged, restart=True)
        return self.get_settings(project_id)

    @staticmethod
    def _provider_family(provider: str | None) -> str:
        if str(provider or "").strip().lower() in {"gemini", "google", "google-ai-studio", "google_ai_studio"}:
            return "gemini"
        return "openai-compatible"

    def _start_mail_monitor(
        self,
        project_id: str,
        daemon: NemesisDaemon,
        settings: dict[str, Any],
        restart: bool = False,
    ) -> None:
        existing = self._mail_monitors.get(project_id)
        if existing and not restart:
            return
        if existing:
            existing.stop()
            self._mail_monitors.pop(project_id, None)
        password = self._get_secret(project_id, "imap_password") or ""
        if not (
            settings.get("imap_enabled")
            and settings.get("imap_host")
            and settings.get("imap_username")
            and password
        ):
            return
        monitor = MailMonitor(daemon, settings, password)
        self._mail_monitors[project_id] = monitor
        monitor.start()

    def close(self) -> None:
        for monitor in list(self._mail_monitors.values()):
            monitor.stop()
        for daemon in list(self._daemons.values()):
            daemon.close()
        with self._lock:
            self._connection.close()

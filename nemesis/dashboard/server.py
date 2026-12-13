"""Stdlib ThreadingHTTPServer + SSE + RBAC API for the Nemesis Realtime Dashboard."""
from __future__ import annotations

import json
import mimetypes
import queue
import sqlite3
import threading
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, parse_qsl, urlparse

from nemesis.daemon import NemesisDaemon
from nemesis.dashboard.projects import ProjectManager, ProjectUnavailableError
from nemesis.rbac.store import ROLE_PERMISSIONS, ROLE_SECTIONS, RBACStore

CANARY_STATUSES = {
    "DEPLOYING_CANARY",
    "DEPLOY_VERIFIED",
    "REPLY_SENT",
    "AUTO_ROLLED_BACK",
    "AWAITING_APPROVAL",
}


def _ui_dir(install_dir: Path) -> Path:
    packaged_ui = Path(__file__).resolve().parent.parent / "ui"
    if (packaged_ui / "index.html").exists():
        return packaged_ui
    installed_ui = install_dir / "ui"
    if (installed_ui / "index.html").exists():
        return installed_ui
    return packaged_ui


class DashboardServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(
        self,
        server_address: tuple[str, int],
        daemon: NemesisDaemon | None,
        rbac: RBACStore,
        projects: ProjectManager,
        default_project_id: str | None = None,
    ):
        self._default_nemesis = daemon
        self._request_context = threading.local()
        self.projects = projects
        self.default_project_id = default_project_id
        self.rbac = rbac
        self.ui_root = _ui_dir(daemon.install_dir) if daemon else Path(__file__).resolve().parent.parent / "ui"
        super().__init__(server_address, _DashboardHandler)

    @property
    def nemesis(self) -> NemesisDaemon | None:
        return getattr(self._request_context, "nemesis", self._default_nemesis)

    def select_project(self, project_id: str | None) -> None:
        if project_id:
            self._request_context.nemesis = self.projects.get_daemon(project_id)
        else:
            self._request_context.nemesis = self._default_nemesis

    def close_resources(self) -> None:
        self.projects.close()
        self.rbac.close()


class _DashboardHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:
        return

    @property
    def srv(self) -> DashboardServer:
        return self.server  # type: ignore[return-value]

    def _send_json(self, code: int, payload: Any, extra_headers: dict[str, str] | None = None) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        for k, v in (extra_headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(raw)
        self.wfile.flush()
        self.close_connection = True

    def _read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        return json.loads(raw.decode("utf-8"))

    def _current_user(self) -> dict[str, Any] | None:
        auth = self.headers.get("Authorization", "")
        if auth.startswith("Bearer "):
            user = self.srv.rbac.verify_token(auth[7:].strip())
            if user:
                return user
        cookie_hdr = self.headers.get("Cookie", "")
        if cookie_hdr:
            c = SimpleCookie()
            c.load(cookie_hdr)
            if "nemesis_session" in c:
                return self.srv.rbac.verify_token(c["nemesis_session"].value)
        return None

    def _require(self, permission: str) -> dict[str, Any] | None:
        user = self._current_user()
        if not user:
            self._send_json(401, {"error": "authentication required"})
            return None
        if not RBACStore.has_permission(user, permission):
            self._send_json(403, {"error": f"forbidden: missing '{permission}' for role '{user['role']}'"})
            return None
        return user

    def _select_request_project(self, project_id: str | None) -> bool:
        if not project_id:
            self.srv.select_project(None)
            return True
        try:
            self.srv.select_project(project_id)
            return True
        except KeyError:
            self._send_json(404, {"error": "project not found"})
        except ProjectUnavailableError as exc:
            self._send_json(409, {"error": str(exc)})
        return False

    def _require_active_project(self, path: str) -> bool:
        global_paths = {
            "/api/health",
            "/api/auth/me",
            "/api/auth/login",
            "/api/auth/logout",
            "/api/projects",
            "/api/projects/import",
            "/api/rbac/users",
        }
        if path.startswith("/api/") and path not in global_paths and not path.startswith("/api/projects/"):
            if self.srv.nemesis is None:
                self._send_json(409, {"error": "Select or add a project first."})
                return False
        return True

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)
        project_id = self.headers.get("X-Nemesis-Project") or qs.get("project_id", [None])[0]
        if not self._select_request_project(project_id) or not self._require_active_project(path):
            return

        if path == "/api/health":
            self._send_json(200, {"ok": True})
            return

        if path == "/api/auth/me":
            user = self._current_user()
            if not user:
                self._send_json(401, {"error": "unauthenticated"})
                return
            self._send_json(200, {"user": user})
            return

        if path == "/api/events":
            user = self._require("overview:read")
            if not user:
                return
            self._handle_sse()
            return

        if path == "/api/overview":
            user = self._require("overview:read")
            if not user:
                return
            stats = self.srv.nemesis.ledger.stats()
            budget = self.srv.nemesis.broker.check_budget()
            self._send_json(200, {
                "activity": self.srv.nemesis.activity,
                "stats": stats,
                "budget": budget,
                "recent_events": self.srv.nemesis.bus.recent(40),
            })
            return

        if path == "/api/tickets":
            user = self._require("tickets:read")
            if not user:
                return
            status = qs.get("status", [None])[0]
            items = self.srv.nemesis.ledger.list_work_items(status=status, limit=100)
            self._send_json(200, {"tickets": items})
            return

        if path.startswith("/api/tickets/"):
            ticket_id = path.split("/")[3]
            user = self._current_user()
            if not user:
                self._send_json(401, {"error": "authentication required"})
                return
            can_read_ticket = RBACStore.has_permission(user, "tickets:read")
            can_read_canary = RBACStore.has_permission(user, "canary:read")
            if not can_read_ticket and not can_read_canary:
                self._send_json(403, {"error": "forbidden: missing 'tickets:read'"})
                return
            item = self.srv.nemesis.ledger.get_work_item(ticket_id)
            if not item:
                self._send_json(404, {"error": "ticket not found"})
                return
            if not can_read_ticket and item["status"] not in CANARY_STATUSES:
                self._send_json(404, {"error": "ticket not found"})
                return
            events = self.srv.nemesis.ledger.inspect(ticket_id)
            can_diffs = RBACStore.has_permission(user, "diffs:read")
            if not can_diffs:
                for ev in events:
                    ev["before_content"] = None
                    ev["after_content"] = None
                    ev["unified_diff"] = "[restricted: developer/admin role required]" if ev.get("unified_diff") else None
            self._send_json(200, {"ticket": item, "events": events, "can_view_diffs": can_diffs})
            return

        if path == "/api/ledger":
            user = self._require("ledger:read")
            if not user:
                return
            ticket = qs.get("ticket", [None])[0]
            ev_type = qs.get("type", [None])[0]
            events = self.srv.nemesis.ledger.list_events(work_item_id=ticket, event_type=ev_type, limit=200)
            self._send_json(200, {"events": events})
            return

        if path == "/api/policy":
            user = self._require("policy:read")
            if not user:
                return
            r = self.srv.nemesis.rules
            self._send_json(200, {
                "no_read": r.no_read,
                "no_write": r.no_write,
                "locked_symbols": r.locked_symbols,
                "autonomous_domains": r.autonomous_domains,
                "approval_domains": r.approval_domains,
                "blocked_domains": r.blocked_domains,
                "blast_radius": r.blast_radius,
            })
            return

        if path == "/api/systems":
            user = self._require("broker:read")
            if not user:
                return
            idx_files = self.srv.nemesis.indexer.conn.execute("SELECT COUNT(*) FROM files").fetchone()[0]
            idx_syms = self.srv.nemesis.indexer.conn.execute("SELECT COUNT(*) FROM symbols").fetchone()[0]
            m = self.srv.nemesis.config.runtime.model
            ep = self.srv.nemesis.slm.active_endpoint()
            self._send_json(200, {
                "budget": self.srv.nemesis.broker.check_budget(),
                "phase": self.srv.nemesis.broker.state.phase,
                "model": {
                    "provider": ep.get("provider", m.provider),
                    "model_id": ep.get("model_id", m.model_id),
                    "model_name": ep.get("model_name", ""),
                    "url": ep.get("url", m.endpoint_url),
                    "api_type": ep.get("api_type", m.api_type),
                    "api_key_configured": bool(ep.get("api_key")),
                    "max_input_tokens": ep.get("max_input_tokens", m.max_input_tokens),
                    "max_output_tokens": ep.get("max_output_tokens", m.max_output_tokens),
                    "tool_calling": ep.get("tool_calling", m.tool_calling),
                },
                "index": {"files": idx_files, "symbols": idx_syms},
            })
            return

        if path == "/api/canary":
            user = self._require("canary:read")
            if not user:
                return
            items = self.srv.nemesis.ledger.list_work_items(limit=100)
            self._send_json(200, {"tickets": [item for item in items if item["status"] in CANARY_STATUSES]})
            return

        if path == "/api/rbac/users":
            user = self._require("*")
            if not user:
                return
            self._send_json(200, {
                "users": self.srv.rbac.list_users(),
                "roles": list(ROLE_PERMISSIONS.keys()),
                "role_permissions": ROLE_PERMISSIONS,
                "role_sections": ROLE_SECTIONS,
            })
            return

        if path == "/api/projects":
            if not self._current_user():
                self._send_json(401, {"error": "authentication required"})
                return
            self._send_json(200, {"projects": self.srv.projects.list_projects()})
            return

        if path.startswith("/api/projects/"):
            user = self._require("overview:read")
            if not user:
                return
            parts = path.strip("/").split("/")
            if len(parts) == 4 and parts[3] == "files":
                try:
                    self._send_json(200, self.srv.projects.project_tree(parts[2]))
                except KeyError:
                    self._send_json(404, {"error": "project not found"})
                except ProjectUnavailableError as exc:
                    self._send_json(409, {"error": str(exc)})
                return
            if len(parts) == 4 and parts[3] == "settings":
                if not RBACStore.has_permission(user, "*"):
                    self._send_json(403, {"error": "admin role required"})
                    return
                try:
                    self._send_json(200, self.srv.projects.get_settings(parts[2]))
                except KeyError:
                    self._send_json(404, {"error": "project not found"})
                return

        # Serve static UI files
        rel = "index.html" if path == "/" else path.lstrip("/")
        target = (self.srv.ui_root / rel).resolve()
        if not target.is_relative_to(self.srv.ui_root.resolve()) or not target.is_file():
            self._send_json(404, {"error": "not found"})
            return
        ctype, _ = mimetypes.guess_type(str(target))
        data = target.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", f"{ctype or 'application/octet-stream'}; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        project_id = self.headers.get("X-Nemesis-Project") or parse_qs(parsed.query).get("project_id", [None])[0]
        if not self._select_request_project(project_id) or not self._require_active_project(path):
            return

        if path == "/api/auth/login":
            body = self._read_json()
            user = self.srv.rbac.authenticate(body.get("username", ""), body.get("password", ""))
            if not user:
                self._send_json(401, {"error": "invalid credentials"})
                return
            token = self.srv.rbac.issue_token(user)
            self._send_json(
                200,
                {"user": user, "token": token},
                extra_headers={"Set-Cookie": f"nemesis_session={token}; HttpOnly; Path=/; SameSite=Lax"},
            )
            return

        if path == "/api/auth/logout":
            self._send_json(
                200,
                {"ok": True},
                extra_headers={"Set-Cookie": "nemesis_session=; HttpOnly; Path=/; Max-Age=0"},
            )
            return

        if path == "/api/projects/import":
            user = self._require("*")
            if not user:
                return
            body = self._read_json()
            try:
                self._send_json(200, self.srv.projects.verify_project(body.get("path", "")))
            except (ValueError, FileNotFoundError, OSError) as exc:
                self._send_json(400, {"error": str(exc)})
            return

        if path == "/api/projects":
            user = self._require("*")
            if not user:
                return
            body = self._read_json()
            try:
                project = self.srv.projects.add_project(body.get("path", ""))
                self._send_json(201, project)
            except (ValueError, FileNotFoundError, OSError) as exc:
                self._send_json(400, {"error": str(exc)})
            except sqlite3.IntegrityError:
                self._send_json(409, {"error": "Project is already registered."})
            return

        if path == "/api/tickets":
            user = self._require("tickets:create")
            if not user:
                return
            body = self._read_json()
            subject = str(body.get("subject", "")).strip()
            request_body = str(body.get("body", "")).strip()
            if not subject or not request_body:
                self._send_json(400, {"error": "Ticket title and request details are required."})
                return
            if len(subject) > 300 or len(request_body) > 20_000:
                self._send_json(400, {"error": "Ticket title must be at most 300 characters and details at most 20,000."})
                return
            res = self.srv.nemesis.raise_ticket(
                subject=subject,
                body=request_body,
                actor=user["username"],
                domain_hint=str(body.get("domain", "")).strip() or None,
            )
            self._send_json(201, res)
            return

        if path.startswith("/api/tickets/") and path.endswith(("/work", "/analyze")):
            user = self._require("tickets:create")
            if not user:
                return
            parts = path.strip("/").split("/")
            if len(parts) != 4:
                self._send_json(404, {"error": "ticket not found"})
                return
            ticket_id = parts[2]
            item = self.srv.nemesis.ledger.get_work_item(ticket_id)
            if not item:
                self._send_json(404, {"error": "ticket not found"})
                return
            if parts[-1] == "analyze":
                self._send_json(410, {"error": "Read-only analysis is retired; use the Work on Ticket action."})
                return
            if item["status"] != "INGESTED":
                self._send_json(409, {"error": "Only newly raised tickets can be sent to the model."})
                return
            events = self.srv.nemesis.ledger.inspect(ticket_id)
            raised = next((event for event in events if event["event_type"] == "TICKET_RAISED"), None)
            if not raised:
                self._send_json(400, {"error": "Only manually raised project tickets can be worked here."})
                return
            try:
                result = self.srv.nemesis.work_ticket(
                    ticket_id,
                    str(raised["metadata"].get("subject", "")),
                    str(raised["metadata"].get("body", "")),
                    actor=user["username"],
                    domain_hint=str(raised["metadata"].get("domain", "")) or None,
                )
                self._send_json(200, result)
            except ValueError as exc:
                self._send_json(409, {"error": str(exc)})
            except RuntimeError as exc:
                self._send_json(502, {"error": str(exc)})
            return

        if path.startswith("/api/tickets/") and path.endswith("/approve"):
            user = self._require("approvals:decide")
            if not user:
                return
            ticket_id = path.split("/")[3]
            res = self.srv.nemesis.approve_ticket(ticket_id, actor=f"human:{user['username']}({user['role']})")
            self._send_json(200 if res.get("ok", True) else 400, res)
            return

        if path.startswith("/api/tickets/") and path.endswith("/reject"):
            user = self._require("approvals:decide")
            if not user:
                return
            ticket_id = path.split("/")[3]
            res = self.srv.nemesis.reject_ticket(ticket_id, actor=f"human:{user['username']}({user['role']})")
            self._send_json(200, res)
            return

        if path.startswith("/api/tickets/") and path.endswith("/rollback"):
            user = self._require("canary:write")
            if not user:
                return
            ticket_id = path.split("/")[3]
            res = self.srv.nemesis.rollback_ticket(ticket_id, actor=f"human:{user['username']}({user['role']})")
            self._send_json(200, res)
            return

        if path == "/api/ledger/verify":
            user = self._require("ledger:verify")
            if not user:
                return
            self._send_json(200, self.srv.nemesis.ledger.verify())
            return

        if path == "/api/systems/index":
            user = self._require("indexer:write")
            if not user:
                return
            res = self.srv.nemesis.indexer.index_repo(full=False)
            self._send_json(200, res)
            return

        if path == "/api/systems/llm-check":
            user = self._require("broker:read")
            if not user:
                return
            self._send_json(200, self.srv.nemesis.check_llm_connection())
            return

        if path.startswith("/api/projects/") and path.endswith("/settings"):
            user = self._require("*")
            if not user:
                return
            project_id = path.strip("/").split("/")[2]
            body = self._read_json()
            try:
                endpoint_url = str(body.get("llm_endpoint_url", "")).strip()
                if endpoint_url:
                    endpoint = urlparse(endpoint_url)
                    if endpoint.scheme not in ("http", "https") or not endpoint.netloc:
                        raise ValueError("LLM endpoint must be an absolute HTTP or HTTPS URL.")
                    sensitive_query_keys = {"key", "api_key", "apikey", "token", "access_token"}
                    if endpoint.username or endpoint.password or any(
                        key.lower() in sensitive_query_keys
                        for key, _ in parse_qsl(endpoint.query, keep_blank_values=True)
                    ):
                        raise ValueError("Do not put credentials in the endpoint URL; use the API key field.")
                imap_port = int(body.get("imap_port", 993))
                poll_interval = int(body.get("imap_poll_interval_sec", 30))
                if not 1 <= imap_port <= 65535:
                    raise ValueError("IMAP port must be between 1 and 65535.")
                if not 10 <= poll_interval <= 3600:
                    raise ValueError("Mail polling interval must be between 10 and 3600 seconds.")
                settings = {
                    "llm_provider": str(body.get("llm_provider", "customendpoint")).strip().lower() or "customendpoint",
                    "llm_endpoint_url": endpoint_url,
                    "llm_model_id": str(body.get("llm_model_id", "")).strip(),
                    "imap_enabled": bool(body.get("imap_enabled")),
                    "imap_host": str(body.get("imap_host", "")).strip(),
                    "imap_port": imap_port,
                    "imap_username": str(body.get("imap_username", "")).strip(),
                    "imap_folder": str(body.get("imap_folder", "INBOX")).strip() or "INBOX",
                    "imap_poll_interval_sec": poll_interval,
                }
                if (
                    settings["llm_provider"] in {"gemini", "google", "google-ai-studio", "google_ai_studio"}
                    and settings["llm_model_id"].lower() in {"", "gemini"}
                ):
                    settings["llm_model_id"] = "gemini-flash-latest"
                credentials = {}
                if body.get("llm_api_key"):
                    credentials["llm_api_key"] = str(body["llm_api_key"])
                if body.get("imap_password"):
                    credentials["imap_password"] = str(body["imap_password"])
                current = self.srv.projects.get_settings(project_id)
                if settings["imap_enabled"] and not (
                    settings["imap_host"]
                    and settings["imap_username"]
                    and (credentials.get("imap_password") or current["imap_password_configured"])
                ):
                    raise ValueError("Enter IMAP host, username, and password before enabling mail monitoring.")
                self._send_json(200, self.srv.projects.save_settings(project_id, settings, credentials))
            except KeyError:
                self._send_json(404, {"error": "project not found"})
            except ValueError as exc:
                self._send_json(400, {"error": str(exc)})
            return

        if path == "/api/rbac/users":
            user = self._require("*")
            if not user:
                return
            body = self._read_json()
            try:
                created = self.srv.rbac.create_user(
                    body["username"],
                    body.get("display_name", body["username"]),
                    body["role"],
                    body["password"],
                )
                self._send_json(201, {"user": created})
            except Exception as exc:
                self._send_json(400, {"error": str(exc)})
            return

        if path.startswith("/api/rbac/users/") and path.endswith("/role"):
            user = self._require("*")
            if not user:
                return
            username = path.split("/")[4]
            body = self._read_json()
            ok = self.srv.rbac.set_role(username, body["role"])
            self._send_json(200 if ok else 404, {"ok": ok})
            return

        if path.startswith("/api/rbac/users/") and path.endswith("/active"):
            user = self._require("*")
            if not user:
                return
            username = path.split("/")[4]
            body = self._read_json()
            ok = self.srv.rbac.set_active(username, bool(body.get("active", True)))
            self._send_json(200 if ok else 404, {"ok": ok})
            return

        self._send_json(404, {"error": "not found"})

    def _handle_sse(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        q = self.srv.nemesis.bus.subscribe()
        try:
            hello = json.dumps({"type": "ACTIVITY", **self.srv.nemesis.activity})
            self.wfile.write(f"data: {hello}\n\n".encode("utf-8"))
            self.wfile.flush()
            while True:
                try:
                    evt = q.get(timeout=15)
                    payload = json.dumps(evt, ensure_ascii=False)
                    self.wfile.write(f"data: {payload}\n\n".encode("utf-8"))
                    self.wfile.flush()
                except queue.Empty:
                    self.wfile.write(b": heartbeat\n\n")
                    self.wfile.flush()
        except Exception:
            pass
        finally:
            self.srv.nemesis.bus.unsubscribe(q)


def create_dashboard_server(
    project_dir: Path | None = None,
    host: str = "127.0.0.1",
    port: int = 8765,
    install_dir: Path | None = None,
) -> DashboardServer:
    if project_dir is None:
        data_dir = Path(install_dir).expanduser().resolve() if install_dir else Path.home() / ".nemesis-dashboard"
        projects = ProjectManager(data_dir)
        daemon = None
        default_project_id = None
        rbac_path = data_dir / "rbac.db"
    else:
        project_path = Path(project_dir).expanduser().resolve()
        data_dir = Path(install_dir).expanduser().resolve() if install_dir else project_path / ".nemesis"
        projects = ProjectManager(data_dir)
        default_project_id = projects.register_existing_project(project_path, install_dir=install_dir)
        daemon = projects.get_daemon(default_project_id)
        rbac_path = data_dir / "rbac.db"
    rbac = RBACStore(rbac_path)
    rbac.ensure_bootstrap_admin()
    return DashboardServer((host, port), daemon, rbac, projects, default_project_id)

"""Singular-folder install and selective/full uninstall for Nemesis."""
from __future__ import annotations

import json
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from nemesis.intelligence.indexer import Indexer
from nemesis.ledger.store import LedgerStore
from nemesis.rbac.store import RBACStore

NEMESIS_DIR = ".nemesis"
MANIFEST_NAME = "install_manifest.json"

DEFAULT_MODELS_JSON = [
    {
        "name": "Inkling 2 Mini - Strata",
        "vendor": "customendpoint",
        "apiKey": "",
        "apiType": "chat-completions",
        "models": [
            {
                "id": "inkling-2-mini-sq-10",
                "name": "Inkling-2-Mini SQ-10 (Local)",
                "url": "",
                "toolCalling": True,
                "vision": False,
                "maxInputTokens": 49152,
                "maxOutputTokens": 16384,
            }
        ],
    }
]

DEFAULT_YAML = """version: 1
repo:
  path: .
  default_branch: main
  canary_branch: nemesis/canary
  worktree_root: .nemesis/worktrees
runtime:
  max_total_ram_gb: 13.5
  sandbox_memory_limit: 6g
  model:
    provider: customendpoint
    models_config: .nemesis/models.json
    api_type: chat-completions
    unload_during_sandbox: true
"""

DEFAULT_POLICY = """# ==============================================================================
# NEMESIS.policy — Plaintext Autonomous Maintenance Guardrails
# ==============================================================================

RESTRICTED ACCESS:
  NO READ:
    - .env*
    - **/secrets/**
    - **/*.pem
    - **/*.key

  NO WRITE:
    - database/migrations/**
    - infra/terraform/**
    - k8s/production/**
    - backend/app/billing/**

  LOCKED SYMBOLS:
    - verify_jwt
    - charge_customer
    - rotate_api_keys
    - execute_raw_sql
    - eval

AUTONOMOUS WORK DOMAINS:
  - frontend
  - docs
  - tests
  - ui
  - copy

APPROVAL REQUIRED WORK DOMAINS:
  - backend
  - api
  - deploy
  - mail
  - auth

BLOCKED WORK DOMAINS:
  - payments
  - migrations
  - infra
  - secrets
  - security
  - deps

BLAST RADIUS LIMITS:
  MAX FILES CHANGED PER TICKET: 5
  MAX LINES CHANGED PER TICKET: 120
  MAX NEW FUNCTIONS PER TICKET: 3
  MAX CALLER FAN-OUT FOR TIER 1: 4
  MAX RETRY ATTEMPTS ON TEST FAILURE: 3
"""


def install(
    project_dir: Path,
    install_dir: Path | None = None,
    skip_models: bool = True,
    skip_db: bool = False,
    skip_ledger: bool = False,
    skip_index: bool = False,
    skip_rbac: bool = False,
    skip_config: bool = False,
    skip_ui: bool = False,
    skip_worktrees: bool = False,
    skip_logs: bool = False,
    skip_hooks: bool = False,
) -> dict[str, Any]:
    """Install Nemesis cleanly into a singular folder (including DBs, configs, UI, models)."""
    project_dir = Path(project_dir).resolve()
    target_dir = Path(install_dir).resolve() if install_dir else (project_dir / NEMESIS_DIR)
    target_dir.mkdir(parents=True, exist_ok=True)

    installed: list[str] = []
    skipped: list[str] = []

    ledger_db_path = target_dir / "ledger.db"
    index_db_path = target_dir / "index.db"
    rbac_db_path = target_dir / "rbac.db"

    # 1. Databases (all inside the singular target_dir)
    if skip_db or skip_ledger:
        skipped.append("ledger.db")
    else:
        store = LedgerStore(target_dir)
        store.close()
        installed.append("ledger.db")

    if skip_db or skip_index:
        skipped.append("index.db")
    else:
        idx = Indexer(project_dir, index_db_path)
        idx.conn.close()
        installed.append("index.db")

    if skip_db or skip_rbac:
        skipped.append("rbac.db")
    else:
        rbac = RBACStore(rbac_db_path)
        rbac.ensure_bootstrap_admin()
        rbac.close()
        installed.append("rbac.db")

    # 2. Directories
    for flag, name in (
        (skip_worktrees, "worktrees"),
        (skip_logs, "logs"),
        (skip_models, "models"),
        (skip_ui, "ui"),
    ):
        if flag:
            skipped.append(f"{name}/")
        else:
            (target_dir / name).mkdir(parents=True, exist_ok=True)
            installed.append(f"{name}/")

    # Copy bundled UI assets into singular folder if UI enabled
    if not skip_ui:
        bundled_ui = Path(__file__).resolve().parent / "ui"
        if bundled_ui.exists():
            dest_ui = target_dir / "ui"
            for item in bundled_ui.iterdir():
                if item.is_file():
                    (dest_ui / item.name).write_bytes(item.read_bytes())

    # 3. Configs stored cleanly inside singular folder
    if skip_config:
        skipped.extend(["nemesis.yaml", "NEMESIS.policy"])
    else:
        yaml_path = target_dir / "nemesis.yaml"
        policy_path = target_dir / "NEMESIS.policy"
        if not yaml_path.exists():
            yaml_path.write_text(DEFAULT_YAML, encoding="utf-8")
            installed.append("nemesis.yaml")
        if not policy_path.exists():
            policy_path.write_text(DEFAULT_POLICY, encoding="utf-8")
            installed.append("NEMESIS.policy")
        models_json_path = target_dir / "models.json"
        if not models_json_path.exists():
            models_json_path.write_text(json.dumps(DEFAULT_MODELS_JSON, indent=2), encoding="utf-8")
            installed.append("models.json")

    # 4. Optional git pre-commit hook
    git_hooks_dir = project_dir / ".git" / "hooks"
    if skip_hooks or not git_hooks_dir.exists():
        skipped.append("git-hook")
    else:
        hook_file = git_hooks_dir / "pre-commit"
        if not hook_file.exists():
            hook_file.write_text(
                "#!/bin/sh\n# NEMESIS pre-commit guardrail\nnemesis policy test\n",
                encoding="utf-8",
            )
            installed.append("git-hook")

    manifest = {
        "version": 1,
        "installed_at_utc": datetime.now(timezone.utc).isoformat(),
        "project_dir": str(project_dir),
        "install_dir": str(target_dir),
        "installed": installed,
        "skipped": skipped,
    }
    (target_dir / MANIFEST_NAME).write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    return {
        "project_dir": str(project_dir),
        "nemesis_dir": str(target_dir),
        "ledger_db": str(ledger_db_path) if not (skip_db or skip_ledger) else None,
        "index_db": str(index_db_path) if not (skip_db or skip_index) else None,
        "rbac_db": str(rbac_db_path) if not (skip_db or skip_rbac) else None,
        "created": installed,
        "skipped": skipped,
        "models_skipped": skip_models,
    }


def uninstall(
    project_dir: Path,
    flags: dict[str, bool],
    install_dir: Path | None = None,
    dashboard_dir: Path | None = None,
) -> dict[str, Any]:
    """Uninstall Nemesis cleanly from its singular folder with optional skip_* exclusions."""
    project_dir = Path(project_dir).resolve()
    target_input = Path(install_dir).expanduser() if install_dir else (project_dir / NEMESIS_DIR)
    if target_input.is_symlink():
        raise ValueError("The Nemesis install directory cannot be a symbolic link.")
    target_dir = target_input.resolve() if install_dir else target_input
    if target_dir == project_dir or target_dir in project_dir.parents:
        raise ValueError("The Nemesis install directory cannot be the project directory or one of its parents.")
    dashboard_input = Path(dashboard_dir).expanduser() if dashboard_dir is not None else None
    if dashboard_input and dashboard_input.is_symlink():
        raise ValueError("The dashboard data directory cannot be a symbolic link.")
    dashboard_dir = (
        dashboard_input.absolute()
        if dashboard_input is not None
        else None
    )
    removed: list[str] = []
    skipped: list[str] = []
    dashboard_files = (
        "dashboard.db",
        "dashboard.db-wal",
        "dashboard.db-shm",
        "credentials.key",
        "rbac.db",
        "rbac.db-wal",
        "rbac.db-shm",
    )

    if flags.get("all"):
        effective = {
            "ledger": True,
            "index": True,
            "rbac": True,
            "worktrees": True,
            "logs": True,
            "models": True,
            "config": True,
            "ui": True,
            "hooks": True,
            "files": True,
            "dashboard": True,
        }
    else:
        effective = dict(flags)
        if effective.get("db"):
            effective["ledger"] = effective["index"] = effective["rbac"] = True

    # Apply granular skip_* exclusions
    if flags.get("skip_db"):
        effective["ledger"] = effective["index"] = effective["rbac"] = False
    for key in ("ledger", "index", "rbac", "worktrees", "logs", "models", "config", "ui", "hooks"):
        if flags.get(f"skip_{key}"):
            effective[key] = False
            skipped.append(key)

    has_target_skips = any(
        flags.get(f"skip_{k}")
        for k in ("db", "ledger", "index", "rbac", "worktrees", "logs", "models", "config", "ui", "hooks")
    )
    if flags.get("skip_dashboard") or flags.get("skip_db") or flags.get("skip_rbac"):
        effective["dashboard"] = False
        skipped.append("dashboard data")

    dashboard_is_target = dashboard_dir is not None and target_dir == dashboard_dir.resolve()
    dashboard_store_exists = bool(
        dashboard_dir
        and dashboard_dir.is_dir()
        and any((dashboard_dir / name).is_file() for name in dashboard_files)
    )
    target_is_dashboard_store = (
        dashboard_is_target
        and dashboard_store_exists
        and not (target_dir / MANIFEST_NAME).is_file()
    )
    if target_is_dashboard_store:
        for key in ("ledger", "index", "rbac", "worktrees", "logs", "models", "config", "ui", "files"):
            effective[key] = False
    remove_target_tree = bool(effective.get("files") or flags.get("all"))
    if remove_target_tree and target_dir.exists() and not has_target_skips and not target_is_dashboard_store:
        manifest_path = target_dir / MANIFEST_NAME
        is_default_install = target_dir == project_dir / NEMESIS_DIR
        if not is_default_install:
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                manifest_project = Path(manifest["project_dir"]).resolve()
                manifest_install = Path(manifest["install_dir"]).resolve()
            except (OSError, KeyError, TypeError, json.JSONDecodeError) as exc:
                raise ValueError(
                    f"Refusing to remove {target_dir}: no valid Nemesis install manifest was found."
                ) from exc
            if manifest_project != project_dir or manifest_install != target_dir:
                raise ValueError(f"Refusing to remove {target_dir}: the install manifest does not match this project.")

    if effective.get("ledger"):
        for name in ("ledger.db", "ledger.db-wal", "ledger.db-shm", "ledger.jsonl"):
            p = target_dir / name
            if p.exists():
                p.unlink()
                removed.append(name)

    if effective.get("index"):
        for name in ("index.db", "index.db-wal", "index.db-shm"):
            p = target_dir / name
            if p.exists():
                p.unlink()
                removed.append(name)

    if effective.get("rbac"):
        for name in ("rbac.db", "rbac.db-wal", "rbac.db-shm"):
            p = target_dir / name
            if p.exists():
                p.unlink()
                removed.append(name)

    for folder in ("worktrees", "logs", "models", "ui"):
        if effective.get(folder):
            d = target_dir / folder
            if d.exists():
                shutil.rmtree(d)
                removed.append(f"{folder}/")

    if effective.get("config"):
        for name in ("nemesis.yaml", "NEMESIS.policy", "models.json"):
            p = target_dir / name
            if p.exists():
                p.unlink()
                removed.append(str(p.relative_to(project_dir)) if p.is_relative_to(project_dir) else name)

    if effective.get("hooks"):
        hook_file = project_dir / ".git" / "hooks" / "pre-commit"
        hook_content = "#!/bin/sh\n# NEMESIS pre-commit guardrail\nnemesis policy test\n"
        if hook_file.exists() and hook_file.read_text(encoding="utf-8", errors="ignore").replace("\r\n", "\n") == hook_content:
            hook_file.unlink()
            removed.append(".git/hooks/pre-commit")

    if remove_target_tree and target_dir.exists() and not has_target_skips and not target_is_dashboard_store:
        shutil.rmtree(target_dir)
        removed.append(f"{target_dir.name}/")
    elif target_dir.exists() and not any(target_dir.iterdir()):
        target_dir.rmdir()
        removed.append(f"{target_dir.name}/")

    if effective.get("dashboard") and dashboard_dir and dashboard_dir.is_dir():
        for name in dashboard_files:
            item = dashboard_dir / name
            if item.is_file() or item.is_symlink():
                item.unlink()
                removed.append(f"{dashboard_dir.name}/{name}")
        if not any(dashboard_dir.iterdir()):
            dashboard_dir.rmdir()
            removed.append(f"{dashboard_dir.name}/")
        else:
            skipped.append(f"{dashboard_dir} (contains unrecognized files)")

    return {"project_dir": str(project_dir), "install_dir": str(target_dir), "removed": removed, "skipped": skipped}

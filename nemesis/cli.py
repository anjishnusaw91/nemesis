"""CLI entry point for Nemesis."""
from __future__ import annotations

import argparse
import importlib.metadata
import json
import subprocess
import sys
from pathlib import Path

from nemesis.config import NemesisConfig
from nemesis.dashboard.server import create_dashboard_server
from nemesis.installer import install, uninstall
from nemesis.intelligence.indexer import Indexer
from nemesis.ledger.store import LedgerStore
from nemesis.policy.compiler import PolicyCompiler
from nemesis.rbac.store import ROLE_PERMISSIONS, RBACStore


def _ask(prompt: str, default: str = "") -> str:
    try:
        answer = input(f"{prompt} [{default}]: " if default else f"{prompt}: ").strip()
    except EOFError:
        return default
    return answer or default


def _ask_bool(prompt: str, default: bool = False) -> bool:
    hint = "Y/n" if default else "y/N"
    ans = _ask(f"{prompt} ({hint})", "y" if default else "n").lower()
    return ans in ("y", "yes", "true", "1")


def _cmd_init(args) -> int:
    project_dir = Path(args.project_dir).resolve()
    install_dir = Path(args.dir).resolve() if args.dir else None

    if not args.yes and sys.stdin.isatty():
        print("NEMESIS interactive install (singular folder)")
        raw_dir = _ask("Project directory", str(project_dir))
        project_dir = Path(raw_dir).resolve()
        raw_inst = _ask("Singular Nemesis folder", str(install_dir or (project_dir / ".nemesis")))
        install_dir = Path(raw_inst).resolve()
        skip_models = _ask_bool("Skip local GGUF model folder?", default=args.skip_models)
        skip_db = _ask_bool("Skip all SQLite databases?", default=args.skip_db)
        skip_ui = _ask_bool("Skip dashboard UI assets?", default=args.skip_ui)
    else:
        skip_models = args.skip_models
        skip_db = args.skip_db
        skip_ui = args.skip_ui

    result = install(
        project_dir=project_dir,
        install_dir=install_dir,
        skip_models=skip_models,
        skip_db=skip_db,
        skip_ledger=args.skip_ledger,
        skip_index=args.skip_index,
        skip_rbac=args.skip_rbac,
        skip_config=args.skip_config,
        skip_ui=skip_ui,
        skip_worktrees=args.skip_worktrees,
        skip_logs=args.skip_logs,
        skip_hooks=args.skip_hooks,
    )
    print(f"NEMESIS {args.cmd}: installed in {result['nemesis_dir']}")
    print(f"  created: {', '.join(result['created']) or 'none'}")
    print(f"  skipped: {', '.join(result['skipped']) or 'none'}")
    return 0


def _cmd_uninstall(args) -> int:
    project_dir = Path(args.project_dir).resolve()
    install_dir = Path(args.dir).resolve() if args.dir else None
    action_names = (
        "db", "files", "models", "worktrees", "logs", "index", "ledger",
        "rbac", "config", "ui", "hooks",
    )
    select_all = args.all or not any(getattr(args, name) for name in action_names)
    flags = {
        "db": args.db or select_all,
        "files": args.files or select_all,
        "models": args.models or select_all,
        "worktrees": args.worktrees or select_all,
        "logs": args.logs or select_all,
        "index": args.index or select_all,
        "ledger": args.ledger or select_all,
        "rbac": args.rbac or select_all,
        "config": args.config or select_all,
        "ui": args.ui or select_all,
        "hooks": args.hooks or select_all,
        "all": select_all,
        "skip_db": args.skip_db,
        "skip_ledger": args.skip_ledger,
        "skip_index": args.skip_index,
        "skip_rbac": args.skip_rbac,
        "skip_models": args.skip_models,
        "skip_worktrees": args.skip_worktrees,
        "skip_logs": args.skip_logs,
        "skip_config": args.skip_config,
        "skip_ui": args.skip_ui,
        "skip_hooks": args.skip_hooks,
        "skip_dashboard": args.keep_dashboard_data,
    }
    dashboard_dir = install_dir or (Path.home() / ".nemesis-dashboard")
    result = uninstall(
        project_dir,
        flags,
        install_dir=install_dir,
        dashboard_dir=dashboard_dir,
    )
    print(f"NEMESIS uninstall ({result['install_dir']}): removed {len(result['removed'])} item(s)")
    for item in result["removed"]:
        print(f"  - {item}")
    if result["skipped"]:
        print(f"  skipped: {', '.join(result['skipped'])}")
    if not result["removed"]:
        print("No managed Nemesis data files were found in the selected locations.")
    if select_all:
        if args.keep_package:
            print("Kept the Python package as requested.")
        else:
            package_removed, message = _uninstall_python_distribution()
            print(message)
            if package_removed is False:
                return 1
    return 0


def _uninstall_python_distribution() -> tuple[bool | None, str]:
    package_name = "nemesis-maintainer"
    try:
        importlib.metadata.distribution(package_name)
    except importlib.metadata.PackageNotFoundError:
        return None, f"Python package {package_name} is not installed in this environment."

    try:
        result = subprocess.run(
            [sys.executable, "-m", "pip", "uninstall", "-y", package_name],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        return False, f"Could not start pip to uninstall {package_name}: {exc}"
    if result.returncode != 0:
        details = (result.stderr or result.stdout).strip() or f"pip exited with {result.returncode}"
        return False, f"Could not uninstall {package_name}: {details}"
    return True, f"Python package {package_name} was uninstalled from the active environment ({sys.executable})."


def _cmd_rbac(args) -> int:
    install_dir = Path(args.dir).resolve() if args.dir else Path(".nemesis").resolve()
    rbac = RBACStore(install_dir / "rbac.db")
    rbac.ensure_bootstrap_admin()
    try:
        if args.rbac_action == "list-users":
            print(json.dumps(rbac.list_users(), indent=2))
            return 0
        if args.rbac_action == "create-user":
            u = rbac.create_user(args.username, args.display_name or args.username, args.role, args.password)
            print(f"Created user {u['username']} with role {u['role']}")
            return 0
        if args.rbac_action == "set-role":
            ok = rbac.set_role(args.username, args.role)
            print("Updated role" if ok else "User not found")
            return 0 if ok else 1
        if args.rbac_action == "disable-user":
            ok = rbac.set_active(args.username, False)
            print("Disabled user" if ok else "User not found")
            return 0 if ok else 1
    finally:
        rbac.close()
    return 1


def main() -> int:
    parser = argparse.ArgumentParser(description="NEMESIS autonomous maintenance daemon")
    sub = parser.add_subparsers(dest="cmd")

    sub.add_parser("doctor")

    install_p = sub.add_parser("install", aliases=["init"])
    install_p.add_argument("project_dir", nargs="?", default=".")
    install_p.add_argument("--dir", default=None, help="Singular install directory (default: <project>/.nemesis)")
    install_p.add_argument("--yes", "-y", action="store_true", help="Non-interactive install")
    install_p.add_argument("--skip-db", action="store_true")
    install_p.add_argument("--skip-ledger", action="store_true")
    install_p.add_argument("--skip-index", action="store_true")
    install_p.add_argument("--skip-rbac", action="store_true")
    install_p.add_argument("--skip-config", action="store_true")
    install_p.add_argument("--skip-models", action="store_true", default=True)
    install_p.add_argument("--include-models", action="store_false", dest="skip_models")
    install_p.add_argument("--skip-ui", action="store_true")
    install_p.add_argument("--skip-worktrees", action="store_true")
    install_p.add_argument("--skip-logs", action="store_true")
    install_p.add_argument("--skip-hooks", action="store_true")

    idx_p = sub.add_parser("index")
    idx_p.add_argument("--full", action="store_true")

    run_p = sub.add_parser("run", aliases=["dashboard"])
    run_p.add_argument("--project-dir", default=None)
    run_p.add_argument("--dir", default=None)
    run_p.add_argument("--host", default="127.0.0.1")
    run_p.add_argument("--port", type=int, default=8765)

    daemon_p = sub.add_parser("daemon")
    daemon_p.add_argument("--project-dir", default=".")
    daemon_p.add_argument("--dir", default=None)
    daemon_p.add_argument("--host", default="127.0.0.1")
    daemon_p.add_argument("--port", type=int, default=8765)

    pol_p = sub.add_parser("policy")
    pol_p.add_argument("action", nargs="?", default="show", choices=["show", "test"])

    led_p = sub.add_parser("ledger")
    led_p.add_argument("action", nargs="?", default="verify", choices=["verify", "inspect"])
    led_p.add_argument("--ticket", default=None)

    rbac_p = sub.add_parser("rbac")
    rbac_p.add_argument("rbac_action", choices=["list-users", "create-user", "set-role", "disable-user"])
    rbac_p.add_argument("--dir", default=None)
    rbac_p.add_argument("--username", default="")
    rbac_p.add_argument("--display-name", default="")
    rbac_p.add_argument("--role", choices=list(ROLE_PERMISSIONS.keys()), default="developer")
    rbac_p.add_argument("--password", default="changeme123")

    un = sub.add_parser("uninstall")
    un.add_argument("project_dir", nargs="?", default=".")
    un.add_argument("--dir", default=None)
    un.add_argument("--db", action="store_true")
    un.add_argument("--files", action="store_true")
    un.add_argument("--models", action="store_true")
    un.add_argument("--worktrees", action="store_true")
    un.add_argument("--logs", action="store_true")
    un.add_argument("--index", action="store_true")
    un.add_argument("--ledger", action="store_true")
    un.add_argument("--rbac", action="store_true")
    un.add_argument("--config", action="store_true")
    un.add_argument("--ui", action="store_true")
    un.add_argument("--hooks", action="store_true")
    un.add_argument("--all", action="store_true")
    un.add_argument("--keep-dashboard-data", action="store_true")
    un.add_argument("--keep-package", action="store_true", help="Remove Nemesis data but keep this Python package installed")
    un.add_argument("--skip-db", action="store_true")
    un.add_argument("--skip-ledger", action="store_true")
    un.add_argument("--skip-index", action="store_true")
    un.add_argument("--skip-rbac", action="store_true")
    un.add_argument("--skip-models", action="store_true")
    un.add_argument("--skip-worktrees", action="store_true")
    un.add_argument("--skip-logs", action="store_true")
    un.add_argument("--skip-config", action="store_true")
    un.add_argument("--skip-ui", action="store_true")
    un.add_argument("--skip-hooks", action="store_true")

    args = parser.parse_args()

    if args.cmd == "doctor":
        cfg = NemesisConfig.load(Path("nemesis.yaml"))
        print(f"NEMESIS doctor: repo={cfg.repo.path}, runtime={cfg.runtime.max_total_ram_gb}GB")
        return 0
    if args.cmd in ("install", "init"):
        return _cmd_init(args)
    if args.cmd == "index":
        cfg = NemesisConfig.load(Path("nemesis.yaml"))
        idx = Indexer(cfg.repo.path, Path(".nemesis/index.db"))
        result = idx.index_repo(full=args.full)
        print(f"NEMESIS index: complete (full={args.full}, changed={result['changed']}, total={result['total']})")
        return 0
    if args.cmd == "policy":
        rules = PolicyCompiler(Path("NEMESIS.policy")).compile()
        print(f"NEMESIS policy {args.action}: {len(rules.locked_symbols)} locked symbols, {len(rules.autonomous_domains)} autonomous domains, {len(rules.approval_domains)} approval domains")
        return 0
    if args.cmd == "ledger":
        store = LedgerStore(Path(".nemesis"))
        if args.action == "inspect":
            if not args.ticket:
                print("NEMESIS ledger inspect: --ticket required")
                return 1
            print(json.dumps(store.inspect(args.ticket), indent=2))
            return 0
        result = store.verify()
        print(f"NEMESIS ledger: verify={result['ok']}, events={result['events']}, errors={result['errors']}")
        return 0 if result["ok"] else 1
    if args.cmd in ("run", "dashboard", "daemon"):
        install_dir = Path(args.dir).resolve() if args.dir else None
        project_dir = Path(args.project_dir) if args.project_dir else None
        srv = create_dashboard_server(project_dir, host=args.host, port=args.port, install_dir=install_dir)
        print(f"NEMESIS {args.cmd} listening on http://{args.host}:{args.port}")
        try:
            srv.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            srv.close_resources()
            srv.server_close()
        return 0
    if args.cmd == "rbac":
        return _cmd_rbac(args)
    if args.cmd == "uninstall":
        return _cmd_uninstall(args)

    parser.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())

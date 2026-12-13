# NEMESIS — Installation & Plug-and-Play Integration Guide

This guide explains how to set up **Nemesis** cleanly, plug it into any existing production project inside **one singular folder** (`.nemesis/` by default, including all SQLite databases), launch the **Realtime RBAC Dashboard**, and uninstall cleanly.

---

## 1. Prerequisites

- **Python 3.10+** (SQLite and `sqlite3` with FTS5 are built into Python's standard library — no separate database server needed).
- **Git** (for isolated worktrees and Canary/PR GitOps).
- Optional (for local LLM inference): `llama-server` from `llama.cpp` + quantized GGUF models (`Q4_K_M`).

---

## 2. Install Nemesis (Clean Virtual Environment)

> **Important:** Name your virtual environment `.venv` (never `nemesis`, so it does not collide with the `nemesis/` package folder).

**Windows (PowerShell):**
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e .
```

**Linux / macOS / WSL:**
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
```

Verify the CLI works:
```bash
nemesis --help
```
*(If you prefer not to run `pip install -e .`, you can invoke every command directly via `python -m nemesis.cli <command>`.)*

---

## 3. Plug Nemesis Into an Existing Project

To attach Nemesis to an existing repository (e.g., `C:\projects\company-x` or `/srv/company-x`), run `init` pointing at that project directory. Everything—including all SQLite databases (`ledger.db`, `index.db`, `rbac.db`), configs, UI assets, logs, and worktrees—is contained inside **one singular folder** (`<project>/.nemesis/` by default, or `--dir <custom-path>`):

### Interactive Setup
```bash
nemesis init /path/to/existing-project
```

### Non-Interactive One-Shot Setup
```bash
nemesis init /path/to/existing-project --yes
```

### Custom Singular Folder & Optional Skip Flags
You can install into a custom folder and skip any component you do not need:
```bash
nemesis init /path/to/existing-project --dir /path/to/existing-project/.nemesis --yes \
  --skip-models \
  --skip-hooks
```

Available `--skip-*` flags during `init`:
- `--skip-db` (skips all SQLite databases)
- `--skip-ledger` (skips `ledger.db` & `ledger.jsonl`)
- `--skip-index` (skips `index.db`)
- `--skip-rbac` (skips `rbac.db`)
- `--skip-config` (skips `nemesis.yaml` and `NEMESIS.policy`)
- `--skip-models` (default `True`; use `--include-models` to create `models/`)
- `--skip-ui` (skips copying dashboard UI assets)
- `--skip-worktrees` / `--skip-logs` / `--skip-hooks`

What gets created inside the singular `.nemesis/` folder:
```text
.nemesis/
├── ledger.db              # Append-only hash-chained audit ledger
├── ledger.jsonl           # Mirror JSONL event stream
├── index.db               # Zero-GPU codebase index (SQLite FTS5 + symbols)
├── rbac.db                # Users, scrypt password hashes & role assignments
├── nemesis.yaml           # Stack, mailbox, runtime & canary config
├── models.json            # Custom chat-completions endpoint & model config
├── NEMESIS.policy         # Plaintext guardrails & restricted work domains
├── ui/                    # Realtime dashboard frontend assets
├── worktrees/             # Ephemeral git worktrees
├── logs/                  # Runtime logs
└── install_manifest.json  # Tracks installed components for clean uninstall
```

---

## 4. Launch and Configure from the Dashboard

From WSL, install the project data and start the dashboard:

```bash
nemesis install /absolute/path/to/project
nemesis run --port 8765
```

Open **`http://127.0.0.1:8765`** and sign in with the first-run admin credentials: **`admin`** / **`nemesis-admin`**. Change the admin password after signing in.

1. Enter an absolute project path and select **Import**. Windows drive paths are accepted when Nemesis runs under WSL. Nemesis checks that it can read the directory, counts source files, detects Git metadata, and reports available logs without changing the project.
2. Review the verification summary and select **Add project to dashboard**. Nemesis creates its project data folder (`.nemesis/`) and registers the workspace.
3. Open the project card to browse its source tree, see live ticket activity, and inspect the file currently being processed.
4. Admins can open **Raise Project Ticket** to create a project-scoped request without configuring email. Select **Work on Ticket** to send a bounded project map plus relevant source, configuration, imports, and test context to the configured model. Nemesis displays the proposed diff and risk reason; it applies low-risk Tier 1 patches only after available checks pass, waits for `approvals:decide` before Tier 2 changes, and does not write blocked Tier 3 changes. It compiles changed Python files, checks changed JavaScript syntax when Node is available, runs locally installed standard package scripts, and supports explicit `build`, `lint`, `typecheck`, `unit_test`, and `smoke_test` commands under `verification.stacks` in `nemesis.yaml`. Failed checks roll the patch back. It never installs dependencies, and the live activity bar and ticket ledger show check progress, output, and errors. Deployment remains a separate operation.
5. In **Project Settings**, choose an OpenAI-compatible endpoint or **Google Gemini (AI Studio)** and configure an optional IMAP mailbox. Gemini defaults to `gemini-flash-latest`; API keys are sent in the `x-goog-api-key` header. Incoming email monitoring is optional.

Before using tickets in a company project, review its `NEMESIS.policy`:

- Add approved company-owned requirements under `COMPANY INVARIANTS`. Nemesis passes these to the model as higher priority than ticket text. Do not rely on prose alone for a critical invariant: put protected implementation files under `RESTRICTED ACCESS / NO WRITE` or protected identifiers under `LOCKED SYMBOLS` for deterministic patch rejection.
- Branding, theme, and visual-identity requests require an authorized human approval. A model-detected conflict is escalated without applying a patch. When two pending proposals edit the same file, neither can be approved until one is rejected.
- Known mail-loop headers and prompt-injection markers cause intake quarantine. This is a known-pattern filter, not comprehensive malicious-content detection.
- IMAP monitoring currently records and screens mail; it does not automatically invoke **Work on Ticket**. Email request execution and semantic deduplication are not enabled.

These are bounded safeguards, not a guarantee that every edge case or semantic conflict can be detected. Keep the policy current and use an accountable reviewer, independent code review, and CI for production changes.

Mailbox passwords and LLM API keys are encrypted in the dashboard database using a private local key file; login passwords continue to use salted password hashing. Keep the dashboard data directory and its `credentials.key` file private and backed up together.

The dashboard data directory defaults to `~/.nemesis-dashboard` (or `%USERPROFILE%\.nemesis-dashboard` on Windows). The optional `--dir` argument selects a different directory. For an existing single-project workflow, `--project-dir /absolute/path` remains supported.

---

## 5. Clean Uninstallation

### Full Uninstall (Removes managed data and the Python package)
```bash
nemesis uninstall /absolute/path/to/project
```

With no component flags, `nemesis uninstall` removes the current directory's `.nemesis/` install, the default `~/.nemesis-dashboard` data, and the `nemesis-maintainer` package from the active Python environment. It preserves unrelated files outside those managed locations and only removes a Git hook if it exactly matches Nemesis's generated hook.

To keep the shared dashboard accounts and encrypted credentials while removing project state:
```bash
nemesis uninstall /absolute/path/to/project --keep-dashboard-data
```

For a selective data uninstall, specify components explicitly. Selective uninstalls keep the Python package installed:
```bash
nemesis uninstall /absolute/path/to/project --index --worktrees --ui
```
Pass `--dir <custom-path>` if you used a custom install/data directory. Custom install directories are removed only when their install manifest matches the selected project.

Use `--keep-package` to remove Nemesis data while leaving the CLI installed. The command never deletes the project source tree or its `.venv`.

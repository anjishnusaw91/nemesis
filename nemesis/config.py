"""Configuration loader for nemesis.yaml (PyYAML/Pydantic with stdlib fallback)."""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

try:
    import yaml  # type: ignore
except ImportError:  # pragma: no cover
    yaml = None

try:
    from pydantic import BaseModel, Field  # type: ignore
    _HAS_PYDANTIC = True
except ImportError:  # pragma: no cover
    _HAS_PYDANTIC = False


def _expand_env(value: Any) -> Any:
    if isinstance(value, str):
        return re.sub(r"\$\{([^}]+)\}", lambda m: os.environ.get(m.group(1), m.group(0)), value)
    if isinstance(value, list):
        return [_expand_env(v) for v in value]
    if isinstance(value, dict):
        return {k: _expand_env(v) for k, v in value.items()}
    return value


def _parse_scalar(val: str) -> Any:
    val = val.strip()
    if not val:
        return ""
    if (val.startswith('"') and val.endswith('"')) or (val.startswith("'") and val.endswith("'")):
        return val[1:-1]
    low = val.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    if low in ("null", "~"):
        return None
    if re.fullmatch(r"-?\d+", val):
        return int(val)
    if re.fullmatch(r"-?\d+\.\d+", val):
        return float(val)
    return val


def _simple_yaml_load(text: str) -> dict[str, Any]:
    """Minimal YAML subset parser for nemesis.yaml when PyYAML is absent."""
    root: dict[str, Any] = {}
    stack: list[tuple[int, Any]] = [(-1, root)]
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        raw_line = lines[i]
        stripped = raw_line.split("#", 1)[0].rstrip() if not raw_line.strip().startswith("#") else ""
        if not stripped.strip():
            i += 1
            continue
        indent = len(raw_line) - len(raw_line.lstrip(" "))
        content = stripped.strip()

        while len(stack) > 1 and indent <= stack[-1][0]:
            stack.pop()
        parent = stack[-1][1]

        if content.startswith("- "):
            item_str = content[2:].strip()
            if not isinstance(parent, list):
                i += 1
                continue
            if ":" in item_str and not item_str.startswith(('"', "'")):
                k, _, v = item_str.partition(":")
                item_dict: dict[str, Any] = {k.strip(): _parse_scalar(v) if v.strip() else {}}
                parent.append(item_dict)
                stack.append((indent + 2, item_dict))
            else:
                parent.append(_parse_scalar(item_str))
        elif ":" in content:
            k, _, v = content.partition(":")
            key = k.strip()
            val = v.strip()
            if val:
                if isinstance(parent, dict):
                    parent[key] = _parse_scalar(val)
            else:
                # Look ahead to decide list vs dict
                nxt = ""
                j = i + 1
                while j < len(lines):
                    cand = lines[j].strip()
                    if cand and not cand.startswith("#"):
                        nxt = cand
                        break
                    j += 1
                container: Any = [] if nxt.startswith("- ") else {}
                if isinstance(parent, dict):
                    parent[key] = container
                    stack.append((indent, container))
        i += 1
    return root


if _HAS_PYDANTIC:
    class RepoConfig(BaseModel):
        path: str = "."
        default_branch: str = "main"
        canary_branch: str = "nemesis/canary"
        worktree_root: str = ".nemesis/worktrees"

    class ModelConfig(BaseModel):
        provider: str = "customendpoint"
        models_config: str = ".nemesis/models.json"
        endpoint_url: str = ""
        api_key: str = ""
        model_id: str = ""
        api_type: str = "chat-completions"
        max_input_tokens: int = 49152
        max_output_tokens: int = 16384
        tool_calling: bool = True
        server_bin: str = "llama-server"
        coder_gguf: str = "./models/qwen2.5-coder-7b-instruct-q4_k_m.gguf"
        router_gguf: str = "./models/qwen2.5-coder-1.5b-instruct-q4_k_m.gguf"
        ctx_size: int = 16384
        threads: int = 6
        cache_type_k: str = "q8_0"
        cache_type_v: str = "q4_0"
        unload_during_sandbox: bool = True

    class RuntimeConfig(BaseModel):
        max_total_ram_gb: float = 13.5
        sandbox_memory_limit: str = "6g"
        model: ModelConfig = Field(default_factory=ModelConfig)

    class MailboxInbound(BaseModel):
        provider: str = "imap"
        host: str = ""
        folder: str = "INBOX"
        poll_interval_sec: int = 30

    class MailboxOutbound(BaseModel):
        provider: str = "smtp"
        host: str = ""
        from_address: str = "support@companyx.com"

    class MailboxConfig(BaseModel):
        inbound: MailboxInbound = Field(default_factory=MailboxInbound)
        outbound: MailboxOutbound = Field(default_factory=MailboxOutbound)

    class VerificationStack(BaseModel):
        name: str
        root: str
        build: str = ""
        lint: str = ""
        typecheck: str = ""
        unit_test: str = ""
        smoke_test: str = ""

    class VerificationConfig(BaseModel):
        stacks: list[VerificationStack] = Field(default_factory=list)

    class DeploymentConfig(BaseModel):
        canary_trigger_webhook: str = ""
        promote_trigger_webhook: str = ""
        cdn_purge_webhook: str = ""
        healthcheck_url: str = ""
        metrics_5xx_query_url: str = ""
        soak_minutes: int = 10
        max_5xx_rate_percent: float = 0.5

    class ApprovalsConfig(BaseModel):
        slack_webhook: str = ""
        approval_base_url: str = ""
        hmac_secret_env: str = "NEMESIS_APPROVAL_HMAC_SECRET"
        ttl_hours: int = 24

    class NemesisConfig(BaseModel):
        version: int = 1
        repo: RepoConfig = Field(default_factory=RepoConfig)
        runtime: RuntimeConfig = Field(default_factory=RuntimeConfig)
        mailbox: MailboxConfig = Field(default_factory=MailboxConfig)
        verification: VerificationConfig = Field(default_factory=VerificationConfig)
        deployment: DeploymentConfig = Field(default_factory=DeploymentConfig)
        approvals: ApprovalsConfig = Field(default_factory=ApprovalsConfig)

        @classmethod
        def load(cls, path: str | Path) -> "NemesisConfig":
            p = _resolve_config_path(Path(path))
            if not p.exists():
                return cls()
            text = p.read_text(encoding="utf-8")
            raw = yaml.safe_load(text) if yaml else _simple_yaml_load(text)
            raw = _expand_env(raw or {})
            return cls.model_validate(raw)

        def repo_path(self) -> Path:
            return Path(self.repo.path).resolve()

        def resolve_endpoint(self, base_dir: Path | None = None) -> dict[str, Any]:
            return _resolve_model_endpoint(self, base_dir)
else:
    @dataclass
    class RepoConfig:
        path: str = "."
        default_branch: str = "main"
        canary_branch: str = "nemesis/canary"
        worktree_root: str = ".nemesis/worktrees"

    @dataclass
    class ModelConfig:
        provider: str = "customendpoint"
        models_config: str = ".nemesis/models.json"
        endpoint_url: str = ""
        api_key: str = ""
        model_id: str = ""
        api_type: str = "chat-completions"
        max_input_tokens: int = 49152
        max_output_tokens: int = 16384
        tool_calling: bool = True
        server_bin: str = "llama-server"
        coder_gguf: str = "./models/qwen2.5-coder-7b-instruct-q4_k_m.gguf"
        router_gguf: str = "./models/qwen2.5-coder-1.5b-instruct-q4_k_m.gguf"
        ctx_size: int = 16384
        threads: int = 6
        cache_type_k: str = "q8_0"
        cache_type_v: str = "q4_0"
        unload_during_sandbox: bool = True

    @dataclass
    class RuntimeConfig:
        max_total_ram_gb: float = 13.5
        sandbox_memory_limit: str = "6g"
        model: ModelConfig = field(default_factory=ModelConfig)

    @dataclass
    class MailboxInbound:
        provider: str = "imap"
        host: str = ""
        folder: str = "INBOX"
        poll_interval_sec: int = 30

    @dataclass
    class MailboxOutbound:
        provider: str = "smtp"
        host: str = ""
        from_address: str = "support@companyx.com"

    @dataclass
    class MailboxConfig:
        inbound: MailboxInbound = field(default_factory=MailboxInbound)
        outbound: MailboxOutbound = field(default_factory=MailboxOutbound)

    @dataclass
    class VerificationStack:
        name: str = ""
        root: str = ""
        build: str = ""
        lint: str = ""
        typecheck: str = ""
        unit_test: str = ""
        smoke_test: str = ""

    @dataclass
    class VerificationConfig:
        stacks: list[VerificationStack] = field(default_factory=list)

    @dataclass
    class DeploymentConfig:
        canary_trigger_webhook: str = ""
        promote_trigger_webhook: str = ""
        cdn_purge_webhook: str = ""
        healthcheck_url: str = ""
        metrics_5xx_query_url: str = ""
        soak_minutes: int = 10
        max_5xx_rate_percent: float = 0.5

    @dataclass
    class ApprovalsConfig:
        slack_webhook: str = ""
        approval_base_url: str = ""
        hmac_secret_env: str = "NEMESIS_APPROVAL_HMAC_SECRET"
        ttl_hours: int = 24

    @dataclass
    class NemesisConfig:
        version: int = 1
        repo: RepoConfig = field(default_factory=RepoConfig)
        runtime: RuntimeConfig = field(default_factory=RuntimeConfig)
        mailbox: MailboxConfig = field(default_factory=MailboxConfig)
        verification: VerificationConfig = field(default_factory=VerificationConfig)
        deployment: DeploymentConfig = field(default_factory=DeploymentConfig)
        approvals: ApprovalsConfig = field(default_factory=ApprovalsConfig)

        @classmethod
        def load(cls, path: str | Path) -> "NemesisConfig":
            p = _resolve_config_path(Path(path))
            if not p.exists():
                return cls()
            text = p.read_text(encoding="utf-8")
            raw = yaml.safe_load(text) if yaml else _simple_yaml_load(text)
            raw = _expand_env(raw or {})
            repo = RepoConfig(**{k: v for k, v in (raw.get("repo") or {}).items() if k in RepoConfig.__dataclass_fields__})
            rt_raw = raw.get("runtime") or {}
            m_raw = rt_raw.get("model") or {}
            model = ModelConfig(**{k: v for k, v in m_raw.items() if k in ModelConfig.__dataclass_fields__})
            runtime = RuntimeConfig(
                max_total_ram_gb=float(rt_raw.get("max_total_ram_gb", 13.5)),
                sandbox_memory_limit=str(rt_raw.get("sandbox_memory_limit", "6g")),
                model=model,
            )
            mb_raw = raw.get("mailbox") or {}
            inbound = MailboxInbound(**{k: v for k, v in (mb_raw.get("inbound") or {}).items() if k in MailboxInbound.__dataclass_fields__})
            outbound = MailboxOutbound(**{k: v for k, v in (mb_raw.get("outbound") or {}).items() if k in MailboxOutbound.__dataclass_fields__})
            mailbox = MailboxConfig(inbound=inbound, outbound=outbound)
            stacks = [VerificationStack(**{k: v for k, v in s.items() if k in VerificationStack.__dataclass_fields__}) for s in (raw.get("verification") or {}).get("stacks", [])]
            verification = VerificationConfig(stacks=stacks)
            deployment = DeploymentConfig(**{k: v for k, v in (raw.get("deployment") or {}).items() if k in DeploymentConfig.__dataclass_fields__})
            approvals = ApprovalsConfig(**{k: v for k, v in (raw.get("approvals") or {}).items() if k in ApprovalsConfig.__dataclass_fields__})
            return cls(
                version=int(raw.get("version", 1)),
                repo=repo,
                runtime=runtime,
                mailbox=mailbox,
                verification=verification,
                deployment=deployment,
                approvals=approvals,
            )

        def repo_path(self) -> Path:
            return Path(self.repo.path).resolve()

        def resolve_endpoint(self, base_dir: Path | None = None) -> dict[str, Any]:
            return _resolve_model_endpoint(self, base_dir)


def _resolve_api_key(raw_key: str) -> str:
    if not raw_key:
        return os.environ.get("NEMESIS_LLM_API_KEY", "")
    if raw_key.startswith("${input:"):
        return os.environ.get("NEMESIS_LLM_API_KEY", "")
    expanded = _expand_env(raw_key)
    if isinstance(expanded, str) and expanded.startswith("${"):
        return os.environ.get("NEMESIS_LLM_API_KEY", "")
    return str(expanded)


def _resolve_model_endpoint(cfg: Any, base_dir: Path | None = None) -> dict[str, Any]:
    m = cfg.runtime.model
    pkg_root = Path(__file__).resolve().parent.parent
    candidates: list[Path] = []
    if base_dir is not None:
        candidates.extend([base_dir / "models.json", base_dir / m.models_config, base_dir / ".nemesis" / "models.json"])
    candidates.extend([Path("models.json"), Path(m.models_config), pkg_root / "models.json"])
    for cand in candidates:
        if cand.exists() and cand.is_file():
            try:
                providers = json.loads(cand.read_text(encoding="utf-8"))
                if isinstance(providers, list) and providers:
                    p0 = providers[0]
                    models = p0.get("models") or []
                    m0 = models[0] if models else {}
                    resolved_key = _resolve_api_key(str(p0.get("apiKey", m.api_key)))
                    # Skip placeholder template files if another candidate has a real key
                    if not resolved_key and cand != pkg_root / "models.json" and (pkg_root / "models.json").exists():
                        continue
                    return {
                        "provider": p0.get("vendor", m.provider),
                        "provider_name": p0.get("name", ""),
                        "api_type": p0.get("apiType", m.api_type),
                        "api_key": _resolve_api_key(str(p0.get("apiKey", m.api_key))),
                        "model_id": m0.get("id", m.model_id),
                        "model_name": m0.get("name", m0.get("id", "")),
                        "url": m0.get("url", m.endpoint_url),
                        "tool_calling": bool(m0.get("toolCalling", m.tool_calling)),
                        "vision": bool(m0.get("vision", False)),
                        "max_input_tokens": int(m0.get("maxInputTokens", m.max_input_tokens)),
                        "max_output_tokens": int(m0.get("maxOutputTokens", m.max_output_tokens)),
                        "source": str(cand),
                    }
            except Exception:
                pass
    return {
        "provider": m.provider,
        "provider_name": m.provider,
        "api_type": m.api_type,
        "api_key": _resolve_api_key(m.api_key),
        "model_id": m.model_id,
        "model_name": m.model_id,
        "url": m.endpoint_url,
        "tool_calling": m.tool_calling,
        "vision": False,
        "max_input_tokens": m.max_input_tokens,
        "max_output_tokens": m.max_output_tokens,
        "source": "nemesis.yaml",
    }


def _resolve_config_path(p: Path) -> Path:
    if p.exists():
        return p
    alt = p.parent / ".nemesis" / p.name
    if alt.exists():
        return alt
    alt2 = p.parent / ".nemesis" / "config" / p.name
    if alt2.exists():
        return alt2
    return p

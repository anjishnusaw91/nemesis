"""Model client for OpenAI-compatible endpoints, Gemini AI Studio, and local llama-server."""
from __future__ import annotations

import json
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote


PATCH_GBNF = r'''
root        ::= "{" ws "\"action\"" ws ":" ws action-type "," ws "\"edits\"" ws ":" ws edit-list "," ws "\"summary\"" ws ":" ws string ws "}"
action-type ::= "\"PATCH\"" | "\"REQUEST_SLICE\"" | "\"NEED_INFO\"" | "\"ESCALATE\""
edit-list   ::= "[" ws (edit ("," ws edit)*)? ws "]"
edit        ::= "{" ws "\"path\"" ws ":" ws string "," ws "\"start_line\"" ws ":" ws number "," ws "\"end_line\"" ws ":" ws number "," ws "\"replacement\"" ws ":" ws string ws "}"
ws          ::= [ \t\n]*
number      ::= [0-9]+
string      ::= "\"" ([^"\\] | "\\" ["\\/bfnrtu])* "\""
'''


class SLMClient:
    def __init__(self, config, base_dir: Path | None = None):
        self.config = config
        self.base_dir = base_dir
        self.server_bin = config.runtime.model.server_bin
        self.coder_model = config.runtime.model.coder_gguf
        self.router_model = config.runtime.model.router_gguf
        self.endpoint_override: dict[str, Any] | None = None
        self.api_key_override: str | None = None

    def active_endpoint(self) -> dict[str, Any]:
        endpoint = self.config.resolve_endpoint(self.base_dir)
        if self.endpoint_override is not None:
            endpoint.update(self.endpoint_override)
        if self.api_key_override is not None:
            endpoint["api_key"] = self.api_key_override
        return endpoint

    def build_server_cmd(self, model_path: Path, port: int = 11435) -> list[str]:
        m = self.config.runtime.model
        return [
            self.server_bin,
            "-m", str(model_path),
            "--host", "127.0.0.1",
            "--port", str(port),
            "--ctx-size", str(m.ctx_size),
            "--n-gpu-layers", "0",
            "--threads", str(m.threads),
            "--flash-attn", "on",
            "--cache-type-k", m.cache_type_k,
            "--cache-type-v", m.cache_type_v,
            "--cache-prompt",
        ]

    def start_server(self, model_path: Path, port: int = 11435) -> subprocess.Popen:
        cmd = self.build_server_cmd(model_path, port=port)
        return subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def stop_server(self, proc: subprocess.Popen) -> None:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except Exception:
            proc.kill()

    def is_running(self, port: int = 11435) -> bool:
        ep = self.active_endpoint()
        try:
            if ep.get("url"):
                return bool(self.check_connection()["connected"])
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(f"http://127.0.0.1:{port}/health", timeout=2) as resp:
                return resp.status == 200
        except Exception:
            return False

    @staticmethod
    def _is_gemini(endpoint: dict[str, Any]) -> bool:
        return str(endpoint.get("provider", "")).strip().lower() in {
            "gemini",
            "google",
            "google-ai-studio",
            "google_ai_studio",
        }

    @staticmethod
    def _gemini_url(endpoint: dict[str, Any]) -> str:
        base_url = str(endpoint.get("url") or "https://generativelanguage.googleapis.com/v1beta").strip()
        model_id = quote(SLMClient.resolve_model_id(endpoint), safe="")
        if "{model}" in base_url:
            return base_url.replace("{model}", model_id)
        if ":generateContent" in base_url:
            return base_url
        return f"{base_url.rstrip('/')}/models/{model_id}:generateContent"

    @staticmethod
    def resolve_model_id(endpoint: dict[str, Any]) -> str:
        model_id = str(endpoint.get("model_id") or "").strip()
        if SLMClient._is_gemini(endpoint) and model_id.lower() in {"", "gemini"}:
            return "gemini-flash-latest"
        return model_id

    @staticmethod
    def _gemini_body(prompt: str, max_tokens: int) -> dict[str, Any]:
        return {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {
                "temperature": 0.0,
                "maxOutputTokens": max_tokens,
                "responseMimeType": "application/json",
            },
        }

    @staticmethod
    def _gemini_text(data: dict[str, Any]) -> str:
        candidates = data.get("candidates") or []
        if not candidates:
            return ""
        parts = candidates[0].get("content", {}).get("parts", [])
        return "".join(str(part.get("text", "")) for part in parts if isinstance(part, dict))

    def check_connection(
        self,
        timeout: int = 30,
        on_status: Callable[[str, str], None] | None = None,
    ) -> dict[str, Any]:
        """Probe the configured model with a minimal provider-specific request."""
        ep = self.active_endpoint()
        model_id = self.resolve_model_id(ep)

        def notify(status: str, detail: str) -> None:
            if on_status:
                on_status(status, detail)

        headers = {"Content-Type": "application/json"}
        if self._is_gemini(ep):
            url = self._gemini_url(ep)
            body = self._gemini_body("Reply with OK as JSON.", 8)
            if ep.get("api_key"):
                headers["x-goog-api-key"] = str(ep["api_key"])
        else:
            url = ep.get("url") or "http://127.0.0.1:11435/v1/chat/completions"
            body = {
                "messages": [{"role": "user", "content": "Reply with OK."}],
                "temperature": 0.0,
                "max_tokens": 1,
            }
            if ep.get("model_id"):
                body["model"] = ep["model_id"]
            if ep.get("api_key"):
                headers["Authorization"] = f"Bearer {ep['api_key']}"

        req = urllib.request.Request(
            url,
            data=json.dumps(body).encode("utf-8"),
            method="POST",
            headers=headers,
        )
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        started = time.monotonic()
        notify("sending", f"Sending a connection test to {model_id or 'the configured model'}; waiting for a response.")
        try:
            with opener.open(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            has_response = False
            if isinstance(data, dict):
                if self._is_gemini(ep):
                    has_response = bool(self._gemini_text(data))
                else:
                    has_response = bool(data.get("choices"))
            if not has_response:
                error = "The model endpoint returned an unexpected response."
                notify("failed", error)
                return {
                    "connected": False,
                    "model_id": model_id,
                    "error": error,
                }
        except urllib.error.HTTPError as exc:
            error = f"Model endpoint returned HTTP {exc.code}."
            if exc.code == 404:
                error += " Check the model ID and API version."
            elif exc.code in {401, 403}:
                error += " Verify the API key and model access."
            notify("failed", error)
            return {
                "connected": False,
                "model_id": model_id,
                "error": error,
            }
        except urllib.error.URLError as exc:
            error = f"Could not reach the model endpoint: {exc.reason}"
            notify("failed", error)
            return {
                "connected": False,
                "model_id": model_id,
                "error": error,
            }
        except TimeoutError:
            error = f"Model endpoint did not respond within {timeout} seconds."
            notify("failed", error)
            return {
                "connected": False,
                "model_id": model_id,
                "error": error,
            }
        except (json.JSONDecodeError, UnicodeDecodeError):
            error = "The model endpoint returned invalid JSON."
            notify("failed", error)
            return {
                "connected": False,
                "model_id": model_id,
                "error": error,
            }

        notify("received", "The model returned a valid response.")
        return {
            "connected": True,
            "model_id": model_id,
            "latency_ms": round((time.monotonic() - started) * 1000),
        }

    def infer_json(
        self,
        prompt: str,
        port: int = 11435,
        max_tokens: int | None = None,
        on_status: Callable[[str, str], None] | None = None,
    ) -> dict:
        ep = self.active_endpoint()
        model_id = self.resolve_model_id(ep)
        out_limit = max_tokens or min(2048, int(ep.get("max_output_tokens", 16384)))
        headers = {"Content-Type": "application/json"}
        if self._is_gemini(ep):
            url = self._gemini_url(ep)
            body = self._gemini_body(prompt, out_limit)
            if ep.get("api_key"):
                headers["x-goog-api-key"] = str(ep["api_key"])
        else:
            url = ep.get("url") or f"http://127.0.0.1:{port}/v1/chat/completions"
            body = {
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0.0,
                "max_tokens": out_limit,
            }
            if ep.get("model_id"):
                body["model"] = ep["model_id"]
            if not ep.get("url"):
                body["grammar"] = PATCH_GBNF.strip()
                body["cache_prompt"] = True
            else:
                body["response_format"] = {"type": "json_object"}
            if ep.get("api_key"):
                headers["Authorization"] = f"Bearer {ep['api_key']}"

        req = urllib.request.Request(
            url,
            data=json.dumps(body).encode("utf-8"),
            method="POST",
            headers=headers,
        )
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        if on_status:
            on_status("sending", f"Sending the request to {model_id or 'the configured model'}; waiting for a response.")
        try:
            with opener.open(req, timeout=120) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            if self._is_gemini(ep):
                content = self._gemini_text(data)
            else:
                content = data["choices"][0]["message"]["content"]
            result = json.loads(content)
        except urllib.error.HTTPError as exc:
            message = f"Model endpoint returned HTTP {exc.code}."
            if exc.code == 404:
                message += " Check the model ID and API version."
            elif exc.code in {401, 403}:
                message += " Verify the API key and model access."
            if on_status:
                on_status("failed", message)
            raise RuntimeError(message) from exc
        except urllib.error.URLError as exc:
            message = f"Could not reach the model endpoint: {exc.reason}"
            if on_status:
                on_status("failed", message)
            raise RuntimeError(message) from exc
        except TimeoutError as exc:
            message = "Model endpoint did not respond within 120 seconds."
            if on_status:
                on_status("failed", message)
            raise RuntimeError(message) from exc
        except (json.JSONDecodeError, UnicodeDecodeError, KeyError, IndexError, TypeError) as exc:
            message = "The model endpoint returned an invalid or unexpected response."
            if on_status:
                on_status("failed", message)
            raise RuntimeError(message) from exc
        if not isinstance(result, dict):
            message = "The model endpoint returned JSON that was not an object."
            if on_status:
                on_status("failed", message)
            raise RuntimeError(message)
        if on_status:
            on_status("received", "The model response was received and parsed.")
        return result

    def grammar_json(self) -> str:
        return json.dumps({
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["PATCH", "REQUEST_SLICE", "NEED_INFO", "ESCALATE"]},
                "summary": {"type": "string"},
                "edits": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "path": {"type": "string"},
                            "start_line": {"type": "integer"},
                            "end_line": {"type": "integer"},
                            "replacement": {"type": "string"},
                        },
                        "required": ["path", "start_line", "end_line", "replacement"],
                    },
                },
            },
            "required": ["action", "summary", "edits"],
        })

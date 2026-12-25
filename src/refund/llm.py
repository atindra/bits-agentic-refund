"""Switchable LLM provider (step 4, decision log D-035 and D-040).

The rest of the system asks for "an LLM" through one small interface and does not know
which provider it gets. Settings come from plain environment variables (see .env.example):

    LLM_PROVIDER     mock (default) | ollama | hosted
    OLLAMA_HOST      default http://localhost:11434
    OLLAMA_MODEL     default qwen2.5:3b
    LLM_TIMEOUT_SECONDS  default 120

mock means "no model": every task uses its deterministic rule-based version, so tests
and the evaluation are free and repeatable. The Ollama client uses only the standard
library (urllib), so no new dependency is needed. The hosted provider is not built yet
(D-040, L-4).
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Protocol, TypeVar

from pydantic import BaseModel, ValidationError

T = TypeVar("T", bound=BaseModel)


class LLMError(RuntimeError):
    """The model could not be reached or did not return usable JSON."""


class LLMClient(Protocol):
    name: str

    def complete_json(self, system: str, user: str, schema: dict) -> dict:
        """Return one JSON object that should match `schema`, or raise LLMError."""
        ...


class OllamaClient:
    """Calls a local Ollama server's /api/chat with structured (JSON-schema) output."""

    def __init__(self, host: str, model: str, timeout: float = 120.0):
        self.host = host.rstrip("/")
        self.model = model
        self.timeout = timeout
        self.name = f"ollama:{model}"

    def complete_json(self, system: str, user: str, schema: dict) -> dict:
        body = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "format": schema,           # Ollama constrains the output to this JSON schema.
            "stream": False,
            "options": {"temperature": 0},  # As repeatable as the model allows.
        }
        request = urllib.request.Request(
            f"{self.host}/api/chat",
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                payload = json.loads(response.read().decode("utf-8"))
            content = payload["message"]["content"]
            result = json.loads(content)
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            raise LLMError(f"Ollama not reachable at {self.host}: {error}") from error
        except (KeyError, TypeError, json.JSONDecodeError) as error:
            raise LLMError(f"Ollama returned unusable output: {error}") from error
        if not isinstance(result, dict):
            raise LLMError("Ollama output is not a JSON object")
        return result


def client_from_env(env: dict[str, str] | None = None) -> LLMClient | None:
    """Pick the provider from environment variables. None means mock (rules only)."""
    env = dict(os.environ) if env is None else env
    provider = env.get("LLM_PROVIDER", "mock").strip().lower()
    if provider == "mock":
        return None
    if provider == "ollama":
        return OllamaClient(
            host=env.get("OLLAMA_HOST", "http://localhost:11434"),
            model=env.get("OLLAMA_MODEL", "qwen2.5:3b"),
            timeout=float(env.get("LLM_TIMEOUT_SECONDS", "120")),
        )
    if provider == "hosted":
        raise LLMError("LLM_PROVIDER=hosted is not implemented yet (D-040, L-4).")
    raise LLMError(f"Unknown LLM_PROVIDER {provider!r}; use mock, ollama or hosted.")


def ask(client: LLMClient, system: str, user: str, model: type[T], attempts: int = 2) -> T | None:
    """Ask for JSON matching `model`, validate it, retry once, else return None (L-2).

    Callers treat None as "the model failed" and fall back to safe behaviour.
    """
    schema = model.model_json_schema()
    for _ in range(attempts):
        try:
            return model.model_validate(client.complete_json(system, user, schema))
        except (LLMError, ValidationError):
            continue
    return None

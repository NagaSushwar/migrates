"""LLM clients behind one small interface.

The engine only ever calls `complete(system, user) -> str`. That keeps every
agent testable with a scripted fake, and lets the real model be swapped by
configuration. ChatCompletionsLLM covers OpenAI and OpenRouter.
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from typing import Any, Callable, Dict, List, Optional, Tuple

try:
    from typing import Protocol
except ImportError:  # pragma: no cover
    Protocol = object  # type: ignore


class LLMError(Exception):
    """The model could not be reached or refused; the step escalates or falls back."""


class LLM(Protocol):
    name: str

    def complete(self, system: str, user: str) -> str: ...


class FakeLLM:
    """Answers from a function you pass in; records every call for assertions."""

    name = "fake"

    def __init__(self, responder: Callable[[str, str], str]):
        self.responder = responder
        self.calls: List[Tuple[str, str]] = []

    def complete(self, system: str, user: str) -> str:
        self.calls.append((system, user))
        return self.responder(system, user)


# ---- OpenAI-compatible chat APIs (OpenAI, OpenRouter) ---------------------------------

PROVIDERS = {
    # name: (base URL, environment variable holding the key, ask for JSON-only replies)
    "openai": ("https://api.openai.com/v1", "OPENAI_API_KEY", True),
    # Not every OpenRouter model accepts response_format, so it is left off; our parser
    # already finds the JSON object in the reply and checks every answer.
    "openrouter": ("https://openrouter.ai/api/v1", "OPENROUTER_API_KEY", False),
}
RETRY_STATUS = {408, 429, 500, 502, 503, 504}


class ChatCompletionsLLM:
    """POST {base}/chat/completions. stdlib only; the key comes from an environment variable."""

    def __init__(self, provider: str, model: str, api_key: str, base_url: Optional[str] = None,
                 json_mode: Optional[bool] = None, timeout: float = 120.0, max_attempts: int = 4,
                 send: Optional[Callable[[urllib.request.Request, float], Dict[str, Any]]] = None,
                 sleep: Callable[[float], None] = time.sleep):
        if provider not in PROVIDERS:
            raise ValueError(f"Unknown AI provider '{provider}'; use one of {', '.join(PROVIDERS)}")
        if not model:
            raise ValueError("Choose a model, e.g. --model <name from your provider's model list>")
        base, _, default_json = PROVIDERS[provider]
        self.name = f"{provider}:{model}"
        self.model, self.key = model, api_key
        self.url = (base_url or base).rstrip("/") + "/chat/completions"
        self.json_mode = default_json if json_mode is None else json_mode
        self.timeout, self.max_attempts = timeout, max_attempts
        self._send = send or _http_json
        self._sleep = sleep

    def complete(self, system: str, user: str) -> str:
        body: Dict[str, Any] = {"model": self.model, "temperature": 0,
                                "messages": [{"role": "system", "content": system},
                                             {"role": "user", "content": user}]}
        if self.json_mode:
            body["response_format"] = {"type": "json_object"}
        headers = {"Authorization": f"Bearer {self.key}", "Content-Type": "application/json",
                   "X-Title": "MigrateOS"}  # generic app name only; nothing about the user
        last = ""
        for attempt in range(1, self.max_attempts + 1):
            req = urllib.request.Request(self.url, data=json.dumps(body).encode(), headers=headers, method="POST")
            try:
                res = self._send(req, self.timeout)
            except _HTTPStatus as e:
                last = f"HTTP {e.status}: {e.detail}"
                if e.status not in RETRY_STATUS or attempt == self.max_attempts:
                    raise LLMError(f"{self.name} {last}") from None
                self._sleep(e.retry_after or min(30.0, 2.0 ** attempt))
                continue
            except (urllib.error.URLError, TimeoutError, OSError) as e:
                last = f"network: {e}"
                if attempt == self.max_attempts:
                    raise LLMError(f"{self.name} {last}") from None
                self._sleep(min(30.0, 2.0 ** attempt))
                continue
            if "error" in res:  # OpenRouter can return 200 with an error object
                raise LLMError(f"{self.name}: {res['error']}")
            try:
                content = res["choices"][0]["message"].get("content")
            except (KeyError, IndexError, TypeError):
                raise LLMError(f"{self.name}: reply has no choices") from None
            if not content:
                raise LLMError(f"{self.name}: empty reply (finish_reason "
                               f"{res['choices'][0].get('finish_reason')})")
            return content
        raise LLMError(f"{self.name} {last}")


class _HTTPStatus(Exception):
    def __init__(self, status: int, detail: str, retry_after: Optional[float] = None):
        super().__init__(f"HTTP {status}")
        self.status, self.detail, self.retry_after = status, detail, retry_after


def _http_json(req: urllib.request.Request, timeout: float) -> Dict[str, Any]:
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")[:300]
        ra = e.headers.get("Retry-After") if e.headers else None
        try:
            retry_after = float(ra) if ra else None
        except ValueError:
            retry_after = None
        raise _HTTPStatus(e.code, detail, retry_after) from None


def make_llm(provider: str, model: Optional[str] = None) -> Optional["LLM"]:
    """'off' -> None (safe defaults). Otherwise key from the provider's environment variable."""
    if provider == "off":
        return None
    if provider not in PROVIDERS:
        raise ValueError(f"Unknown AI provider '{provider}'; use off, {', '.join(PROVIDERS)}")
    env = PROVIDERS[provider][1]
    key = os.environ.get(env)
    if not key:
        raise ValueError(f"Set {env} to use --ai {provider}")
    return ChatCompletionsLLM(provider, model or os.environ.get("MIGRATEOS_MODEL", ""), key)

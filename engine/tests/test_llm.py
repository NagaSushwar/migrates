"""OpenAI / OpenRouter client: request shape, retries, and failures that must become LLMError."""
import json

import pytest

from migrateos.ai.llm import ChatCompletionsLLM, LLMError, _HTTPStatus, make_llm


def reply(text):
    return {"choices": [{"message": {"content": text}, "finish_reason": "stop"}]}


class Wire:
    def __init__(self, *outcomes):
        self.outcomes, self.requests = list(outcomes), []

    def __call__(self, req, timeout):
        self.requests.append((req, json.loads(req.data)))
        out = self.outcomes.pop(0)
        if isinstance(out, Exception):
            raise out
        return out


def client(provider, wire, **kw):
    return ChatCompletionsLLM(provider, "some-model", "sk-test", send=wire, sleep=lambda s: None, **kw)


def test_openai_request_shape_and_json_mode():
    wire = Wire(reply('{"answers": []}'))
    assert client("openai", wire).complete("SYS", "USER") == '{"answers": []}'
    req, body = wire.requests[0]
    assert req.full_url == "https://api.openai.com/v1/chat/completions"
    assert req.get_header("Authorization") == "Bearer sk-test"
    assert body["model"] == "some-model" and body["temperature"] == 0
    assert body["messages"] == [{"role": "system", "content": "SYS"}, {"role": "user", "content": "USER"}]
    assert body["response_format"] == {"type": "json_object"}


def test_openrouter_url_and_no_json_mode():
    wire = Wire(reply("ok"))
    client("openrouter", wire).complete("s", "u")
    req, body = wire.requests[0]
    assert req.full_url == "https://openrouter.ai/api/v1/chat/completions"
    assert "response_format" not in body


def test_rate_limit_and_server_errors_are_retried():
    wire = Wire(_HTTPStatus(429, "slow down", 1.0), _HTTPStatus(503, "busy"), reply("done"))
    assert client("openrouter", wire).complete("s", "u") == "done"
    assert len(wire.requests) == 3


def test_bad_key_fails_at_once():
    wire = Wire(_HTTPStatus(401, "invalid key"))
    with pytest.raises(LLMError, match="401"):
        client("openai", wire).complete("s", "u")
    assert len(wire.requests) == 1


def test_error_body_and_empty_reply_become_llm_errors():
    with pytest.raises(LLMError, match="rate-limited upstream"):
        client("openrouter", Wire({"error": {"message": "rate-limited upstream"}})).complete("s", "u")
    with pytest.raises(LLMError, match="empty reply"):
        client("openai", Wire({"choices": [{"message": {"content": None}, "finish_reason": "content_filter"}]})
               ).complete("s", "u")


def test_keys_and_models_come_from_settings(monkeypatch):
    assert make_llm("off") is None
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    with pytest.raises(ValueError, match="Set OPENROUTER_API_KEY"):
        make_llm("openrouter", "m")
    monkeypatch.setenv("OPENROUTER_API_KEY", "k")
    monkeypatch.delenv("MIGRATEOS_MODEL", raising=False)
    with pytest.raises(ValueError, match="Choose a model"):
        make_llm("openrouter")
    assert make_llm("openrouter", "m").name == "openrouter:m"

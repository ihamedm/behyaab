"""Tests for the generation interface and OpenAI-compatible cloud provider."""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from behyaab import generation
from behyaab.config import Settings
from behyaab.generation import (
    ChatMessage,
    GenerationError,
    GenerationResult,
    Generator,
    LocalGenerator,
    OpenAICompatibleGenerator,
)


class FakeState:
    def __init__(self) -> None:
        self.status = 200
        self.body = b"{}"
        self.delay = 0.0
        self.requests: list[dict] = []


@pytest.fixture()
def fake_api():
    state = FakeState()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0") or 0)
            raw = self.rfile.read(length)
            state.requests.append(
                {
                    "path": self.path,
                    "headers": dict(self.headers),
                    "body": json.loads(raw.decode("utf-8")) if raw else None,
                }
            )
            if state.delay:
                time.sleep(state.delay)
            try:
                self.send_response(state.status)
                self.send_header(
                    "Content-Type", getattr(state, "content_type", "application/json")
                )
                self.send_header("Content-Length", str(len(state.body)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(state.body)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def log_message(self, *args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield state, f"http://127.0.0.1:{server.server_address[1]}/v1"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def success_body(**overrides) -> bytes:
    payload = {
        "model": "gpt-test",
        "choices": [
            {
                "message": {"role": "assistant", "content": "پاسخ آزمایشی"},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18},
    }
    payload.update(overrides)
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


def test_openai_compatible_request_and_response(fake_api):
    state, base_url = fake_api
    state.body = success_body()
    generator = OpenAICompatibleGenerator(
        base_url=base_url,
        model="gpt-test",
        api_key="sk-secret",
        timeout_seconds=5,
    )
    assert isinstance(generator, Generator)
    assert generator.provider == "openai-compatible"
    assert generator.model_id == "gpt-test"
    assert generator.endpoint == f"{base_url}/chat/completions"

    result = generator.generate(
        [
            ChatMessage("system", "کوتاه و دقیق پاسخ بده"),
            ChatMessage("user", "سلام"),
        ],
        max_tokens=64,
        temperature=0.2,
    )
    assert result == GenerationResult(
        text="پاسخ آزمایشی",
        model="gpt-test",
        prompt_tokens=11,
        completion_tokens=7,
        total_tokens=18,
        finish_reason="stop",
    )
    request = state.requests[-1]
    assert request["path"] == "/v1/chat/completions"
    assert request["headers"]["Authorization"] == "Bearer sk-secret"
    assert request["headers"]["Content-Type"] == "application/json"
    assert request["body"] == {
        "model": "gpt-test",
        "messages": [
            {"role": "system", "content": "کوتاه و دقیق پاسخ بده"},
            {"role": "user", "content": "سلام"},
        ],
        "temperature": 0.2,
        "max_tokens": 64,
    }


def test_endpoint_detection_optional_key_and_missing_usage(fake_api):
    state, base_url = fake_api
    state.body = json.dumps(
        {"choices": [{"message": {"content": "  فقط متن  "}}]},
        ensure_ascii=False,
    ).encode("utf-8")
    generator = OpenAICompatibleGenerator(
        base_url=f"{base_url}/chat/completions", model="local-model"
    )
    result = generator.generate([ChatMessage("user", "سلام")])
    assert generator.endpoint == f"{base_url}/chat/completions"
    assert "Authorization" not in state.requests[-1]["headers"]
    assert "max_tokens" not in state.requests[-1]["body"]
    assert result == GenerationResult(
        text="فقط متن",
        model="local-model",
        prompt_tokens=None,
        completion_tokens=None,
        total_tokens=None,
        finish_reason=None,
    )


def test_http_error_message_is_sanitized(fake_api):
    state, base_url = fake_api
    state.status = 401
    state.body = json.dumps({"error": {"message": "invalid API key sk-secret"}}).encode(
        "utf-8"
    )
    generator = OpenAICompatibleGenerator(
        base_url, model="gpt-test", api_key="sk-secret"
    )
    with pytest.raises(GenerationError) as excinfo:
        generator.generate([ChatMessage("user", "سلام")])
    message = str(excinfo.value)
    assert "HTTP 401" in message
    assert "invalid API key" in message
    assert "sk-secret" not in message
    assert "[REDACTED]" in message


def test_non_json_http_error_still_raises_generation_error(fake_api):
    state, base_url = fake_api
    state.status = 500
    state.body = b"<html>server exploded sk-secret</html>"
    generator = OpenAICompatibleGenerator(
        base_url, model="gpt-test", api_key="sk-secret"
    )
    with pytest.raises(GenerationError, match="HTTP 500") as excinfo:
        generator.generate([ChatMessage("user", "سلام")])
    assert "sk-secret" not in str(excinfo.value)


def test_timeout_raises_generation_error_without_secret(fake_api):
    state, base_url = fake_api
    state.delay = 0.5
    state.body = success_body()
    generator = OpenAICompatibleGenerator(
        base_url,
        model="gpt-test",
        api_key="sk-secret",
        timeout_seconds=0.05,
    )
    started = time.perf_counter()
    with pytest.raises(GenerationError, match="request failed") as excinfo:
        generator.generate([ChatMessage("user", "سلام")])
    assert time.perf_counter() - started < 1.0
    assert "sk-secret" not in str(excinfo.value)


@pytest.mark.parametrize(
    ("body", "message"),
    [
        (b"not json", "invalid JSON"),
        (b"[]", "unexpected response"),
        (json.dumps({"choices": []}).encode(), "no choices"),
        (
            json.dumps({"choices": [{"message": {"content": None}}]}).encode(),
            "no text",
        ),
        (
            json.dumps({"choices": [{"message": {"content": "   "}}]}).encode(),
            "no text",
        ),
    ],
)
def test_malformed_responses_raise_generation_error(fake_api, body, message):
    state, base_url = fake_api
    state.body = body
    generator = OpenAICompatibleGenerator(base_url, model="gpt-test")
    with pytest.raises(GenerationError, match=message):
        generator.generate([ChatMessage("user", "سلام")])


def test_input_validation():
    with pytest.raises(ValueError, match="base_url"):
        OpenAICompatibleGenerator("", model="m")
    with pytest.raises(ValueError, match="base_url"):
        OpenAICompatibleGenerator("ftp://example.com/v1", model="m")
    with pytest.raises(ValueError, match="model"):
        OpenAICompatibleGenerator("https://example.com/v1", model="  ")
    with pytest.raises(ValueError, match="timeout"):
        OpenAICompatibleGenerator(
            "https://example.com/v1", model="m", timeout_seconds=0
        )

    generator = OpenAICompatibleGenerator("https://example.com/v1", model="m")
    with pytest.raises(ValueError, match="messages"):
        generator.generate([])
    with pytest.raises(TypeError, match="ChatMessage"):
        generator.generate([{"role": "user", "content": "x"}])  # type: ignore[list-item]
    with pytest.raises(ValueError, match="role"):
        generator.generate([ChatMessage("tool", "x")])  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="content"):
        generator.generate([ChatMessage("user", "   ")])
    with pytest.raises(ValueError, match="max_tokens"):
        generator.generate([ChatMessage("user", "x")], max_tokens=0)
    with pytest.raises(ValueError, match="temperature"):
        generator.generate([ChatMessage("user", "x")], temperature=-0.1)


def test_create_cloud_generator_uses_settings(monkeypatch):
    enabled = SimpleNamespace(
        cloud_llm_enabled=True,
        cloud_llm_base_url="https://api.example.com/v1",
        cloud_llm_api_key="sk-env",
        cloud_llm_model="gpt-test",
        cloud_llm_timeout_seconds=12.5,
    )
    monkeypatch.setattr(generation, "settings", enabled)
    assert generation.cloud_generation_configured() is True
    generator = generation.create_cloud_generator()
    assert isinstance(generator, OpenAICompatibleGenerator)
    assert generator.model_id == "gpt-test"
    assert generator.endpoint == "https://api.example.com/v1/chat/completions"
    assert generator.timeout_seconds == 12.5

    disabled = SimpleNamespace(**{**enabled.__dict__, "cloud_llm_enabled": False})
    monkeypatch.setattr(generation, "settings", disabled)
    assert generation.cloud_generation_configured() is False
    assert generation.create_cloud_generator() is None

    unconfigured = SimpleNamespace(**{**enabled.__dict__, "cloud_llm_base_url": ""})
    monkeypatch.setattr(generation, "settings", unconfigured)
    assert generation.cloud_generation_configured() is False
    assert generation.create_cloud_generator() is None


def test_settings_reads_cloud_llm_environment(monkeypatch):
    monkeypatch.setenv("BEHYAAB_CLOUD_LLM_ENABLED", "false")
    monkeypatch.setenv("BEHYAAB_CLOUD_LLM_BASE_URL", "https://api.example.com/v1")
    monkeypatch.setenv("BEHYAAB_CLOUD_LLM_API_KEY", "sk-env")
    monkeypatch.setenv("BEHYAAB_CLOUD_LLM_MODEL", "env-model")
    monkeypatch.setenv("BEHYAAB_CLOUD_LLM_TIMEOUT_SECONDS", "7.5")
    loaded = Settings.from_env()
    assert loaded.cloud_llm_enabled is False
    assert loaded.cloud_llm_base_url == "https://api.example.com/v1"
    assert loaded.cloud_llm_api_key == "sk-env"
    assert loaded.cloud_llm_model == "env-model"
    assert loaded.cloud_llm_timeout_seconds == 7.5


def test_local_generator_uses_openai_protocol_with_local_provider(fake_api):
    state, base_url = fake_api
    state.body = success_body(model="local-model")
    generator = LocalGenerator(base_url, model="local-model", timeout_seconds=5)
    assert isinstance(generator, Generator)
    assert generator.provider == "local"
    assert generator.model_id == "local-model"
    result = generator.generate([ChatMessage("user", "سلام")])
    assert result.text == "پاسخ آزمایشی"
    request = state.requests[-1]
    assert request["path"] == "/v1/chat/completions"
    assert request["body"]["model"] == "local-model"


def test_create_local_generator_uses_settings(monkeypatch):
    enabled = SimpleNamespace(
        local_llm_enabled=True,
        local_llm_base_url="http://ollama.local:11434/v1",
        local_llm_api_key="",
        local_llm_model="qwen2.5:1.5b",
        local_llm_timeout_seconds=90.0,
    )
    monkeypatch.setattr(generation, "settings", enabled)
    assert generation.local_generation_configured() is True
    generator = generation.create_local_generator()
    assert isinstance(generator, LocalGenerator)
    assert generator.provider == "local"
    assert generator.model_id == "qwen2.5:1.5b"
    assert generator.endpoint == "http://ollama.local:11434/v1/chat/completions"
    assert generator.timeout_seconds == 90.0

    no_model = SimpleNamespace(**{**enabled.__dict__, "local_llm_model": ""})
    monkeypatch.setattr(generation, "settings", no_model)
    assert generation.local_generation_configured() is False
    assert generation.create_local_generator() is None

    disabled = SimpleNamespace(**{**enabled.__dict__, "local_llm_enabled": False})
    monkeypatch.setattr(generation, "settings", disabled)
    assert generation.local_generation_configured() is False
    assert generation.create_local_generator() is None


def test_settings_reads_local_llm_environment(monkeypatch):
    monkeypatch.setenv("BEHYAAB_LOCAL_LLM_ENABLED", "false")
    monkeypatch.setenv("BEHYAAB_LOCAL_LLM_BASE_URL", "http://127.0.0.1:8080/v1")
    monkeypatch.setenv("BEHYAAB_LOCAL_LLM_API_KEY", "dummy")
    monkeypatch.setenv("BEHYAAB_LOCAL_LLM_MODEL", "local-model")
    monkeypatch.setenv("BEHYAAB_LOCAL_LLM_TIMEOUT_SECONDS", "45.5")
    loaded = Settings.from_env()
    assert loaded.local_llm_enabled is False
    assert loaded.local_llm_base_url == "http://127.0.0.1:8080/v1"
    assert loaded.local_llm_api_key == "dummy"
    assert loaded.local_llm_model == "local-model"
    assert loaded.local_llm_timeout_seconds == 45.5


def test_stream_yields_sse_deltas(fake_api):
    state, base_url = fake_api
    state.content_type = "text/event-stream"
    sse = (
        'data: {"choices":[{"delta":{"content":"سلام"}}]}\n\n'
        'data: {"choices":[{"delta":{"content":" دنیا"}}]}\n\n'
        'data: {"choices":[{"delta":{}}]}\n\n'
        "data: [DONE]\n\n"
    )
    state.body = sse.encode()
    generator = OpenAICompatibleGenerator(
        base_url, model="gpt-test", api_key="sk-secret", timeout_seconds=5
    )
    chunks = list(
        generator.stream([ChatMessage("user", "سلام")], max_tokens=16, temperature=0.1)
    )
    assert chunks == ["سلام", " دنیا"]
    body = state.requests[-1]["body"]
    assert body["stream"] is True
    assert body["model"] == "gpt-test"
    assert body["max_tokens"] == 16


def test_stream_error_and_empty_stream_raise_sanitized_errors(fake_api):
    state, base_url = fake_api
    generator = OpenAICompatibleGenerator(
        base_url,
        model="gpt-test",
        api_key="sk-secret",
        timeout_seconds=5,
    )

    state.status = 500
    state.body = b'{"error":{"message":"stream failed sk-secret"}}'
    with pytest.raises(GenerationError, match="HTTP 500") as excinfo:
        list(generator.stream([ChatMessage("user", "سلام")]))
    assert "sk-secret" not in str(excinfo.value)

    state.status = 200
    state.body = b"data: [DONE]\n\n"
    with pytest.raises(GenerationError, match="returned no text"):
        list(generator.stream([ChatMessage("user", "سلام")]))

    state.body = b'data: {"error":{"message":"bad sk-secret"}}\n\n'
    with pytest.raises(GenerationError, match="stream error") as excinfo:
        list(generator.stream([ChatMessage("user", "سلام")]))
    assert "sk-secret" not in str(excinfo.value)


def test_stream_requests_and_parses_usage(fake_api):
    state, base_url = fake_api
    state.content_type = "text/event-stream"
    sse = (
        'data: {"model":"gpt-stream","choices":[{"delta":{"content":"سلام"},'
        '"finish_reason":null}]}\n\n'
        'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\n'
        'data: {"choices":[],"usage":{"prompt_tokens":12,"completion_tokens":4,'
        '"total_tokens":16}}\n\n'
        "data: [DONE]\n\n"
    )
    state.body = sse.encode()
    generator = OpenAICompatibleGenerator(
        base_url, model="gpt-test", api_key="sk-secret", timeout_seconds=5
    )
    chunks = list(generator.stream_chunks([ChatMessage("user", "سلام")]))
    assert [chunk.delta for chunk in chunks if chunk.delta] == ["سلام"]
    result = chunks[-1].result
    assert result is not None
    assert result.text == "سلام"
    assert result.model == "gpt-stream"
    assert (result.prompt_tokens, result.completion_tokens, result.total_tokens) == (
        12,
        4,
        16,
    )
    assert result.finish_reason == "stop"
    body = state.requests[-1]["body"]
    assert body["stream_options"] == {"include_usage": True}


def test_local_generator_inherits_stream(fake_api):
    state, base_url = fake_api
    state.body = (
        'data: {"choices":[{"delta":{"content":"متن"}}]}\n\ndata: [DONE]\n\n'
    ).encode()
    generator = LocalGenerator(base_url, model="local-model")
    assert list(generator.stream([ChatMessage("user", "سلام")])) == ["متن"]

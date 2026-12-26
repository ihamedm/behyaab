"""Tests for the generation fallback chain (P5.3)."""

from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest

from behyaab import fallback as fallback_module
from behyaab import generation
from behyaab.fallback import (
    FallbackGenerator,
    FallbackOutcome,
    create_fallback_generator,
)
from behyaab.generation import (
    ChatMessage,
    GenerationError,
    GenerationResult,
    StreamChunk,
)


class FakeProvider:
    def __init__(self, name: str, *, result=None, error: Exception | None = None):
        self.provider = name
        self.model_id = f"fake/{name}"
        self.result = result
        self.error = error
        self.calls: list[tuple[list[ChatMessage], int | None, float]] = []

    def generate(self, messages, *, max_tokens=None, temperature=0.0):
        self.calls.append((list(messages), max_tokens, temperature))
        if self.error is not None:
            raise self.error
        assert self.result is not None
        return self.result


def make_result(provider: str) -> GenerationResult:
    return GenerationResult(
        text=f"پاسخ از {provider}",
        model=f"model-{provider}",
        prompt_tokens=10,
        completion_tokens=5,
        total_tokens=15,
        finish_reason="stop",
    )


def test_chain_uses_cloud_first_and_skips_local():
    cloud = FakeProvider("cloud", result=make_result("cloud"))
    local = FakeProvider("local", result=make_result("local"))
    chain = FallbackGenerator(cloud=cloud, local=local)
    assert [name for name, _ in chain.providers] == ["cloud", "local"]

    messages = [ChatMessage("user", "سلام")]
    outcome = chain.generate(messages, max_tokens=32, temperature=0.1)
    assert outcome == FallbackOutcome(
        result=make_result("cloud"),
        provider="cloud",
        attempts=("cloud",),
        errors=(),
    )
    assert outcome.results_only is False
    assert len(cloud.calls) == 1
    assert cloud.calls[0][1:] == (32, 0.1)
    assert local.calls == []


def test_cloud_timeout_falls_back_to_local(caplog):
    cloud = FakeProvider(
        "cloud",
        error=GenerationError("cloud generation request failed: timed out"),
    )
    local = FakeProvider("local", result=make_result("local"))
    chain = FallbackGenerator(cloud=cloud, local=local)

    with caplog.at_level(logging.WARNING, logger="behyaab.generation"):
        outcome = chain.generate([ChatMessage("user", "سلام")])

    assert outcome.provider == "local"
    assert outcome.result == make_result("local")
    assert outcome.attempts == ("cloud", "local")
    assert outcome.errors == ("cloud: cloud generation request failed: timed out",)
    assert outcome.results_only is False
    assert len(cloud.calls) == 1
    assert len(local.calls) == 1
    assert "cloud" in caplog.text
    assert "timed out" in caplog.text


def test_cloud_outage_falls_back_to_local():
    cloud = FakeProvider(
        "cloud",
        error=GenerationError("cloud generation HTTP 503: service unavailable"),
    )
    local = FakeProvider("local", result=make_result("local"))
    outcome = FallbackGenerator(cloud=cloud, local=local).generate(
        [ChatMessage("user", "سلام")]
    )
    assert outcome.provider == "local"
    assert outcome.attempts == ("cloud", "local")
    assert outcome.errors == ("cloud: cloud generation HTTP 503: service unavailable",)


def test_timeout_and_outage_on_both_providers_returns_results_only():
    cloud = FakeProvider("cloud", error=TimeoutError("timed out"))
    local = FakeProvider("local", error=GenerationError("connection refused"))
    chain = FallbackGenerator(cloud=cloud, local=local)
    outcome = chain.generate([ChatMessage("user", "سلام")])

    assert outcome.provider == "results-only"
    assert outcome.result is None
    assert outcome.results_only is True
    assert outcome.attempts == ("cloud", "local")
    assert outcome.errors == ("cloud: timed out", "local: connection refused")
    assert len(cloud.calls) == 1
    assert len(local.calls) == 1


def test_missing_providers_fall_through_to_results_only():
    local = FakeProvider("local", result=make_result("local"))
    no_cloud = FallbackGenerator(cloud=None, local=local)
    outcome = no_cloud.generate([ChatMessage("user", "سلام")])
    assert outcome.provider == "local"
    assert outcome.attempts == ("local",)

    empty = FallbackGenerator()
    assert empty.providers == ()
    outcome = empty.generate([ChatMessage("user", "سلام")])
    assert outcome == FallbackOutcome(
        result=None, provider="results-only", attempts=(), errors=()
    )


def test_create_fallback_generator_uses_settings_factories(monkeypatch):
    disabled = SimpleNamespace(
        cloud_llm_enabled=False,
        cloud_llm_base_url="",
        cloud_llm_api_key="",
        cloud_llm_model="",
        cloud_llm_timeout_seconds=30.0,
        local_llm_enabled=False,
        local_llm_base_url="",
        local_llm_api_key="",
        local_llm_model="",
        local_llm_timeout_seconds=120.0,
    )
    monkeypatch.setattr(generation, "settings", disabled)
    chain = create_fallback_generator()
    assert chain.providers == ()

    cloud = FakeProvider("cloud", result=make_result("cloud"))
    local = FakeProvider("local", result=make_result("local"))
    injected = create_fallback_generator(cloud=cloud, local=local)
    assert injected.cloud is cloud
    assert injected.local is local
    assert [name for name, _ in injected.providers] == ["cloud", "local"]


def test_programming_errors_are_not_swallowed():
    cloud = FakeProvider("cloud", error=ValueError("bad messages"))
    local = FakeProvider("local", result=make_result("local"))
    chain = FallbackGenerator(cloud=cloud, local=local)
    with pytest.raises(ValueError, match="bad messages"):
        chain.generate([ChatMessage("user", "سلام")])
    assert local.calls == []


def test_factory_imports_are_patchable(monkeypatch):
    cloud = FakeProvider("cloud", result=make_result("cloud"))
    local = FakeProvider("local", result=make_result("local"))
    monkeypatch.setattr(fallback_module, "create_cloud_generator", lambda: cloud)
    monkeypatch.setattr(fallback_module, "create_local_generator", lambda: local)
    chain = create_fallback_generator()
    assert chain.cloud is cloud
    assert chain.local is local


class FakeStreamProvider(FakeProvider):
    def __init__(
        self,
        name: str,
        *,
        chunks=(),
        error: Exception | None = None,
        error_after: int | None = None,
    ):
        super().__init__(name, result=make_result(name))
        self.chunks = list(chunks)
        self.stream_error = error
        self.error_after = error_after
        self.stream_calls = 0

    def stream(self, messages, *, max_tokens=None, temperature=0.0):
        self.stream_calls += 1
        self.calls.append((list(messages), max_tokens, temperature))
        for index, chunk in enumerate(self.chunks):
            if self.stream_error is not None and self.error_after == index:
                raise self.stream_error
            yield chunk
        if self.stream_error is not None and self.error_after is None:
            raise self.stream_error


def test_stream_yields_cloud_deltas_and_final_outcome():
    cloud = FakeStreamProvider("cloud", chunks=["سلام", " دنیا"])
    local = FakeStreamProvider("local", chunks=["local"])
    chain = FallbackGenerator(cloud=cloud, local=local)
    updates = list(chain.stream([ChatMessage("user", "سلام")], max_tokens=16))
    assert [update.delta for update in updates if update.outcome is None] == [
        "سلام",
        " دنیا",
    ]
    outcome = updates[-1].outcome
    assert outcome is not None
    assert outcome.provider == "cloud"
    assert outcome.result is not None
    assert outcome.result.text == "سلام دنیا"
    assert outcome.attempts == ("cloud",)
    assert cloud.stream_calls == 1
    assert local.stream_calls == 0


def test_stream_falls_back_when_cloud_fails_before_any_delta():
    cloud = FakeStreamProvider("cloud", chunks=[], error=GenerationError("timed out"))
    local = FakeStreamProvider("local", chunks=["پاسخ ", "محلی"])
    updates = list(
        FallbackGenerator(cloud=cloud, local=local).stream(
            [ChatMessage("user", "سلام")]
        )
    )
    assert [update.delta for update in updates if update.outcome is None] == [
        "پاسخ ",
        "محلی",
    ]
    outcome = updates[-1].outcome
    assert outcome is not None
    assert outcome.provider == "local"
    assert outcome.attempts == ("cloud", "local")
    assert outcome.errors == ("cloud: timed out",)
    assert outcome.result is not None
    assert outcome.result.text == "پاسخ محلی"


def test_stream_all_providers_failing_returns_results_only():
    cloud = FakeStreamProvider("cloud", chunks=[], error=TimeoutError("timeout"))
    local = FakeStreamProvider("local", chunks=[], error=OSError("outage"))
    updates = list(
        FallbackGenerator(cloud=cloud, local=local).stream(
            [ChatMessage("user", "سلام")]
        )
    )
    assert [update.delta for update in updates if update.outcome is None] == []
    outcome = updates[-1].outcome
    assert outcome is not None
    assert outcome.provider == "results-only"
    assert outcome.results_only is True
    assert outcome.attempts == ("cloud", "local")


def test_stream_uses_generate_for_non_streaming_providers():
    cloud = FakeProvider("cloud", error=GenerationError("outage"))
    local = FakeProvider("local", result=make_result("local"))
    updates = list(
        FallbackGenerator(cloud=cloud, local=local).stream(
            [ChatMessage("user", "سلام")]
        )
    )
    assert [update.delta for update in updates if update.outcome is None] == [
        "پاسخ از local"
    ]
    outcome = updates[-1].outcome
    assert outcome is not None
    assert outcome.provider == "local"
    assert outcome.attempts == ("cloud", "local")


def test_stream_uses_provider_usage_from_stream_chunks():
    class ChunkProvider(FakeStreamProvider):
        def stream_chunks(self, messages, *, max_tokens=None, temperature=0.0):
            self.calls.append((list(messages), max_tokens, temperature))
            yield StreamChunk(delta="سلام")
            yield StreamChunk(delta=" دنیا")
            yield StreamChunk(
                result=GenerationResult(
                    text="سلام دنیا",
                    model="fake/cloud",
                    prompt_tokens=11,
                    completion_tokens=7,
                    total_tokens=18,
                )
            )

    cloud = ChunkProvider("cloud")
    updates = list(FallbackGenerator(cloud=cloud).stream([ChatMessage("user", "x")]))
    assert [u.delta for u in updates if u.outcome is None] == ["سلام", " دنیا"]
    outcome = updates[-1].outcome
    assert outcome is not None
    assert outcome.provider == "cloud"
    assert outcome.result is not None
    assert outcome.result.text == "سلام دنیا"
    assert (
        outcome.result.prompt_tokens,
        outcome.result.completion_tokens,
        outcome.result.total_tokens,
    ) == (11, 7, 18)
    assert cloud.stream_calls == 0


def test_stream_error_after_delta_stops_with_results_only():
    cloud = FakeStreamProvider(
        "cloud",
        chunks=["نیمه"],
        error=GenerationError("connection reset"),
    )
    local = FakeStreamProvider("local", chunks=["local"])
    updates = list(
        FallbackGenerator(cloud=cloud, local=local).stream(
            [ChatMessage("user", "سلام")]
        )
    )
    assert [update.delta for update in updates if update.outcome is None] == ["نیمه"]
    outcome = updates[-1].outcome
    assert outcome is not None
    assert outcome.provider == "results-only"
    assert outcome.results_only is True
    assert local.stream_calls == 0

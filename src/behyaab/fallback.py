"""Generation fallback chain: cloud -> local -> results-only (P5.3)."""

from __future__ import annotations

import logging
from collections.abc import Iterator, Sequence
from dataclasses import dataclass

from behyaab.generation import (
    ChatMessage,
    GenerationError,
    GenerationResult,
    Generator,
    create_cloud_generator,
    create_local_generator,
)

logger = logging.getLogger("behyaab.generation")


@dataclass(frozen=True)
class StreamUpdate:
    """One streamed delta or the final outcome of the fallback chain."""

    delta: str = ""
    outcome: FallbackOutcome | None = None


@dataclass(frozen=True)
class FallbackOutcome:
    """Result of trying the generation chain.

    ``result is None`` (``provider == "results-only"``) means every configured
    provider failed or none was available; callers should show search results
    without a generated answer.
    """

    result: GenerationResult | None
    provider: str
    attempts: tuple[str, ...] = ()
    errors: tuple[str, ...] = ()

    @property
    def results_only(self) -> bool:
        return self.result is None


class FallbackGenerator:
    """Try configured providers in fallback order, then results-only."""

    def __init__(
        self,
        cloud: Generator | None = None,
        local: Generator | None = None,
        order: Sequence[str] = ("cloud", "local"),
    ) -> None:
        if len(order) != 2 or set(order) != {"cloud", "local"}:
            raise ValueError("order must be a permutation of ('cloud', 'local')")
        self.cloud = cloud
        self.local = local
        self.order = tuple(order)

    @property
    def providers(self) -> tuple[tuple[str, Generator], ...]:
        by_name = {"cloud": self.cloud, "local": self.local}
        return tuple(
            (name, provider)
            for name in self.order
            if (provider := by_name[name]) is not None
        )

    def generate(
        self,
        messages: Sequence[ChatMessage],
        *,
        max_tokens: int | None = None,
        temperature: float = 0.0,
    ) -> FallbackOutcome:
        attempted: list[str] = []
        errors: list[str] = []
        for name, provider in self.providers:
            attempted.append(name)
            try:
                result = provider.generate(
                    messages,
                    max_tokens=max_tokens,
                    temperature=temperature,
                )
            except (GenerationError, OSError) as exc:
                message = str(exc).strip() or type(exc).__name__
                errors.append(f"{name}: {message}")
                logger.warning("generation provider %s failed: %s", name, message)
                continue
            return FallbackOutcome(
                result=result,
                provider=name,
                attempts=tuple(attempted),
                errors=tuple(errors),
            )
        if attempted:
            logger.warning("all generation providers failed; using results-only")
        else:
            logger.info("no generation provider configured; using results-only")
        return FallbackOutcome(
            result=None,
            provider="results-only",
            attempts=tuple(attempted),
            errors=tuple(errors),
        )

    def stream(
        self,
        messages: Sequence[ChatMessage],
        *,
        max_tokens: int | None = None,
        temperature: float = 0.0,
    ) -> Iterator[StreamUpdate]:
        """Yield deltas from the first working provider, or a results-only outcome."""
        attempted: list[str] = []
        errors: list[str] = []
        for name, provider in self.providers:
            attempted.append(name)
            chunks: list[str] = []
            emitted = False
            try:
                stream_chunks_fn = getattr(provider, "stream_chunks", None)
                stream_fn = getattr(provider, "stream", None)
                if callable(stream_chunks_fn):
                    result: GenerationResult | None = None
                    for chunk in stream_chunks_fn(
                        messages,
                        max_tokens=max_tokens,
                        temperature=temperature,
                    ):
                        if chunk.delta:
                            chunks.append(chunk.delta)
                            emitted = True
                            yield StreamUpdate(delta=chunk.delta)
                        if chunk.result is not None:
                            result = chunk.result
                    if result is None or not result.text.strip():
                        raise GenerationError("generation stream returned no text")
                elif callable(stream_fn):
                    for delta in stream_fn(
                        messages,
                        max_tokens=max_tokens,
                        temperature=temperature,
                    ):
                        if delta:
                            chunks.append(delta)
                            emitted = True
                            yield StreamUpdate(delta=delta)
                    text = "".join(chunks).strip()
                    if not text:
                        raise GenerationError("generation stream returned no text")
                    result = GenerationResult(text=text, model=provider.model_id)
                else:
                    result = provider.generate(
                        messages,
                        max_tokens=max_tokens,
                        temperature=temperature,
                    )
                    emitted = True
                    yield StreamUpdate(delta=result.text)
            except (GenerationError, OSError) as exc:
                message = str(exc).strip() or type(exc).__name__
                errors.append(f"{name}: {message}")
                logger.warning("generation provider %s failed: %s", name, message)
                if emitted:
                    yield StreamUpdate(
                        outcome=FallbackOutcome(
                            result=None,
                            provider="results-only",
                            attempts=tuple(attempted),
                            errors=tuple(errors),
                        )
                    )
                    return
                continue
            yield StreamUpdate(
                outcome=FallbackOutcome(
                    result=result,
                    provider=name,
                    attempts=tuple(attempted),
                    errors=tuple(errors),
                )
            )
            return
        if attempted:
            logger.warning("all generation providers failed; using results-only")
        else:
            logger.info("no generation provider configured; using results-only")
        yield StreamUpdate(
            outcome=FallbackOutcome(
                result=None,
                provider="results-only",
                attempts=tuple(attempted),
                errors=tuple(errors),
            )
        )


def create_fallback_generator(
    cloud: Generator | None = None,
    local: Generator | None = None,
) -> FallbackGenerator:
    """Build the chain from explicit providers or the configured settings."""
    return FallbackGenerator(
        cloud=cloud if cloud is not None else create_cloud_generator(),
        local=local if local is not None else create_local_generator(),
    )

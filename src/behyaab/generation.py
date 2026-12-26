"""Generation interface and OpenAI-compatible cloud provider.

Generation is optional and separate from retrieval: search works without any
generation provider. The cloud adapter speaks the OpenAI-compatible
``/chat/completions`` protocol over HTTP(S) using only the standard library.
API keys are never logged or included in error messages.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from typing import Literal, Protocol, runtime_checkable

from behyaab.config import settings

Role = Literal["system", "user", "assistant"]
_ALLOWED_ROLES = ("system", "user", "assistant")


@dataclass(frozen=True)
class ChatMessage:
    """One message in a chat-completion request."""

    role: Role
    content: str

    def as_dict(self) -> dict[str, str]:
        return {"role": self.role, "content": self.content}


@dataclass(frozen=True)
class GenerationResult:
    """Text returned by a generation provider plus optional token usage."""

    text: str
    model: str
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None
    finish_reason: str | None = None


@dataclass(frozen=True)
class StreamChunk:
    """One streamed text delta, or the final result carrying token usage."""

    delta: str = ""
    result: GenerationResult | None = None


class GenerationError(RuntimeError):
    """Generation failed because of network, timeout, HTTP or response errors."""


@runtime_checkable
class Generator(Protocol):
    """Common interface for text generation providers."""

    provider: str
    model_id: str

    def generate(
        self,
        messages: Sequence[ChatMessage],
        *,
        max_tokens: int | None = None,
        temperature: float = 0.0,
    ) -> GenerationResult:
        """Generate one assistant reply for the given conversation."""
        ...

    def stream(
        self,
        messages: Sequence[ChatMessage],
        *,
        max_tokens: int | None = None,
        temperature: float = 0.0,
    ) -> Iterator[str]:
        """Yield text deltas for one assistant reply."""
        ...


def _sanitize(text: str, secret: str) -> str:
    if secret:
        text = text.replace(secret, "[REDACTED]")
    return " ".join(text.split())[:300]


def _validate_messages(messages: Sequence[ChatMessage]) -> list[dict[str, str]]:
    if not messages:
        raise ValueError("messages must not be empty")
    payload: list[dict[str, str]] = []
    for message in messages:
        if not isinstance(message, ChatMessage):
            raise TypeError("messages must contain ChatMessage objects")
        if message.role not in _ALLOWED_ROLES:
            raise ValueError(f"unsupported message role: {message.role}")
        if not isinstance(message.content, str) or not message.content.strip():
            raise ValueError("message content must be a non-empty string")
        payload.append(message.as_dict())
    return payload


def _int_or_none(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


def _parse_response(data: object, fallback_model: str) -> GenerationResult:
    if not isinstance(data, dict):
        raise GenerationError("cloud generation returned an unexpected response")
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices:
        raise GenerationError("cloud generation response has no choices")
    first = choices[0]
    if not isinstance(first, dict):
        raise GenerationError("cloud generation response choice is invalid")
    message = first.get("message")
    if not isinstance(message, dict):
        raise GenerationError("cloud generation response message is missing")
    content = message.get("content")
    if not isinstance(content, str) or not content.strip():
        raise GenerationError("cloud generation response has no text")
    usage = data.get("usage")
    if not isinstance(usage, dict):
        usage = {}
    model = data.get("model")
    if not isinstance(model, str) or not model.strip():
        model = fallback_model
    finish_reason = first.get("finish_reason")
    if not isinstance(finish_reason, str):
        finish_reason = None
    return GenerationResult(
        text=content.strip(),
        model=model,
        prompt_tokens=_int_or_none(usage.get("prompt_tokens")),
        completion_tokens=_int_or_none(usage.get("completion_tokens")),
        total_tokens=_int_or_none(usage.get("total_tokens")),
        finish_reason=finish_reason,
    )


class OpenAICompatibleGenerator:
    """Cloud generation through an OpenAI-compatible chat-completions API."""

    provider = "openai-compatible"

    def __init__(
        self,
        base_url: str,
        model: str,
        api_key: str = "",
        timeout_seconds: float = 30.0,
    ) -> None:
        cleaned_url = (base_url or "").strip().rstrip("/")
        parsed = urllib.parse.urlparse(cleaned_url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ValueError("base_url must be an http(s) URL")
        cleaned_model = (model or "").strip()
        if not cleaned_model:
            raise ValueError("model must not be blank")
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        self.base_url = cleaned_url
        self.model_id = cleaned_model
        self.timeout_seconds = float(timeout_seconds)
        self._api_key = (api_key or "").strip()

    @property
    def endpoint(self) -> str:
        if self.base_url.endswith("/chat/completions"):
            return self.base_url
        return f"{self.base_url}/chat/completions"

    def _build_request(self, payload: dict[str, object]) -> urllib.request.Request:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "behyaab/0.2",
        }
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        return urllib.request.Request(
            self.endpoint,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers=headers,
            method="POST",
        )

    def _prepare_payload(
        self,
        messages: Sequence[ChatMessage],
        max_tokens: int | None,
        temperature: float,
    ) -> dict[str, object]:
        if max_tokens is not None and max_tokens < 1:
            raise ValueError("max_tokens must be positive")
        if temperature < 0:
            raise ValueError("temperature must be non-negative")
        payload: dict[str, object] = {
            "model": self.model_id,
            "messages": _validate_messages(messages),
            "temperature": temperature,
        }
        if max_tokens is not None:
            payload["max_tokens"] = int(max_tokens)
        return payload

    def _http_error(self, exc: urllib.error.HTTPError) -> GenerationError:
        detail = ""
        try:
            body = exc.read(4096).decode("utf-8", errors="replace")
            try:
                parsed = json.loads(body)
                error = parsed.get("error") if isinstance(parsed, dict) else None
                if isinstance(error, dict) and isinstance(error.get("message"), str):
                    detail = error["message"]
                elif isinstance(error, str):
                    detail = error
                else:
                    detail = body
            except json.JSONDecodeError:
                detail = body
        except OSError:
            detail = ""
        suffix = f": {_sanitize(detail, self._api_key)}" if detail else ""
        return GenerationError(f"cloud generation HTTP {exc.code}{suffix}")

    def _request_failed(self, exc: Exception) -> GenerationError:
        reason = getattr(exc, "reason", None) or type(exc).__name__
        return GenerationError(
            f"cloud generation request failed: {_sanitize(str(reason), self._api_key)}"
        )

    def generate(
        self,
        messages: Sequence[ChatMessage],
        *,
        max_tokens: int | None = None,
        temperature: float = 0.0,
    ) -> GenerationResult:
        payload = self._prepare_payload(messages, max_tokens, temperature)
        request = self._build_request(payload)
        try:
            with urllib.request.urlopen(
                request, timeout=self.timeout_seconds
            ) as response:
                raw = response.read()
        except urllib.error.HTTPError as exc:
            raise self._http_error(exc) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise self._request_failed(exc) from exc
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise GenerationError("cloud generation returned invalid JSON") from exc
        return _parse_response(data, self.model_id)

    def stream_chunks(
        self,
        messages: Sequence[ChatMessage],
        *,
        max_tokens: int | None = None,
        temperature: float = 0.0,
    ) -> Iterator[StreamChunk]:
        """Yield deltas and a final StreamChunk carrying model/usage metadata."""
        payload = self._prepare_payload(messages, max_tokens, temperature)
        payload["stream"] = True
        payload["stream_options"] = {"include_usage": True}
        request = self._build_request(payload)
        chunks: list[str] = []
        usage: dict[str, object] = {}
        model = self.model_id
        finish_reason: str | None = None
        try:
            with urllib.request.urlopen(
                request, timeout=self.timeout_seconds
            ) as response:
                for raw_line in response:
                    line = raw_line.decode("utf-8", errors="replace").strip()
                    if not line or line.startswith(":") or not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    try:
                        parsed = json.loads(data)
                    except json.JSONDecodeError as exc:
                        raise GenerationError(
                            "cloud generation returned invalid JSON"
                        ) from exc
                    if not isinstance(parsed, dict):
                        continue
                    if "error" in parsed:
                        error = parsed.get("error")
                        detail = (
                            error.get("message") if isinstance(error, dict) else error
                        )
                        raise GenerationError(
                            "cloud generation stream error: "
                            f"{_sanitize(str(detail), self._api_key)}"
                        )
                    if isinstance(parsed.get("model"), str) and parsed["model"].strip():
                        model = parsed["model"]
                    chunk_usage = parsed.get("usage")
                    if isinstance(chunk_usage, dict):
                        usage = chunk_usage
                    choices = parsed.get("choices")
                    if not isinstance(choices, list) or not choices:
                        continue
                    first = choices[0] if isinstance(choices[0], dict) else {}
                    if isinstance(first.get("finish_reason"), str):
                        finish_reason = first["finish_reason"]
                    delta = first.get("delta")
                    if not isinstance(delta, dict):
                        continue
                    content = delta.get("content")
                    if isinstance(content, str) and content:
                        chunks.append(content)
                        yield StreamChunk(delta=content)
        except urllib.error.HTTPError as exc:
            raise self._http_error(exc) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise self._request_failed(exc) from exc
        if not chunks:
            raise GenerationError("cloud generation stream returned no text")
        yield StreamChunk(
            result=GenerationResult(
                text="".join(chunks).strip(),
                model=model,
                prompt_tokens=_int_or_none(usage.get("prompt_tokens")),
                completion_tokens=_int_or_none(usage.get("completion_tokens")),
                total_tokens=_int_or_none(usage.get("total_tokens")),
                finish_reason=finish_reason,
            )
        )

    def stream(
        self,
        messages: Sequence[ChatMessage],
        *,
        max_tokens: int | None = None,
        temperature: float = 0.0,
    ) -> Iterator[str]:
        for chunk in self.stream_chunks(
            messages,
            max_tokens=max_tokens,
            temperature=temperature,
        ):
            if chunk.delta:
                yield chunk.delta


def cloud_generation_configured() -> bool:
    """Return True when cloud generation is enabled and fully configured."""
    return bool(
        settings.cloud_llm_enabled
        and settings.cloud_llm_base_url.strip()
        and settings.cloud_llm_model.strip()
    )


def create_cloud_generator() -> OpenAICompatibleGenerator | None:
    """Create the configured cloud generator, or None when unavailable/disabled."""
    if not cloud_generation_configured():
        return None
    return OpenAICompatibleGenerator(
        base_url=settings.cloud_llm_base_url,
        model=settings.cloud_llm_model,
        api_key=settings.cloud_llm_api_key,
        timeout_seconds=settings.cloud_llm_timeout_seconds,
    )


class LocalGenerator(OpenAICompatibleGenerator):
    """Local model adapter for OpenAI-compatible servers (Ollama, llama.cpp).

    Both Ollama (``http://localhost:11434/v1``) and llama.cpp's server
    (``http://localhost:8080/v1``) expose the OpenAI chat-completions protocol,
    so the local adapter reuses the same request/response handling while
    identifying itself as the ``local`` provider.
    """

    provider = "local"


def local_generation_configured() -> bool:
    """Return True when local generation is enabled and configured."""
    return bool(
        settings.local_llm_enabled
        and settings.local_llm_base_url.strip()
        and settings.local_llm_model.strip()
    )


def create_local_generator() -> LocalGenerator | None:
    """Create the configured local generator, or None when unavailable/disabled."""
    if not local_generation_configured():
        return None
    return LocalGenerator(
        base_url=settings.local_llm_base_url,
        model=settings.local_llm_model,
        api_key=settings.local_llm_api_key,
        timeout_seconds=settings.local_llm_timeout_seconds,
    )

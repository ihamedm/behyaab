"""Deterministic character-budget chunking for normalized text."""

from __future__ import annotations

from behyaab.normalize import normalize_persian

DEFAULT_MAX_CHARS = 600
DEFAULT_OVERLAP_CHARS = 100


def chunk_text(
    text: str,
    max_chars: int = DEFAULT_MAX_CHARS,
    overlap_chars: int = DEFAULT_OVERLAP_CHARS,
) -> list[str]:
    """Split normalized text into chunks no longer than ``max_chars``.

    Chunks break on word boundaries and carry a short trailing overlap so a
    phrase split across a boundary still appears together in one chunk.
    """
    if max_chars <= 0:
        raise ValueError("max_chars must be positive")
    if not 0 <= overlap_chars < max_chars:
        raise ValueError("overlap_chars must be between 0 and max_chars - 1")

    normalized = normalize_persian(text)
    if not normalized:
        return []
    if len(normalized) <= max_chars:
        return [normalized]

    chunks: list[str] = []
    current: list[str] = []
    current_len = 0

    def flush() -> None:
        nonlocal current, current_len
        if current:
            chunks.append(" ".join(current))
            current = []
            current_len = 0

    for word in normalized.split():
        if len(word) > max_chars:
            flush()
            chunks.extend(
                word[start : start + max_chars]
                for start in range(0, len(word), max_chars)
            )
            continue

        added = len(word) + (1 if current else 0)
        if current and current_len + added > max_chars:
            previous = current
            flush()
            overlap: list[str] = []
            overlap_len = 0
            for tail_word in reversed(previous):
                tail_added = len(tail_word) + (1 if overlap else 0)
                if overlap_len + tail_added > overlap_chars:
                    break
                overlap.insert(0, tail_word)
                overlap_len += tail_added
            current = overlap
            current_len = overlap_len
            added = len(word) + (1 if current else 0)
        current.append(word)
        current_len += added

    flush()
    return chunks

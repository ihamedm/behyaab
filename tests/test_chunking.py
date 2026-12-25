"""Unit tests for chunking."""

import pytest

from behyaab.chunking import chunk_text
from behyaab.normalize import normalize_persian


def test_chunk_text_empty_returns_no_chunks():
    assert chunk_text("") == []
    assert chunk_text("   \n\t ") == []


def test_chunk_text_normalizes_short_text():
    raw = "رگولاتور  ولتاژ ۵ ولت"
    assert chunk_text(raw, max_chars=100, overlap_chars=10) == [normalize_persian(raw)]


def test_chunk_text_splits_words_with_overlap_and_limit():
    text = "aaaa bbbb cccc dddd eeee ffff"
    assert chunk_text(text, max_chars=20, overlap_chars=9) == [
        "aaaa bbbb cccc dddd",
        "cccc dddd eeee ffff",
    ]


def test_chunk_text_splits_word_longer_than_limit():
    chunks = chunk_text("short " + "x" * 25 + " tail", max_chars=10, overlap_chars=2)
    assert all(len(chunk) <= 10 for chunk in chunks)
    assert "short" in chunks[0]
    assert "tail" in chunks[-1]
    assert "".join(c for c in chunks if set(c) == {"x"}) == "x" * 25


def test_chunk_text_rejects_invalid_limits():
    with pytest.raises(ValueError):
        chunk_text("text", max_chars=0)
    with pytest.raises(ValueError):
        chunk_text("text", max_chars=10, overlap_chars=10)
    with pytest.raises(ValueError):
        chunk_text("text", max_chars=10, overlap_chars=-1)

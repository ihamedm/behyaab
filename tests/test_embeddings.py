"""Tests for the embedding interface (no model download required)."""

import math
from types import SimpleNamespace
from typing import ClassVar

import pytest

from behyaab import embeddings
from behyaab.embeddings import Embedder, FastEmbedder, create_embedder

MODEL_NAME = "fake/model"
DIMENSIONS = 3


class FakeTextEmbedding:
    instances: ClassVar[list["FakeTextEmbedding"]] = []
    supported: ClassVar[list[dict]] = [
        {"model": MODEL_NAME, "dim": DIMENSIONS},
    ]

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.passage_inputs: list[list[str]] = []
        self.query_inputs: list[str] = []
        FakeTextEmbedding.instances.append(self)

    @staticmethod
    def list_supported_models():
        return FakeTextEmbedding.supported

    def passage_embed(self, texts):
        self.passage_inputs.append(list(texts))
        for text in texts:
            length = float(len(text) or 1)
            yield [length, 2.0, 0.0]

    def query_embed(self, queries):
        for query in queries:
            self.query_inputs.append(query)
            yield [3.0, 4.0, 0.0]


@pytest.fixture()
def fake_fastembed(monkeypatch):
    FakeTextEmbedding.instances = []
    monkeypatch.setattr("fastembed.TextEmbedding", FakeTextEmbedding)
    return FakeTextEmbedding


def test_protocol_is_implemented(fake_fastembed):
    embedder = FastEmbedder(MODEL_NAME)
    assert isinstance(embedder, Embedder)
    assert embedder.model_id == MODEL_NAME
    assert embedder.dimensions == DIMENSIONS


def test_embed_documents_normalizes_and_keeps_order(fake_fastembed):
    embedder = FastEmbedder(MODEL_NAME, cache_dir="/tmp/cache", threads=2)
    vectors = embedder.embed_documents(["سلام", "دنیای من"])
    assert len(vectors) == 2
    for vector in vectors:
        assert len(vector) == DIMENSIONS
        assert math.isclose(sum(value * value for value in vector), 1.0)
    # Distinct lengths -> distinct vectors; order preserved.
    assert vectors[0] != vectors[1]
    fake = fake_fastembed.instances[-1]
    assert fake.kwargs["cache_dir"] == "/tmp/cache"
    assert fake.kwargs["threads"] == 2
    assert fake.passage_inputs == [["سلام", "دنیای من"]]


def test_embed_documents_empty_list(fake_fastembed):
    assert FastEmbedder(MODEL_NAME).embed_documents([]) == []


def test_embed_documents_rejects_non_strings(fake_fastembed):
    with pytest.raises(TypeError):
        FastEmbedder(MODEL_NAME).embed_documents(["ok", 123])  # type: ignore[list-item]


def test_embed_query_normalizes_and_uses_query_embedding(fake_fastembed):
    embedder = FastEmbedder(MODEL_NAME)
    vector = embedder.embed_query("رگولاتور")
    assert vector == pytest.approx([0.6, 0.8, 0.0])
    assert fake_fastembed.instances[-1].query_inputs == ["رگولاتور"]


def test_embed_query_rejects_empty_text(fake_fastembed):
    embedder = FastEmbedder(MODEL_NAME)
    with pytest.raises(ValueError):
        embedder.embed_query("   ")
    with pytest.raises(ValueError):
        embedder.embed_query("")


def test_unknown_model_raises_without_fallback(fake_fastembed):
    with pytest.raises(ValueError, match="unsupported embedding model"):
        FastEmbedder("unknown/model")
    assert fake_fastembed.instances == []


def test_create_embedder_uses_settings_model(fake_fastembed, monkeypatch):
    fake_settings = SimpleNamespace(embedding_model=MODEL_NAME, embedding_cache_dir="")
    monkeypatch.setattr(embeddings, "settings", fake_settings)
    embedder = create_embedder()
    assert isinstance(embedder, FastEmbedder)
    assert embedder.model_id == MODEL_NAME


class FakeCustomEmbedding:
    supported: ClassVar[list[dict]] = []
    calls: ClassVar[list[dict]] = []
    instances: ClassVar[list["FakeCustomEmbedding"]] = []

    @classmethod
    def reset(cls):
        cls.supported = []
        cls.calls = []
        cls.instances = []

    @staticmethod
    def list_supported_models():
        return FakeCustomEmbedding.supported

    @classmethod
    def add_custom_model(cls, **kwargs):
        cls.calls.append(kwargs)
        cls.supported.append({"model": kwargs["model"], "dim": kwargs["dim"]})

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.passage_inputs = []
        self.query_inputs = []
        FakeCustomEmbedding.instances.append(self)

    def passage_embed(self, texts):
        self.passage_inputs.append(list(texts))
        for _ in texts:
            yield [1.0] * 384

    def query_embed(self, queries):
        self.query_inputs.extend(queries)
        for _ in queries:
            yield [1.0] * 384


def test_quantized_model_registration_prefixes_and_local_path(monkeypatch):
    FakeCustomEmbedding.reset()
    monkeypatch.setattr("fastembed.TextEmbedding", FakeCustomEmbedding)
    embedder = FastEmbedder(
        "Xenova/multilingual-e5-small", model_path="/models/e5-small"
    )
    assert embedder.dimensions == 384
    assert len(FakeCustomEmbedding.calls) == 1
    registered = FakeCustomEmbedding.calls[0]
    assert registered["model"] == "Xenova/multilingual-e5-small"
    assert registered["model_file"] == "onnx/model_quantized.onnx"
    assert registered["dim"] == 384

    embedder.embed_documents(["سلام", "دنیا"])
    embedder.embed_query("رگولاتور")
    instance = FakeCustomEmbedding.instances[-1]
    assert instance.passage_inputs == [["passage: سلام", "passage: دنیا"]]
    assert instance.query_inputs == ["query: رگولاتور"]
    assert instance.kwargs["specific_model_path"] == "/models/e5-small"

    # A second embedder must not register the same model twice.
    FastEmbedder("Xenova/multilingual-e5-small")
    assert len(FakeCustomEmbedding.calls) == 1


def test_static_model_requires_local_model_path(monkeypatch):
    FakeCustomEmbedding.reset()
    monkeypatch.setattr("fastembed.TextEmbedding", FakeCustomEmbedding)
    with pytest.raises(ValueError, match="requires a local model_path"):
        FastEmbedder("sentence-transformers/static-similarity-mrl-multilingual-v1")
    assert FakeCustomEmbedding.instances == []

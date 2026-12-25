"""Embedding interface and local CPU embedder.

Vectors from different models are not comparable: every vector is stored with
its model id and changing the model requires re-indexing. There is no silent
fallback to another model; load errors propagate.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, runtime_checkable

from behyaab.config import settings


@dataclass(frozen=True)
class ModelSpec:
    """Quantized CPU model definition registered with fastembed."""

    dimensions: int
    source: str
    model_file: str
    pooling: str = "mean"
    query_prefix: str = ""
    document_prefix: str = ""
    requires_local_path: bool = False


# Quantized ONNX models (~110 MB each) keep first-run downloads and RAM low on
# CPU-only machines. E5 and BGE-style models need different query/passage prefixes.
MODEL_SPECS: dict[str, ModelSpec] = {
    "Xenova/paraphrase-multilingual-MiniLM-L12-v2": ModelSpec(
        dimensions=384,
        source="Xenova/paraphrase-multilingual-MiniLM-L12-v2",
        model_file="onnx/model_quantized.onnx",
    ),
    "Xenova/multilingual-e5-small": ModelSpec(
        dimensions=384,
        source="Xenova/multilingual-e5-small",
        model_file="onnx/model_quantized.onnx",
        query_prefix="query: ",
        document_prefix="passage: ",
    ),
    # Its HF repo keeps the tokenizer under 0_StaticEmbedding/ without a root
    # tokenizer_config.json, so it only loads from a staged local model_path.
    "sentence-transformers/static-similarity-mrl-multilingual-v1": ModelSpec(
        dimensions=1024,
        source="sentence-transformers/static-similarity-mrl-multilingual-v1",
        model_file="onnx/model_quantized.onnx",
        pooling="disabled",
        requires_local_path=True,
    ),
}


@runtime_checkable
class Embedder(Protocol):
    """Common interface for embedding providers."""

    model_id: str
    dimensions: int

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        """Embed documents/passages for indexing."""
        ...

    def embed_query(self, text: str) -> list[float]:
        """Embed a search query."""
        ...


def _normalize(values: Sequence[float]) -> list[float]:
    vector = [float(value) for value in values]
    norm = sum(value * value for value in vector) ** 0.5
    if norm > 0:
        vector = [value / norm for value in vector]
    return vector


def _register_custom_model(TextEmbedding: type, name: str, spec: ModelSpec) -> None:
    from fastembed.common.model_description import ModelSource, PoolingType

    if any(
        item["model"].lower() == name.lower()
        for item in TextEmbedding.list_supported_models()
    ):
        return
    pooling = {
        "mean": PoolingType.MEAN,
        "cls": PoolingType.CLS,
        "last_token": PoolingType.LAST_TOKEN,
        "disabled": PoolingType.DISABLED,
    }[spec.pooling]
    TextEmbedding.add_custom_model(
        model=name,
        pooling=pooling,
        normalization=True,
        sources=ModelSource(hf=spec.source),
        dim=spec.dimensions,
        model_file=spec.model_file,
        description="Quantized ONNX multilingual CPU embedding model",
        size_in_gb=0.12,
    )


class FastEmbedder:
    """Local CPU embedder backed by fastembed (ONNX runtime)."""

    def __init__(
        self,
        model_name: str | None = None,
        cache_dir: str | Path | None = None,
        threads: int | None = None,
        model_path: str | Path | None = None,
    ) -> None:
        from fastembed import TextEmbedding

        name = model_name or settings.embedding_model
        spec = MODEL_SPECS.get(name)
        if spec is not None:
            _register_custom_model(TextEmbedding, name, spec)
        metadata = next(
            (
                item
                for item in TextEmbedding.list_supported_models()
                if item["model"].lower() == name.lower()
            ),
            None,
        )
        if metadata is None:
            raise ValueError(f"unsupported embedding model: {name}")
        if spec is not None and spec.requires_local_path and model_path is None:
            raise ValueError(
                f"model {name} requires a local model_path with staged tokenizer files"
            )
        kwargs: dict = {"model_name": name}
        resolved_cache = cache_dir or settings.embedding_cache_dir or None
        if resolved_cache:
            kwargs["cache_dir"] = str(resolved_cache)
        if threads is not None:
            kwargs["threads"] = threads
        if model_path is not None:
            kwargs["specific_model_path"] = str(model_path)
        self.model_id = name
        self.dimensions = int(metadata["dim"])
        self._spec = spec
        self._model = TextEmbedding(**kwargs)

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        if any(not isinstance(text, str) for text in texts):
            raise TypeError("texts must be strings")
        inputs = self._prefixed(texts, self._spec.document_prefix if self._spec else "")
        vectors = [_normalize(vector) for vector in self._model.passage_embed(inputs)]
        self._check_dimensions(vectors)
        return vectors

    def embed_query(self, text: str) -> list[float]:
        if not isinstance(text, str) or not text.strip():
            raise ValueError("query must be a non-empty string")
        query = self._prefixed([text], self._spec.query_prefix if self._spec else "")[0]
        vector = _normalize(next(iter(self._model.query_embed([query]))))
        self._check_dimensions([vector])
        return vector

    @staticmethod
    def _prefixed(texts: Sequence[str], prefix: str) -> list[str]:
        return [f"{prefix}{text}" for text in texts] if prefix else list(texts)

    def _check_dimensions(self, vectors: list[list[float]]) -> None:
        for vector in vectors:
            if len(vector) != self.dimensions:
                raise RuntimeError(
                    f"model {self.model_id} returned {len(vector)} dimensions, "
                    f"expected {self.dimensions}"
                )


def create_embedder(
    model_name: str | None = None,
    cache_dir: str | Path | None = None,
    threads: int | None = None,
    model_path: str | Path | None = None,
) -> FastEmbedder:
    """Create the configured local embedder (no fallback model)."""
    return FastEmbedder(
        model_name=model_name,
        cache_dir=cache_dir,
        threads=threads,
        model_path=model_path,
    )

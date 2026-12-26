"""Optional CPU cross-encoder reranker for search results.

Reranking is a second stage after retrieval: the top candidates from hybrid,
vector or lexical search are re-scored by a local cross-encoder model. Models
are quantized ONNX files loaded with fastembed on CPU. Like embeddings there is
no silent fallback: an unknown model name or a load error propagates.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, runtime_checkable

from behyaab.config import settings


@dataclass(frozen=True)
class RerankerSpec:
    """Quantized CPU cross-encoder definition."""

    source: str
    model_file: str
    license: str


# Only permissively licensed multilingual rerankers belong here. BGE reranker
# v2 m3 (int8 ONNX) is Apache-2.0 and covers Persian among 100+ languages.
RERANKER_SPECS: dict[str, RerankerSpec] = {
    "BAAI/bge-reranker-v2-m3-int8": RerankerSpec(
        source="onnx-community/bge-reranker-v2-m3-ONNX",
        model_file="onnx/model_int8.onnx",
        license="apache-2.0",
    ),
}


@runtime_checkable
class Reranker(Protocol):
    """Common interface for cross-encoder rerankers."""

    model_id: str

    def rerank(self, query: str, documents: Sequence[str]) -> list[float]:
        """Return one relevance score per document, in input order."""
        ...


class FastEmbedReranker:
    """Local CPU cross-encoder backed by fastembed (ONNX runtime)."""

    def __init__(
        self,
        model_name: str | None = None,
        cache_dir: str | Path | None = None,
        threads: int | None = None,
    ) -> None:
        from fastembed.rerank.cross_encoder import TextCrossEncoder

        name = model_name or settings.reranker_model
        if name not in RERANKER_SPECS:
            raise ValueError(f"unsupported reranker model: {name}")
        kwargs: dict = {"model_name": name}
        resolved_cache = cache_dir or settings.reranker_cache_dir or None
        if resolved_cache:
            kwargs["cache_dir"] = str(resolved_cache)
        if threads is not None:
            kwargs["threads"] = threads
        self.model_id = name
        self._model = TextCrossEncoder(**kwargs)

    def rerank(self, query: str, documents: Sequence[str]) -> list[float]:
        if not isinstance(query, str) or not query.strip():
            raise ValueError("query must be a non-empty string")
        docs = list(documents)
        if any(not isinstance(document, str) for document in docs):
            raise TypeError("documents must be strings")
        if not docs:
            return []
        scores = [float(score) for score in self._model.rerank(query, docs)]
        if len(scores) != len(docs):
            raise RuntimeError(
                f"reranker returned {len(scores)} scores for {len(docs)} documents"
            )
        return scores


def create_reranker(
    model_name: str | None = None,
    cache_dir: str | Path | None = None,
    threads: int | None = None,
) -> FastEmbedReranker:
    """Create the configured local reranker (no fallback model)."""
    return FastEmbedReranker(
        model_name=model_name,
        cache_dir=cache_dir,
        threads=threads,
    )

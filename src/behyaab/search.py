"""Search over a collection: hybrid, vector and lexical modes with field filtering."""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Callable
from typing import Annotated, Any, Literal
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Request
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field, field_validator

from behyaab.api_keys import (
    RESTRICTED_SCOPE,
    ApiKeyContext,
    require_search_key,
)
from behyaab.db import get_db
from behyaab.embeddings import Embedder, create_embedder
from behyaab.events import record_event
from behyaab.normalize import extract_code_terms
from behyaab.rerankers import Reranker, create_reranker
from behyaab.rewrite import (
    RewriteResult,
    baseline_rewrite,
    rewrite_query,
)

router = APIRouter(prefix="/collections/{collection_id}/search", tags=["search"])
logger = logging.getLogger("behyaab.search")

FilterValue = str | int | float | bool

# Matching only a standalone conjunction would return almost every item.
_STOP_WORDS = {"و"}

RRF_K = 60
# P4.5 measured vector 1x + lexical 2x RRF as the best default on the Phase 4
# listings question set; P4.8 sets it as the shipped default.
DEFAULT_VECTOR_WEIGHT = 1.0
DEFAULT_LEXICAL_WEIGHT = 2.0
HYBRID_CANDIDATE_FACTOR = 4
HYBRID_MIN_CANDIDATES = 50
# When rerank=true the top candidates are re-scored by the cross-encoder. The
# depth trades rerank CPU time for quality: only the top N fused/found rows go
# to the model, then the best `limit` are returned.
RERANK_CANDIDATES = 20
# Bound the document text sent to the cross-encoder (CPU cost grows with length).
RERANK_MAX_DOC_CHARS = 1500

# method: (exact_code, code_sim, trigram, fts, use_code, use_trigram, use_fts)
_LEXICAL_METHODS: dict[str, tuple[float, float, float, float, bool, bool, bool]] = {
    "combined": (3.0, 2.0, 1.0, 2.0, True, True, True),
    "no_code": (0.0, 0.0, 1.0, 2.0, False, True, True),
    "fts": (0.0, 0.0, 0.0, 1.0, False, False, True),
    "trigram": (0.0, 0.0, 1.0, 0.0, False, True, False),
    "code": (3.0, 2.0, 0.0, 0.0, True, False, False),
}
LEXICAL_METHODS = tuple(_LEXICAL_METHODS)


class SearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    filters: dict[str, FilterValue] = Field(default_factory=dict)
    limit: int = Field(default=10, ge=1, le=100)
    mode: Literal["hybrid", "vector", "lexical"] = "hybrid"
    rerank: bool = False
    rewrite: bool = True

    @field_validator("query")
    @classmethod
    def strip_query(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("query must not be blank")
        return value


class SearchResult(BaseModel):
    id: UUID
    external_id: str
    fields: dict[str, Any]
    score: float


def get_embedder(request: Request) -> Embedder:
    embedder = getattr(request.app.state, "embedder", None)
    if embedder is None:
        embedder = create_embedder()
        request.app.state.embedder = embedder
    return embedder


def get_reranker(request: Request) -> Reranker:
    reranker = getattr(request.app.state, "reranker", None)
    if reranker is None:
        reranker = create_reranker()
        request.app.state.reranker = reranker
    return reranker


def _load_schema(
    conn: psycopg.Connection, collection_id: UUID, workspace_id: UUID | None
) -> dict[str, dict[str, Any]]:
    if workspace_id is None:
        row = conn.execute(
            "SELECT 1 FROM collections WHERE id = %s", (collection_id,)
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT 1 FROM collections WHERE id = %s AND workspace_id = %s",
            (collection_id, workspace_id),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="collection not found")
    rows = conn.execute(
        "SELECT name, field_type, searchable, filterable, returned, restricted"
        " FROM collection_fields WHERE collection_id = %s",
        (collection_id,),
    ).fetchall()
    return {
        row[0]: {
            "field_type": row[1],
            "searchable": row[2],
            "filterable": row[3],
            "returned": row[4],
            "restricted": row[5],
        }
        for row in rows
    }


def _check_filters(
    schema: dict[str, dict[str, Any]],
    filters: dict[str, Any],
    allow_restricted: bool,
) -> None:
    for name in filters:
        meta = schema.get(name)
        if (
            meta is None
            or not meta["filterable"]
            or (meta["restricted"] and not allow_restricted)
        ):
            raise HTTPException(
                status_code=422, detail=f"filter not allowed on field: {name}"
            )


def _returned_fields(
    schema: dict[str, dict[str, Any]], allow_restricted: bool
) -> set[str]:
    return {
        name
        for name, meta in schema.items()
        if meta["returned"] and (allow_restricted or not meta["restricted"])
    }


def _result(row: tuple, returned: set[str]) -> SearchResult:
    return SearchResult(
        id=row[0],
        external_id=row[1],
        fields={name: value for name, value in row[2].items() if name in returned},
        score=float(row[3]),
    )


def _vector_search(
    conn: psycopg.Connection,
    collection_id: UUID,
    body: SearchRequest,
    embedder: Embedder,
    returned: set[str],
    limit: int,
    query_text: str,
) -> list[SearchResult]:
    vector = json.dumps([float(value) for value in embedder.embed_query(query_text)])
    where = ["i.collection_id = %s", "v.model = %s"]
    params: list[Any] = [vector, collection_id, embedder.model_id]
    if body.filters:
        where.append("i.fields @> %s::jsonb")
        params.append(Jsonb(body.filters))
    params.extend([vector, limit])
    rows = conn.execute(
        "WITH scored AS ("
        " SELECT DISTINCT ON (i.id) i.id, i.external_id, i.fields,"
        " 1 - (v.embedding <=> %s::vector) AS score"
        " FROM vectors v"
        " JOIN chunks c ON c.id = v.chunk_id"
        " JOIN items i ON i.id = c.item_id"
        f" WHERE {' AND '.join(where)}"
        " ORDER BY i.id, v.embedding <=> %s::vector"
        ")"
        " SELECT id, external_id, fields, score FROM scored"
        " ORDER BY score DESC, id LIMIT %s",
        params,
    ).fetchall()
    return [_result(row, returned) for row in rows]


def _lexical_search(
    conn: psycopg.Connection,
    collection_id: UUID,
    body: SearchRequest,
    returned: set[str],
    limit: int,
    method: str = "combined",
    rewrite_result: RewriteResult | None = None,
) -> list[SearchResult]:
    if method not in _LEXICAL_METHODS:
        raise ValueError(f"unknown lexical method: {method}")
    exact_w, code_w, trigram_w, fts_w, use_code, use_trigram, use_fts = (
        _LEXICAL_METHODS[method]
    )
    if rewrite_result is None:
        rewrite_result = rewrite_query(body.query)
    normalized = rewrite_result.rewritten.lower()
    tokens = list(dict.fromkeys(re.findall(r"\w+", normalized)))
    for term in rewrite_result.added_terms:
        for token in re.findall(r"\w+", term.lower()):
            if token not in tokens:
                tokens.append(token)
    fts_query = " OR ".join(token for token in tokens if token not in _STOP_WORDS)
    latin_codes = extract_code_terms(normalized)
    code_terms = list(dict.fromkeys([normalized, *tokens, *latin_codes]))
    code_similarity_query = " ".join(latin_codes) or normalized
    where = ["i.collection_id = %s"]
    filter_params: list[Any] = [collection_id]
    if body.filters:
        where.append("i.fields @> %s::jsonb")
        filter_params.append(Jsonb(body.filters))
    rows = conn.execute(
        "WITH filtered AS ("
        " SELECT i.id, i.external_id, i.fields FROM items i"
        f" WHERE {' AND '.join(where)}"
        "), chunk_scored AS ("
        " SELECT f.id,"
        " max(ts_rank_cd(to_tsvector('simple'::regconfig, c.text),"
        " websearch_to_tsquery('simple'::regconfig, %s))) AS fts_rank,"
        " max(word_similarity(%s, c.text)) AS trigram"
        " FROM filtered f JOIN chunks c ON c.item_id = f.id"
        " GROUP BY f.id"
        "), code_scored AS ("
        " SELECT f.id,"
        " max(CASE WHEN lower(f.fields->>cf.name) = ANY(%s::text[])"
        " THEN 1.0 ELSE 0.0 END) AS exact_code,"
        " max(word_similarity(lower(f.fields->>cf.name), %s)) AS code_sim"
        " FROM filtered f JOIN collection_fields cf"
        " ON cf.collection_id = %s AND cf.field_type = 'code'"
        " AND cf.searchable AND NOT cf.restricted"
        " WHERE jsonb_typeof(f.fields->cf.name) IN ('string', 'number')"
        " GROUP BY f.id"
        "), combined AS ("
        " SELECT f.id, f.external_id, f.fields,"
        " COALESCE(cs.exact_code, 0) AS exact_code,"
        " COALESCE(cs.code_sim, 0) AS code_sim,"
        " COALESCE(ch.fts_rank, 0) AS fts_rank,"
        " COALESCE(ch.trigram, 0) AS trigram"
        " FROM filtered f"
        " LEFT JOIN chunk_scored ch ON ch.id = f.id"
        " LEFT JOIN code_scored cs ON cs.id = f.id"
        ")"
        " SELECT id, external_id, fields,"
        " exact_code * %s + code_sim * %s + trigram * %s + fts_rank * %s AS score"
        " FROM combined"
        " WHERE (%s AND (exact_code = 1 OR code_sim >= 0.45))"
        " OR (%s AND trigram >= 0.45) OR (%s AND fts_rank > 0)"
        " ORDER BY score DESC, id LIMIT %s",
        (
            *filter_params,
            fts_query,
            normalized,
            code_terms,
            code_similarity_query,
            collection_id,
            exact_w,
            code_w,
            trigram_w,
            fts_w,
            use_code,
            use_trigram,
            use_fts,
            limit,
        ),
    ).fetchall()
    return [_result(row, returned) for row in rows]


def _rrf_fuse(
    ranked_lists: list[list[SearchResult]],
    limit: int,
    weights: list[float] | None = None,
) -> list[SearchResult]:
    if weights is None:
        weights = [1.0] * len(ranked_lists)
    if len(weights) != len(ranked_lists):
        raise ValueError("weights must match ranked lists")
    if any(weight < 0 for weight in weights):
        raise ValueError("weights must not be negative")
    scores: dict[UUID, float] = {}
    by_id: dict[UUID, SearchResult] = {}
    for ranked, weight in zip(ranked_lists, weights):
        if weight == 0:
            continue
        for rank, result in enumerate(ranked, start=1):
            by_id.setdefault(result.id, result)
            scores[result.id] = scores.get(result.id, 0.0) + weight / (RRF_K + rank)
    ordered = sorted(by_id.values(), key=lambda item: (-scores[item.id], str(item.id)))
    return [
        result.model_copy(update={"score": scores[result.id]})
        for result in ordered[:limit]
    ]


def _rerank_documents(
    conn: psycopg.Connection, item_ids: list[UUID]
) -> dict[UUID, str]:
    """Return indexed searchable text per item (chunks never hold restricted fields)."""
    if not item_ids:
        return {}
    rows = conn.execute(
        "SELECT c.item_id, string_agg(c.text, ' ' ORDER BY c.chunk_index)"
        " FROM chunks c"
        " WHERE c.item_id = ANY(%s)"
        " GROUP BY c.item_id",
        (item_ids,),
    ).fetchall()
    return {row[0]: row[1] for row in rows}


def _rerank_results(
    conn: psycopg.Connection,
    query: str,
    results: list[SearchResult],
    reranker: Reranker,
    limit: int,
) -> list[SearchResult]:
    if not results:
        return []
    documents = _rerank_documents(conn, [result.id for result in results])
    texts = [documents.get(result.id, "")[:RERANK_MAX_DOC_CHARS] for result in results]
    scores = reranker.rerank(query, texts)
    if len(scores) != len(results):
        raise RuntimeError(
            f"reranker returned {len(scores)} scores for {len(results)} results"
        )
    ranked = [
        result.model_copy(update={"score": float(score)})
        for result, score in zip(results, scores, strict=True)
    ]
    ranked.sort(key=lambda item: (-item.score, str(item.id)))
    return ranked[:limit]


def execute_search(
    conn: psycopg.Connection,
    collection_id: UUID,
    body: SearchRequest,
    get_embedder_fn: Callable[[], Embedder],
    *,
    allow_restricted: bool,
    workspace_id: UUID | None = None,
    on_lexical_miss: Callable[[], None] | None = None,
    lexical_method: str = "combined",
    vector_weight: float = DEFAULT_VECTOR_WEIGHT,
    lexical_weight: float = DEFAULT_LEXICAL_WEIGHT,
    reranker: Reranker | None = None,
    rerank_candidates: int = RERANK_CANDIDATES,
    query_rewrite: bool = True,
) -> list[SearchResult]:
    """Run a search for internal callers (API endpoint and server-rendered pages)."""
    schema = _load_schema(conn, collection_id, workspace_id)
    _check_filters(schema, body.filters, allow_restricted)
    returned = _returned_fields(schema, allow_restricted)
    if body.rerank and reranker is None:
        raise ValueError("reranker is required when rerank is enabled")
    if rerank_candidates < 1:
        raise ValueError("rerank_candidates must be positive")
    rewrite_result = (
        rewrite_query(body.query)
        if body.rewrite and query_rewrite
        else baseline_rewrite(body.query)
    )
    rerank_query = rewrite_result.embedding_text
    pool_limit = max(body.limit, rerank_candidates) if body.rerank else body.limit
    if body.mode == "lexical":
        lexical_only = _lexical_search(
            conn,
            collection_id,
            body,
            returned,
            pool_limit,
            lexical_method,
            rewrite_result,
        )
        if body.rerank:
            assert reranker is not None
            return _rerank_results(
                conn, rerank_query, lexical_only, reranker, body.limit
            )
        return lexical_only
    embedder = get_embedder_fn()
    if body.mode == "vector":
        vector_only = _vector_search(
            conn,
            collection_id,
            body,
            embedder,
            returned,
            pool_limit,
            rewrite_result.embedding_text,
        )
        if body.rerank:
            assert reranker is not None
            return _rerank_results(
                conn, rerank_query, vector_only, reranker, body.limit
            )
        return vector_only
    candidate_limit = max(pool_limit * HYBRID_CANDIDATE_FACTOR, HYBRID_MIN_CANDIDATES)
    vector_results = _vector_search(
        conn,
        collection_id,
        body,
        embedder,
        returned,
        candidate_limit,
        rewrite_result.embedding_text,
    )
    lexical_results = _lexical_search(
        conn,
        collection_id,
        body,
        returned,
        candidate_limit,
        lexical_method,
        rewrite_result,
    )
    if not lexical_results and on_lexical_miss is not None:
        on_lexical_miss()
    fused = _rrf_fuse(
        [vector_results, lexical_results],
        pool_limit,
        [vector_weight, lexical_weight],
    )
    if body.rerank:
        assert reranker is not None
        return _rerank_results(conn, rerank_query, fused, reranker, body.limit)
    return fused


@router.post("", response_model=list[SearchResult])
def search_collection(
    collection_id: UUID,
    body: SearchRequest,
    request: Request,
    key: Annotated[ApiKeyContext, Depends(require_search_key)],
    conn: Annotated[psycopg.Connection, Depends(get_db)],
) -> list[SearchResult]:
    started = time.perf_counter()
    results = execute_search(
        conn,
        collection_id,
        body,
        lambda: get_embedder(request),
        allow_restricted=RESTRICTED_SCOPE in key.scopes,
        workspace_id=key.workspace_id,
        reranker=get_reranker(request) if body.rerank else None,
    )
    latency_ms = max(0, round((time.perf_counter() - started) * 1000))
    try:
        record_event(
            conn,
            key.workspace_id,
            "search",
            {
                "query": body.query,
                "result_count": len(results),
                "zero_results": len(results) == 0,
                "mode": body.mode,
                "latency_ms": latency_ms,
            },
            collection_id=collection_id,
        )
    except Exception:
        logger.warning("could not record search event", exc_info=True)
    return results

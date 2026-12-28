"""Background worker: claim queued jobs, hash, chunk, embed, retry with backoff."""

from __future__ import annotations

import hashlib
import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from behyaab.chunking import chunk_text
from behyaab.config import settings
from behyaab.crawler import Fetcher, crawl_source, enqueue_due_crawl_jobs
from behyaab.embeddings import Embedder, create_embedder
from behyaab.events import purge_expired_events, purge_expired_workflow_runs
from behyaab.logging_config import setup_logging
from behyaab.normalize import normalize_persian

logger = logging.getLogger("behyaab.worker")

DEFAULT_RETRY_BACKOFF_SECONDS = 5.0
POLL_SECONDS = 1.0
EVENT_PURGE_INTERVAL_SECONDS = 3600.0


@dataclass(frozen=True)
class ClaimedJob:
    id: UUID
    workspace_id: UUID | None
    collection_id: UUID | None
    kind: str
    payload: dict[str, Any]
    attempts: int
    max_attempts: int


@dataclass(frozen=True)
class _ItemSnapshot:
    id: UUID
    collection_id: UUID
    updated_at: datetime
    content_hash: str | None
    fields: dict[str, Any]


def claim_job(conn: psycopg.Connection) -> ClaimedJob | None:
    """Atomically claim the oldest due queued job, incrementing attempts."""
    with conn.transaction():
        row = conn.execute(
            "UPDATE jobs"
            " SET status = 'running', attempts = attempts + 1,"
            " started_at = now(), updated_at = now()"
            " WHERE id = ("
            "   SELECT id FROM jobs"
            "   WHERE status = 'queued' AND run_after <= now()"
            "   ORDER BY created_at, id"
            "   FOR UPDATE SKIP LOCKED"
            "   LIMIT 1"
            " )"
            " RETURNING id, workspace_id, collection_id, kind, payload, attempts,"
            " max_attempts"
        ).fetchone()
    if row is None:
        return None
    return ClaimedJob(
        id=row[0],
        workspace_id=row[1],
        collection_id=row[2],
        kind=row[3],
        payload=row[4],
        attempts=row[5],
        max_attempts=row[6],
    )


def _searchable_text(fields: dict[str, Any], names: list[str]) -> str:
    pieces: list[str] = []
    for name in names:
        value = fields.get(name)
        if value is None:
            continue
        if isinstance(value, str):
            pieces.append(value)
        else:
            pieces.append(json.dumps(value, ensure_ascii=False, sort_keys=True))
    return "\n".join(pieces)


def _content_hash(normalized_text: str) -> str:
    return hashlib.sha256(normalized_text.encode("utf-8")).hexdigest()


def _index_item(
    conn: psycopg.Connection,
    job: ClaimedJob,
    get_embedder: Callable[[], Embedder],
) -> None:
    item_id = UUID(str(job.payload["item_id"]))
    row = conn.execute(
        "SELECT id, collection_id, updated_at, content_hash, fields"
        " FROM items WHERE id = %s",
        (item_id,),
    ).fetchone()
    if row is None:
        return
    item = _ItemSnapshot(*row)

    field_names = [
        field_row[0]
        for field_row in conn.execute(
            "SELECT name FROM collection_fields"
            " WHERE collection_id = %s AND searchable AND NOT restricted"
            " ORDER BY ordinal, name",
            (item.collection_id,),
        ).fetchall()
    ]
    normalized = normalize_persian(_searchable_text(item.fields, field_names))
    digest = _content_hash(normalized)
    if digest == item.content_hash:
        return

    chunks = chunk_text(normalized)
    embedder: Embedder | None = None
    vectors: list[list[float]] = []
    if chunks:
        embedder = get_embedder()
        vectors = embedder.embed_documents(chunks)
        if len(vectors) != len(chunks):
            raise RuntimeError(
                f"embedder returned {len(vectors)} vectors for {len(chunks)} chunks"
            )

    # Lock the item only for the write phase and skip stale work: a newer upsert
    # has already enqueued its own job and will index the latest fields.
    current = conn.execute(
        "SELECT updated_at FROM items WHERE id = %s FOR UPDATE", (item_id,)
    ).fetchone()
    if current is None or current[0] != item.updated_at:
        return

    conn.execute("DELETE FROM chunks WHERE item_id = %s", (item_id,))
    for index, (chunk, vector) in enumerate(zip(chunks, vectors, strict=True)):
        assert embedder is not None
        if len(vector) != embedder.dimensions:
            raise RuntimeError(
                f"embedder returned {len(vector)} dimensions,"
                f" expected {embedder.dimensions}"
            )
        chunk_id = conn.execute(
            "INSERT INTO chunks (item_id, chunk_index, text)"
            " VALUES (%s, %s, %s) RETURNING id",
            (item_id, index, chunk),
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO vectors (chunk_id, model, embedding)"
            " VALUES (%s, %s, %s::vector)",
            (chunk_id, embedder.model_id, json.dumps(vector)),
        )
    conn.execute("UPDATE items SET content_hash = %s WHERE id = %s", (digest, item_id))


class Worker:
    """Processes queued jobs from the Postgres queue."""

    def __init__(
        self,
        embedder: Embedder | None = None,
        retry_backoff_seconds: float = DEFAULT_RETRY_BACKOFF_SECONDS,
        crawl_fetcher: Fetcher | None = None,
    ) -> None:
        self._embedder = embedder
        self.retry_backoff_seconds = retry_backoff_seconds
        self.crawl_fetcher = crawl_fetcher

    @property
    def embedder(self) -> Embedder:
        if self._embedder is None:
            self._embedder = create_embedder()
        return self._embedder

    def process_next(self, conn: psycopg.Connection) -> bool:
        """Claim and process one due job. Returns False when the queue is empty."""
        job = claim_job(conn)
        if job is None:
            return False
        try:
            with conn.transaction():
                self._run(conn, job)
                conn.execute(
                    "UPDATE jobs SET status = 'done', finished_at = now(),"
                    " error = NULL, updated_at = now() WHERE id = %s",
                    (job.id,),
                )
        except Exception as exc:  # noqa: BLE001 - every job failure must be recorded
            self._handle_failure(conn, job, exc)
        return True

    def _run(self, conn: psycopg.Connection, job: ClaimedJob) -> None:
        if job.kind == "index_item":
            _index_item(conn, job, lambda: self.embedder)
            return
        if job.kind == "crawl_source":
            source_id = UUID(str(job.payload["source_id"]))
            crawl_source(conn, source_id, fetcher=self.crawl_fetcher)
            return
        raise ValueError(f"unknown job kind: {job.kind}")

    def _handle_failure(
        self, conn: psycopg.Connection, job: ClaimedJob, exc: Exception
    ) -> None:
        error = f"{type(exc).__name__}: {exc}"[:2000]
        logger.warning(
            "job %s attempt %s/%s failed: %s",
            job.id,
            job.attempts,
            job.max_attempts,
            error,
        )
        with conn.transaction():
            if job.kind == "crawl_source" and "source_id" in job.payload:
                try:
                    source_id = UUID(str(job.payload["source_id"]))
                except ValueError:
                    source_id = None
                if source_id is not None:
                    conn.execute(
                        "UPDATE sources SET last_run_at = now(),"
                        " last_status = 'failed', last_error = %s,"
                        " updated_at = now()"
                        " WHERE id = %s AND kind = 'crawler'",
                        (error, source_id),
                    )
            if job.attempts >= job.max_attempts:
                conn.execute(
                    "UPDATE jobs SET status = 'failed', finished_at = now(),"
                    " error = %s, updated_at = now() WHERE id = %s",
                    (error, job.id),
                )
                return
            delay = self.retry_backoff_seconds * (2 ** (job.attempts - 1))
            conn.execute(
                "UPDATE jobs SET status = 'queued',"
                " run_after = now() + (%s * interval '1 second'),"
                " error = %s, updated_at = now() WHERE id = %s",
                (delay, error, job.id),
            )


def main(poll_seconds: float = POLL_SECONDS) -> None:
    setup_logging()
    if not settings.database_url:
        raise RuntimeError("BEHYAAB_DATABASE_URL is not set")
    worker = Worker()
    last_purge = 0.0
    logger.info("worker started")
    while True:
        try:
            with psycopg.connect(settings.database_url, autocommit=True) as conn:
                while True:
                    enqueue_due_crawl_jobs(conn)
                    now = time.monotonic()
                    if now - last_purge >= EVENT_PURGE_INTERVAL_SECONDS:
                        purged = purge_expired_events(conn)
                        purged += purge_expired_workflow_runs(conn)
                        last_purge = now
                        if purged:
                            logger.info(
                                "purged %s expired analytics events/runs", purged
                            )
                    if not worker.process_next(conn):
                        time.sleep(poll_seconds)
        except psycopg.Error:
            logger.exception("worker database error; reconnecting")
            time.sleep(poll_seconds)


if __name__ == "__main__":
    main()

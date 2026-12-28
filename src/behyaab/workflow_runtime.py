"""Public workflow runtime endpoint and shared run recording (P9.6)."""

from __future__ import annotations

import logging
import re
import uuid
from typing import Annotated, Any

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, field_validator

from behyaab.answers import get_fallback_generator
from behyaab.api_keys import ApiKeyContext, require_search_key
from behyaab.db import get_db
from behyaab.events import record_event
from behyaab.search import get_embedder, get_reranker
from behyaab.workflows import (
    execute_workflow,
    list_workflows,
    record_workflow_run,
)

logger = logging.getLogger("behyaab.workflow_runtime")

router = APIRouter(tags=["workflows"])

MAX_QUERY_LENGTH = 2000


class WorkflowRunRequest(BaseModel):
    query: str = Field(min_length=1, max_length=MAX_QUERY_LENGTH)
    filters: dict[str, Any] = Field(default_factory=dict)
    variables: dict[str, Any] = Field(default_factory=dict)
    conversation_id: str | None = Field(default=None, max_length=100)

    @field_validator("query")
    @classmethod
    def strip_query(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("query must not be blank")
        return value


def workflow_slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.strip().lower()).strip("-")


def workflow_template_name(definition: dict[str, Any]) -> str | None:
    metadata = definition.get("metadata")
    if isinstance(metadata, dict) and isinstance(metadata.get("template"), str):
        return metadata["template"]
    return None


def run_workflow_and_record(
    request: Request,
    conn: psycopg.Connection,
    *,
    workspace_id: uuid.UUID,
    collection_id: uuid.UUID,
    workflow_id: uuid.UUID,
    definition: dict[str, Any],
    trigger: dict[str, Any],
    version: int,
) -> dict[str, Any]:
    """Execute a valid definition and persist the run and analytics event."""
    nodes = definition.get("nodes")
    has_rerank = isinstance(nodes, list) and any(
        isinstance(node, dict) and node.get("type") == "rerank" for node in nodes
    )
    reranker = get_reranker(request) if has_rerank else None
    result = execute_workflow(
        definition,
        trigger,
        workspace_id=workspace_id,
        collection_id=collection_id,
        workflow_id=str(workflow_id),
        workflow_version=version,
        conn=conn,
        get_embedder=lambda: get_embedder(request),
        reranker=reranker,
        get_fallback_generator=lambda: get_fallback_generator(
            request, conn, workspace_id
        ),
    )
    trace = result.get("trace") if isinstance(result.get("trace"), list) else []
    with conn.transaction():
        record_workflow_run(conn, workspace_id, workflow_id, result, trigger=trigger)
        record_event(
            conn,
            workspace_id,
            "workflow_run",
            {
                "workflow_id": str(workflow_id),
                "workflow_version": version,
                "status": result.get("status"),
                "duration_ms": result.get("elapsed_ms"),
                "node_count": len(trace),
                "template": workflow_template_name(definition),
            },
            collection_id=collection_id,
        )
    logger.info(
        "workflow run workflow_id=%s workspace_id=%s status=%s elapsed_ms=%s",
        workflow_id,
        workspace_id,
        result.get("status"),
        result.get("elapsed_ms"),
    )
    return result


def _resolve_public_workflow(
    conn: psycopg.Connection,
    workspace_id: uuid.UUID,
    collection_id: uuid.UUID,
    slug: str,
) -> dict[str, Any] | None:
    wanted = slug.strip()
    candidates = [
        workflow
        for workflow in list_workflows(conn, workspace_id)
        if workflow["collection_id"] == str(collection_id)
    ]
    try:
        workflow_id = uuid.UUID(wanted)
    except ValueError:
        workflow_id = None
    if workflow_id is not None:
        for workflow in candidates:
            if workflow["id"] == str(workflow_id):
                return workflow
        return None
    lowered = wanted.casefold()
    for workflow in candidates:
        if workflow["name"].strip().casefold() == lowered:
            return workflow
    slugged = workflow_slug(wanted)
    if not slugged:
        return None
    for workflow in candidates:
        if workflow_slug(workflow["name"]) == slugged:
            return workflow
    return None


@router.post("/collections/{collection_id}/workflows/{slug}/run")
def run_public_workflow(
    collection_id: uuid.UUID,
    slug: str,
    body: WorkflowRunRequest,
    request: Request,
    key: Annotated[ApiKeyContext, Depends(require_search_key)],
    conn: Annotated[psycopg.Connection, Depends(get_db)],
) -> dict[str, Any]:
    owned = conn.execute(
        "SELECT 1 FROM collections WHERE id = %s AND workspace_id = %s",
        (collection_id, key.workspace_id),
    ).fetchone()
    if owned is None:
        raise HTTPException(status_code=404, detail="collection not found")
    workflow = _resolve_public_workflow(conn, key.workspace_id, collection_id, slug)
    if workflow is None:
        raise HTTPException(status_code=404, detail="workflow not found")
    if not workflow["enabled"]:
        raise HTTPException(status_code=409, detail="workflow is disabled")
    trigger = body.model_dump(exclude_none=True)
    return run_workflow_and_record(
        request,
        conn,
        workspace_id=key.workspace_id,
        collection_id=collection_id,
        workflow_id=uuid.UUID(workflow["id"]),
        definition=workflow["definition"],
        trigger=trigger,
        version=int(workflow["current_version"]),
    )

"""Workflow schema validation, DAG executor and persistence (ADR 0005, P9.2).

The executor is deterministic and side-effect free except for injected node
handlers. Workflow definitions are validated against the schema version 1.0
contract before execution: a single input entry, DAG (no cycles), bounded
nodes/edges/steps, condition branches, terminal replies, safe ``{{ path }}``
templates and per-node timeouts/on_error policies.

Node handlers for ``input``, ``condition`` and ``reply`` are built in here;
P9.3/P9.4 register the remaining node types via ``WorkflowExecutor(handlers)``
or the default registry.
"""

from __future__ import annotations

import copy
import json
import queue
import re
import threading
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

import psycopg
from psycopg.types.json import Jsonb

from behyaab import http_tools
from behyaab.answers import (
    SYSTEM_PROMPT,
    build_messages,
    build_sources,
    generate_answer,
)
from behyaab.embeddings import Embedder, create_embedder
from behyaab.events import ANALYTICS_WINDOW_DAYS
from behyaab.fallback import FallbackGenerator
from behyaab.generation import ChatMessage
from behyaab.provider_config import (
    ProviderConfigError,
    create_workspace_fallback_generator,
)
from behyaab.rerankers import Reranker
from behyaab.rewrite import rewrite_follow_up, rewrite_query
from behyaab.search import SearchRequest, SearchResult, execute_search
from behyaab.usage import (
    SpendLimitExceeded,
    check_spend_limits,
    record_usage,
    usage_from_outcome,
)

SCHEMA_VERSION = "1.0"
NODE_TYPES = (
    "input",
    "rewrite",
    "search",
    "filter",
    "condition",
    "rerank",
    "generate",
    "http",
    "reply",
)
NODE_OUTPUT_PORTS: dict[str, tuple[str, ...]] = {
    "input": ("out",),
    "rewrite": ("out",),
    "search": ("out",),
    "filter": ("out",),
    "rerank": ("out",),
    "generate": ("out",),
    "http": ("out",),
    "condition": ("true", "false"),
    "reply": (),
}
NODE_DEFAULT_TIMEOUT_MS = {
    "input": 1000,
    "rewrite": 3000,
    "search": 3000,
    "filter": 3000,
    "condition": 3000,
    "rerank": 3000,
    "generate": 30000,
    "http": 5000,
    "reply": 1000,
}
NODE_CONFIG_KEYS: dict[str, frozenset[str]] = {
    "input": frozenset(),
    "rewrite": frozenset({"mode"}),
    "search": frozenset({"mode", "limit", "filters", "rewrite", "rerank"}),
    "filter": frozenset({"conditions", "match", "max_results"}),
    "condition": frozenset({"left", "op", "right"}),
    "rerank": frozenset({"top_k"}),
    "generate": frozenset(
        {"max_tokens", "temperature", "system_prompt", "include_history"}
    ),
    "http": frozenset({"method", "url", "headers", "body", "auth", "timeout_ms"}),
    "reply": frozenset({"format", "text"}),
}
FILTER_OPS = frozenset(
    {"eq", "ne", "contains", "in", "gt", "gte", "lt", "lte", "exists"}
)
CONDITION_OPS = frozenset(
    {
        "eq",
        "ne",
        "gt",
        "gte",
        "lt",
        "lte",
        "contains",
        "starts_with",
        "ends_with",
        "is_empty",
        "not_empty",
        "in",
        "truthy",
    }
)
HTTP_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE"})
REPLY_FORMATS = frozenset({"auto", "text", "answer", "json"})

MAX_NODES = 32
MAX_EDGES = 64
MAX_STEPS = 64
MAX_WORKFLOW_TIMEOUT_MS = 60000
DEFAULT_WORKFLOW_TIMEOUT_MS = 15000
DEFAULT_MAX_RESULTS = 20
MAX_RESULTS = 20
MAX_TRACE_JSON_BYTES = 256 * 1024

_NODE_ID_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9_-]{0,39}$")
_PLACEHOLDER_RE = re.compile(r"\{\{\s*(.*?)\s*\}\}")
_PATH_SEGMENT_RE = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)(?:\[(\d+)\])?")
_TEMPLATE_ROOTS = frozenset({"trigger", "steps", "vars", "conversation"})
_TEMPLATE_DEFAULT_RE = re.compile(
    r'^(?:"([^"]*)"|\'([^\']*)\'|(true|false|null|[-+]?\d+(?:\.\d+)?)|([^\s].*))$'
)


@dataclass(frozen=True)
class WorkflowIssue:
    path: str
    code: str
    message: str

    def as_dict(self) -> dict[str, str]:
        return {"path": self.path, "code": self.code, "message": self.message}


class WorkflowValidationError(ValueError):
    """One or more workflow definition validation errors."""

    def __init__(self, issues: Sequence[WorkflowIssue]):
        self.issues = tuple(issues)
        summary = "; ".join(
            f"{issue.path}: {issue.message}" for issue in self.issues[:5]
        )
        if len(self.issues) > 5:
            summary += f"; ... ({len(self.issues)} issues)"
        super().__init__(summary)


@dataclass(frozen=True)
class NodeExecution:
    output: Any = None
    branch: str | None = None
    usage: dict[str, Any] | None = None


@dataclass
class NodeContext:
    workflow: dict[str, Any]
    trigger: dict[str, Any]
    input: Any
    steps: dict[str, dict[str, Any]]
    variables: dict[str, Any] = field(default_factory=dict)
    conversation: dict[str, Any] | None = None
    workspace_id: uuid.UUID | None = None
    collection_id: uuid.UUID | None = None
    conn: psycopg.Connection | None = None
    get_embedder: Callable[[], Embedder] | None = None
    reranker: Reranker | None = None
    get_fallback_generator: Callable[[], FallbackGenerator] | None = None

    def template_context(self) -> dict[str, Any]:
        return {
            "trigger": self.trigger,
            "steps": self.steps,
            "vars": self.variables,
            "conversation": self.conversation or {},
        }


NodeHandler = Callable[[dict[str, Any], NodeContext], NodeExecution | Any]


class WorkflowNodeError(Exception):
    def __init__(self, code: str, message: str):
        self.code = code
        self.message = message
        super().__init__(message)


# ---------------------------------------------------------------------------
# Templates: safe dotted-path resolution, no code evaluation
# ---------------------------------------------------------------------------


def _parse_default(raw: str) -> Any:
    raw = raw.strip()
    match = _TEMPLATE_DEFAULT_RE.match(raw)
    if not match:
        return raw
    if match.group(1) is not None:
        return match.group(1)
    if match.group(2) is not None:
        return match.group(2)
    literal = match.group(3)
    if literal is not None:
        if literal == "true":
            return True
        if literal == "false":
            return False
        if literal == "null":
            return None
        if "." in literal:
            return float(literal)
        return int(literal)
    return match.group(4)


def _parse_path(path: str) -> list[tuple[str, int | None]]:
    segments: list[tuple[str, int | None]] = []
    position = 0
    while position < len(path):
        if path[position] == "." and segments:
            position += 1
        match = _PATH_SEGMENT_RE.match(path, position)
        if not match:
            raise ValueError(f"invalid template path: {path}")
        index = int(match.group(2)) if match.group(2) is not None else None
        segments.append((match.group(1), index))
        position = match.end()
    if not segments:
        raise ValueError(f"invalid template path: {path}")
    return segments


def _validate_template_expression(
    expression: str,
    path: str,
    node_id: str | None,
    node_ids: set[str],
    *,
    allow_secrets: bool = False,
) -> list[WorkflowIssue]:
    issues: list[WorkflowIssue] = []
    expr, separator, default = expression.partition("??")
    expr = expr.strip()
    if separator and not default.strip():
        issues.append(
            WorkflowIssue(path, "template_syntax", "template default is empty")
        )
    try:
        segments = _parse_path(expr)
    except ValueError as exc:
        issues.append(WorkflowIssue(path, "template_syntax", str(exc)))
        return issues
    root = segments[0][0]
    if root == "secrets":
        if not allow_secrets:
            issues.append(
                WorkflowIssue(
                    path,
                    "template_root",
                    "secrets are only allowed in HTTP header templates",
                )
            )
        elif len(segments) != 2 or segments[1][1] is not None:
            issues.append(
                WorkflowIssue(
                    path,
                    "template_path",
                    "secret reference must be secrets.<name>",
                )
            )
        elif not http_tools.HTTP_SECRET_NAME_RE.fullmatch(segments[1][0]):
            issues.append(
                WorkflowIssue(path, "template_path", "invalid HTTP secret name")
            )
    elif root not in _TEMPLATE_ROOTS:
        issues.append(
            WorkflowIssue(
                path,
                "template_root",
                f"template root '{root}' is not allowed",
            )
        )
    elif root == "steps":
        if len(segments) < 2:
            issues.append(
                WorkflowIssue(path, "template_path", "steps reference needs a node id")
            )
        else:
            referenced = segments[1][0]
            if referenced not in node_ids:
                issues.append(
                    WorkflowIssue(
                        path,
                        "template_path",
                        f"unknown step '{referenced}'",
                    )
                )
            elif node_id is not None and referenced == node_id:
                issues.append(
                    WorkflowIssue(
                        path,
                        "template_path",
                        "a node cannot reference its own output",
                    )
                )
    return issues


def _validate_templates_in_value(
    value: Any,
    path: str,
    node_id: str | None,
    node_ids: set[str],
    issues: list[WorkflowIssue],
    *,
    allow_secrets: bool = False,
) -> None:
    if isinstance(value, str):
        matches = list(_PLACEHOLDER_RE.finditer(value))
        stripped = _PLACEHOLDER_RE.sub("", value)
        if "{{" in stripped or "}}" in stripped:
            issues.append(
                WorkflowIssue(path, "template_syntax", "unbalanced template braces")
            )
            return
        for match in matches:
            issues.extend(
                _validate_template_expression(
                    match.group(1),
                    path,
                    node_id,
                    node_ids,
                    allow_secrets=allow_secrets,
                )
            )
    elif isinstance(value, dict):
        for key, item in value.items():
            _validate_templates_in_value(
                item,
                f"{path}.{key}",
                node_id,
                node_ids,
                issues,
                allow_secrets=allow_secrets,
            )
    elif isinstance(value, list):
        for index, item in enumerate(value):
            _validate_templates_in_value(
                item,
                f"{path}[{index}]",
                node_id,
                node_ids,
                issues,
                allow_secrets=allow_secrets,
            )


def validate_template_string(
    value: str, *, node_id: str | None = None, node_ids: set[str] | None = None
) -> list[WorkflowIssue]:
    issues: list[WorkflowIssue] = []
    _validate_templates_in_value(value, "template", node_id, node_ids or set(), issues)
    return issues


def _lookup_path(
    context: Mapping[str, Any], segments: Sequence[tuple[str, int | None]]
) -> tuple[bool, Any]:
    current: Any = context
    for name, index in segments:
        if isinstance(current, Mapping):
            if name in current:
                current = current[name]
            elif name == "length" and not index:
                current = len(current)
            else:
                return False, None
        elif isinstance(current, (list, tuple, str)):
            if name == "length" and not index:
                current = len(current)
            else:
                return False, None
        else:
            return False, None
        if index is not None:
            if not isinstance(current, (list, tuple)) or index >= len(current):
                return False, None
            current = current[index]
    return True, current


def resolve_template_value(
    expression: str, context: Mapping[str, Any]
) -> tuple[bool, Any]:
    expr, separator, default = expression.partition("??")
    try:
        segments = _parse_path(expr.strip())
    except ValueError:
        return False, ""
    found, value = _lookup_path(context, segments)
    if found:
        return True, value
    if separator:
        return True, _parse_default(default)
    return False, ""


def resolve_templates(value: Any, context: Mapping[str, Any]) -> Any:
    """Resolve ``{{ path }}`` placeholders in strings/dicts/lists.

    A string consisting only of one placeholder returns the typed value; mixed
    strings substitute the string representation. Missing paths resolve to an
    empty string unless a default (``??``) is provided.
    """
    if isinstance(value, str):
        whole = _PLACEHOLDER_RE.fullmatch(value.strip())
        if whole:
            return resolve_template_value(whole.group(1), context)[1]

        def replace(match: re.Match[str]) -> str:
            found, resolved = resolve_template_value(match.group(1), context)
            if not found or resolved is None:
                return ""
            return str(resolved)

        return _PLACEHOLDER_RE.sub(replace, value)
    if isinstance(value, dict):
        return {key: resolve_templates(item, context) for key, item in value.items()}
    if isinstance(value, list):
        return [resolve_templates(item, context) for item in value]
    return value


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _validate_uuid(
    value: Any, path: str, issues: list[WorkflowIssue], required: bool
) -> None:
    if value is None and not required:
        return
    try:
        uuid.UUID(str(value))
    except (ValueError, TypeError, AttributeError):
        issues.append(WorkflowIssue(path, "uuid", "must be a valid UUID"))


def _validate_node_config(
    node_type: str,
    config: Any,
    path: str,
    node_id: str,
    node_ids: set[str],
    issues: list[WorkflowIssue],
) -> None:
    if not isinstance(config, dict):
        issues.append(WorkflowIssue(path, "config_type", "config must be an object"))
        return
    allowed = NODE_CONFIG_KEYS[node_type]
    for key in config:
        if key not in allowed:
            issues.append(
                WorkflowIssue(
                    f"{path}.{key}",
                    "unknown_config_key",
                    f"unknown config key '{key}' for {node_type}",
                )
            )
    if node_type == "http":
        non_header_config = {
            key: value for key, value in config.items() if key != "headers"
        }
        _validate_templates_in_value(non_header_config, path, node_id, node_ids, issues)
        if isinstance(config.get("headers"), dict):
            _validate_templates_in_value(
                config["headers"],
                f"{path}.headers",
                node_id,
                node_ids,
                issues,
                allow_secrets=True,
            )
    else:
        _validate_templates_in_value(config, path, node_id, node_ids, issues)

    if node_type == "rewrite":
        mode = config.get("mode", "auto")
        if mode not in ("auto", "follow_up", "dictionary"):
            issues.append(
                WorkflowIssue(f"{path}.mode", "invalid_value", "invalid rewrite mode")
            )
    elif node_type == "search":
        mode = config.get("mode", "hybrid")
        if mode not in ("hybrid", "vector", "lexical"):
            issues.append(
                WorkflowIssue(f"{path}.mode", "invalid_value", "invalid search mode")
            )
        limit = config.get("limit", 5)
        if not _is_int(limit) or not 1 <= limit <= MAX_RESULTS:
            issues.append(
                WorkflowIssue(
                    f"{path}.limit", "range", f"limit must be 1..{MAX_RESULTS}"
                )
            )
        if "filters" in config and not isinstance(config["filters"], dict):
            issues.append(
                WorkflowIssue(f"{path}.filters", "type", "filters must be an object")
            )
        for flag in ("rewrite", "rerank"):
            if flag in config and not isinstance(config[flag], bool):
                issues.append(
                    WorkflowIssue(f"{path}.{flag}", "type", f"{flag} must be a boolean")
                )
    elif node_type == "filter":
        conditions = config.get("conditions")
        if not isinstance(conditions, list) or not conditions:
            issues.append(
                WorkflowIssue(
                    f"{path}.conditions",
                    "type",
                    "conditions must be a non-empty list",
                )
            )
        else:
            for index, condition in enumerate(conditions):
                cpath = f"{path}.conditions[{index}]"
                if not isinstance(condition, dict):
                    issues.append(
                        WorkflowIssue(cpath, "type", "condition must be an object")
                    )
                    continue
                allowed_condition = {"field", "op", "value"}
                for key in condition:
                    if key not in allowed_condition:
                        issues.append(
                            WorkflowIssue(
                                f"{cpath}.{key}",
                                "unknown_config_key",
                                f"unknown filter condition key '{key}'",
                            )
                        )
                if (
                    not isinstance(condition.get("field"), str)
                    or not condition["field"].strip()
                ):
                    issues.append(
                        WorkflowIssue(f"{cpath}.field", "type", "field is required")
                    )
                if condition.get("op") not in FILTER_OPS:
                    issues.append(
                        WorkflowIssue(
                            f"{cpath}.op", "invalid_value", "unknown filter operator"
                        )
                    )
                if (
                    condition.get("op") not in (None, "exists")
                    and "value" not in condition
                ):
                    issues.append(
                        WorkflowIssue(f"{cpath}.value", "required", "value is required")
                    )
        match = config.get("match", "all")
        if match not in ("all", "any"):
            issues.append(
                WorkflowIssue(f"{path}.match", "invalid_value", "match must be all/any")
            )
        max_results = config.get("max_results", DEFAULT_MAX_RESULTS)
        if not _is_int(max_results) or not 1 <= max_results <= MAX_RESULTS:
            issues.append(
                WorkflowIssue(
                    f"{path}.max_results",
                    "range",
                    f"max_results must be 1..{MAX_RESULTS}",
                )
            )
    elif node_type == "condition":
        if "left" not in config:
            issues.append(
                WorkflowIssue(f"{path}.left", "required", "left operand is required")
            )
        op = config.get("op")
        if op not in CONDITION_OPS:
            issues.append(
                WorkflowIssue(
                    f"{path}.op", "invalid_value", "unknown condition operator"
                )
            )
        if (
            op not in (None, "is_empty", "not_empty", "truthy")
            and "right" not in config
        ):
            issues.append(
                WorkflowIssue(f"{path}.right", "required", "right operand is required")
            )
    elif node_type == "rerank":
        top_k = config.get("top_k", 5)
        if not _is_int(top_k) or not 1 <= top_k <= MAX_RESULTS:
            issues.append(
                WorkflowIssue(
                    f"{path}.top_k", "range", f"top_k must be 1..{MAX_RESULTS}"
                )
            )
    elif node_type == "generate":
        max_tokens = config.get("max_tokens", 320)
        if not _is_int(max_tokens) or not 1 <= max_tokens <= 1024:
            issues.append(
                WorkflowIssue(
                    f"{path}.max_tokens", "range", "max_tokens must be 1..1024"
                )
            )
        temperature = config.get("temperature", 0)
        if (
            isinstance(temperature, bool)
            or not isinstance(temperature, (int, float))
            or not 0 <= temperature <= 1
        ):
            issues.append(
                WorkflowIssue(
                    f"{path}.temperature", "range", "temperature must be 0..1"
                )
            )
        if (
            "system_prompt" in config
            and config["system_prompt"] is not None
            and not isinstance(config["system_prompt"], str)
        ):
            issues.append(
                WorkflowIssue(
                    f"{path}.system_prompt",
                    "type",
                    "system_prompt must be a string or null",
                )
            )
        if "include_history" in config and not isinstance(
            config["include_history"], bool
        ):
            issues.append(
                WorkflowIssue(
                    f"{path}.include_history",
                    "type",
                    "include_history must be a boolean",
                )
            )
    elif node_type == "http":
        method = config.get("method", "GET")
        if method not in HTTP_METHODS:
            issues.append(
                WorkflowIssue(f"{path}.method", "invalid_value", "invalid HTTP method")
            )
        url = config.get("url")
        if not isinstance(url, str) or not url.strip():
            issues.append(WorkflowIssue(f"{path}.url", "required", "url is required"))
        elif "\r" in url or "\n" in url:
            issues.append(
                WorkflowIssue(
                    f"{path}.url", "invalid_value", "url must not contain newlines"
                )
            )
        elif not _PLACEHOLDER_RE.search(url):
            try:
                parsed = urlsplit(url.strip())
                host = (parsed.hostname or "").rstrip(".").lower()
                _ = parsed.port
                if (
                    parsed.scheme.lower() not in ("http", "https")
                    or not host
                    or parsed.username is not None
                    or parsed.password is not None
                ):
                    raise ValueError("invalid url")
                if host in ("localhost", "localhost.localdomain") or host.endswith(
                    (".localhost", ".local", ".internal")
                ):
                    issues.append(
                        WorkflowIssue(
                            f"{path}.url",
                            "invalid_value",
                            "local hostnames are not allowed",
                        )
                    )
            except ValueError:
                issues.append(
                    WorkflowIssue(
                        f"{path}.url",
                        "invalid_value",
                        "url must be a valid http or https URL without credentials",
                    )
                )
        headers = config.get("headers")
        if headers is not None:
            if not isinstance(headers, dict):
                issues.append(
                    WorkflowIssue(
                        f"{path}.headers",
                        "type",
                        "headers must map strings to strings",
                    )
                )
            else:
                seen_headers: set[str] = set()
                for raw_name, raw_value in headers.items():
                    if not isinstance(raw_name, str) or not isinstance(raw_value, str):
                        issues.append(
                            WorkflowIssue(
                                f"{path}.headers",
                                "type",
                                "headers must map strings to strings",
                            )
                        )
                        break
                    if not http_tools.HEADER_NAME_RE.fullmatch(raw_name):
                        issues.append(
                            WorkflowIssue(
                                f"{path}.headers.{raw_name}",
                                "invalid_value",
                                "invalid HTTP header name",
                            )
                        )
                    elif http_tools.is_forbidden_request_header(raw_name):
                        issues.append(
                            WorkflowIssue(
                                f"{path}.headers.{raw_name}",
                                "invalid_value",
                                f"request header '{raw_name}' is not allowed",
                            )
                        )
                    if raw_name.lower() in seen_headers:
                        issues.append(
                            WorkflowIssue(
                                f"{path}.headers.{raw_name}",
                                "invalid_value",
                                "duplicate HTTP header name",
                            )
                        )
                    seen_headers.add(raw_name.lower())
                    if "\r" in raw_value or "\n" in raw_value:
                        issues.append(
                            WorkflowIssue(
                                f"{path}.headers.{raw_name}",
                                "invalid_value",
                                "HTTP header value must not contain newlines",
                            )
                        )
                    elif len(raw_value) > 8192:
                        issues.append(
                            WorkflowIssue(
                                f"{path}.headers.{raw_name}",
                                "range",
                                "HTTP header value is too long",
                            )
                        )
        if "body" in config:
            if not isinstance(config["body"], str):
                issues.append(
                    WorkflowIssue(f"{path}.body", "type", "body must be a string")
                )
            elif (
                len(config["body"].encode("utf-8")) > http_tools.MAX_HTTP_REQUEST_BYTES
            ):
                issues.append(
                    WorkflowIssue(
                        f"{path}.body",
                        "range",
                        "HTTP request body exceeds 256 KB",
                    )
                )
        timeout_ms = config.get("timeout_ms", http_tools.DEFAULT_HTTP_TIMEOUT_MS)
        if (
            not _is_int(timeout_ms)
            or not 1 <= timeout_ms <= http_tools.MAX_HTTP_TIMEOUT_MS
        ):
            issues.append(
                WorkflowIssue(
                    f"{path}.timeout_ms",
                    "range",
                    f"http timeout_ms must be 1..{http_tools.MAX_HTTP_TIMEOUT_MS}",
                )
            )
        auth = config.get("auth")
        if auth is not None and (
            not isinstance(auth, dict)
            or auth.get("type") != "bearer"
            or not isinstance(auth.get("secret_ref"), str)
            or not http_tools.HTTP_SECRET_NAME_RE.fullmatch(auth["secret_ref"].strip())
        ):
            issues.append(
                WorkflowIssue(
                    f"{path}.auth",
                    "type",
                    "auth must be null or bearer with secret_ref",
                )
            )
    elif node_type == "reply":
        reply_format = config.get("format", "auto")
        if reply_format not in REPLY_FORMATS:
            issues.append(
                WorkflowIssue(f"{path}.format", "invalid_value", "invalid reply format")
            )
        if "text" in config and not isinstance(config["text"], str):
            issues.append(
                WorkflowIssue(f"{path}.text", "type", "reply text must be a string")
            )
        if reply_format == "text" and (
            not isinstance(config.get("text"), str)
            or not config.get("text", "").strip()
        ):
            issues.append(
                WorkflowIssue(
                    f"{path}.text",
                    "required",
                    "text is required when format is text",
                )
            )


def collect_validation_issues(
    definition: Any,
    *,
    expected_workspace_id: uuid.UUID | None = None,
    expected_collection_id: uuid.UUID | None = None,
) -> list[WorkflowIssue]:
    issues: list[WorkflowIssue] = []
    if not isinstance(definition, dict):
        return [WorkflowIssue("", "type", "workflow definition must be an object")]

    if definition.get("schema_version") != SCHEMA_VERSION:
        issues.append(
            WorkflowIssue(
                "schema_version",
                "unsupported_version",
                f"schema_version must be '{SCHEMA_VERSION}'",
            )
        )
    _validate_uuid(definition.get("id"), "id", issues, required=False)
    _validate_uuid(definition.get("workspace_id"), "workspace_id", issues, True)
    _validate_uuid(definition.get("collection_id"), "collection_id", issues, True)
    if expected_workspace_id is not None and str(
        definition.get("workspace_id")
    ) not in {str(expected_workspace_id)}:
        issues.append(
            WorkflowIssue(
                "workspace_id", "ownership", "workflow workspace does not match"
            )
        )
    if expected_collection_id is not None and str(
        definition.get("collection_id")
    ) not in {str(expected_collection_id)}:
        issues.append(
            WorkflowIssue(
                "collection_id", "ownership", "workflow collection does not match"
            )
        )
    name = definition.get("name")
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 120:
        issues.append(WorkflowIssue("name", "length", "name must be 1..120 characters"))
    description = definition.get("description", "")
    if not isinstance(description, str) or len(description) > 1000:
        issues.append(
            WorkflowIssue(
                "description", "length", "description must be at most 1000 characters"
            )
        )
    if "enabled" in definition and not isinstance(definition["enabled"], bool):
        issues.append(WorkflowIssue("enabled", "type", "enabled must be a boolean"))
    if "version" in definition and (
        not _is_int(definition["version"]) or definition["version"] < 1
    ):
        issues.append(
            WorkflowIssue("version", "range", "version must be a positive integer")
        )

    limits = definition.get("limits", {})
    if not isinstance(limits, dict):
        issues.append(WorkflowIssue("limits", "type", "limits must be an object"))
        limits = {}
    else:
        for key in limits:
            if key not in {"timeout_ms", "max_steps", "max_results"}:
                issues.append(
                    WorkflowIssue(f"limits.{key}", "unknown_key", "unknown limits key")
                )
        timeout_ms = limits.get("timeout_ms", DEFAULT_WORKFLOW_TIMEOUT_MS)
        if not _is_int(timeout_ms) or not 1 <= timeout_ms <= MAX_WORKFLOW_TIMEOUT_MS:
            issues.append(
                WorkflowIssue(
                    "limits.timeout_ms",
                    "range",
                    f"timeout_ms must be 1..{MAX_WORKFLOW_TIMEOUT_MS}",
                )
            )
        max_steps = limits.get("max_steps")
        if max_steps is not None and (
            not _is_int(max_steps) or not 1 <= max_steps <= MAX_STEPS
        ):
            issues.append(
                WorkflowIssue(
                    "limits.max_steps",
                    "range",
                    f"max_steps must be 1..{MAX_STEPS}",
                )
            )
        max_results = limits.get("max_results", DEFAULT_MAX_RESULTS)
        if not _is_int(max_results) or not 1 <= max_results <= MAX_RESULTS:
            issues.append(
                WorkflowIssue(
                    "limits.max_results",
                    "range",
                    f"max_results must be 1..{MAX_RESULTS}",
                )
            )

    nodes = definition.get("nodes")
    node_map: dict[str, dict[str, Any]] = {}
    input_nodes: list[str] = []
    reply_nodes: list[str] = []
    if not isinstance(nodes, list) or not nodes:
        issues.append(WorkflowIssue("nodes", "type", "nodes must be a non-empty list"))
        nodes = []
    elif len(nodes) > MAX_NODES:
        issues.append(
            WorkflowIssue("nodes", "limit", f"at most {MAX_NODES} nodes are allowed")
        )
    node_ids: set[str] = set()
    pending_config_checks: list[tuple[str, dict[str, Any], str, str]] = []
    for index, node in enumerate(nodes):
        path = f"nodes[{index}]"
        if not isinstance(node, dict):
            issues.append(WorkflowIssue(path, "type", "node must be an object"))
            continue
        node_id = node.get("id")
        if not isinstance(node_id, str) or not _NODE_ID_RE.match(node_id):
            issues.append(
                WorkflowIssue(
                    f"{path}.id",
                    "invalid_id",
                    "node id must match [a-zA-Z][a-zA-Z0-9_-]{0,39}",
                )
            )
        elif node_id in node_ids:
            issues.append(
                WorkflowIssue(f"{path}.id", "duplicate_id", "duplicate node id")
            )
        else:
            node_ids.add(node_id)
            node_map[node_id] = node
        node_type = node.get("type")
        if node_type not in NODE_TYPES:
            issues.append(
                WorkflowIssue(
                    f"{path}.type", "invalid_type", f"unknown node type: {node_type}"
                )
            )
            continue
        for key in node:
            if key not in {
                "id",
                "type",
                "label",
                "config",
                "timeout_ms",
                "on_error",
            }:
                issues.append(
                    WorkflowIssue(
                        f"{path}.{key}", "unknown_key", f"unknown node key '{key}'"
                    )
                )
        if "label" in node and (
            not isinstance(node["label"], str) or len(node["label"]) > 120
        ):
            issues.append(
                WorkflowIssue(
                    f"{path}.label", "length", "label must be at most 120 characters"
                )
            )
        if "timeout_ms" in node and (
            not _is_int(node["timeout_ms"])
            or not 1 <= node["timeout_ms"] <= MAX_WORKFLOW_TIMEOUT_MS
        ):
            issues.append(
                WorkflowIssue(
                    f"{path}.timeout_ms",
                    "range",
                    f"timeout_ms must be 1..{MAX_WORKFLOW_TIMEOUT_MS}",
                )
            )
        if node.get("on_error", "fail") not in ("fail", "continue", "skip"):
            issues.append(
                WorkflowIssue(
                    f"{path}.on_error",
                    "invalid_value",
                    "on_error must be fail, continue or skip",
                )
            )
        if node_type == "input":
            input_nodes.append(node_id)
        if node_type == "reply":
            reply_nodes.append(node_id)
        if isinstance(node_id, str):
            pending_config_checks.append(
                (node_type, node.get("config", {}), f"{path}.config", node_id)
            )

    for node_type, config, path, node_id in pending_config_checks:
        _validate_node_config(
            node_type,
            config,
            path,
            node_id,
            node_ids,
            issues,
        )

    if len(input_nodes) != 1:
        issues.append(
            WorkflowIssue(
                "nodes", "input_count", "workflow must contain exactly one input node"
            )
        )
    if not reply_nodes:
        issues.append(
            WorkflowIssue(
                "nodes", "reply_count", "workflow must contain at least one reply node"
            )
        )
    entry = definition.get("entry")
    if (
        not isinstance(entry, str)
        or entry not in node_map
        or node_map[entry].get("type") != "input"
    ):
        issues.append(
            WorkflowIssue(
                "entry", "entry", "entry must reference the unique input node"
            )
        )
        entry = input_nodes[0] if input_nodes else None

    edges = definition.get("edges")
    if not isinstance(edges, list):
        issues.append(WorkflowIssue("edges", "type", "edges must be a list"))
        edges = []
    elif len(edges) > MAX_EDGES:
        issues.append(
            WorkflowIssue("edges", "limit", f"at most {MAX_EDGES} edges are allowed")
        )
    edge_ids: set[str] = set()
    valid_edges: list[dict[str, Any]] = []
    incoming: dict[str, list[str]] = {node_id: [] for node_id in node_map}
    outgoing: dict[str, list[str]] = {node_id: [] for node_id in node_map}
    for index, edge in enumerate(edges):
        path = f"edges[{index}]"
        if not isinstance(edge, dict):
            issues.append(WorkflowIssue(path, "type", "edge must be an object"))
            continue
        for key in edge:
            if key not in {"id", "source", "source_port", "target", "target_port"}:
                issues.append(
                    WorkflowIssue(
                        f"{path}.{key}", "unknown_key", f"unknown edge key '{key}'"
                    )
                )
        edge_id = edge.get("id")
        if not isinstance(edge_id, str) or not edge_id:
            issues.append(
                WorkflowIssue(f"{path}.id", "invalid_id", "edge id is required")
            )
            continue
        if edge_id in edge_ids:
            issues.append(
                WorkflowIssue(f"{path}.id", "duplicate_id", "duplicate edge id")
            )
            continue
        edge_ids.add(edge_id)
        source = edge.get("source")
        target = edge.get("target")
        if source not in node_map:
            issues.append(
                WorkflowIssue(f"{path}.source", "unknown_node", "unknown source node")
            )
            continue
        if target not in node_map:
            issues.append(
                WorkflowIssue(f"{path}.target", "unknown_node", "unknown target node")
            )
            continue
        source_type = node_map[source].get("type")
        target_type = node_map[target].get("type")
        source_ports = NODE_OUTPUT_PORTS.get(str(source_type), ())
        source_port = edge.get("source_port", "out")
        if source_port not in source_ports:
            issues.append(
                WorkflowIssue(
                    f"{path}.source_port",
                    "invalid_port",
                    f"node {source} has no output port '{source_port}'",
                )
            )
            continue
        target_port = edge.get("target_port", "in")
        if target_type == "input":
            issues.append(
                WorkflowIssue(
                    f"{path}.target",
                    "invalid_target",
                    "input node cannot have incoming edges",
                )
            )
            continue
        if target_port != "in":
            issues.append(
                WorkflowIssue(
                    f"{path}.target_port",
                    "invalid_port",
                    "target_port must be 'in'",
                )
            )
            continue
        clean_edge = {
            "id": edge_id,
            "source": source,
            "source_port": source_port,
            "target": target,
            "target_port": "in",
        }
        valid_edges.append(clean_edge)
        incoming[target].append(edge_id)
        outgoing[source].append(edge_id)

    for node_id, node in node_map.items():
        if node.get("type") == "input":
            continue
        if len(incoming[node_id]) > 1:
            issues.append(
                WorkflowIssue(
                    f"nodes.{node_id}",
                    "multiple_inputs",
                    "non-input nodes may have at most one incoming edge",
                )
            )
        if node.get("type") != "input" and not incoming[node_id]:
            issues.append(
                WorkflowIssue(
                    f"nodes.{node_id}",
                    "missing_input",
                    "node must have an incoming edge",
                )
            )
    for node_id, node in node_map.items():
        node_type = node.get("type")
        out_edges = [e for e in valid_edges if e["source"] == node_id]
        if node_type == "condition":
            ports = sorted(e["source_port"] for e in out_edges)
            if ports != ["false", "true"]:
                issues.append(
                    WorkflowIssue(
                        f"nodes.{node_id}",
                        "condition_ports",
                        "condition must have exactly one true and one false edge",
                    )
                )
        elif node_type == "reply":
            if out_edges:
                issues.append(
                    WorkflowIssue(
                        f"nodes.{node_id}",
                        "reply_outgoing",
                        "reply node must not have outgoing edges",
                    )
                )
        elif len(out_edges) > 1:
            issues.append(
                WorkflowIssue(
                    f"nodes.{node_id}",
                    "multiple_outputs",
                    "only condition nodes may have two outgoing edges",
                )
            )
        elif node_type != "input" and not out_edges and node_type != "reply":
            issues.append(
                WorkflowIssue(
                    f"nodes.{node_id}",
                    "non_terminal_leaf",
                    "every terminal leaf must be a reply node",
                )
            )

    # Cycles and reachability over valid edges.
    if not issues and entry in node_map:
        indegree = {node_id: 0 for node_id in node_map}
        adjacency: dict[str, list[str]] = {node_id: [] for node_id in node_map}
        for edge in valid_edges:
            adjacency[edge["source"]].append(edge["target"])
            indegree[edge["target"]] += 1
        order_index = {node_id: idx for idx, node_id in enumerate(node_map)}
        ready = sorted(
            (node_id for node_id, degree in indegree.items() if degree == 0),
            key=lambda node_id: order_index[node_id],
        )
        visited: list[str] = []
        while ready:
            current = ready.pop(0)
            visited.append(current)
            for target in adjacency[current]:
                indegree[target] -= 1
                if indegree[target] == 0:
                    ready.append(target)
                    ready.sort(key=lambda node_id: order_index[node_id])
        if len(visited) != len(node_map):
            issues.append(
                WorkflowIssue("edges", "cycle", "workflow graph contains a cycle")
            )
        else:
            reachable = {entry}
            stack = [entry]
            while stack:
                current = stack.pop()
                for target in adjacency[current]:
                    if target not in reachable:
                        reachable.add(target)
                        stack.append(target)
            for node_id in node_map:
                if node_id not in reachable:
                    issues.append(
                        WorkflowIssue(
                            f"nodes.{node_id}",
                            "unreachable",
                            "node is not reachable from entry",
                        )
                    )
    return issues


def validate_workflow(
    definition: Any,
    *,
    expected_workspace_id: uuid.UUID | None = None,
    expected_collection_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    issues = collect_validation_issues(
        definition,
        expected_workspace_id=expected_workspace_id,
        expected_collection_id=expected_collection_id,
    )
    if issues:
        raise WorkflowValidationError(issues)
    return definition


def _topological_order(definition: dict[str, Any]) -> list[dict[str, Any]]:
    nodes = definition["nodes"]
    node_map = {node["id"]: node for node in nodes}
    order_index = {node["id"]: idx for idx, node in enumerate(nodes)}
    indegree = {node_id: 0 for node_id in node_map}
    adjacency: dict[str, list[str]] = {node_id: [] for node_id in node_map}
    for edge in definition.get("edges", []):
        adjacency[edge["source"]].append(edge["target"])
        indegree[edge["target"]] += 1
    ready = sorted(
        (node_id for node_id, degree in indegree.items() if degree == 0),
        key=lambda node_id: order_index[node_id],
    )
    ordered: list[dict[str, Any]] = []
    while ready:
        current = ready.pop(0)
        ordered.append(node_map[current])
        for target in adjacency[current]:
            indegree[target] -= 1
            if indegree[target] == 0:
                ready.append(target)
                ready.sort(key=lambda node_id: order_index[node_id])
    return ordered


# ---------------------------------------------------------------------------
# Built-in node handlers: input, condition, reply
# ---------------------------------------------------------------------------


def _handle_input(node: dict[str, Any], context: NodeContext) -> NodeExecution:
    trigger = context.trigger
    if not isinstance(trigger, dict):
        raise WorkflowNodeError("invalid_input", "trigger must be an object")
    query = trigger.get("query")
    if not isinstance(query, str) or not query.strip():
        raise WorkflowNodeError("invalid_input", "query must be a non-empty string")
    query = query.strip()
    if len(query) > 2000:
        raise WorkflowNodeError("invalid_input", "query must be at most 2000 chars")
    filters = trigger.get("filters", {})
    if not isinstance(filters, dict):
        raise WorkflowNodeError("invalid_input", "filters must be an object")
    variables = trigger.get("variables", {})
    if not isinstance(variables, dict):
        raise WorkflowNodeError("invalid_input", "variables must be an object")
    encoded = json.dumps(variables, ensure_ascii=False)
    if len(encoded.encode("utf-8")) > 8192:
        raise WorkflowNodeError("invalid_input", "variables exceed 8 KB")
    conversation_id = trigger.get("conversation_id")
    return NodeExecution(
        output={
            "query": query,
            "filters": filters,
            "conversation_id": conversation_id,
            "variables": variables,
        }
    )


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _evaluate_condition(left: Any, op: str, right: Any) -> bool:
    if op == "eq":
        if isinstance(left, bool) != isinstance(right, bool):
            return False
        return left == right
    if op == "ne":
        if isinstance(left, bool) != isinstance(right, bool):
            return True
        return left != right
    if op in ("gt", "gte", "lt", "lte"):
        if not (
            (_is_number(left) and _is_number(right))
            or (isinstance(left, str) and isinstance(right, str))
        ):
            return False
        if op == "gt":
            return left > right
        if op == "gte":
            return left >= right
        if op == "lt":
            return left < right
        return left <= right
    if op == "contains":
        if isinstance(left, str) and isinstance(right, str):
            return right in left
        if isinstance(left, (list, tuple)):
            return right in left
        if isinstance(left, dict):
            return right in left
        return False
    if op == "starts_with":
        return (
            isinstance(left, str) and isinstance(right, str) and left.startswith(right)
        )
    if op == "ends_with":
        return isinstance(left, str) and isinstance(right, str) and left.endswith(right)
    if op == "is_empty":
        return left in (None, "", [], {})
    if op == "not_empty":
        return left not in (None, "", [], {})
    if op == "in":
        if isinstance(right, str) and isinstance(left, str):
            return left in right
        if isinstance(right, (list, tuple, dict)):
            return left in right
        return False
    if op == "truthy":
        return bool(left)
    return False


def _handle_condition(node: dict[str, Any], context: NodeContext) -> NodeExecution:
    config = node.get("config", {})
    resolved = resolve_templates(config, context.template_context())
    left = resolved.get("left")
    right = resolved.get("right")
    result = _evaluate_condition(left, str(resolved.get("op")), right)
    return NodeExecution(
        output={"result": result}, branch="true" if result else "false"
    )


def _handle_reply(node: dict[str, Any], context: NodeContext) -> NodeExecution:
    config = node.get("config", {})
    reply_format = config.get("format", "auto")
    upstream = context.input
    if reply_format == "text":
        text = resolve_templates(config.get("text", ""), context.template_context())
        return NodeExecution(output={"status": "ok", "text": str(text)})
    if reply_format == "json":
        return NodeExecution(output=upstream)
    if reply_format == "answer":
        if not isinstance(upstream, dict) or "answer" not in upstream:
            raise WorkflowNodeError(
                "invalid_input", "reply format 'answer' requires an answer input"
            )
        return NodeExecution(output=upstream)
    # auto
    if (
        isinstance(upstream, dict)
        and isinstance(upstream.get("status"), str)
        and ("answer" in upstream or "results" in upstream)
    ):
        return NodeExecution(output=upstream)
    if isinstance(upstream, dict) and isinstance(upstream.get("results"), list):
        return NodeExecution(
            output={
                "status": "results_only",
                "text": "در حال حاضر امکان تولید پاسخ نیست؛ نتایج مرتبط در ادامه آمده است.",
                "results": upstream["results"],
            }
        )
    if isinstance(config.get("text"), str) and config["text"].strip():
        text = resolve_templates(config["text"], context.template_context())
        return NodeExecution(output={"status": "ok", "text": str(text)})
    if upstream is None:
        return NodeExecution(output={"status": "ok", "text": ""})
    if isinstance(upstream, str):
        return NodeExecution(output={"status": "ok", "text": upstream})
    return NodeExecution(output=upstream)


def _history_pairs(conversation: Any) -> list[tuple[str, str]]:
    if isinstance(conversation, dict):
        raw = conversation.get("messages", [])
    elif isinstance(conversation, (list, tuple)):
        raw = conversation
    else:
        return []
    if not isinstance(raw, (list, tuple)):
        return []
    pairs: list[tuple[str, str]] = []
    for item in raw:
        if isinstance(item, dict):
            role = item.get("role")
            content = item.get("content")
        elif isinstance(item, (list, tuple)) and len(item) == 2:
            role, content = item
        else:
            role = getattr(item, "role", None)
            content = getattr(item, "content", None)
        if (
            role in ("user", "assistant", "system")
            and isinstance(content, str)
            and content.strip()
        ):
            pairs.append((str(role), content))
    return pairs


def _conversation_messages(context: NodeContext) -> list[ChatMessage]:
    return [
        ChatMessage(role=role, content=content)  # type: ignore[arg-type]
        for role, content in _history_pairs(context.conversation)
    ]


def _step_query(context: NodeContext) -> str:
    if (
        isinstance(context.input, dict)
        and isinstance(context.input.get("query"), str)
        and context.input["query"].strip()
    ):
        return context.input["query"]
    if isinstance(context.input, str) and context.input.strip():
        return context.input
    for step in reversed(list(context.steps.values())):
        output = step.get("output")
        if (
            isinstance(output, dict)
            and isinstance(output.get("query"), str)
            and output["query"].strip()
        ):
            return output["query"]
    if isinstance(context.trigger, dict) and isinstance(
        context.trigger.get("query"), str
    ):
        return context.trigger["query"]
    raise WorkflowNodeError("invalid_input", "query is required")


def _extract_results_input(context: NodeContext) -> list[Any]:
    payload = context.input
    if isinstance(payload, dict):
        if isinstance(payload.get("results"), list):
            return list(payload["results"])
        if isinstance(payload.get("sources"), list):
            return list(payload["sources"])
    if isinstance(payload, list):
        return list(payload)
    # A node after a condition receives the condition result; reuse the most
    # recent upstream Results/Answer payload from the step context.
    for step in reversed(list(context.steps.values())):
        output = step.get("output") if isinstance(step, dict) else None
        if isinstance(output, dict):
            if isinstance(output.get("results"), list):
                return list(output["results"])
            if isinstance(output.get("sources"), list):
                return list(output["sources"])
    raise WorkflowNodeError(
        "invalid_input", "node requires results or answer sources input"
    )


def _workflow_max_results(context: NodeContext) -> int:
    limits = context.workflow.get("limits", {})
    if isinstance(limits, dict):
        value = limits.get("max_results", DEFAULT_MAX_RESULTS)
        if _is_int(value):
            return min(max(int(value), 1), MAX_RESULTS)
    return DEFAULT_MAX_RESULTS


def _handle_rewrite(node: dict[str, Any], context: NodeContext) -> NodeExecution:
    raw_query = _step_query(context)
    config = node.get("config", {})
    mode = config.get("mode", "auto")
    pairs = _history_pairs(context.conversation)
    follow_up_result = None
    if mode in ("auto", "follow_up") and pairs:
        follow_up_result = rewrite_follow_up(raw_query, pairs)
    is_follow_up = bool(follow_up_result and follow_up_result.is_follow_up)
    base_query = (
        follow_up_result.rewritten_query
        if follow_up_result is not None and is_follow_up
        else raw_query
    )
    dictionary_result = rewrite_query(base_query)
    return NodeExecution(
        output={
            "original_query": raw_query,
            "query": dictionary_result.embedding_text or dictionary_result.rewritten,
            "rewritten": dictionary_result.rewritten,
            "added_terms": list(dictionary_result.added_terms),
            "is_follow_up": is_follow_up,
        }
    )


def _handle_search(node: dict[str, Any], context: NodeContext) -> NodeExecution:
    if context.conn is None or context.collection_id is None:
        raise WorkflowNodeError(
            "configuration_error",
            "search node requires a database connection and collection",
        )
    if context.workspace_id is None:
        raise WorkflowNodeError(
            "configuration_error", "search node requires a workspace"
        )
    config = resolve_templates(node.get("config", {}), context.template_context())
    if not isinstance(config, dict):
        raise WorkflowNodeError("invalid_config", "search config must be an object")
    query = _step_query(context)
    filters: dict[str, Any] = {}
    if isinstance(context.input, dict) and isinstance(
        context.input.get("filters"), dict
    ):
        filters.update(context.input["filters"])
    if isinstance(context.trigger, dict) and isinstance(
        context.trigger.get("filters"), dict
    ):
        filters.update(context.trigger["filters"])
    if isinstance(config.get("filters"), dict):
        filters.update(config["filters"])
    limit = config.get("limit", 5)
    if not _is_int(limit) or not 1 <= limit <= MAX_RESULTS:
        raise WorkflowNodeError("invalid_config", "search limit is invalid")
    limit = min(int(limit), _workflow_max_results(context))
    mode = config.get("mode", "hybrid")
    if mode not in ("hybrid", "vector", "lexical"):
        raise WorkflowNodeError("invalid_config", "search mode is invalid")
    rewrite_ran = any(
        isinstance(node_entry, dict)
        and node_entry.get("type") == "rewrite"
        and node_entry.get("id") in context.steps
        for node_entry in context.workflow.get("nodes", [])
    )
    rewrite = config.get("rewrite", not rewrite_ran)
    if not isinstance(rewrite, bool):
        raise WorkflowNodeError("invalid_config", "search rewrite flag is invalid")
    rerank = config.get("rerank", False)
    if not isinstance(rerank, bool):
        raise WorkflowNodeError("invalid_config", "search rerank flag is invalid")
    if rerank and context.reranker is None:
        raise WorkflowNodeError(
            "reranker_unavailable", "rerank requires a configured reranker"
        )
    get_embedder = context.get_embedder or create_embedder
    started = time.perf_counter()
    results = execute_search(
        context.conn,
        context.collection_id,
        SearchRequest(
            query=query,
            filters=filters,
            limit=limit,
            mode=mode,
            rewrite=rewrite,
            rerank=rerank,
        ),
        get_embedder,
        allow_restricted=False,
        workspace_id=context.workspace_id,
        reranker=context.reranker if rerank else None,
    )
    latency_ms = (time.perf_counter() - started) * 1000.0
    items = [
        {
            "id": str(result.id),
            "external_id": result.external_id,
            "fields": result.fields,
            "score": float(result.score),
        }
        for result in results
    ]
    return NodeExecution(
        output={
            "results": items,
            "count": len(items),
            "query": query,
            "latency_ms": round(latency_ms, 3),
        }
    )


def _filter_lookup(item: Any, field: str) -> tuple[bool, Any]:
    if not isinstance(item, dict):
        return False, None
    if field in ("external_id", "score"):
        return field in item, item.get(field)
    if field.startswith("fields."):
        current: Any = item.get("fields", {})
        for part in field[7:].split("."):
            if isinstance(current, dict) and part in current:
                current = current[part]
            else:
                return False, None
        return True, current
    fields = item.get("fields")
    if isinstance(fields, dict) and field in fields:
        return True, fields[field]
    return False, None


def _handle_filter(node: dict[str, Any], context: NodeContext) -> NodeExecution:
    items = _extract_results_input(context)
    config = resolve_templates(node.get("config", {}), context.template_context())
    if not isinstance(config, dict):
        raise WorkflowNodeError("invalid_config", "filter config must be an object")
    conditions = config.get("conditions")
    if not isinstance(conditions, list) or not conditions:
        raise WorkflowNodeError("invalid_config", "filter condition list is required")
    match = config.get("match", "all")
    max_results = config.get("max_results", DEFAULT_MAX_RESULTS)
    if not _is_int(max_results) or not 1 <= max_results <= MAX_RESULTS:
        raise WorkflowNodeError("invalid_config", "filter max_results is invalid")
    max_results = min(int(max_results), _workflow_max_results(context))
    filtered: list[Any] = []
    for item in items:
        outcomes: list[bool] = []
        for condition in conditions:
            if not isinstance(condition, dict):
                raise WorkflowNodeError(
                    "invalid_config", "filter condition must be an object"
                )
            field = condition.get("field")
            op = condition.get("op")
            if not isinstance(field, str) or not isinstance(op, str):
                raise WorkflowNodeError(
                    "invalid_config", "filter condition field/op is required"
                )
            found, value = _filter_lookup(item, field)
            if op == "exists":
                outcomes.append(found and value is not None)
            elif op not in FILTER_OPS:
                raise WorkflowNodeError("invalid_config", "unknown filter operator")
            else:
                outcomes.append(
                    bool(
                        found and _evaluate_condition(value, op, condition.get("value"))
                    )
                )
        if all(outcomes) if match == "all" else any(outcomes):
            filtered.append(item)
            if len(filtered) >= max_results:
                break
    return NodeExecution(output={"results": filtered, "count": len(filtered)})


def _handle_rerank(node: dict[str, Any], context: NodeContext) -> NodeExecution:
    if context.reranker is None:
        raise WorkflowNodeError(
            "reranker_unavailable", "rerank node requires a configured reranker"
        )
    items = _extract_results_input(context)
    config = resolve_templates(node.get("config", {}), context.template_context())
    if not isinstance(config, dict):
        raise WorkflowNodeError("invalid_config", "rerank config must be an object")
    top_k = config.get("top_k", 5)
    if not _is_int(top_k) or not 1 <= top_k <= MAX_RESULTS:
        raise WorkflowNodeError("invalid_config", "rerank top_k is invalid")
    top_k = min(int(top_k), _workflow_max_results(context))
    if not items:
        return NodeExecution(output={"results": [], "count": 0})
    query = _step_query(context)
    documents: list[str] = []
    for item in items:
        fields = item.get("fields", {}) if isinstance(item, dict) else {}
        if isinstance(fields, dict):
            text = " | ".join(
                f"{key}: "
                + (
                    value
                    if isinstance(value, str)
                    else json.dumps(value, ensure_ascii=False, sort_keys=True)
                )
                for key, value in sorted(fields.items())
            )
        else:
            text = str(fields)
        documents.append(text[:1500])
    scores = context.reranker.rerank(query, documents)
    if len(scores) != len(items):
        raise WorkflowNodeError(
            "rerank_error", "reranker returned an unexpected number of scores"
        )
    ranked: list[dict[str, Any]] = []
    for item, score in zip(items, scores, strict=True):
        copied = dict(item) if isinstance(item, dict) else {"value": item}
        copied["score"] = float(score)
        ranked.append(copied)
    ranked.sort(
        key=lambda item: (
            -float(item.get("score", 0.0)),
            str(item.get("external_id", "") or item.get("id", "")),
        )
    )
    selected = ranked[:top_k]
    return NodeExecution(output={"results": selected, "count": len(selected)})


def _handle_generate(node: dict[str, Any], context: NodeContext) -> NodeExecution:
    if (
        context.conn is None
        or context.workspace_id is None
        or context.collection_id is None
    ):
        raise WorkflowNodeError(
            "configuration_error",
            "generate node requires database and collection context",
        )
    items = _extract_results_input(context)
    config = resolve_templates(node.get("config", {}), context.template_context())
    if not isinstance(config, dict):
        raise WorkflowNodeError("invalid_config", "generate config must be an object")
    max_tokens = config.get("max_tokens", 320)
    if not _is_int(max_tokens) or not 1 <= max_tokens <= 1024:
        raise WorkflowNodeError("invalid_config", "generate max_tokens is invalid")
    temperature = config.get("temperature", 0)
    if (
        isinstance(temperature, bool)
        or not isinstance(temperature, (int, float))
        or not 0 <= temperature <= 1
    ):
        raise WorkflowNodeError("invalid_config", "generate temperature is invalid")
    include_history = config.get("include_history", True)
    if not isinstance(include_history, bool):
        raise WorkflowNodeError("invalid_config", "generate include_history is invalid")
    system_prompt = config.get("system_prompt") or SYSTEM_PROMPT
    if not isinstance(system_prompt, str):
        raise WorkflowNodeError(
            "invalid_config", "generate system_prompt must be a string"
        )
    try:
        check_spend_limits(context.conn, context.workspace_id)
    except SpendLimitExceeded as exc:
        raise WorkflowNodeError("spend_limit", str(exc)) from exc

    source_results: list[SearchResult] = []
    for item in items[:5]:
        try:
            source_results.append(SearchResult.model_validate(item))
        except Exception as exc:
            raise WorkflowNodeError(
                "invalid_input", "generate node received invalid results"
            ) from exc
    sources = build_sources(source_results)
    query = _step_query(context)
    history = _conversation_messages(context) if include_history else None
    messages = build_messages(
        query, sources, history=history, system_prompt=system_prompt
    )
    if context.get_fallback_generator is not None:
        chain = context.get_fallback_generator()
    else:
        chain = create_workspace_fallback_generator(context.conn, context.workspace_id)
    usage_meta: dict[str, Any] = {}

    def record(payload: Any, outcome: Any, latency_ms: int) -> None:
        usage = usage_from_outcome(outcome, messages, payload.answer, latency_ms)
        record_usage(
            context.conn,  # type: ignore[arg-type]
            context.workspace_id,  # type: ignore[arg-type]
            context.collection_id,  # type: ignore[arg-type]
            usage,
            status=payload.status,
        )
        usage_meta.update(
            {
                "provider": usage.provider,
                "model": usage.model,
                "prompt_tokens": usage.prompt_tokens,
                "completion_tokens": usage.completion_tokens,
                "total_tokens": usage.total_tokens,
                "cost_usd": usage.cost_usd,
                "latency_ms": usage.latency_ms,
                "estimated": usage.estimated,
                "attempts": list(usage.attempts),
            }
        )

    payload = generate_answer(
        query,
        sources,
        messages,
        chain,
        on_trace=record,
        max_tokens=int(max_tokens),
        temperature=float(temperature),
    )
    return NodeExecution(
        output=payload.model_dump(mode="json"),
        usage=usage_meta or None,
    )


def _http_secret_names(value: Any) -> set[str]:
    names: set[str] = set()
    if not isinstance(value, str):
        return names
    for match in _PLACEHOLDER_RE.finditer(value):
        expr = match.group(1).partition("??")[0].strip()
        try:
            segments = _parse_path(expr)
        except ValueError:
            continue
        if segments and segments[0][0] == "secrets":
            if len(segments) != 2 or segments[1][1] is not None:
                raise WorkflowNodeError(
                    "invalid_config", "secret reference must be secrets.<name>"
                )
            if not http_tools.HTTP_SECRET_NAME_RE.fullmatch(segments[1][0]):
                raise WorkflowNodeError("invalid_config", "invalid HTTP secret name")
            names.add(segments[1][0])
    return names


def _resolve_http_secret_value(context: NodeContext, name: str) -> str:
    assert context.conn is not None and context.workspace_id is not None
    try:
        return http_tools.resolve_http_secret(context.conn, context.workspace_id, name)
    except LookupError as exc:
        raise WorkflowNodeError(
            "secret_not_found", f"HTTP secret '{name}' is not configured"
        ) from exc
    except ProviderConfigError as exc:
        raise WorkflowNodeError(
            "secret_unavailable", "HTTP secret could not be decrypted"
        ) from exc


def _handle_http(node: dict[str, Any], context: NodeContext) -> NodeExecution:
    if context.conn is None or context.workspace_id is None:
        raise WorkflowNodeError(
            "configuration_error",
            "http node requires a database connection and workspace",
        )
    raw_config = node.get("config", {})
    if not isinstance(raw_config, dict):
        raise WorkflowNodeError("invalid_config", "http config must be an object")
    base_config = resolve_templates(
        {key: value for key, value in raw_config.items() if key != "headers"},
        context.template_context(),
    )
    if not isinstance(base_config, dict):
        raise WorkflowNodeError("invalid_config", "http config must be an object")
    method = base_config.get("method", "GET")
    if not isinstance(method, str) or method not in HTTP_METHODS:
        raise WorkflowNodeError("invalid_config", "invalid HTTP method")
    url = base_config.get("url")
    if not isinstance(url, str) or not url.strip():
        raise WorkflowNodeError("invalid_config", "HTTP url is required")
    timeout_ms = base_config.get("timeout_ms", http_tools.DEFAULT_HTTP_TIMEOUT_MS)
    if not _is_int(timeout_ms) or not 1 <= timeout_ms <= http_tools.MAX_HTTP_TIMEOUT_MS:
        raise WorkflowNodeError("invalid_config", "invalid HTTP timeout_ms")
    body = base_config.get("body")
    if body is not None and not isinstance(body, str):
        raise WorkflowNodeError("invalid_config", "HTTP body must be a string")

    raw_headers = raw_config.get("headers") or {}
    if not isinstance(raw_headers, dict) or any(
        not isinstance(key, str) or not isinstance(value, str)
        for key, value in raw_headers.items()
    ):
        raise WorkflowNodeError("invalid_config", "HTTP headers must be strings")
    secret_names: set[str] = set()
    for value in raw_headers.values():
        secret_names.update(_http_secret_names(value))
    secrets_map = {
        name: _resolve_http_secret_value(context, name) for name in sorted(secret_names)
    }
    header_context = {
        **context.template_context(),
        "secrets": secrets_map,
    }
    resolved_headers = resolve_templates(raw_headers, header_context)
    if not isinstance(resolved_headers, dict):
        raise WorkflowNodeError("invalid_config", "HTTP headers must be strings")
    headers: dict[str, str] = {}
    for key, value in resolved_headers.items():
        if not isinstance(key, str) or not isinstance(value, str):
            raise WorkflowNodeError("invalid_config", "HTTP headers must be strings")
        headers[key] = value
    auth = base_config.get("auth")
    if auth is not None:
        if (
            not isinstance(auth, dict)
            or auth.get("type") != "bearer"
            or not isinstance(auth.get("secret_ref"), str)
        ):
            raise WorkflowNodeError("invalid_config", "invalid HTTP auth config")
        secret_ref = auth["secret_ref"].strip()
        if not http_tools.HTTP_SECRET_NAME_RE.fullmatch(secret_ref):
            raise WorkflowNodeError("invalid_config", "invalid HTTP secret_ref")
        secret = _resolve_http_secret_value(context, secret_ref)
        headers = {
            key: value
            for key, value in headers.items()
            if key.lower() != "authorization"
        }
        headers["Authorization"] = f"Bearer {secret}"
    try:
        allowlist = http_tools.get_http_allowlist(context.conn, context.workspace_id)
        result = http_tools.request_http(
            url.strip(),
            method=method,
            headers=headers,
            body=body.encode("utf-8") if body else None,
            timeout_ms=int(timeout_ms),
            allowlist=allowlist,
        )
    except LookupError as exc:
        raise WorkflowNodeError("configuration_error", "workspace not found") from exc
    except http_tools.HTTPFetchError as exc:
        raise WorkflowNodeError(exc.code, exc.message) from exc
    content_type = result.headers.get("content-type", "")
    charset_match = re.search(r"charset\s*=\s*([\w-]+)", content_type, re.IGNORECASE)
    charset = charset_match.group(1) if charset_match else "utf-8"
    try:
        body_text = result.body.decode(charset, errors="replace")
    except LookupError:
        body_text = result.body.decode("utf-8", errors="replace")
    parsed_json = None
    media_type = content_type.split(";", 1)[0].strip().lower()
    if media_type == "application/json" or media_type.endswith("+json"):
        try:
            parsed_json = json.loads(body_text)
        except (ValueError, TypeError):
            parsed_json = None
    return NodeExecution(
        output={
            "status_code": result.status_code,
            "headers": result.headers,
            "body_text": body_text,
            "json": parsed_json,
            "truncated": result.truncated,
            "elapsed_ms": result.elapsed_ms,
        }
    )


DEFAULT_HANDLERS: dict[str, NodeHandler] = {
    "input": _handle_input,
    "rewrite": _handle_rewrite,
    "search": _handle_search,
    "filter": _handle_filter,
    "condition": _handle_condition,
    "rerank": _handle_rerank,
    "generate": _handle_generate,
    "http": _handle_http,
    "reply": _handle_reply,
}


# ---------------------------------------------------------------------------
# Executor
# ---------------------------------------------------------------------------


class _NodeTimeout(Exception):
    pass


def _run_with_timeout(function: Callable[[], Any], timeout_seconds: float) -> Any:
    results: queue.Queue[tuple[bool, Any]] = queue.Queue(maxsize=1)

    def target() -> None:
        try:
            results.put((True, function()))
        except BaseException as exc:  # noqa: BLE001 - propagated to caller
            results.put((False, exc))

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    thread.join(timeout_seconds)
    if thread.is_alive():
        raise _NodeTimeout()
    succeeded, value = results.get_nowait()
    if not succeeded:
        raise value
    return value


def _sanitize_error(message: str) -> str:
    return " ".join(str(message).split())[:300]


def _trace_output_meta(output: Any) -> tuple[int, str]:
    """Return byte size and a value-free shape summary for a node output."""
    encoded = json.dumps(output, ensure_ascii=False, default=str)
    size = len(encoded.encode("utf-8"))
    if isinstance(output, dict):
        keys = sorted(str(key) for key in output)[:6]
        summary = f"object({len(output)} keys)"
        if keys:
            summary += ": " + ", ".join(keys)
    elif isinstance(output, list):
        summary = f"array({len(output)} items)"
    elif isinstance(output, str):
        summary = f"string({len(output)} chars)"
    elif output is None:
        summary = "null"
    else:
        summary = type(output).__name__
    return size, summary[:200]


def _trace_entry(
    node: dict[str, Any],
    status: str,
    started_at: str,
    duration_ms: float,
    *,
    error_code: str | None = None,
    error_message: str | None = None,
    output_bytes: int = 0,
    output_summary: str | None = None,
) -> dict[str, Any]:
    return {
        "node_id": node["id"],
        "type": node.get("type"),
        "status": status,
        "started_at": started_at,
        "duration_ms": round(duration_ms, 3),
        "error_code": error_code,
        "error_message": error_message,
        "output_bytes": output_bytes,
        "output_summary": output_summary,
    }


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


class WorkflowExecutor:
    """Deterministic DAG executor for schema version 1.0 workflows."""

    def __init__(
        self,
        handlers: Mapping[str, NodeHandler] | None = None,
        *,
        conn: psycopg.Connection | None = None,
        get_embedder: Callable[[], Embedder] | None = None,
        reranker: Reranker | None = None,
        get_fallback_generator: Callable[[], FallbackGenerator] | None = None,
    ) -> None:
        self.handlers: dict[str, NodeHandler] = dict(DEFAULT_HANDLERS)
        if handlers:
            self.handlers.update(handlers)
        self.conn = conn
        self.get_embedder = get_embedder
        self.reranker = reranker
        self.get_fallback_generator = get_fallback_generator

    def run(
        self,
        definition: dict[str, Any],
        trigger: dict[str, Any],
        *,
        workspace_id: uuid.UUID | None = None,
        collection_id: uuid.UUID | None = None,
        workflow_id: str | None = None,
        workflow_version: int | None = None,
        conversation: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        started = time.monotonic()
        run_id = str(uuid.uuid4())

        def elapsed_ms() -> float:
            return (time.monotonic() - started) * 1000.0

        def envelope(
            *,
            status: str,
            output: Any = None,
            error: dict[str, Any] | None = None,
            trace: list[dict[str, Any]] | None = None,
            usage: dict[str, Any] | None = None,
        ) -> dict[str, Any]:
            trace = trace or []
            trace_bytes = len(json.dumps(trace, ensure_ascii=False).encode("utf-8"))
            if trace_bytes > MAX_TRACE_JSON_BYTES:
                trace = trace[: max(1, len(trace) // 2)]
            return {
                "run_id": run_id,
                "workflow_id": workflow_id
                or (
                    str(definition.get("id")) if isinstance(definition, dict) else None
                ),
                "workflow_version": workflow_version
                if workflow_version is not None
                else (
                    definition.get("version") if isinstance(definition, dict) else None
                ),
                "status": status,
                "output": output,
                "error": error,
                "trace": trace,
                "elapsed_ms": round(elapsed_ms(), 3),
                "usage": usage,
            }

        try:
            validate_workflow(
                definition,
                expected_workspace_id=workspace_id,
                expected_collection_id=collection_id,
            )
        except WorkflowValidationError as exc:
            return envelope(
                status="error",
                error={
                    "code": "validation_error",
                    "message": _sanitize_error(str(exc)),
                    "node_id": None,
                },
            )

        nodes = {node["id"]: node for node in definition["nodes"]}
        edges = list(definition.get("edges", []))
        limits = definition.get("limits", {})
        workflow_timeout_ms = limits.get("timeout_ms", DEFAULT_WORKFLOW_TIMEOUT_MS)
        max_steps = limits.get("max_steps", len(nodes) + 8)
        incoming: dict[str, list[dict[str, Any]]] = {node_id: [] for node_id in nodes}
        outgoing: dict[str, list[dict[str, Any]]] = {node_id: [] for node_id in nodes}
        for edge in edges:
            incoming[edge["target"]].append(edge)
            outgoing[edge["source"]].append(edge)

        entry = definition["entry"]
        active_edges: set[str] = set()
        steps: dict[str, dict[str, Any]] = {}
        outputs: dict[str, Any] = {}
        trace: list[dict[str, Any]] = []
        usage: dict[str, Any] | None = None
        executed_steps = 0
        reply_output: Any = None
        reply_seen = False
        variables = (
            trigger.get("variables", {})
            if isinstance(trigger, dict) and isinstance(trigger.get("variables"), dict)
            else {}
        )

        for node in _topological_order(definition):
            node_id = node["id"]
            node_type = node["type"]
            incoming_edges = incoming[node_id]
            is_active = node_id == entry or any(
                edge["id"] in active_edges for edge in incoming_edges
            )
            if not is_active:
                trace.append(_trace_entry(node, "skipped", _utc_now(), 0.0))
                continue
            if executed_steps >= max_steps:
                trace.append(
                    _trace_entry(
                        node,
                        "error",
                        _utc_now(),
                        0.0,
                        error_code="limit_exceeded",
                        error_message="workflow step limit exceeded",
                    )
                )
                return envelope(
                    status="error",
                    trace=trace,
                    usage=usage,
                    error={
                        "code": "limit_exceeded",
                        "message": "workflow step limit exceeded",
                        "node_id": node_id,
                    },
                )
            remaining_ms = workflow_timeout_ms - elapsed_ms()
            if remaining_ms <= 0:
                trace.append(
                    _trace_entry(
                        node,
                        "error",
                        _utc_now(),
                        0.0,
                        error_code="timeout",
                        error_message="workflow timed out",
                    )
                )
                return envelope(
                    status="error",
                    trace=trace,
                    usage=usage,
                    error={
                        "code": "timeout",
                        "message": "workflow timed out",
                        "node_id": node_id,
                    },
                )
            node_timeout_ms = node.get(
                "timeout_ms", NODE_DEFAULT_TIMEOUT_MS.get(node_type, 3000)
            )
            timeout_ms = min(int(node_timeout_ms), int(remaining_ms))
            input_payload = (
                outputs.get(incoming_edges[0]["source"]) if incoming_edges else None
            )
            context = NodeContext(
                workflow=definition,
                trigger=trigger,
                input=input_payload,
                steps=steps,
                variables=variables,
                conversation=conversation,
                workspace_id=workspace_id,
                collection_id=collection_id,
                conn=self.conn,
                get_embedder=self.get_embedder,
                reranker=self.reranker,
                get_fallback_generator=self.get_fallback_generator,
            )
            started_node = _utc_now()
            node_started = time.monotonic()
            handler = self.handlers.get(node_type)
            try:
                if handler is None:
                    raise WorkflowNodeError(
                        "not_implemented",
                        f"node type '{node_type}' is not implemented",
                    )
                raw_result = _run_with_timeout(
                    lambda handler=handler, node=node, context=context: handler(
                        node, context
                    ),
                    timeout_ms / 1000.0,
                )
                execution = (
                    raw_result
                    if isinstance(raw_result, NodeExecution)
                    else NodeExecution(output=raw_result)
                )
                try:
                    json.dumps(execution.output, ensure_ascii=False)
                except (TypeError, ValueError) as exc:
                    raise WorkflowNodeError(
                        "invalid_output", "node output is not JSON-serializable"
                    ) from exc
                executed_steps += 1
                outputs[node_id] = execution.output
                steps[node_id] = {"output": execution.output}
                output_bytes, output_summary = _trace_output_meta(execution.output)
                trace.append(
                    _trace_entry(
                        node,
                        "ok",
                        started_node,
                        (time.monotonic() - node_started) * 1000.0,
                        output_bytes=output_bytes,
                        output_summary=output_summary,
                    )
                )
                if execution.usage is not None:
                    usage = execution.usage
                if node_type == "reply":
                    reply_output = execution.output
                    reply_seen = True
                elif node_type == "condition":
                    branch = execution.branch
                    if branch not in ("true", "false"):
                        raise WorkflowNodeError(
                            "invalid_branch",
                            "condition node returned no valid branch",
                        )
                    matching = [
                        edge
                        for edge in outgoing[node_id]
                        if edge["source_port"] == branch
                    ]
                    if matching:
                        active_edges.add(matching[0]["id"])
                elif outgoing[node_id]:
                    active_edges.add(outgoing[node_id][0]["id"])
            except _NodeTimeout:
                error = {
                    "code": "timeout",
                    "message": f"node {node_id} timed out",
                    "node_id": node_id,
                }
                trace.append(
                    _trace_entry(
                        node,
                        "error",
                        started_node,
                        (time.monotonic() - node_started) * 1000.0,
                        error_code="timeout",
                        error_message=error["message"],
                    )
                )
                if self._continue_on_error(
                    node, input_payload, outputs, steps, outgoing, active_edges
                ):
                    continue
                return envelope(status="error", trace=trace, usage=usage, error=error)
            except WorkflowNodeError as exc:
                error = {
                    "code": exc.code,
                    "message": _sanitize_error(exc.message),
                    "node_id": node_id,
                }
                trace.append(
                    _trace_entry(
                        node,
                        "error",
                        started_node,
                        (time.monotonic() - node_started) * 1000.0,
                        error_code=exc.code,
                        error_message=error["message"],
                    )
                )
                if self._continue_on_error(
                    node, input_payload, outputs, steps, outgoing, active_edges
                ):
                    continue
                return envelope(status="error", trace=trace, usage=usage, error=error)
            except Exception as exc:  # noqa: BLE001 - converted to run error
                message = _sanitize_error(str(exc)) or type(exc).__name__
                error = {
                    "code": "node_error",
                    "message": message,
                    "node_id": node_id,
                }
                trace.append(
                    _trace_entry(
                        node,
                        "error",
                        started_node,
                        (time.monotonic() - node_started) * 1000.0,
                        error_code="node_error",
                        error_message=message,
                    )
                )
                if self._continue_on_error(
                    node, input_payload, outputs, steps, outgoing, active_edges
                ):
                    continue
                return envelope(status="error", trace=trace, usage=usage, error=error)

        if not reply_seen:
            return envelope(
                status="error",
                trace=trace,
                usage=usage,
                error={
                    "code": "no_reply",
                    "message": "workflow finished without executing a reply node",
                    "node_id": None,
                },
            )
        return envelope(
            status="ok",
            output=reply_output,
            trace=trace,
            usage=usage,
        )

    @staticmethod
    def _continue_on_error(
        node: dict[str, Any],
        input_payload: Any,
        outputs: dict[str, Any],
        steps: dict[str, dict[str, Any]],
        outgoing: dict[str, list[dict[str, Any]]],
        active_edges: set[str],
    ) -> bool:
        policy = node.get("on_error", "fail")
        node_id = node["id"]
        if policy == "continue":
            outputs[node_id] = input_payload
            steps[node_id] = {"output": input_payload}
            if outgoing[node_id]:
                if node.get("type") == "condition":
                    return False
                active_edges.add(outgoing[node_id][0]["id"])
            return True
        return policy == "skip"


def execute_workflow(
    definition: dict[str, Any],
    trigger: dict[str, Any],
    *,
    handlers: Mapping[str, NodeHandler] | None = None,
    workspace_id: uuid.UUID | None = None,
    collection_id: uuid.UUID | None = None,
    workflow_id: str | None = None,
    workflow_version: int | None = None,
    conversation: dict[str, Any] | None = None,
    conn: psycopg.Connection | None = None,
    get_embedder: Callable[[], Embedder] | None = None,
    reranker: Reranker | None = None,
    get_fallback_generator: Callable[[], FallbackGenerator] | None = None,
) -> dict[str, Any]:
    """Validate and execute a workflow with the default or supplied handlers."""
    return WorkflowExecutor(
        handlers,
        conn=conn,
        get_embedder=get_embedder,
        reranker=reranker,
        get_fallback_generator=get_fallback_generator,
    ).run(
        definition,
        trigger,
        workspace_id=workspace_id,
        collection_id=collection_id,
        workflow_id=workflow_id,
        workflow_version=workflow_version,
        conversation=conversation,
    )


# ---------------------------------------------------------------------------
# Persistence helpers (migration 0011)
# ---------------------------------------------------------------------------


def create_workflow(
    conn: psycopg.Connection,
    workspace_id: uuid.UUID,
    collection_id: uuid.UUID,
    definition: dict[str, Any],
    *,
    created_by: uuid.UUID | None = None,
) -> dict[str, Any]:
    """Validate and store a new workflow (version 1) with its first version row."""
    owned = conn.execute(
        "SELECT 1 FROM collections WHERE id = %s AND workspace_id = %s",
        (collection_id, workspace_id),
    ).fetchone()
    if owned is None:
        raise LookupError("collection not found in workspace")
    normalized = copy.deepcopy(definition)
    normalized["id"] = str(normalized.get("id") or uuid.uuid4())
    normalized["workspace_id"] = str(workspace_id)
    normalized["collection_id"] = str(collection_id)
    normalized["version"] = 1
    validate_workflow(
        normalized,
        expected_workspace_id=workspace_id,
        expected_collection_id=collection_id,
    )
    row = conn.execute(
        "INSERT INTO workflows"
        " (id, workspace_id, collection_id, name, description, enabled,"
        "  current_version, definition_json)"
        " VALUES (%s, %s, %s, %s, %s, %s, 1, %s)"
        " RETURNING id, workspace_id, collection_id, name, description, enabled,"
        " current_version, definition_json, created_at, updated_at",
        (
            normalized["id"],
            workspace_id,
            collection_id,
            normalized["name"].strip(),
            normalized.get("description", ""),
            normalized.get("enabled", True),
            Jsonb(normalized),
        ),
    ).fetchone()
    assert row is not None
    conn.execute(
        "INSERT INTO workflow_versions"
        " (workflow_id, version, definition_json, created_by)"
        " VALUES (%s, 1, %s, %s)",
        (row[0], Jsonb(normalized), created_by),
    )
    return _workflow_row(row)


def update_workflow(
    conn: psycopg.Connection,
    workflow_id: uuid.UUID,
    workspace_id: uuid.UUID,
    definition: dict[str, Any],
    *,
    created_by: uuid.UUID | None = None,
) -> dict[str, Any] | None:
    """Store a new immutable version for an existing workspace workflow."""
    current = conn.execute(
        "SELECT collection_id, current_version FROM workflows"
        " WHERE id = %s AND workspace_id = %s FOR UPDATE",
        (workflow_id, workspace_id),
    ).fetchone()
    if current is None:
        return None
    collection_id, current_version = current
    normalized = copy.deepcopy(definition)
    normalized["id"] = str(workflow_id)
    normalized["workspace_id"] = str(workspace_id)
    normalized["collection_id"] = str(collection_id)
    normalized["version"] = current_version + 1
    validate_workflow(
        normalized,
        expected_workspace_id=workspace_id,
        expected_collection_id=collection_id,
    )
    row = conn.execute(
        "UPDATE workflows SET name = %s, description = %s, enabled = %s,"
        " current_version = %s, definition_json = %s, draft_json = NULL,"
        " updated_at = now()"
        " WHERE id = %s AND workspace_id = %s"
        " RETURNING id, workspace_id, collection_id, name, description, enabled,"
        " current_version, definition_json, created_at, updated_at",
        (
            normalized["name"].strip(),
            normalized.get("description", ""),
            normalized.get("enabled", True),
            normalized["version"],
            Jsonb(normalized),
            workflow_id,
            workspace_id,
        ),
    ).fetchone()
    assert row is not None
    conn.execute(
        "INSERT INTO workflow_versions"
        " (workflow_id, version, definition_json, created_by)"
        " VALUES (%s, %s, %s, %s)",
        (workflow_id, normalized["version"], Jsonb(normalized), created_by),
    )
    return _workflow_row(row)


def _workflow_row(row: tuple[Any, ...]) -> dict[str, Any]:
    return {
        "id": str(row[0]),
        "workspace_id": str(row[1]),
        "collection_id": str(row[2]),
        "name": row[3],
        "description": row[4],
        "enabled": row[5],
        "current_version": row[6],
        "definition": row[7],
        "created_at": row[8],
        "updated_at": row[9],
    }


def get_workflow_draft(
    conn: psycopg.Connection,
    workflow_id: uuid.UUID,
    workspace_id: uuid.UUID,
) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT draft_json FROM workflows WHERE id = %s AND workspace_id = %s",
        (workflow_id, workspace_id),
    ).fetchone()
    return row[0] if row is not None and isinstance(row[0], dict) else None


def save_workflow_draft(
    conn: psycopg.Connection,
    workflow_id: uuid.UUID,
    workspace_id: uuid.UUID,
    definition: dict[str, Any],
) -> dict[str, Any] | None:
    """Store an editable draft without validating or publishing it (P9.5)."""
    current = conn.execute(
        "SELECT collection_id, current_version FROM workflows"
        " WHERE id = %s AND workspace_id = %s FOR UPDATE",
        (workflow_id, workspace_id),
    ).fetchone()
    if current is None:
        return None
    collection_id, current_version = current
    normalized = copy.deepcopy(definition)
    normalized["id"] = str(workflow_id)
    normalized["workspace_id"] = str(workspace_id)
    normalized["collection_id"] = str(collection_id)
    normalized["version"] = current_version
    conn.execute(
        "UPDATE workflows SET draft_json = %s, updated_at = now()"
        " WHERE id = %s AND workspace_id = %s",
        (Jsonb(normalized), workflow_id, workspace_id),
    )
    return normalized


def get_workflow(
    conn: psycopg.Connection,
    workflow_id: uuid.UUID,
    workspace_id: uuid.UUID | None = None,
) -> dict[str, Any] | None:
    if workspace_id is None:
        row = conn.execute(
            "SELECT id, workspace_id, collection_id, name, description, enabled,"
            " current_version, definition_json, created_at, updated_at"
            " FROM workflows WHERE id = %s",
            (workflow_id,),
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT id, workspace_id, collection_id, name, description, enabled,"
            " current_version, definition_json, created_at, updated_at"
            " FROM workflows WHERE id = %s AND workspace_id = %s",
            (workflow_id, workspace_id),
        ).fetchone()
    return _workflow_row(row) if row is not None else None


def list_workflows(
    conn: psycopg.Connection, workspace_id: uuid.UUID
) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT id, workspace_id, collection_id, name, description, enabled,"
        " current_version, definition_json, created_at, updated_at"
        " FROM workflows WHERE workspace_id = %s ORDER BY created_at, id",
        (workspace_id,),
    ).fetchall()
    return [_workflow_row(row) for row in rows]


def record_workflow_run(
    conn: psycopg.Connection,
    workspace_id: uuid.UUID,
    workflow_id: uuid.UUID,
    result: dict[str, Any],
    *,
    trigger: dict[str, Any] | None = None,
) -> uuid.UUID:
    row = conn.execute(
        "INSERT INTO workflow_runs"
        " (id, workspace_id, workflow_id, workflow_version, trigger, status,"
        "  elapsed_ms, error_code, error_message, output_json, trace_json)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
        " RETURNING id",
        (
            result.get("run_id") or str(uuid.uuid4()),
            workspace_id,
            workflow_id,
            int(result.get("workflow_version") or 1),
            Jsonb(trigger or {}),
            result.get("status", "error"),
            float(result.get("elapsed_ms", 0)),
            (result.get("error") or {}).get("code"),
            (result.get("error") or {}).get("message"),
            Jsonb(result.get("output")) if result.get("output") is not None else None,
            Jsonb(result.get("trace", [])),
        ),
    ).fetchone()
    assert row is not None
    return row[0]


def list_workflow_versions(
    conn: psycopg.Connection,
    workflow_id: uuid.UUID,
    workspace_id: uuid.UUID,
) -> list[dict[str, Any]]:
    """Return immutable versions newest first, scoped to the workspace."""
    rows = conn.execute(
        "SELECT v.version, v.created_at, u.email, u.name, v.definition_json"
        " FROM workflow_versions v"
        " JOIN workflows w ON w.id = v.workflow_id"
        " LEFT JOIN dashboard_users u ON u.id = v.created_by"
        " WHERE v.workflow_id = %s AND w.workspace_id = %s"
        " ORDER BY v.version DESC",
        (workflow_id, workspace_id),
    ).fetchall()
    versions: list[dict[str, Any]] = []
    for row in rows:
        definition = row[4] if isinstance(row[4], dict) else {}
        nodes = definition.get("nodes")
        versions.append(
            {
                "version": int(row[0]),
                "created_at": row[1],
                "created_by_email": row[2],
                "created_by_name": row[3],
                "definition": definition,
                "name": definition.get("name", ""),
                "description": definition.get("description", ""),
                "node_count": len(nodes) if isinstance(nodes, list) else 0,
            }
        )
    return versions


def get_workflow_version(
    conn: psycopg.Connection,
    workflow_id: uuid.UUID,
    workspace_id: uuid.UUID,
    version: int,
) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT v.version, v.created_at, u.email, u.name, v.definition_json"
        " FROM workflow_versions v"
        " JOIN workflows w ON w.id = v.workflow_id"
        " LEFT JOIN dashboard_users u ON u.id = v.created_by"
        " WHERE v.workflow_id = %s AND v.version = %s AND w.workspace_id = %s",
        (workflow_id, version, workspace_id),
    ).fetchone()
    if row is None:
        return None
    definition = row[4] if isinstance(row[4], dict) else {}
    return {
        "version": int(row[0]),
        "created_at": row[1],
        "created_by_email": row[2],
        "created_by_name": row[3],
        "definition": definition,
    }


def get_workflow_statistics(
    conn: psycopg.Connection,
    workflow_id: uuid.UUID,
    workspace_id: uuid.UUID,
    *,
    days: int = ANALYTICS_WINDOW_DAYS,
) -> dict[str, Any] | None:
    """Aggregate recorded runs for a workspace workflow over a day window."""
    if days < 1:
        raise ValueError("statistics window must be at least one day")
    owned = conn.execute(
        "SELECT 1 FROM workflows WHERE id = %s AND workspace_id = %s",
        (workflow_id, workspace_id),
    ).fetchone()
    if owned is None:
        return None
    summary = conn.execute(
        "SELECT count(*),"
        " count(*) FILTER (WHERE r.status = 'ok'),"
        " count(*) FILTER (WHERE r.status = 'error'),"
        " avg(r.elapsed_ms)::float8,"
        " percentile_cont(0.95) WITHIN GROUP"
        "   (ORDER BY r.elapsed_ms)::float8,"
        " max(r.created_at)"
        " FROM workflow_runs r"
        " JOIN workflows w ON w.id = r.workflow_id"
        " WHERE r.workflow_id = %s AND w.workspace_id = %s"
        " AND r.created_at >= now() - (%s * interval '1 day')",
        (workflow_id, workspace_id, days),
    ).fetchone()
    assert summary is not None
    total = int(summary[0])
    ok_runs = int(summary[1])
    versions = conn.execute(
        "SELECT r.workflow_version, count(*),"
        " count(*) FILTER (WHERE r.status = 'ok'),"
        " count(*) FILTER (WHERE r.status = 'error'),"
        " avg(r.elapsed_ms)::float8, max(r.created_at)"
        " FROM workflow_runs r"
        " JOIN workflows w ON w.id = r.workflow_id"
        " WHERE r.workflow_id = %s AND w.workspace_id = %s"
        " AND r.created_at >= now() - (%s * interval '1 day')"
        " GROUP BY r.workflow_version ORDER BY r.workflow_version DESC",
        (workflow_id, workspace_id, days),
    ).fetchall()
    return {
        "window_days": days,
        "total_runs": total,
        "ok_runs": ok_runs,
        "error_runs": int(summary[2]),
        "success_rate": round(100.0 * ok_runs / total, 1) if total else None,
        "average_ms": float(summary[3]) if summary[3] is not None else None,
        "p95_ms": float(summary[4]) if summary[4] is not None else None,
        "last_run_at": summary[5],
        "versions": [
            {
                "version": int(row[0]),
                "total_runs": int(row[1]),
                "ok_runs": int(row[2]),
                "error_runs": int(row[3]),
                "average_ms": float(row[4]) if row[4] is not None else None,
                "last_run_at": row[5],
            }
            for row in versions
        ],
    }


def list_workflow_runs(
    conn: psycopg.Connection,
    workflow_id: uuid.UUID,
    workspace_id: uuid.UUID,
    *,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """Return recent stored runs for a workspace workflow, newest first."""
    bounded = max(1, min(int(limit), 100))
    rows = conn.execute(
        "SELECT r.id, r.workflow_version, r.trigger, r.status, r.elapsed_ms,"
        " r.error_code, r.error_message, r.output_json, r.trace_json, r.created_at"
        " FROM workflow_runs r"
        " JOIN workflows w ON w.id = r.workflow_id"
        " WHERE r.workflow_id = %s AND w.workspace_id = %s"
        " ORDER BY r.created_at DESC, r.id DESC LIMIT %s",
        (workflow_id, workspace_id, bounded),
    ).fetchall()
    return [
        {
            "id": str(row[0]),
            "workflow_version": int(row[1]),
            "trigger": row[2] if isinstance(row[2], dict) else {},
            "status": row[3],
            "elapsed_ms": float(row[4]),
            "error_code": row[5],
            "error_message": row[6],
            "output": row[7],
            "trace": row[8] if isinstance(row[8], list) else [],
            "created_at": row[9],
        }
        for row in rows
    ]

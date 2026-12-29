"""Ready-made workflow templates for the two demos (P9.7, ADR 0005).

Templates are shipped as code definitions and copied into a workspace
collection on request through the dashboard. Each definition carries
``metadata.template`` so analytics events can identify it.
"""

from __future__ import annotations

import copy
import uuid
from typing import Any

import psycopg

from behyaab.directory import RECOMMENDATION_PROMPTS
from behyaab.workflows import create_workflow

PARTS_FALLBACK_PHONE = "۰۲۶-۵۵۵۰۰۰۰۰"

TEMPLATE_DESCRIPTIONS = {
    "parts-fallback": {
        "en": "Search the parts collection and generate a cited answer; reply "
        "with a phone number when nothing matches.",
        "fa": "جست‌وجو در کالکشن قطعات و تولید پاسخ استناددار؛ در صورت نبود نتیجه، "
        "نمایش شماره تماس.",
    },
    "directory-recommendation": {
        "en": "Search the city directory and generate a short cited "
        "recommendation; explain when nothing matches.",
        "fa": "جست‌وجو در دایرکتوری شهر و تولید پیشنهاد کوتاه استناددار؛ در صورت "
        "نبود نتیجه، توضیح کوتاه.",
    },
}

_TEMPLATE_ORDER = ("parts-fallback", "directory-recommendation")


def _node(
    node_id: str,
    node_type: str,
    label: str,
    config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {"id": node_id, "type": node_type, "label": label, "config": config or {}}


def _edge(edge_id: str, source: str, target: str, source_port: str = "out") -> dict:
    return {
        "id": edge_id,
        "source": source,
        "source_port": source_port,
        "target": target,
        "target_port": "in",
    }


def _base_definition(
    *,
    template_id: str,
    name: str,
    description: str,
    nodes: list[dict[str, Any]],
    edges: list[dict[str, Any]],
    positions: dict[str, dict[str, int]],
) -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "workspace_id": "",
        "collection_id": "",
        "name": name,
        "description": description,
        "enabled": True,
        "version": 1,
        "entry": "n_input",
        "limits": {"timeout_ms": 15000, "max_steps": 16, "max_results": 20},
        "nodes": nodes,
        "edges": edges,
        "ui": {"positions": positions, "zoom": 1},
        "metadata": {"template": template_id},
    }


def _parts_fallback(lang: str) -> dict[str, Any]:
    labels = (
        {
            "input": "Input",
            "rewrite": "Rewrite query",
            "search": "Search parts",
            "condition": "Any results?",
            "generate": "Generate answer",
            "answer": "Reply with answer",
            "fallback": "Phone fallback",
        }
        if lang == "en"
        else {
            "input": "ورودی",
            "rewrite": "بازنویسی پرس‌وجو",
            "search": "جست‌وجوی قطعات",
            "condition": "نتیجه‌ای هست؟",
            "generate": "تولید پاسخ",
            "answer": "پاسخ استناددار",
            "fallback": "پاسخ جایگزین با تلفن",
        }
    )
    nodes = [
        _node("n_input", "input", labels["input"]),
        _node("n_rewrite", "rewrite", labels["rewrite"], {"mode": "auto"}),
        _node(
            "n_search",
            "search",
            labels["search"],
            {
                "mode": "hybrid",
                "limit": 5,
                "filters": {},
                "rewrite": False,
                "rerank": False,
            },
        ),
        _node(
            "n_has_results",
            "condition",
            labels["condition"],
            {
                "left": "{{ steps.n_search.output.results.length }}",
                "op": "gt",
                "right": 0,
            },
        ),
        _node(
            "n_generate",
            "generate",
            labels["generate"],
            {"max_tokens": 320, "temperature": 0, "include_history": True},
        ),
        _node("n_reply_answer", "reply", labels["answer"], {"format": "answer"}),
        _node(
            "n_reply_fallback",
            "reply",
            labels["fallback"],
            {
                "format": "text",
                "text": (
                    "پاسخی پیدا نشد. برای مشاوره تماس بگیرید: "
                    '{{ vars.fallback_phone ?? "' + PARTS_FALLBACK_PHONE + '" }}'
                ),
            },
        ),
    ]
    edges = [
        _edge("e1", "n_input", "n_rewrite"),
        _edge("e2", "n_rewrite", "n_search"),
        _edge("e3", "n_search", "n_has_results"),
        _edge("e4", "n_has_results", "n_generate", "true"),
        _edge("e5", "n_generate", "n_reply_answer"),
        _edge("e6", "n_has_results", "n_reply_fallback", "false"),
    ]
    positions = {
        "n_input": {"x": 0, "y": 120},
        "n_rewrite": {"x": 200, "y": 120},
        "n_search": {"x": 400, "y": 120},
        "n_has_results": {"x": 620, "y": 120},
        "n_generate": {"x": 840, "y": 40},
        "n_reply_answer": {"x": 1080, "y": 40},
        "n_reply_fallback": {"x": 1080, "y": 220},
    }
    return _base_definition(
        template_id="parts-fallback",
        name="Parts fallback",
        description="Search parts and answer, or show contact info when empty",
        nodes=nodes,
        edges=edges,
        positions=positions,
    )


def _directory_recommendation(lang: str) -> dict[str, Any]:
    labels = (
        {
            "input": "Input",
            "rewrite": "Rewrite need",
            "search": "Search directory",
            "condition": "Any results?",
            "generate": "Generate recommendation",
            "answer": "Reply with recommendation",
            "fallback": "No-match reply",
        }
        if lang == "en"
        else {
            "input": "ورودی",
            "rewrite": "بازنویسی نیاز",
            "search": "جست‌وجوی دایرکتوری",
            "condition": "نتیجه‌ای هست؟",
            "generate": "تولید پیشنهاد",
            "answer": "پاسخ با پیشنهاد",
            "fallback": "پاسخ بدون نتیجه",
        }
    )
    nodes = [
        _node("n_input", "input", labels["input"]),
        _node("n_rewrite", "rewrite", labels["rewrite"], {"mode": "auto"}),
        _node(
            "n_search",
            "search",
            labels["search"],
            {
                "mode": "hybrid",
                "limit": 5,
                "filters": {},
                "rewrite": False,
                "rerank": False,
            },
        ),
        _node(
            "n_has_results",
            "condition",
            labels["condition"],
            {
                "left": "{{ steps.n_search.output.results.length }}",
                "op": "gt",
                "right": 0,
            },
        ),
        _node(
            "n_generate",
            "generate",
            labels["generate"],
            {
                "max_tokens": 180,
                "temperature": 0,
                "include_history": False,
                "system_prompt": RECOMMENDATION_PROMPTS["fa"],
            },
        ),
        _node("n_reply_answer", "reply", labels["answer"], {"format": "answer"}),
        _node(
            "n_reply_fallback",
            "reply",
            labels["fallback"],
            {
                "format": "text",
                "text": (
                    "کسب‌وکاری با این جست‌وجو پیدا نشد. لطفاً نیاز خود را با "
                    "کلمات دیگر یا فیلترهای دیگری امتحان کنید."
                ),
            },
        ),
    ]
    edges = [
        _edge("e1", "n_input", "n_rewrite"),
        _edge("e2", "n_rewrite", "n_search"),
        _edge("e3", "n_search", "n_has_results"),
        _edge("e4", "n_has_results", "n_generate", "true"),
        _edge("e5", "n_generate", "n_reply_answer"),
        _edge("e6", "n_has_results", "n_reply_fallback", "false"),
    ]
    positions = {
        "n_input": {"x": 0, "y": 120},
        "n_rewrite": {"x": 200, "y": 120},
        "n_search": {"x": 400, "y": 120},
        "n_has_results": {"x": 620, "y": 120},
        "n_generate": {"x": 840, "y": 40},
        "n_reply_answer": {"x": 1080, "y": 40},
        "n_reply_fallback": {"x": 1080, "y": 220},
    }
    return _base_definition(
        template_id="directory-recommendation",
        name="Directory recommendation",
        description="Search the city directory and generate a short cited recommendation",
        nodes=nodes,
        edges=edges,
        positions=positions,
    )


_BUILDERS = {
    "parts-fallback": _parts_fallback,
    "directory-recommendation": _directory_recommendation,
}


def list_workflow_templates(lang: str = "en") -> list[dict[str, Any]]:
    return [
        {
            "id": template_id,
            "name": _BUILDERS[template_id](lang)["name"],
            "description": TEMPLATE_DESCRIPTIONS[template_id].get(
                lang, TEMPLATE_DESCRIPTIONS[template_id]["en"]
            ),
        }
        for template_id in _TEMPLATE_ORDER
    ]


def build_template_definition(
    template_id: str,
    workspace_id: uuid.UUID,
    collection_id: uuid.UUID,
    *,
    name: str | None = None,
    lang: str = "en",
) -> dict[str, Any]:
    """Return a fresh valid definition for a template and workspace collection."""
    builder = _BUILDERS.get(template_id)
    if builder is None:
        raise KeyError(template_id)
    definition = builder(lang)
    definition = copy.deepcopy(definition)
    definition["workspace_id"] = str(workspace_id)
    definition["collection_id"] = str(collection_id)
    if name and name.strip():
        definition["name"] = name.strip()
    description = TEMPLATE_DESCRIPTIONS[template_id].get(
        lang, TEMPLATE_DESCRIPTIONS[template_id]["en"]
    )
    definition["description"] = description
    return definition


def create_workflow_from_template(
    conn: psycopg.Connection,
    workspace_id: uuid.UUID,
    collection_id: uuid.UUID,
    template_id: str,
    *,
    name: str | None = None,
    created_by: uuid.UUID | None = None,
    lang: str = "en",
) -> dict[str, Any]:
    """Validate and copy a template definition into the workspace collection."""
    definition = build_template_definition(
        template_id, workspace_id, collection_id, name=name, lang=lang
    )
    return create_workflow(
        conn, workspace_id, collection_id, definition, created_by=created_by
    )

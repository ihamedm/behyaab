"""Query rewriting with a Persian synonym and alias dictionary.

The dictionary is data (``src/behyaab/data/query_dictionary.json``) with two
parts:

- ``aliases``: whole-word/phrase replacements used for canonicalisation:
  Finglish transliterations, common English/loanword forms, spelling variants
  and conversational fillers (replaced with an empty string when removed).
- ``synonyms``: equivalence groups that add the missing terms to the query
  without removing the original ones, boosting lexical and vector recall.

Rewriting runs before Persian number expansion so terms such as "ye" or
"yek" can be handled as words. Part codes and dotted/hyphenated identifiers
are left untouched (alias boundaries exclude ``.``/``-``/``_``/word chars).
An optional deployment dictionary can be layered on top through
``BEHYAAB_QUERY_DICTIONARY``.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from behyaab.config import settings
from behyaab.normalize import expand_query, normalize_persian

DEFAULT_DICTIONARY_PATH = Path(__file__).with_name("data") / "query_dictionary.json"
PHRASE_BOUNDARY = r"(?<![\w.\-]){term}(?![\w.\-])"
MAX_ALIAS_PASSES = 4


@dataclass(frozen=True)
class RewriteResult:
    """Canonical rewritten query plus synonym additions."""

    original: str
    rewritten: str
    embedding_text: str
    added_terms: tuple[str, ...] = ()
    replaced_aliases: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class QueryDictionary:
    aliases: dict[str, str]
    synonyms: tuple[tuple[tuple[str, re.Pattern[str]], ...], ...]
    alias_pattern: re.Pattern[str] | None

    @property
    def alias_count(self) -> int:
        return len(self.aliases)

    @property
    def synonym_group_count(self) -> int:
        return len(self.synonyms)


def _phrase_pattern(term: str) -> re.Pattern[str]:
    bound = PHRASE_BOUNDARY.format(term=re.escape(term))
    return re.compile(bound, flags=re.IGNORECASE)


def _normalize_alias_key(key: str) -> str:
    return normalize_persian(key).lower()


def _read_dictionary_file(path: Path) -> tuple[dict[str, str], list[list[str]]]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"invalid query dictionary file: {path}") from exc
    if not isinstance(data, dict):
        raise TypeError(f"query dictionary must be a JSON object: {path}")
    raw_aliases = data.get("aliases", {})
    raw_synonyms = data.get("synonyms", [])
    if not isinstance(raw_aliases, dict) or any(
        not isinstance(key, str) or not isinstance(value, str)
        for key, value in raw_aliases.items()
    ):
        raise TypeError(f"dictionary aliases must map strings to strings: {path}")
    if not isinstance(raw_synonyms, list) or any(
        not isinstance(group, list)
        or not group
        or any(not isinstance(term, str) for term in group)
        for group in raw_synonyms
    ):
        raise TypeError(f"dictionary synonyms must be lists of strings: {path}")
    aliases = {
        _normalize_alias_key(key): normalize_persian(value)
        for key, value in raw_aliases.items()
    }
    synonyms = [
        [normalize_persian(term) for term in group if normalize_persian(term)]
        for group in raw_synonyms
    ]
    return aliases, synonyms


@lru_cache(maxsize=8)
def load_dictionary(extra_path: str = "") -> QueryDictionary:
    """Load the built-in dictionary and optionally merge a deployment file."""
    aliases, synonym_lists = _read_dictionary_file(DEFAULT_DICTIONARY_PATH)
    if extra_path:
        extra_aliases, extra_synonyms = _read_dictionary_file(Path(extra_path))
        aliases.update(extra_aliases)
        synonym_lists.extend(extra_synonyms)

    keys = sorted((key for key in aliases if key), key=len, reverse=True)
    alias_pattern = None
    if keys:
        joined = "|".join(re.escape(key) for key in keys)
        alias_pattern = re.compile(
            rf"(?<![\w.\-])(?:{joined})(?![\w.\-])",
            flags=re.IGNORECASE,
        )

    synonym_groups = []
    for group in synonym_lists:
        terms: list[tuple[str, re.Pattern[str]]] = []
        seen: set[str] = set()
        for term in group:
            key = term.lower()
            if key in seen:
                continue
            seen.add(key)
            terms.append((term, _phrase_pattern(term)))
        if len(terms) >= 2:
            synonym_groups.append(tuple(terms))

    return QueryDictionary(
        aliases=aliases,
        synonyms=tuple(synonym_groups),
        alias_pattern=alias_pattern,
    )


def default_dictionary() -> QueryDictionary:
    return load_dictionary(settings.query_dictionary_path)


def baseline_rewrite(query: str) -> RewriteResult:
    """Return the pre-P4.7 baseline form: normalization + number expansion."""
    if not isinstance(query, str):
        raise TypeError("rewrite_query() expects a string")
    expanded = expand_query(query)
    return RewriteResult(original=query, rewritten=expanded, embedding_text=expanded)


def _apply_aliases(
    text: str, dictionary: QueryDictionary
) -> tuple[str, tuple[tuple[str, str], ...]]:
    if dictionary.alias_pattern is None:
        return text, ()
    applied: list[tuple[str, str]] = []
    current = text
    aliases = dictionary.aliases
    for _ in range(MAX_ALIAS_PASSES):
        changed = False

        def replace(match: re.Match[str]) -> str:
            nonlocal changed
            matched = match.group(0)
            replacement = aliases[matched.lower()]
            applied.append((matched, replacement))
            changed = True
            return replacement

        updated = dictionary.alias_pattern.sub(replace, current)
        updated = " ".join(updated.split())
        if not changed or updated == current:
            return updated, tuple(applied)
        current = updated
    return current, tuple(applied)


def _expand_synonyms(canonical: str, dictionary: QueryDictionary) -> tuple[str, ...]:
    lowered = canonical.lower()
    added: list[str] = []
    seen_added: set[str] = set()
    for group in dictionary.synonyms:
        matched = [term for term, pattern in group if pattern.search(lowered)]
        if not matched:
            continue
        for term, pattern in group:
            if pattern.search(lowered):
                continue
            key = term.lower()
            if key in seen_added:
                continue
            seen_added.add(key)
            added.append(term)
    return tuple(added)


def rewrite_query(
    query: str, dictionary: QueryDictionary | None = None
) -> RewriteResult:
    """Apply alias canonicalisation, number expansion and synonym expansion."""
    if not isinstance(query, str):
        raise TypeError("rewrite_query() expects a string")
    if not query.strip():
        return RewriteResult(original=query, rewritten="", embedding_text="")
    resolved = dictionary or default_dictionary()
    normalized = normalize_persian(query)
    replaced, applied = _apply_aliases(normalized, resolved)
    canonical = expand_query(replaced)
    added_terms = _expand_synonyms(canonical, resolved)
    embedding_text = canonical
    if added_terms:
        embedding_text = f"{canonical} {' '.join(added_terms)}"
    return RewriteResult(
        original=query,
        rewritten=canonical,
        embedding_text=embedding_text,
        added_terms=added_terms,
        replaced_aliases=applied,
    )


@dataclass(frozen=True)
class FollowUpResult:
    """Result of conversational follow-up rewriting (P5.5)."""

    original_query: str
    rewritten_query: str
    is_follow_up: bool = False
    used_history: tuple[str, ...] = ()


_ANAPHORA_TOKENS = frozenset(
    {
        "اون",
        "اونها",
        "این",
        "اینها",
        "همین",
        "همون",
        "همونا",
        "اینا",
        "قیمتش",
        "قیمتشون",
        "موجودیش",
        "رنگش",
        "سایزش",
        "مدلش",
        "کدش",
        "قفسهش",
        "چندش",
        "چقدرش",
        "ش",
    }
)
_FOLLOW_UP_GENERIC_TOKENS = frozenset(
    {
        "قیمت",
        "چقدر",
        "چقدره",
        "چنده",
        "چند",
        "موجود",
        "موجودی",
        "موجودیه",
        "هست",
        "هستش",
        "هستی",
        "داره",
        "دارید",
        "دارین",
        "کدوم",
        "کد",
        "قفسه",
        "رنگ",
        "مدل",
        "سایز",
        "چطور",
        "چطوره",
        "چی",
        "چیه",
        "کجا",
        "کجاست",
        "ارزان",
        "ارزون",
        "ارزانتر",
        "ارزونتر",
        "گران",
        "گرون",
        "گرونتر",
        "بهتر",
        "بگو",
        "لطفا",
        "از",
        "ها",
        "یه",
        "یک",
        "بیشتر",
        "کم",
        "توضیح",
        "بده",
        "و",
        "یا",
    }
)
MAX_FOLLOW_UP_CHARS = 500


def rewrite_follow_up(
    query: str,
    history: Sequence[tuple[str, str]],
) -> FollowUpResult:
    """Rewrite an elliptical follow-up using recent user questions.

    ``history`` is a chronological sequence of ``(role, content)`` pairs.
    A query is treated as a follow-up when it contains an anaphoric reference
    to the previous turn or consists only of generic question words such as
    price/stock/availability terms. The previous user question(s) are then
    prefixed to make the search query standalone.
    """
    if not isinstance(query, str):
        raise TypeError("rewrite_follow_up() expects a string")
    cleaned = query.strip()
    if not cleaned:
        return FollowUpResult(original_query=query, rewritten_query="")
    previous_user = [
        content.strip()
        for role, content in history
        if role == "user" and isinstance(content, str) and content.strip()
    ]
    if not previous_user:
        return FollowUpResult(original_query=query, rewritten_query=cleaned)

    normalized = normalize_persian(cleaned).lower()
    tokens = re.findall(r"\w+", normalized)
    has_anaphora = any(token in _ANAPHORA_TOKENS for token in tokens)
    starts_with_connector = bool(tokens) and tokens[0] in {"و", "یا"}
    content_tokens = [
        token for token in tokens if token not in _FOLLOW_UP_GENERIC_TOKENS
    ]
    is_follow_up = has_anaphora or starts_with_connector or not content_tokens
    if not is_follow_up:
        return FollowUpResult(original_query=query, rewritten_query=cleaned)

    used: list[str] = []
    for content in reversed(previous_user):
        if content not in used:
            used.insert(0, content)
        if len(used) >= 2:
            break
    rewritten = " ".join([*used, cleaned])[:MAX_FOLLOW_UP_CHARS].strip()
    return FollowUpResult(
        original_query=query,
        rewritten_query=rewritten,
        is_follow_up=True,
        used_history=tuple(used),
    )

"""Small CPU verifier for cited Persian answers (P10.3).

Two layers are combined:

- A deterministic guard that checks citation validity, subject/source match,
  negation/availability, Persian number words, numeric/code mismatches and
  unsupported additions. It is always available, offline and fast.
- An optional three-way NLI cross-encoder run directly with ``onnxruntime``
  and ``tokenizers`` from a staged local ONNX model. No PyTorch or
  ``transformers`` dependency and no silent fallback: an unknown model name or
  a missing/broken file raises an explicit error.

The verifier never mutates the answer or sources and only reads non-restricted
fields. See docs/VERIFIER.md for the output contract and limits.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from behyaab.answer_eval import citation_indices, split_sentences
from behyaab.answers import AnswerPayload, AnswerSource, _format_fields
from behyaab.config import settings
from behyaab.normalize import normalize_persian

VERDICTS = ("supported", "contradicted", "not_entailed")

# Restricted fields must never reach the verifier or a model. Callers with
# custom restricted field names can pass ``restricted_fields`` too.
DEFAULT_RESTRICTED_FIELDS = frozenset({"purchase_price"})

_CITATION_RE = re.compile(r"\[([0-9]+|[۰-۹]+)\]")
_THOUSANDS_RE = re.compile(r"(?<=\d)[٬,](?=\d)")
_NUMBER_RE = re.compile(r"\d+(?:\.\d+)?")
_CODE_RE = re.compile(r"[a-z0-9][a-z0-9._+-]*")
_PERSIAN_WORD_RE = re.compile(r"[آ-ی]+")


@dataclass(frozen=True)
class VerifierSpec:
    """Staged CPU NLI model definition."""

    source: str
    model_file: str
    license: str
    max_length: int = 512
    labels: tuple[str, str, str] | None = None


# Both models are MIT-licensed multilingual NLI cross-encoders. Their
# id2label maps to entailment/neutral/contradiction; files are staged under
# <verifier_cache_dir>/<slug>/ with no network download during verification.
NLI_MODEL_SPECS: dict[str, VerifierSpec] = {
    "MoritzLaurer/mDeBERTa-v3-base-mnli-xnli": VerifierSpec(
        source="MoritzLaurer/mDeBERTa-v3-base-mnli-xnli",
        model_file="onnx/model_quantized.onnx",
        license="mit",
        max_length=512,
    ),
    "MoritzLaurer/multilingual-MiniLMv2-L6-mnli-xnli": VerifierSpec(
        source="MoritzLaurer/multilingual-MiniLMv2-L6-mnli-xnli",
        model_file="onnx/model.onnx",
        license="mit",
        max_length=512,
    ),
}

# ParsBERT-nli-FarsTail-FarSick is the planned Persian-native challenger, but
# its repository has no ONNX artifact and this image has no torch/transformers
# export tooling; it is intentionally not registered until a staged ONNX file
# and its LABEL_0/1/2 class order are verified.


# Persian number words ---------------------------------------------------------

_ONES = {
    "صفر": 0,
    "یک": 1,
    "یه": 1,
    "دو": 2,
    "سه": 3,
    "چهار": 4,
    "پنج": 5,
    "شش": 6,
    "شیش": 6,
    "هفت": 7,
    "هشت": 8,
    "نه": 9,
}
_TEENS = {
    "ده": 10,
    "یازده": 11,
    "دوازده": 12,
    "سیزده": 13,
    "چهارده": 14,
    "پانزده": 15,
    "پونزده": 15,
    "شانزده": 16,
    "شونزده": 16,
    "هفده": 17,
    "هجده": 18,
    "نوزده": 19,
}
_TENS = {
    "بیست": 20,
    "سی": 30,
    "چهل": 40,
    "پنجاه": 50,
    "شصت": 60,
    "هفتاد": 70,
    "هشتاد": 80,
    "نود": 90,
}
_HUNDREDS = {
    "صد": 100,
    "دویست": 200,
    "سیصد": 300,
    "چهارصد": 400,
    "پانصد": 500,
    "ششصد": 600,
    "هفتصد": 700,
    "هشتصد": 800,
    "نهصد": 900,
}
_SCALES = {"هزار": 1_000, "میلیون": 1_000_000}
_NUMBER_WORDS = {**_ONES, **_TEENS, **_TENS, **_HUNDREDS}
_UNIT_AFTER_ONE = frozenset(
    {
        "خدمت",
        "عدد",
        "تومان",
        "ریال",
        "سال",
        "ماه",
        "روز",
        "هزار",
        "میلیون",
        "ولت",
        "آمپر",
        "میکروفاراد",
        "نانوفاراد",
        "گرم",
        "کیلو",
        "متر",
    }
)

# Common commercial claims that are not supported unless the source mentions
# them. This catches extra properties without turning every unknown word into
# a contradiction.
_UNSUPPORTED_TERMS = (
    "گارانتی",
    "ضمانت",
    "رایگان",
    "اقساط",
    "پارکینگ",
    "تخفیف",
    "ضد استاتیک",
    "ضداستاتیک",
    "ارسال سریع",
)


@dataclass(frozen=True)
class NumberMention:
    value: float
    start: int
    end: int


def _norm(text: str) -> str:
    prepared = normalize_persian(text).lower().replace("٫", ".")
    return _THOUSANDS_RE.sub("", " ".join(prepared.split()))


def _strip_citations(sentence: str) -> str:
    return _CITATION_RE.sub(" ", sentence)


def _content(sentence: str) -> str:
    return _norm(_strip_citations(sentence))


def _parse_number_words(
    tokens: Sequence[tuple[str, int, int]],
) -> list[tuple[float, int, int]]:
    results: list[tuple[float, int, int]] = []
    index = 0
    count = len(tokens)
    while index < count:
        word, start, _end = tokens[index]
        if word not in _NUMBER_WORDS and word not in _SCALES:
            index += 1
            continue
        parts: list[str] = []
        last_end = start
        cursor = index
        while cursor < count:
            token, _token_start, token_end = tokens[cursor]
            if (
                token in _NUMBER_WORDS
                or token in _SCALES
                or (
                    token == "و"
                    and parts
                    and cursor + 1 < count
                    and tokens[cursor + 1][0] in _NUMBER_WORDS | _SCALES
                )
            ):
                parts.append(token)
                last_end = token_end
                cursor += 1
            else:
                break
        next_word = tokens[cursor][0] if cursor < count else ""
        if parts == ["یک"] and next_word not in _UNIT_AFTER_ONE:
            # Indefinite article ("یک رستوران"), not a numeric claim.
            index = cursor
            continue
        total = 0
        current = 0
        for part in parts:
            if part == "و":
                continue
            if part in _SCALES:
                scale = _SCALES[part]
                current = current or 1
                total += current * scale
                current = 0
            else:
                current += _NUMBER_WORDS[part]
        value = float(total + current)
        results.append((value, start, last_end))
        index = cursor
    return results


def extract_numbers(text: str) -> list[NumberMention]:
    """Extract digits and Persian number words from normalized text."""
    text = _norm(text)
    mentions: list[NumberMention] = []
    for match in _NUMBER_RE.finditer(text):
        mentions.append(
            NumberMention(float(match.group(0)), match.start(), match.end())
        )
    tokens = [
        (match.group(0), match.start(), match.end())
        for match in _PERSIAN_WORD_RE.finditer(text)
    ]
    for value, start, end in _parse_number_words(tokens):
        mentions.append(NumberMention(value, start, end))
    mentions.sort(key=lambda item: (item.start, item.end))
    return mentions


def _numbers_close(left: float, right: float) -> bool:
    return math.isclose(left, right, rel_tol=1e-9, abs_tol=1e-6)


def _field_strings(fields: dict[str, Any], key: str) -> list[str]:
    value = fields.get(key)
    if isinstance(value, str) and value.strip():
        return [_norm(value)]
    return []


def _field_numbers(fields: dict[str, Any], key: str) -> list[float]:
    value = fields.get(key)
    if isinstance(value, bool):
        return []
    if isinstance(value, (int, float)):
        return [float(value)]
    return []


@dataclass
class _SourceView:
    source: AnswerSource
    fields: dict[str, Any]
    name: str
    evidence: str
    numbers: tuple[float, ...]

    @classmethod
    def build(cls, source: AnswerSource, restricted: frozenset[str]) -> _SourceView:
        fields = {
            key: value for key, value in source.fields.items() if key not in restricted
        }
        evidence = _norm(_format_fields(fields))
        name = _norm(str(fields.get("name", ""))) if fields.get("name") else ""
        numbers = tuple(item.value for item in extract_numbers(evidence))
        return cls(
            source=source,
            fields=fields,
            name=name,
            evidence=evidence,
            numbers=numbers,
        )


@dataclass(frozen=True)
class GuardAssessment:
    verdict: str | None
    reasons: tuple[str, ...]


def _availability(fields: dict[str, Any]) -> bool | None:
    in_stock = fields.get("in_stock")
    if isinstance(in_stock, bool):
        return in_stock
    stock = fields.get("stock")
    if isinstance(stock, (int, float)) and not isinstance(stock, bool):
        return stock > 0
    available = fields.get("available")
    if isinstance(available, bool):
        return available
    return None


def _has_any_value(values: Sequence[float], claimed: float) -> bool:
    return any(_numbers_close(value, claimed) for value in values)


def _assess(
    sentence: str,
    sources: Sequence[AnswerSource],
    restricted: frozenset[str],
) -> GuardAssessment:
    cited_indices = list(dict.fromkeys(citation_indices(sentence)))
    by_index = {source.index: source for source in sources}
    valid = [by_index[index] for index in cited_indices if index in by_index]
    if not valid:
        return GuardAssessment("not_entailed", ("no_valid_citation",))

    views = [_SourceView.build(source, restricted) for source in valid]
    content = _content(sentence)
    named = [view for view in views if view.name]
    matched = [view for view in named if view.name in content]
    if named and not matched:
        return GuardAssessment("not_entailed", ("wrong_subject_or_citation",))
    if not matched:
        matched = views

    claims: list[str] = []
    unknown: list[str] = []

    def contradicted(reason: str) -> GuardAssessment:
        return GuardAssessment("contradicted", (reason,))

    def field_values(key: str) -> list[str]:
        values: list[str] = []
        for view in matched:
            values.extend(_field_strings(view.fields, key))
        return values

    def numeric_values(keys: Sequence[str]) -> list[float]:
        values: list[float] = []
        for view in matched:
            for key in keys:
                values.extend(_field_numbers(view.fields, key))
        return values

    evidence = " ".join(view.evidence for view in matched)
    numbers = extract_numbers(content)
    allowed_extra: list[float] = []

    # Availability and explicit negation -----------------------------------
    negative_available = any(
        marker in content for marker in ("موجودی ندارد", "موجود نیست", "ناموجود")
    )
    positive_available = ("موجود است" in content) and not negative_available
    if negative_available or positive_available:
        states = [
            state
            for view in matched
            if (state := _availability(view.fields)) is not None
        ]
        if not states:
            unknown.append("availability")
        elif negative_available:
            if any(states):
                return contradicted("availability_negation")
            claims.append("availability")
        else:
            if not any(states):
                return contradicted("availability")
            claims.append("availability")

    neighborhood_negation = re.search(r"در\s+محله\s+(.+?)\s+نیست", content)
    if neighborhood_negation:
        claimed = neighborhood_negation.group(1).strip(" .،؛")
        neighborhoods = field_values("neighborhood")
        if claimed in neighborhoods or f"محله {claimed}" in neighborhoods:
            return contradicted("neighborhood_negation")
        return GuardAssessment("not_entailed", ("negation_unverified",))

    # Field-specific claims ------------------------------------------------
    if "تومان" in content or "ریال" in content:
        marker = content.find("تومان")
        if marker < 0:
            marker = content.find("ریال")
        before = [item for item in numbers if item.end <= marker]
        if before:
            claimed = before[-1].value
            price_keys = [
                key
                for key in {key for view in matched for key in view.fields}
                if key in ("sale_price", "price")
                or (key.endswith("_price") and "range" not in key)
            ]
            prices = numeric_values(sorted(price_keys))
            if prices:
                if not _has_any_value(prices, claimed):
                    return contradicted("price_mismatch")
                claims.append("price")
            else:
                unknown.append("price")

    stock_match = re.search(r"عدد\s+موجود", content)
    if stock_match:
        before = [item for item in numbers if item.end <= stock_match.start()]
        if before:
            claimed = before[-1].value
            stocks = numeric_values(("stock",))
            if stocks:
                if not _has_any_value(stocks, claimed):
                    return contradicted("stock_mismatch")
                claims.append("stock")
            else:
                unknown.append("stock")

    service_token = re.search(r"(?<![آ-ی])خدمت(?![آ-ی])", content)
    if service_token:
        before = [item for item in numbers if item.end <= service_token.start()]
        if before:
            claimed = before[-1].value
            lists = [
                view.fields["services"]
                for view in matched
                if isinstance(view.fields.get("services"), list)
            ]
            if lists:
                counts = [float(len(items)) for items in lists]
                if not _has_any_value(counts, claimed):
                    return contradicted("services_count_mismatch")
                claims.append("services_count")
                allowed_extra.append(claimed)
            else:
                unknown.append("services_count")

    if "امتیاز" in content and numbers:
        claimed = numbers[-1].value
        ratings = numeric_values(("rating",))
        if ratings:
            if not any(abs(value - claimed) <= 0.05 for value in ratings):
                return contradicted("rating_mismatch")
            claims.append("rating")
        else:
            unknown.append("rating")

    if "شماره تماس" in content:
        phones = re.findall(r"\d[\d-]{5,}", content)
        if phones:
            claimed_phone = re.sub(r"\D", "", phones[-1])
            source_phones = [
                re.sub(r"\D", "", value) for value in field_values("phone")
            ]
            if source_phones:
                if claimed_phone not in source_phones:
                    return contradicted("phone_mismatch")
                claims.append("phone")
            else:
                unknown.append("phone")

    if "قفسه" in content:
        shelf_match = re.search(r"قفسه\s+([a-z0-9][a-z0-9._+-]*)", content)
        if shelf_match:
            claimed = shelf_match.group(1).strip("._+-")
            shelves = [value.strip("._+-") for value in field_values("shelf")]
            if shelves:
                if claimed not in shelves:
                    return contradicted("shelf_mismatch")
                claims.append("shelf")
            else:
                unknown.append("shelf")

    if "کد" in content:
        code_match = re.search(r"کد\s+([a-z0-9][a-z0-9._+-]*)", content)
        if code_match:
            claimed = code_match.group(1).strip("._+-")
            code_keys = sorted(
                {
                    key
                    for view in matched
                    for key in view.fields
                    if key in ("part_code", "code", "sku") or key.endswith("_code")
                }
            )
            codes = [
                value.strip("._+-") for key in code_keys for value in field_values(key)
            ]
            if codes:
                if claimed not in codes:
                    return contradicted("code_mismatch")
                claims.append("code")
            else:
                unknown.append("code")

    if "دسته" in content:
        categories = field_values("category")
        claimed_category = None
        category_match = re.search(r"در\s+دسته\s+(.+?)\s+قرار\s+می\s+گیرد", content)
        if category_match:
            claimed_category = category_match.group(1).strip()
        else:
            for view in matched:
                position = content.find(view.name) if view.name else -1
                if position < 0:
                    continue
                tail = content[position + len(view.name) :]
                tail_match = re.match(r"\s+(.+?)\s+است(?:\s|$|\.)", tail)
                if tail_match:
                    claimed_category = tail_match.group(1).strip()
                    break
        if categories:
            if claimed_category is not None:
                if claimed_category not in categories:
                    return contradicted("category_mismatch")
            elif not any(value in content for value in categories):
                return contradicted("category_mismatch")
            claims.append("category")
        else:
            unknown.append("category")

    if "محدوده قیمت" in content:
        ranges = field_values("price_range")
        if ranges:
            if not any(value in content for value in ranges):
                return contradicted("price_range_mismatch")
            claims.append("price_range")
        else:
            unknown.append("price_range")

    if "برند" in content or "بسته بندی" in content:
        brand_match = re.search(
            r"از\s+برند\s+(.+?)\s+و\s+در\s+بسته\s+بندی\s+(.+?)\s+"
            r"عرضه\s+می\s+شود",
            content,
        )
        if brand_match:
            claimed_brand = brand_match.group(1).strip()
            claimed_package = brand_match.group(2).strip()
            brands = field_values("brand")
            packages = field_values("package")
            if brands:
                if claimed_brand not in brands:
                    return contradicted("brand_mismatch")
                claims.append("brand")
            else:
                unknown.append("brand")
            if packages:
                if claimed_package not in packages:
                    return contradicted("package_mismatch")
                claims.append("package")
            else:
                unknown.append("package")
        else:
            for key, label in (("brand", "brand"), ("package", "package")):
                values = field_values(key)
                if values:
                    if not any(value in content for value in values):
                        return contradicted(f"{label}_mismatch")
                    claims.append(label)
                else:
                    unknown.append(label)

    if "محله" in content and "نیست" not in content:
        neighborhoods = field_values("neighborhood")
        if neighborhoods:
            if not any(value in content for value in neighborhoods):
                return contradicted("neighborhood_mismatch")
            claims.append("neighborhood")
        else:
            unknown.append("neighborhood")

    category_pattern = re.search(r"(?<![آ-ی])یک\s+(.+?)\s+در\s+(.+?)\s+است", content)
    if category_pattern:
        claimed_category = category_pattern.group(1).strip()
        claimed_area = category_pattern.group(2).strip(" .،؛")
        categories = field_values("category")
        neighborhoods = field_values("neighborhood")
        if categories:
            if claimed_category not in categories:
                return contradicted("category_mismatch")
            claims.append("category")
        elif "یک" in content:
            unknown.append("category")
        if neighborhoods:
            if claimed_area not in neighborhoods:
                return contradicted("neighborhood_mismatch")
            claims.append("neighborhood")
        elif "یک" in content:
            unknown.append("neighborhood")

    if "نشانی" in content:
        addresses = field_values("address")
        if addresses:
            if not any(value in content for value in addresses):
                return contradicted("address_mismatch")
            claims.append("address")
        else:
            unknown.append("address")

    if "خدمات" in content:
        services = [
            _norm(item)
            for view in matched
            if isinstance(view.fields.get("services"), list)
            for item in view.fields["services"]
            if isinstance(item, str)
        ]
        if services:
            if any(service in content for service in services):
                claims.append("services")
            else:
                unknown.append("services")
        else:
            unknown.append("services")

    # Unsupported additions (warranty, parking, free shipping, ...) --------
    for term in _UNSUPPORTED_TERMS:
        if term in content and term not in evidence:
            return GuardAssessment("not_entailed", (f"unsupported_addition:{term}",))

    if unknown:
        return GuardAssessment("not_entailed", (f"unverified_claim:{unknown[0]}",))

    # Generic numeric / Latin-code veto for values not tied to a field rule.
    source_numbers = [value for view in matched for value in view.numbers]
    for mention in numbers:
        if _has_any_value(source_numbers, mention.value):
            continue
        if _has_any_value(allowed_extra, mention.value):
            continue
        return contradicted("numeric_mismatch")

    sentence_codes = {token.strip("._+-") for token in _CODE_RE.findall(content)}
    sentence_codes = {
        token for token in sentence_codes if any(c.isalpha() for c in token)
    }
    source_codes = {
        token.strip("._+-")
        for view in matched
        for token in _CODE_RE.findall(view.evidence)
    }
    if sentence_codes - source_codes:
        return contradicted("code_mismatch")

    if claims:
        return GuardAssessment(
            "supported", tuple(f"verified:{name}" for name in sorted(set(claims)))
        )
    return GuardAssessment(None, ("no_field_claim",))


def assess_sentence(
    sentence: str,
    sources: Sequence[AnswerSource],
    *,
    restricted_fields: Collection[str] = (),
) -> GuardAssessment:
    """Run only the deterministic guard on one sentence."""
    restricted = DEFAULT_RESTRICTED_FIELDS | frozenset(restricted_fields)
    return _assess(sentence, sources, restricted)


def deterministic_verdict(
    sentence: str,
    sources: Sequence[AnswerSource],
    *,
    restricted_fields: Collection[str] = (),
) -> tuple[str, list[str]]:
    """Return a three-class verdict from the deterministic guard/baseline."""
    restricted = DEFAULT_RESTRICTED_FIELDS | frozenset(restricted_fields)
    assessment = _assess(sentence, sources, restricted)
    return assessment.verdict or "not_entailed", list(assessment.reasons)


# Optional ONNX NLI model ------------------------------------------------------


class PairClassifier:
    """Protocol for sentence/source pair classifiers used by the verifier."""

    model_id: str

    def classify(self, pairs: Sequence[tuple[str, str]]) -> list[dict[str, float]]:
        raise NotImplementedError


def _softmax(logits: Sequence[float]) -> list[float]:
    peak = max(logits)
    exps = [math.exp(value - peak) for value in logits]
    total = sum(exps)
    return [value / total for value in exps]


def _resolve_label_map(model_dir: Path, spec: VerifierSpec) -> dict[int, str]:
    config_path = model_dir / "config.json"
    if not config_path.is_file():
        raise FileNotFoundError(f"missing model config: {config_path}")
    config = json.loads(config_path.read_text(encoding="utf-8"))
    id2label = config.get("id2label")
    if spec.labels is not None:
        labels = list(spec.labels)
    elif isinstance(id2label, dict):
        labels = [str(id2label[str(index)]) for index in range(len(id2label))]
    else:
        raise ValueError(f"model {model_dir} has no id2label mapping")
    mapping: dict[int, str] = {}
    for index, label in enumerate(labels):
        lower = label.lower()
        if "entail" in lower:
            mapping[index] = "supported"
        elif "contradict" in lower:
            mapping[index] = "contradicted"
        elif "neutral" in lower:
            mapping[index] = "not_entailed"
        else:
            raise ValueError(
                f"unsupported NLI label {label!r} at index {index} in {model_dir}"
            )
    if set(mapping.values()) != {"supported", "contradicted", "not_entailed"}:
        raise ValueError(f"incomplete NLI label mapping in {model_dir}: {mapping}")
    return mapping


def _pad_token_id(tokenizer: Any, model_dir: Path) -> int:
    for filename in ("tokenizer_config.json", "special_tokens_map.json"):
        path = model_dir / filename
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        pad = data.get("pad_token")
        if isinstance(pad, dict):
            pad = pad.get("content")
        if isinstance(pad, str):
            token_id = tokenizer.token_to_id(pad)
            if token_id is not None:
                return int(token_id)
    for token in ("[PAD]", "<pad>"):
        token_id = tokenizer.token_to_id(token)
        if token_id is not None:
            return int(token_id)
    return 0


class OnnxNliClassifier:
    """CPU NLI classifier using onnxruntime + tokenizers directly."""

    def __init__(
        self,
        model_name: str,
        *,
        cache_dir: str | Path | None = None,
        threads: int | None = None,
    ) -> None:
        if model_name not in NLI_MODEL_SPECS:
            raise ValueError(f"unsupported verifier model: {model_name}")
        spec = NLI_MODEL_SPECS[model_name]
        root = Path(
            cache_dir
            or settings.verifier_cache_dir
            or Path.home() / ".cache" / "behyaab" / "verifier"
        )
        slug = model_name.rsplit("/", 1)[-1]
        model_dir = root / slug
        model_path = model_dir / spec.model_file
        tokenizer_path = model_dir / "tokenizer.json"
        if not model_path.is_file():
            raise FileNotFoundError(f"missing staged verifier ONNX model: {model_path}")
        if not tokenizer_path.is_file():
            raise FileNotFoundError(
                f"missing staged verifier tokenizer: {tokenizer_path}"
            )

        import onnxruntime as ort
        from tokenizers import Tokenizer

        self.model_id = model_name
        self.model_dir = model_dir
        self._label_map = _resolve_label_map(model_dir, spec)
        self._tokenizer = Tokenizer.from_file(str(tokenizer_path))
        pad_id = _pad_token_id(self._tokenizer, model_dir)
        self._tokenizer.enable_truncation(
            max_length=spec.max_length, strategy="only_first"
        )
        self._tokenizer.enable_padding(pad_id=pad_id, pad_token="[PAD]")
        options = ort.SessionOptions()
        if threads is not None:
            options.intra_op_num_threads = max(1, int(threads))
            options.inter_op_num_threads = 1
        self._session = ort.InferenceSession(
            str(model_path),
            sess_options=options,
            providers=["CPUExecutionProvider"],
        )
        self._input_names = {item.name for item in self._session.get_inputs()}
        output_shape = self._session.get_outputs()[0].shape
        expected = len(self._label_map)
        if len(output_shape) != 2 or (
            isinstance(output_shape[1], int) and output_shape[1] != expected
        ):
            raise ValueError(
                f"unexpected ONNX output shape for {model_name}: {output_shape}"
            )

    def classify(self, pairs: Sequence[tuple[str, str]]) -> list[dict[str, float]]:
        if not pairs:
            return []
        normalized = [
            (_norm(premise), _norm(hypothesis)) for premise, hypothesis in pairs
        ]
        encodings = self._tokenizer.encode_batch(normalized)
        input_ids = [encoding.ids for encoding in encodings]
        attention_mask = [encoding.attention_mask for encoding in encodings]
        feeds: dict[str, Any] = {
            "input_ids": input_ids,
            "attention_mask": attention_mask,
        }
        if "token_type_ids" in self._input_names:
            feeds["token_type_ids"] = [encoding.type_ids for encoding in encodings]
        feeds = {name: feeds[name] for name in self._input_names if name in feeds}
        logits = self._session.run(None, feeds)[0]
        results: list[dict[str, float]] = []
        for row in logits:
            probabilities = _softmax([float(value) for value in row])
            labelled = {
                self._label_map[index]: probabilities[index]
                for index in range(len(probabilities))
            }
            results.append(
                {
                    "supported": labelled["supported"],
                    "not_entailed": labelled["not_entailed"],
                    "contradicted": labelled["contradicted"],
                }
            )
        return results


def nli_label(
    probabilities: dict[str, float],
    *,
    entailment_threshold: float = 0.5,
    contradiction_threshold: float = 0.5,
) -> str:
    if probabilities["supported"] >= entailment_threshold:
        return "supported"
    if probabilities["contradicted"] >= contradiction_threshold:
        return "contradicted"
    return "not_entailed"


def aggregate_nli(
    per_source: Sequence[dict[str, float]],
    *,
    entailment_threshold: float = 0.5,
    contradiction_threshold: float = 0.5,
) -> tuple[str, float]:
    """Combine per-source NLI probabilities into one sentence verdict."""
    if not per_source:
        return "not_entailed", 0.0
    labels = [
        nli_label(
            probabilities,
            entailment_threshold=entailment_threshold,
            contradiction_threshold=contradiction_threshold,
        )
        for probabilities in per_source
    ]
    if "supported" in labels:
        verdict = "supported"
    elif "contradicted" in labels:
        verdict = "contradicted"
    else:
        verdict = "not_entailed"
    score = max(probabilities[verdict] for probabilities in per_source)
    return verdict, score


def source_evidence(
    source: AnswerSource, *, restricted_fields: Collection[str] = ()
) -> str:
    """Serialise non-restricted source fields like answers._format_fields."""
    restricted = DEFAULT_RESTRICTED_FIELDS | frozenset(restricted_fields)
    return _format_fields(_filtered(source, restricted))


def filtered_fields(
    source: AnswerSource, restricted_fields: Collection[str] = ()
) -> dict[str, Any]:
    """Return only non-restricted fields for verification."""
    restricted = DEFAULT_RESTRICTED_FIELDS | frozenset(restricted_fields)
    return _filtered(source, restricted)


class Verifier:
    """Per-sentence verifier with deterministic guard and optional NLI."""

    def __init__(
        self,
        classifier: PairClassifier | None = None,
        *,
        restricted_fields: Collection[str] = (),
        entailment_threshold: float = 0.5,
        contradiction_threshold: float = 0.5,
        aggregation: str = "separate",
    ) -> None:
        if aggregation not in ("separate", "concatenated"):
            raise ValueError(f"unknown aggregation: {aggregation}")
        self.classifier = classifier
        self.model_id = (
            classifier.model_id if classifier is not None else "deterministic"
        )
        self.restricted = DEFAULT_RESTRICTED_FIELDS | frozenset(restricted_fields)
        self.entailment_threshold = float(entailment_threshold)
        self.contradiction_threshold = float(contradiction_threshold)
        self.aggregation = aggregation

    def verify_sentence(
        self, sentence_index: int, sentence: str, sources: Sequence[AnswerSource]
    ) -> dict[str, Any]:
        raw_citations = citation_indices(sentence)
        by_index = {source.index: source for source in sources}
        valid_indices = list(
            dict.fromkeys(index for index in raw_citations if index in by_index)
        )
        valid_sources = [by_index[index] for index in valid_indices]
        assessment = _assess(sentence, sources, self.restricted)

        source_verdicts: list[dict[str, Any]] = []
        if self.classifier is None or assessment.verdict is not None:
            verdict = assessment.verdict or "not_entailed"
            reasons = list(assessment.reasons) or ["insufficient_evidence"]
            score = 1.0
            source_verdicts = [
                {
                    "source_index": index,
                    "verdict": verdict,
                    "scores": {},
                }
                for index in valid_indices
            ]
        else:
            pairs = [
                (
                    source_evidence(source, restricted_fields=self.restricted),
                    _strip_citations(sentence),
                )
                for source in valid_sources
            ]
            if self.aggregation == "concatenated":
                combined = " | ".join(premise for premise, _ in pairs)
                probabilities = self.classifier.classify(
                    [(combined, _strip_citations(sentence))]
                )[0]
                per_source = [probabilities for _ in valid_indices]
            else:
                per_source = self.classifier.classify(pairs)
            source_verdicts = []
            for index, probabilities in zip(valid_indices, per_source):
                label = nli_label(
                    probabilities,
                    entailment_threshold=self.entailment_threshold,
                    contradiction_threshold=self.contradiction_threshold,
                )
                source_verdicts.append(
                    {
                        "source_index": index,
                        "verdict": label,
                        "scores": probabilities,
                    }
                )
            verdict, score = aggregate_nli(
                per_source,
                entailment_threshold=self.entailment_threshold,
                contradiction_threshold=self.contradiction_threshold,
            )
            reasons = list(assessment.reasons) + [f"nli:{self.aggregation}"]

        return {
            "sentence_index": sentence_index,
            "text": sentence,
            "citations": raw_citations,
            "verdict": verdict,
            "score": round(float(score), 6),
            "source_verdicts": source_verdicts,
            "reasons": reasons,
        }

    def verify_text(
        self, text: str, sources: Sequence[AnswerSource]
    ) -> list[dict[str, Any]]:
        return [
            self.verify_sentence(index, sentence, sources)
            for index, sentence in enumerate(split_sentences(text))
        ]

    def verify_answer(
        self,
        answer: AnswerPayload,
        sources: Sequence[AnswerSource] | None = None,
    ) -> list[dict[str, Any]]:
        if answer.status != "ok":
            return []
        return self.verify_text(
            answer.answer, sources if sources is not None else answer.sources
        )


def _filtered(source: AnswerSource, restricted: frozenset[str]) -> dict[str, Any]:
    return {key: value for key, value in source.fields.items() if key not in restricted}


def create_verifier(
    model_name: str | None = None,
    *,
    cache_dir: str | Path | None = None,
    threads: int | None = None,
    classifier: PairClassifier | None = None,
    restricted_fields: Collection[str] = (),
    entailment_threshold: float = 0.5,
    contradiction_threshold: float = 0.5,
    aggregation: str = "separate",
) -> Verifier:
    """Create a verifier; no silent fallback when a model is requested."""
    if classifier is not None and model_name:
        raise ValueError("pass either classifier or model_name, not both")
    resolved = model_name if model_name is not None else settings.verifier_model
    resolved = (resolved or "").strip()
    if classifier is None and resolved and resolved != "deterministic":
        classifier = OnnxNliClassifier(
            resolved,
            cache_dir=cache_dir,
            threads=threads,
        )
    return Verifier(
        classifier,
        restricted_fields=restricted_fields,
        entailment_threshold=entailment_threshold,
        contradiction_threshold=contradiction_threshold,
        aggregation=aggregation,
    )


def verify_answer(
    answer: AnswerPayload | str,
    sources: Sequence[AnswerSource] | None = None,
    *,
    model_name: str | None = None,
    cache_dir: str | Path | None = None,
    threads: int | None = None,
    classifier: PairClassifier | None = None,
    restricted_fields: Collection[str] = (),
) -> list[dict[str, Any]]:
    """Verify a cited answer and return the per-sentence contract."""
    verifier = create_verifier(
        model_name,
        cache_dir=cache_dir,
        threads=threads,
        classifier=classifier,
        restricted_fields=restricted_fields,
    )
    if isinstance(answer, AnswerPayload):
        return verifier.verify_answer(answer, sources)
    if not isinstance(answer, str):
        raise TypeError("answer must be an AnswerPayload or string")
    return verifier.verify_text(answer, list(sources or []))

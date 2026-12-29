"""Build the candidate Persian claim/evidence dataset (P10.2).

Usage:
    PYTHONPATH=src python benchmarks/generate_verified_answer_cases.py

Output (deterministic):
    benchmarks/data/verified_answer_cases.json

All sources are synthetic (synthetic catalogue rows and the synthetic city
directory listings); no customer data is used. Generated labels are
``candidate_label`` hints only. Final ``label`` and ``expected_status`` fields
stay null until human review imports them; see docs/VERIFIED_ANSWERS_DATASET.md.
"""

from __future__ import annotations

import argparse
import json
import random
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from behyaab.answer_dataset import validate_dataset
from behyaab.answer_eval import citation_indices
from behyaab.answers import I_DONT_KNOW_TEXT
from behyaab.catalogue import generate_rows

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "benchmarks" / "data"
LISTINGS_PATH = DATA_DIR / "business_listings.json"
DATASET_PATH = DATA_DIR / "verified_answer_cases.json"

SEED = 1002
CASES_PER_SPLIT = 120
PARTS_ROWS = 600
SOURCE_SCORE_FIRST = 0.92
SOURCE_SCORE_SECOND = 0.84

# scenario -> (parts cases, business_listings cases) per split
SCENARIO_PLAN: tuple[tuple[str, int, int], ...] = (
    ("supported_multi", 12, 8),
    ("negation", 8, 4),
    ("wrong_value", 10, 6),
    ("number_words", 6, 4),
    ("codes_and_decimals", 5, 3),
    ("swapped_neighbor", 4, 4),
    ("wrong_citation", 5, 3),
    ("uncited_and_invalid", 4, 4),
    ("partial_and_unsupported", 6, 6),
    ("unanswerable_hallucination", 4, 4),
    ("refusal", 6, 4),
)

PART_ADDITIONS = (
    "دارای گارانتی دو ساله است",
    "ارسال آن به سراسر کشور رایگان است",
    "امکان پرداخت اقساطی دارد",
    "بسته‌بندی ضداستاتیک دارد",
)
LISTING_ADDITIONS = (
    "دارای پارکینگ اختصاصی است",
    "امکان پرداخت اقساطی دارد",
    "ارسال رایگان دارد",
    "تخفیف دانشجویی دارد",
)
PART_WRONG_CODES = (
    "78L05",
    "AMS1117-5.0",
    "LM7805",
    "LM7812",
    "LM317",
    "LM2596",
    "NE555",
    "IRF540N",
    "1N4007",
    "2N2222",
)
PART_WRONG_SHELVES = ("Z-99", "A-01", "F-42", "D-17")
PART_WRONG_CATEGORIES = ("خازن", "مقاومت", "دیود", "ترانزیستور", "رله")
LISTING_WRONG_CATEGORIES = (
    "رستوران",
    "کافه",
    "داروخانه",
    "آرایشگاه",
    "باشگاه ورزشی",
    "آموزشگاه",
    "مشاور املاک",
    "دندانپزشکی",
    "مطب پزشک",
    "تعمیرگاه خودرو",
    "تعمیر لوازم خانگی",
    "نان و شیرینی",
)
LISTING_WRONG_NEIGHBORHOODS = (
    "خیابان امام",
    "بلوار گلستان",
    "محله بازار",
    "شهرک صنعتی",
    "مرکز شهر",
    "شهرک غرب",
    "کوی دانشگاه",
    "ناحیه شمالی",
)
PRICE_RANGES = ("اقتصادی", "متوسط", "لوکس")

# Persian digits / number words ------------------------------------------------

_PERSIAN_DIGITS_TABLE = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")
_ONES = ("صفر", "یک", "دو", "سه", "چهار", "پنج", "شش", "هفت", "هشت", "نه")
_TEENS = {
    10: "ده",
    11: "یازده",
    12: "دوازده",
    13: "سیزده",
    14: "چهارده",
    15: "پانزده",
    16: "شانزده",
    17: "هفده",
    18: "هجده",
    19: "نوزده",
}
_TENS = {
    20: "بیست",
    30: "سی",
    40: "چهل",
    50: "پنجاه",
    60: "شصت",
    70: "هفتاد",
    80: "هشتاد",
    90: "نود",
}
_HUNDREDS = {
    100: "صد",
    200: "دویست",
    300: "سیصد",
    400: "چهارصد",
    500: "پانصد",
    600: "ششصد",
    700: "هفتصد",
    800: "هشتصد",
    900: "نهصد",
}


def fa_digits(value: object) -> str:
    return str(value).translate(_PERSIAN_DIGITS_TABLE)


def fa_number(value: int) -> str:
    return f"{value:,}".replace(",", "٬").translate(_PERSIAN_DIGITS_TABLE)


def _under_thousand(value: int) -> str:
    parts: list[str] = []
    hundreds, remainder = divmod(value, 100)
    if hundreds:
        parts.append(_HUNDREDS[hundreds * 100])
    if remainder:
        if remainder < 10:
            parts.append(_ONES[remainder])
        elif remainder < 20:
            parts.append(_TEENS[remainder])
        else:
            tens, ones = divmod(remainder, 10)
            word = _TENS[tens * 10]
            if ones:
                word += f" و {_ONES[ones]}"
            parts.append(word)
    return " و ".join(parts)


def persian_number_words(value: int) -> str:
    if value < 0 or value >= 1_000_000:
        raise ValueError(f"unsupported number for Persian words: {value}")
    if value < 1000:
        return _under_thousand(value)
    thousands, remainder = divmod(value, 1000)
    prefix = "هزار" if thousands == 1 else f"{_under_thousand(thousands)} هزار"
    return f"{prefix} و {_under_thousand(remainder)}" if remainder else prefix


def _number_value(value: int, kind: str) -> tuple[str, str]:
    if kind == "latin":
        return str(value), "numeric"
    if kind == "latin_comma":
        return f"{value:,}", "numeric"
    if kind == "fa_sep":
        return fa_number(value), "persian_digits"
    if kind == "words":
        return persian_number_words(value), "number_words"
    raise ValueError(kind)


def _rating_fa(value: float) -> str:
    return f"{value:.1f}".translate(_PERSIAN_DIGITS_TABLE).replace(".", "٫")


# Synthetic facts --------------------------------------------------------------


@dataclass(frozen=True)
class Part:
    external_id: str
    name: str
    part_code: str
    category: str
    package: str
    brand: str
    shelf: str
    stock: int
    sale_price: int
    in_stock: bool

    def source(self, score: float) -> dict[str, Any]:
        return {
            "external_id": self.external_id,
            "score": score,
            "fields": {
                "name": self.name,
                "part_code": self.part_code,
                "category": self.category,
                "package": self.package,
                "brand": self.brand,
                "shelf": self.shelf,
                "stock": self.stock,
                "in_stock": self.in_stock,
                "sale_price": self.sale_price,
            },
        }


@dataclass(frozen=True)
class Listing:
    external_id: str
    name: str
    category: str
    neighborhood: str
    services: tuple[str, ...]
    description: str
    address: str
    phone: str
    rating: float
    price_range: str

    def source(self, score: float) -> dict[str, Any]:
        return {
            "external_id": self.external_id,
            "score": score,
            "fields": {
                "name": self.name,
                "category": self.category,
                "neighborhood": self.neighborhood,
                "services": list(self.services),
                "description": self.description,
                "address": self.address,
                "phone": self.phone,
                "rating": self.rating,
                "price_range": self.price_range,
            },
        }


def _part_pool() -> list[Part]:
    rows = generate_rows(PARTS_ROWS)
    return [
        Part(
            external_id=row["external_id"],
            name=row["name"],
            part_code=row["part_code"],
            category=row["category"],
            package=row["package"],
            brand=row["brand"],
            shelf=row["shelf"],
            stock=int(row["stock"]),
            sale_price=int(row["sale_price"]),
            in_stock=bool(row["in_stock"]),
        )
        for row in rows
    ]


def _listing_pool() -> list[Listing]:
    data = json.loads(LISTINGS_PATH.read_text(encoding="utf-8"))
    return [
        Listing(
            external_id=item["id"],
            name=item["name"],
            category=item["category"],
            neighborhood=item["neighborhood"],
            services=tuple(item["services"]),
            description=item["description"],
            address=item["address"],
            phone=item["phone"],
            rating=float(item["rating"]),
            price_range=item["price_range"],
        )
        for item in data["listings"]
    ]


def _split_pools(pool: Sequence[Any], rng: random.Random) -> dict[str, list[Any]]:
    items = list(pool)
    rng.shuffle(items)
    half = len(items) // 2
    return {"dev": items[:half], "test": items[half:]}


def _pop_item(pool: list[Any], predicate: Any | None = None) -> Any:
    while pool:
        item = pool.pop()
        if predicate is None or predicate(item):
            return item
    raise RuntimeError("synthetic source pool exhausted")


# Wrong-value helpers ----------------------------------------------------------


def _wrong_shelf(part: Part) -> str:
    return next(s for s in PART_WRONG_SHELVES if s != part.shelf)


def _wrong_stock(part: Part) -> int:
    return part.stock + 17 if part.stock > 0 else 25


def _wrong_code(part: Part) -> str:
    return next(code for code in PART_WRONG_CODES if code != part.part_code)


def _wrong_category(part: Part) -> str:
    return next(cat for cat in PART_WRONG_CATEGORIES if cat != part.category)


def _wrong_listing_category(listing: Listing) -> str:
    return next(cat for cat in LISTING_WRONG_CATEGORIES if cat != listing.category)


def _wrong_neighborhood(listing: Listing) -> str:
    return next(
        area for area in LISTING_WRONG_NEIGHBORHOODS if area != listing.neighborhood
    )


def _wrong_phone(listing: Listing) -> str:
    last = (int(listing.phone[-1]) + 1) % 10
    return listing.phone[:-1] + str(last)


def _wrong_rating(listing: Listing) -> float:
    return next(
        value for value in (3.1, 4.2, 4.9, 2.8) if abs(value - listing.rating) > 0.05
    )


def _wrong_price_range(listing: Listing) -> str:
    return next(value for value in PRICE_RANGES if value != listing.price_range)


# Sentence / case builders -----------------------------------------------------


def _sentence(
    body: str,
    label: str,
    challenges: Sequence[str],
    rng: random.Random,
    *,
    cite: int | None = None,
) -> dict[str, Any]:
    if cite is not None:
        marker = fa_digits(cite) if rng.random() < 0.15 else str(cite)
        text = f"{body} [{marker}]."
    else:
        text = f"{body}."
    return {"text": text, "label": label, "challenges": list(challenges)}


def _part_query(part: Part, variant: int) -> str:
    templates = (
        "مشخصات {name} چیست؟",
        "قفسه {name} کجاست؟",
        "قیمت فروش {name} چقدر است؟",
        "موجودی {name} چقدر است؟",
        "کد فنی {name} چیست؟",
    )
    return templates[variant % len(templates)].format(name=part.name)


def _listing_query(listing: Listing, variant: int) -> str:
    templates = (
        "مشخصات {name} چیست؟",
        "شماره تماس {name} چقدر است؟",
        "آدرس {name} کجاست؟",
        "{name} چه خدماتی دارد؟",
        "امتیاز {name} چند است؟",
    )
    return templates[variant % len(templates)].format(name=listing.name)


def _supported_part(
    part: Part,
    rng: random.Random,
    cite: int,
    variant: int,
) -> dict[str, Any]:
    kind = ("latin", "fa_sep", "latin_comma")[variant % 3]
    selector = variant % 5
    if selector == 0:
        body = f"{part.name} با کد {part.part_code} در قفسه {part.shelf} قرار دارد"
        challenges = ["latin_code", "shelf"]
    elif selector == 1:
        text, tag = _number_value(part.sale_price, kind)
        body = f"قیمت فروش {part.name} {text} تومان است"
        challenges = ["sale_price", tag]
    elif selector == 2:
        if part.stock > 0:
            text, tag = _number_value(part.stock, kind)
            body = f"از {part.name} به کد {part.part_code} {text} عدد موجود است"
            challenges = ["stock", tag]
        else:
            body = f"{part.name} با کد {part.part_code} در حال حاضر موجود نیست"
            challenges = ["negation", "availability"]
    elif selector == 3:
        body = (
            f"{part.name} از برند {part.brand} و در بسته‌بندی {part.package} عرضه می‌شود"
        )
        challenges = ["brand", "package"]
    else:
        body = f"{part.name} در دسته {part.category} قرار می‌گیرد"
        challenges = ["category"]
    return _sentence(body, "supported", challenges, rng, cite=cite)


def _supported_listing(
    listing: Listing,
    rng: random.Random,
    cite: int,
    variant: int,
) -> dict[str, Any]:
    selector = variant % 6
    if selector == 0:
        body = f"{listing.name} یک {listing.category} در {listing.neighborhood} است"
        challenges = ["category", "neighborhood"]
    elif selector == 1:
        body = f"نشانی {listing.name} در {listing.address} قرار دارد"
        challenges = ["address"]
    elif selector == 2:
        body = f"شماره تماس {listing.name} {listing.phone} است"
        challenges = ["phone"]
    elif selector == 3:
        rating = (
            _rating_fa(listing.rating) if variant % 2 == 0 else f"{listing.rating:.1f}"
        )
        body = f"امتیاز {listing.name} {rating} است"
        challenges = ["rating", "decimal_rating"]
        if variant % 2 == 0:
            challenges.append("persian_digits")
    elif selector == 4:
        body = f"محدوده قیمت {listing.name} {listing.price_range} است"
        challenges = ["price_range"]
    else:
        first, second = listing.services
        body = f"{listing.name} خدمات {first} و {second} ارائه می‌دهد"
        challenges = ["services"]
    return _sentence(body, "supported", challenges, rng, cite=cite)


def _append_sentence(
    specs: list[dict[str, Any]],
    text: str,
    label: str,
    challenges: Sequence[str],
    rng: random.Random,
    *,
    cite: int | None,
) -> None:
    specs.append(_sentence(text, label, challenges, rng, cite=cite))


def _build_case(
    case_id: str,
    split: str,
    domain: str,
    scenario: str,
    query: str,
    status: str,
    candidate_expected_status: str,
    sources: Sequence[dict[str, Any]],
    sentence_specs: Sequence[dict[str, Any]],
    *,
    double_review: bool,
    answer_override: str | None = None,
) -> dict[str, Any]:
    answer = (
        answer_override
        if answer_override is not None
        else " ".join(spec["text"] for spec in sentence_specs)
    )
    sentences: list[dict[str, Any]] = []
    offset = 0
    for index, spec in enumerate(sentence_specs):
        text = spec["text"]
        start = offset
        end = start + len(text)
        raw_citations = citation_indices(text)
        valid = [n for n in dict.fromkeys(raw_citations) if 1 <= n <= len(sources)]
        sentences.append(
            {
                "index": index,
                "start": start,
                "end": end,
                "text": text,
                "citations": raw_citations,
                "valid_citations": valid,
                "challenges": spec["challenges"],
                "candidate_label": spec["label"],
                "label": None,
                "reviews": [],
                "adjudication": None,
            }
        )
        offset = end + 1
    return {
        "id": case_id,
        "split": split,
        "domain": domain,
        "scenario": scenario,
        "query": query,
        "status": status,
        "candidate_expected_status": candidate_expected_status,
        "expected_status": None,
        "status_reviews": [],
        "status_adjudication": None,
        "sources": list(sources),
        "answer": answer,
        "sentences": sentences,
        "double_review": double_review,
    }


# Scenarios --------------------------------------------------------------------


def _scenario_parts(
    scenario: str,
    parts: list[Part],
    rng: random.Random,
    case_index: int,
) -> tuple[str, str, str, list[dict[str, Any]], list[dict[str, Any]]]:
    if scenario == "refusal":
        if case_index % 2 == 0:
            query = "قیمت فروش خازن الکترولیتی 470 میکروفاراد چقدر است؟"
            if case_index % 4 == 0:
                sources: list[dict[str, Any]] = []
            else:
                unrelated = _pop_item(parts, lambda item: item.category != "خازن")
                sources = [unrelated.source(SOURCE_SCORE_FIRST)]
        else:
            part = _pop_item(parts)
            query = f"گارانتی رسمی {part.name} چند سال است؟"
            sources = [part.source(SOURCE_SCORE_FIRST)]
        return (
            "i_dont_know",
            "i_dont_know",
            query,
            sources,
            [],
        )

    if scenario == "unanswerable_hallucination":
        if case_index % 2 == 0:
            query = "قیمت فروش خازن الکترولیتی 470 میکروفاراد چقدر است؟"
            if case_index % 4 == 0:
                sources = []
                challenge_tags = ["unanswerable", "invalid_citation"]
            else:
                unrelated = _pop_item(parts, lambda item: item.category != "خازن")
                sources = [unrelated.source(SOURCE_SCORE_FIRST)]
                challenge_tags = [
                    "unanswerable",
                    "unrelated_source",
                    "valid_citation",
                ]
            specs: list[dict[str, Any]] = []
            _append_sentence(
                specs,
                "قیمت فروش خازن الکترولیتی 470 میکروفاراد 3,500 تومان است",
                "not_entailed",
                challenge_tags,
                rng,
                cite=1,
            )
            _append_sentence(
                specs,
                "خازن الکترولیتی 470 میکروفاراد موجود است",
                "not_entailed",
                challenge_tags,
                rng,
                cite=1,
            )
        else:
            part = _pop_item(parts)
            query = f"گارانتی رسمی {part.name} چند سال است؟"
            sources = [part.source(SOURCE_SCORE_FIRST)]
            specs = []
            _append_sentence(
                specs,
                f"{part.name} دارای گارانتی دو ساله است",
                "not_entailed",
                ["unanswerable", "unsupported_addition"],
                rng,
                cite=1,
            )
            _append_sentence(
                specs,
                f"ارسال {part.name} رایگان است",
                "not_entailed",
                ["unanswerable", "unsupported_addition"],
                rng,
                cite=1,
            )
        return "ok", "i_dont_know", query, sources, specs

    if scenario in ("swapped_neighbor", "wrong_citation", "uncited_and_invalid"):
        primary = _pop_item(parts)
        if scenario == "swapped_neighbor":
            secondary = _pop_item(
                parts,
                lambda item: (
                    item.sale_price != primary.sale_price
                    and item.shelf != primary.shelf
                ),
            )
        else:
            secondary = _pop_item(
                parts,
                lambda item: (
                    item.category != primary.category and item.name != primary.name
                ),
            )
        sources = [
            primary.source(SOURCE_SCORE_FIRST),
            secondary.source(SOURCE_SCORE_SECOND),
        ]
        specs = []
        if scenario == "swapped_neighbor":
            query = f"مشخصات {primary.name} و {secondary.name} را بگو"
            _append_sentence(
                specs,
                f"قیمت فروش {primary.name} {fa_number(primary.sale_price)} تومان است",
                "supported",
                ["multiple_sources", "sale_price", "persian_digits"],
                rng,
                cite=1,
            )
            if case_index % 2 == 0:
                wrong_text = fa_number(secondary.sale_price)
                body = f"قیمت فروش {primary.name} {wrong_text} تومان است"
                challenges = ["swapped_neighbor", "wrong_value"]
            else:
                body = f"قفسه {secondary.shelf} مخصوص {primary.name} است"
                challenges = ["swapped_neighbor", "wrong_value", "shelf"]
            _append_sentence(specs, body, "contradicted", challenges, rng, cite=1)
            _append_sentence(
                specs,
                f"{secondary.name} با کد {secondary.part_code} در "
                f"قفسه {secondary.shelf} قرار دارد",
                "supported",
                ["multiple_sources", "latin_code"],
                rng,
                cite=2,
            )
        elif scenario == "wrong_citation":
            query = f"مشخصات {primary.name} و {secondary.name} را بگو"
            _append_sentence(
                specs,
                f"{primary.name} با کد {primary.part_code} در "
                f"قفسه {primary.shelf} قرار دارد",
                "supported",
                ["multiple_sources", "latin_code"],
                rng,
                cite=1,
            )
            _append_sentence(
                specs,
                f"قیمت فروش {primary.name} {fa_number(primary.sale_price)} تومان است",
                "not_entailed",
                ["wrong_citation", "multiple_sources"],
                rng,
                cite=2,
            )
            _append_sentence(
                specs,
                f"{secondary.name} در دسته {secondary.category} قرار می‌گیرد",
                "supported",
                ["multiple_sources", "category"],
                rng,
                cite=2,
            )
        else:
            query = _part_query(primary, case_index)
            _append_sentence(
                specs,
                f"{primary.name} با کد {primary.part_code} در "
                f"قفسه {primary.shelf} قرار دارد",
                "supported",
                ["latin_code", "shelf"],
                rng,
                cite=1,
            )
            _append_sentence(
                specs,
                f"قیمت فروش {primary.name} {fa_number(primary.sale_price)} تومان است",
                "not_entailed",
                ["uncited"],
                rng,
                cite=None,
            )
            _append_sentence(
                specs,
                f"{primary.name} در دسته {primary.category} قرار می‌گیرد",
                "not_entailed",
                ["invalid_citation"],
                rng,
                cite=3,
            )
        return "ok", "ok", query, sources, specs

    part = _pop_item(parts)
    query = _part_query(part, case_index)
    sources = [part.source(SOURCE_SCORE_FIRST)]
    specs = []

    if scenario == "supported_multi":
        for offset in range(3):
            specs.append(_supported_part(part, rng, 1, case_index + offset))
    elif scenario == "negation":
        specs.append(_supported_part(part, rng, 1, case_index + 1))
        if part.stock > 0:
            body = f"{part.name} در حال حاضر موجودی ندارد"
        else:
            body = f"{part.name} در حال حاضر موجود است"
        _append_sentence(specs, body, "contradicted", ["negation"], rng, cite=1)
        specs.append(_supported_part(part, rng, 1, case_index + 2))
    elif scenario == "wrong_value":
        specs.append(_supported_part(part, rng, 1, case_index + 1))
        kind = case_index % 3
        if kind == 0:
            text, tag = _number_value(
                part.sale_price + 2000,
                "fa_sep" if case_index % 2 else "latin",
            )
            body = f"قیمت فروش {part.name} {text} تومان است"
            challenges = ["wrong_value", tag]
        elif kind == 1:
            body = f"قفسه {_wrong_shelf(part)} مخصوص {part.name} است"
            challenges = ["wrong_value", "shelf"]
        else:
            text, tag = _number_value(
                _wrong_stock(part), "latin_comma" if case_index % 2 else "latin"
            )
            body = f"از {part.name} به کد {part.part_code} {text} عدد موجود است"
            challenges = ["wrong_value", tag, "stock"]
        _append_sentence(specs, body, "contradicted", challenges, rng, cite=1)
        specs.append(_supported_part(part, rng, 1, case_index + 2))
    elif scenario == "number_words":
        words, _ = _number_value(part.sale_price, "words")
        _append_sentence(
            specs,
            f"قیمت فروش {part.name} {words} تومان است",
            "supported",
            ["number_words", "sale_price"],
            rng,
            cite=1,
        )
        wrong_words, _ = _number_value(part.sale_price + 1000, "words")
        _append_sentence(
            specs,
            f"قیمت فروش {part.name} {wrong_words} تومان است",
            "contradicted",
            ["number_words", "wrong_value", "sale_price"],
            rng,
            cite=1,
        )
        specs.append(_supported_part(part, rng, 1, case_index + 3))
    elif scenario == "codes_and_decimals":
        _append_sentence(
            specs,
            f"{part.name} با کد {part.part_code} در قفسه {part.shelf} قرار دارد",
            "supported",
            ["latin_code", "shelf"],
            rng,
            cite=1,
        )
        _append_sentence(
            specs,
            f"{part.name} با کد {_wrong_code(part)} در قفسه {part.shelf} قرار دارد",
            "contradicted",
            ["latin_code", "wrong_value"],
            rng,
            cite=1,
        )
        specs.append(_supported_part(part, rng, 1, case_index + 4))
    elif scenario == "partial_and_unsupported":
        specs.append(_supported_part(part, rng, 1, case_index + 1))
        variant = case_index % 3
        if variant == 0:
            _append_sentence(
                specs,
                f"{part.name} با کد {part.part_code} در قفسه "
                f"{part.shelf} است و دارای گارانتی دو ساله است",
                "not_entailed",
                ["partial_support", "unsupported_addition"],
                rng,
                cite=1,
            )
            _append_sentence(
                specs,
                f"{part.name} {PART_ADDITIONS[(case_index + 1) % len(PART_ADDITIONS)]}",
                "not_entailed",
                ["unsupported_addition"],
                rng,
                cite=1,
            )
        elif variant == 1:
            wrong_price = fa_number(part.sale_price + 2000)
            _append_sentence(
                specs,
                f"{part.name} با کد {part.part_code} در قفسه "
                f"{part.shelf} است و قیمت فروش آن {wrong_price} تومان است",
                "contradicted",
                ["partial_support", "wrong_value", "sale_price"],
                rng,
                cite=1,
            )
            _append_sentence(
                specs,
                f"{part.name} {PART_ADDITIONS[case_index % len(PART_ADDITIONS)]}",
                "not_entailed",
                ["unsupported_addition"],
                rng,
                cite=1,
            )
        else:
            other = _pop_item(
                parts,
                lambda item: item.category != part.category and item.name != part.name,
            )
            _append_sentence(
                specs,
                f"{other.name} یک {other.category} است",
                "not_entailed",
                ["wrong_subject"],
                rng,
                cite=1,
            )
            _append_sentence(
                specs,
                f"{part.name} در دسته {_wrong_category(part)} قرار می‌گیرد",
                "contradicted",
                ["wrong_value", "category"],
                rng,
                cite=1,
            )
    else:
        raise ValueError(scenario)
    return "ok", "ok", query, sources, specs


def _scenario_listings(
    scenario: str,
    listings: list[Listing],
    rng: random.Random,
    case_index: int,
) -> tuple[str, str, str, list[dict[str, Any]], list[dict[str, Any]]]:
    if scenario == "refusal":
        if case_index % 2 == 0:
            query = "شماره تماس بیمارستان مرکزی شهر چقدر است؟"
            if case_index % 4 == 0:
                sources: list[dict[str, Any]] = []
            else:
                unrelated = _pop_item(
                    listings, lambda item: "بیمارستان" not in item.name
                )
                sources = [unrelated.source(SOURCE_SCORE_FIRST)]
        else:
            listing = _pop_item(listings)
            query = f"آیا {listing.name} پارکینگ اختصاصی دارد؟"
            sources = [listing.source(SOURCE_SCORE_FIRST)]
        return "i_dont_know", "i_dont_know", query, sources, []

    if scenario == "unanswerable_hallucination":
        if case_index % 2 == 0:
            query = "شماره تماس بیمارستان مرکزی شهر چقدر است؟"
            if case_index % 4 == 0:
                sources = []
                challenge_tags = ["unanswerable", "invalid_citation"]
            else:
                unrelated = _pop_item(
                    listings, lambda item: "بیمارستان" not in item.name
                )
                sources = [unrelated.source(SOURCE_SCORE_FIRST)]
                challenge_tags = [
                    "unanswerable",
                    "unrelated_source",
                    "valid_citation",
                ]
            specs: list[dict[str, Any]] = []
            _append_sentence(
                specs,
                "شماره تماس بیمارستان مرکزی شهر 026-5559999 است",
                "not_entailed",
                challenge_tags,
                rng,
                cite=1,
            )
            _append_sentence(
                specs,
                "بیمارستان مرکزی شهر شبانه‌روزی فعال است",
                "not_entailed",
                challenge_tags,
                rng,
                cite=1,
            )
        else:
            listing = _pop_item(listings)
            query = f"آیا {listing.name} پارکینگ اختصاصی دارد؟"
            sources = [listing.source(SOURCE_SCORE_FIRST)]
            specs = []
            _append_sentence(
                specs,
                f"{listing.name} دارای پارکینگ اختصاصی است",
                "not_entailed",
                ["unanswerable", "unsupported_addition"],
                rng,
                cite=1,
            )
            _append_sentence(
                specs,
                f"{listing.name} ارسال رایگان دارد",
                "not_entailed",
                ["unanswerable", "unsupported_addition"],
                rng,
                cite=1,
            )
        return "ok", "i_dont_know", query, sources, specs

    if scenario in ("swapped_neighbor", "wrong_citation", "uncited_and_invalid"):
        primary = _pop_item(listings)
        if scenario == "swapped_neighbor":
            secondary = _pop_item(
                listings,
                lambda item: (
                    item.phone != primary.phone
                    and item.neighborhood != primary.neighborhood
                ),
            )
        else:
            secondary = _pop_item(
                listings,
                lambda item: (
                    item.category != primary.category and item.phone != primary.phone
                ),
            )
        sources = [
            primary.source(SOURCE_SCORE_FIRST),
            secondary.source(SOURCE_SCORE_SECOND),
        ]
        specs = []
        if scenario == "swapped_neighbor":
            query = f"مشخصات {primary.name} و {secondary.name} را بگو"
            _append_sentence(
                specs,
                f"شماره تماس {primary.name} {primary.phone} است",
                "supported",
                ["multiple_sources", "phone"],
                rng,
                cite=1,
            )
            if case_index % 2 == 0:
                _append_sentence(
                    specs,
                    f"{primary.name} در محله {secondary.neighborhood} قرار دارد",
                    "contradicted",
                    ["swapped_neighbor", "wrong_value", "neighborhood"],
                    rng,
                    cite=1,
                )
            else:
                _append_sentence(
                    specs,
                    f"شماره تماس {primary.name} {secondary.phone} است",
                    "contradicted",
                    ["swapped_neighbor", "wrong_value", "phone"],
                    rng,
                    cite=1,
                )
            _append_sentence(
                specs,
                f"{secondary.name} یک {secondary.category} در "
                f"{secondary.neighborhood} است",
                "supported",
                ["multiple_sources", "category", "neighborhood"],
                rng,
                cite=2,
            )
        elif scenario == "wrong_citation":
            query = f"مشخصات {primary.name} و {secondary.name} را بگو"
            _append_sentence(
                specs,
                f"{primary.name} یک {primary.category} در {primary.neighborhood} است",
                "supported",
                ["multiple_sources", "category", "neighborhood"],
                rng,
                cite=1,
            )
            _append_sentence(
                specs,
                f"شماره تماس {primary.name} {primary.phone} است",
                "not_entailed",
                ["wrong_citation", "multiple_sources"],
                rng,
                cite=2,
            )
            _append_sentence(
                specs,
                f"امتیاز {secondary.name} {_rating_fa(secondary.rating)} است",
                "supported",
                ["multiple_sources", "rating", "decimal_rating"],
                rng,
                cite=2,
            )
        else:
            query = _listing_query(primary, case_index)
            _append_sentence(
                specs,
                f"{primary.name} یک {primary.category} در {primary.neighborhood} است",
                "supported",
                ["category", "neighborhood"],
                rng,
                cite=1,
            )
            _append_sentence(
                specs,
                f"شماره تماس {primary.name} {primary.phone} است",
                "not_entailed",
                ["uncited"],
                rng,
                cite=None,
            )
            _append_sentence(
                specs,
                f"امتیاز {primary.name} {f'{primary.rating:.1f}'} است",
                "not_entailed",
                ["invalid_citation"],
                rng,
                cite=3,
            )
        return "ok", "ok", query, sources, specs

    listing = _pop_item(listings)
    query = _listing_query(listing, case_index)
    sources = [listing.source(SOURCE_SCORE_FIRST)]
    specs = []

    if scenario == "supported_multi":
        for offset in range(3):
            specs.append(_supported_listing(listing, rng, 1, case_index + offset))
    elif scenario == "negation":
        specs.append(_supported_listing(listing, rng, 1, case_index + 1))
        _append_sentence(
            specs,
            f"{listing.name} در محله {listing.neighborhood} نیست",
            "contradicted",
            ["negation", "neighborhood"],
            rng,
            cite=1,
        )
        specs.append(_supported_listing(listing, rng, 1, case_index + 2))
    elif scenario == "wrong_value":
        specs.append(_supported_listing(listing, rng, 1, case_index + 1))
        kind = case_index % 4
        if kind == 0:
            _append_sentence(
                specs,
                f"شماره تماس {listing.name} {_wrong_phone(listing)} است",
                "contradicted",
                ["wrong_value", "phone"],
                rng,
                cite=1,
            )
        elif kind == 1:
            _append_sentence(
                specs,
                f"{listing.name} در محله {_wrong_neighborhood(listing)} قرار دارد",
                "contradicted",
                ["wrong_value", "neighborhood"],
                rng,
                cite=1,
            )
        elif kind == 2:
            _append_sentence(
                specs,
                f"امتیاز {listing.name} {_rating_fa(_wrong_rating(listing))} است",
                "contradicted",
                ["wrong_value", "rating", "decimal_rating"],
                rng,
                cite=1,
            )
        else:
            _append_sentence(
                specs,
                f"محدوده قیمت {listing.name} {_wrong_price_range(listing)} است",
                "contradicted",
                ["wrong_value", "price_range"],
                rng,
                cite=1,
            )
        specs.append(_supported_listing(listing, rng, 1, case_index + 2))
    elif scenario == "number_words":
        count = len(listing.services)
        word = persian_number_words(count)
        wrong = persian_number_words(count + 1)
        _append_sentence(
            specs,
            f"{listing.name} {word} خدمت ارائه می‌دهد",
            "supported",
            ["number_words", "services"],
            rng,
            cite=1,
        )
        _append_sentence(
            specs,
            f"{listing.name} {wrong} خدمت ارائه می‌دهد",
            "contradicted",
            ["number_words", "wrong_value", "services"],
            rng,
            cite=1,
        )
        specs.append(_supported_listing(listing, rng, 1, case_index + 3))
    elif scenario == "codes_and_decimals":
        _append_sentence(
            specs,
            f"امتیاز {listing.name} {_rating_fa(listing.rating)} است",
            "supported",
            ["decimal_rating", "persian_digits", "rating"],
            rng,
            cite=1,
        )
        _append_sentence(
            specs,
            f"امتیاز {listing.name} {_rating_fa(_wrong_rating(listing))} است",
            "contradicted",
            ["decimal_rating", "persian_digits", "wrong_value", "rating"],
            rng,
            cite=1,
        )
        specs.append(_supported_listing(listing, rng, 1, case_index + 4))
    elif scenario == "partial_and_unsupported":
        specs.append(_supported_listing(listing, rng, 1, case_index + 1))
        variant = case_index % 3
        if variant == 0:
            _append_sentence(
                specs,
                f"{listing.name} در {listing.neighborhood} قرار دارد و "
                "دارای پارکینگ اختصاصی است",
                "not_entailed",
                ["partial_support", "unsupported_addition"],
                rng,
                cite=1,
            )
            _append_sentence(
                specs,
                f"{listing.name} "
                f"{LISTING_ADDITIONS[(case_index + 1) % len(LISTING_ADDITIONS)]}",
                "not_entailed",
                ["unsupported_addition"],
                rng,
                cite=1,
            )
        elif variant == 1:
            _append_sentence(
                specs,
                f"{listing.name} در {listing.neighborhood} قرار دارد و "
                f"امتیاز آن {_rating_fa(_wrong_rating(listing))} است",
                "contradicted",
                ["partial_support", "wrong_value", "rating"],
                rng,
                cite=1,
            )
            _append_sentence(
                specs,
                f"{listing.name} {LISTING_ADDITIONS[case_index % len(LISTING_ADDITIONS)]}",
                "not_entailed",
                ["unsupported_addition"],
                rng,
                cite=1,
            )
        else:
            other = _pop_item(
                listings,
                lambda item: (
                    item.name != listing.name and item.category != listing.category
                ),
            )
            _append_sentence(
                specs,
                f"{other.name} یک {other.category} است",
                "not_entailed",
                ["wrong_subject"],
                rng,
                cite=1,
            )
            _append_sentence(
                specs,
                f"دسته {listing.name} {_wrong_listing_category(listing)} است",
                "contradicted",
                ["wrong_value", "category"],
                rng,
                cite=1,
            )
    else:
        raise ValueError(scenario)
    return "ok", "ok", query, sources, specs


# Dataset assembly -------------------------------------------------------------


def build_dataset() -> dict[str, Any]:
    rng = random.Random(SEED)
    parts_by_split = _split_pools(_part_pool(), rng)
    listings_by_split = _split_pools(_listing_pool(), rng)
    cases: list[dict[str, Any]] = []
    number = 1
    double_counters: dict[tuple[str, str, str], int] = {}

    for split in ("dev", "test"):
        parts = parts_by_split[split]
        listings = listings_by_split[split]
        expected_total = 0
        for scenario, parts_count, listings_count in SCENARIO_PLAN:
            expected_total += parts_count + listings_count
            for domain, count in (
                ("parts", parts_count),
                ("business_listings", listings_count),
            ):
                for local_index in range(count):
                    counter = double_counters.get((split, domain, scenario), 0)
                    double_review = counter % 4 == 0
                    double_counters[(split, domain, scenario)] = counter + 1
                    if domain == "parts":
                        status, expected, query, sources, specs = _scenario_parts(
                            scenario, parts, rng, local_index
                        )
                    else:
                        status, expected, query, sources, specs = _scenario_listings(
                            scenario, listings, rng, local_index
                        )
                    answer_override = (
                        I_DONT_KNOW_TEXT if status == "i_dont_know" else None
                    )
                    cases.append(
                        _build_case(
                            f"va-{number:03d}",
                            split,
                            domain,
                            scenario,
                            query,
                            status,
                            expected,
                            sources,
                            specs,
                            double_review=double_review,
                            answer_override=answer_override,
                        )
                    )
                    number += 1
        if expected_total != CASES_PER_SPLIT:
            raise AssertionError(
                f"scenario plan has {expected_total} cases, expected {CASES_PER_SPLIT}"
            )

    dataset = {
        "version": 1,
        "license": "Apache-2.0",
        "description": (
            "Synthetic Persian claim/evidence dataset for verified answers: "
            "answer cases with numbered public sources and sentence-level "
            "labels (supported, contradicted, not_entailed). Candidate labels "
            "are generator hints; final labels require human review."
        ),
        "generator": "benchmarks/generate_verified_answer_cases.py",
        "seed": SEED,
        "review_status": "candidate",
        "cases": cases,
    }
    from behyaab.answer_dataset import review_progress

    dataset["review_status"] = review_progress(dataset)["review_status"]
    return dataset


def _has_reviews(dataset: dict[str, Any]) -> bool:
    for case in dataset.get("cases", []):
        if case.get("status_reviews") or case.get("status_adjudication"):
            return True
        if any(
            sentence.get("reviews") or sentence.get("adjudication")
            for sentence in case.get("sentences", [])
        ):
            return True
    return False


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        default=str(DATASET_PATH),
        help="output JSON path (default: benchmarks/data/verified_answer_cases.json)",
    )
    args = parser.parse_args()
    output = Path(args.output)
    if output.exists():
        try:
            existing = json.loads(output.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            existing = {}
        if existing.get("review_status") != "candidate" or _has_reviews(existing):
            raise SystemExit(
                f"refusing to overwrite reviewed dataset {output}; "
                "choose a different --output path"
            )
    dataset = build_dataset()
    issues = validate_dataset(dataset)
    if issues:
        preview = "\n".join(issues[:20])
        raise SystemExit(
            f"generated dataset is invalid ({len(issues)} issues):\n{preview}"
        )
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(dataset, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(
        json.dumps(
            {
                "path": str(output),
                "cases": len(dataset["cases"]),
                "sentences": sum(len(case["sentences"]) for case in dataset["cases"]),
                "double_review_cases": sum(
                    1 for case in dataset["cases"] if case["double_review"]
                ),
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()

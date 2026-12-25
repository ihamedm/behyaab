"""Table-driven tests for the Persian normalizer."""

import pytest

from behyaab.normalize import normalize_persian

# (raw, expected, category) — one row per normalization rule.
CASES = [
    # ی / ک variants
    ("علي", "علی", "arabic yeh -> persian yeh"),
    ("مصطفى", "مصطفی", "alef maksura -> persian yeh"),
    ("مسئله", "مسیله", "yeh with hamza -> persian yeh"),
    ("كتاب", "کتاب", "arabic kaf -> persian keheh"),
    ("كيميا", "کیمیا", "kaf + yeh together"),
    ("خانة", "خانه", "teh marbuta -> heh"),
    ("خانۀ", "خانه", "heh with yeh above -> heh"),
    ("مؤمن", "مومن", "hamza on waw -> waw"),
    ("آب", "اب", "alef madda -> alef"),
    ("أحمد", "احمد", "alef with hamza above -> alef"),
    ("إسلام", "اسلام", "alef with hamza below -> alef"),
    ("ٱلله", "الله", "alef wasla -> alef"),
    # ZWNJ and zero-width characters
    ("می\u200cرود", "می رود", "ZWNJ -> space"),
    ("خانه\u200cها", "خانه ها", "ZWNJ in plural"),
    ("می\u200c رود", "می رود", "ZWNJ next to space collapses"),
    ("می\u200dرود", "می رود", "ZWJ -> space"),
    ("می\u200bرود", "می رود", "ZWSP -> space"),
    ("\ufeffسلام", "سلام", "BOM -> space then trimmed"),
    ("نیم\u00a0فاصله", "نیم فاصله", "non-breaking space -> space"),
    ("  دو   فاصله\tو\nخط ", "دو فاصله و خط", "whitespace collapsed"),
    # Digits
    ("۱۲۳۴۵۶۷۸۹۰", "1234567890", "persian digits -> ASCII"),
    ("٠١٢٣٤٥٦٧٨٩", "0123456789", "arabic-indic digits -> ASCII"),
    ("１２３", "123", "fullwidth digits -> ASCII"),
    ("قطعه ۱۲۳", "قطعه 123", "persian digits in text"),
    # Diacritics and tatweel
    ("کِتاب", "کتاب", "kasra removed"),
    ("مُعَلِّم", "معلم", "multiple diacritics removed"),
    ("مُحَمَّدٌ", "محمد", "tanwin removed"),
    ("بَ", "ب", "single fatha removed"),
    ("کـــتاب", "کتاب", "tatweel removed"),
    # Mixed / edge cases
    ("", "", "empty string"),
    ("   ", "", "whitespace only"),
    ("Docker ۱۲۳", "Docker 123", "latin text preserved, digits converted"),
    ("سلام، دنیا!", "سلام، دنیا!", "punctuation preserved"),
]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [(raw, expected) for raw, expected, _ in CASES],
    ids=[category for _, _, category in CASES],
)
def test_normalize_persian_table(raw: str, expected: str) -> None:
    assert normalize_persian(raw) == expected


def test_normalizer_is_idempotent() -> None:
    sample = "مُعَلِّمِ ۱۲ کلاس در سالن اجتماعات می‌نویسد الكِتاب"
    once = normalize_persian(sample)
    assert normalize_persian(once) == once
    assert once == "معلم 12 کلاس در سالن اجتماعات می نویسد الکتاب"


def test_arabic_and_persian_spellings_match() -> None:
    assert normalize_persian("علي كريم") == normalize_persian("علی کریم")


def test_zwnj_and_space_spellings_match() -> None:
    assert normalize_persian("می‌رود") == normalize_persian("می رود")


def test_none_like_input_is_not_mutated() -> None:
    with pytest.raises(TypeError):
        normalize_persian(None)  # type: ignore[arg-type]

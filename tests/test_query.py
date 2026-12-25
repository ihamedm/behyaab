"""Unit tests for query expansion and Latin part-code extraction."""

from behyaab.normalize import expand_query, extract_code_terms


def test_expand_query_number_words():
    assert expand_query("رگولاتور پنج ولت") == "رگولاتور 5 ولت"
    assert expand_query("رگولاتور ۵ ولت") == "رگولاتور 5 ولت"
    assert expand_query("پنج‌ولت") == "5 ولت"
    assert expand_query("چهارده ولت") == "14 ولت"
    assert expand_query("پنجاه ولت") == "50 ولت"
    assert expand_query("یه رگولاتور دوازده ولت") == "1 رگولاتور 12 ولت"
    assert expand_query("پنجره و پنجره‌ها") == "پنجره و پنجره ها"
    assert expand_query("رگولاتور ولتاژ") == "رگولاتور ولتاژ"


def test_extract_code_terms_from_mixed_text():
    assert extract_code_terms("لطفاً قیمت 78L05. رو بگو") == ["78l05"]
    assert extract_code_terms("قیمت AMS1117-5.0 چنده؟") == ["ams1117-5.0"]
    assert extract_code_terms("LM2596 و 78L05") == ["lm2596", "78l05"]
    assert extract_code_terms("رگولاتور پنج ولت") == []
    assert extract_code_terms("خازن الکترولیتی میکروفاراد") == []

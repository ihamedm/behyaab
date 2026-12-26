"""Tests for query rewriting with the synonym and alias dictionary."""

from __future__ import annotations

import json

import pytest

from behyaab.rewrite import (
    DEFAULT_DICTIONARY_PATH,
    baseline_rewrite,
    load_dictionary,
    rewrite_query,
)


def test_default_dictionary_is_present_and_valid():
    data = json.loads(DEFAULT_DICTIONARY_PATH.read_text(encoding="utf-8"))
    assert data["version"] == 1
    assert len(data["aliases"]) > 300
    assert len(data["synonyms"]) >= 10
    dictionary = load_dictionary()
    assert dictionary.alias_count == len(data["aliases"])
    assert dictionary.synonym_group_count >= len(data["synonyms"])


def test_alias_and_number_rewriting():
    result = rewrite_query("رگلاتور پنج ولت")
    assert result.rewritten == "رگولاتور 5 ولت"
    assert result.embedding_text == "رگولاتور 5 ولت"
    assert result.added_terms == ()
    assert ("رگلاتور", "رگولاتور") in result.replaced_aliases


def test_finglish_aliases_rewrite_to_persian_and_keep_part_codes():
    first = rewrite_query("regulator LDO 300 miliamper brand MIC keyfiat orginal")
    assert first.rewritten == ("رگولاتور LDO 300 میلی امپر برند MIC کیفیت اورجینال")
    second = rewrite_query("khazen electroliti 470 microfarad")
    assert second.rewritten == "خازن الکترولیتی 470 میکروفاراد"

    code = rewrite_query("قیمت FUSE-2A و LM2596 چنده؟")
    assert "FUSE-2A" in code.rewritten
    assert "LM2596" in code.rewritten
    assert "قیمت" in code.rewritten
    assert "FUSE-2A" not in " ".join(
        replacement for _, replacement in code.replaced_aliases
    )

    listing = rewrite_query(
        "matab pezeshk khub dar khiyaban emam ke vizit omumi araye mide"
    )
    assert listing.rewritten == "مطب پزشک خوب در خیابان امام ویزیت عمومی"


def test_colloquial_frames_are_rewritten():
    result = rewrite_query("توی بلوار گلستان یه جایی برای شنا می خوام")
    assert result.rewritten == "در بلوار گلستان برای شنا"
    assert result.embedding_text == "در بلوار گلستان برای شنا"

    positive = rewrite_query("کجا می‌توانم نان پیدا کنم؟")
    assert "کجا" not in positive.rewritten
    assert "پیدا" not in positive.rewritten
    assert "نان" in positive.rewritten

    requirement = rewrite_query("نیاز به کیک خانگی در محله بازار دارم")
    assert requirement.rewritten == "کیک خانگی در محله بازار"


def test_synonyms_add_missing_terms_without_removing_original():
    result = rewrite_query("led زرد")
    assert result.rewritten == "led زرد"
    assert result.added_terms == ("ال ای دی", "دیود نورانی")
    assert result.embedding_text == "led زرد ال ای دی دیود نورانی"

    power = rewrite_query("منبع تغذیه 5 ولت")
    assert power.rewritten == "منبع تغذیه 5 ولت"
    assert power.added_terms == ("اداپتور", "پاور")
    assert "اداپتور" in power.embedding_text

    bakery = rewrite_query("قنادی نزدیک خیابان امام")
    assert bakery.rewritten == "نان و شیرینی نزدیک خیابان امام"
    assert "قنادی" in bakery.added_terms


def test_baseline_rewrite_skips_dictionary():
    result = baseline_rewrite("رگلاتور پنج ولت")
    assert result.rewritten == "رگلاتور 5 ولت"
    assert result.embedding_text == "رگلاتور 5 ولت"
    assert result.added_terms == ()
    assert result.replaced_aliases == ()


def test_empty_and_invalid_query_handling():
    empty = rewrite_query("   ")
    assert empty.rewritten == ""
    assert empty.embedding_text == ""
    with pytest.raises(TypeError):
        rewrite_query(None)  # type: ignore[arg-type]


def test_custom_dictionary_overlay_and_validation(tmp_path):
    custom = tmp_path / "custom.json"
    custom.write_text(
        json.dumps(
            {
                "aliases": {"کاپا": "خازن"},
                "synonyms": [["خازن", "کاپا"]],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    dictionary = load_dictionary(str(custom))
    result = rewrite_query("کاپا 10", dictionary)
    assert result.rewritten == "خازن 10"
    assert "کاپا" in result.added_terms

    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    load_dictionary.cache_clear()
    with pytest.raises(ValueError, match="invalid query dictionary"):
        load_dictionary(str(bad))

    wrong_shape = tmp_path / "wrong.json"
    wrong_shape.write_text(json.dumps({"aliases": ["not", "a", "dict"]}))
    with pytest.raises(TypeError, match="aliases"):
        load_dictionary(str(wrong_shape))
    load_dictionary.cache_clear()

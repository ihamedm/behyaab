"""Unit tests for role-based sale price rules."""

import pytest

from behyaab.catalogue import generate_rows
from behyaab.pricing import DEFAULT_ROLE, PRICE_RULES, price_rule, sale_price


def test_role_rules_markup_and_rounding():
    assert DEFAULT_ROLE == "seller"
    assert PRICE_RULES["seller"].sees_purchase_price is True
    assert PRICE_RULES["customer"].sees_purchase_price is False
    assert PRICE_RULES["reseller"].sees_purchase_price is False

    assert sale_price(4000, "seller") == 6000
    assert sale_price(8000, "seller") == 12000
    assert sale_price(4000) == 6000
    assert sale_price(4000, "customer") == 6000
    assert sale_price(4000, "reseller") == 5000

    # Markup is applied before rounding up to the step (not nearest).
    assert sale_price(2100, "seller") == 4000
    assert sale_price(2100, "customer") == 4000
    assert sale_price(2100, "reseller") == 3000
    assert sale_price(1001, "reseller") == 2000


def test_price_rule_validates_inputs():
    for bad in (0, -100, True, "1000", None):
        with pytest.raises(ValueError):
            sale_price(bad)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        price_rule("admin")
    with pytest.raises(ValueError):
        sale_price(4000, "admin")


def test_catalogue_sale_prices_come_from_role_rule():
    rows = generate_rows(90)
    assert all(row["sale_price"] == sale_price(row["purchase_price"]) for row in rows)

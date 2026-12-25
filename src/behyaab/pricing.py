"""Sale price rules in code: role markup percentages and rounding steps."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_CEILING, Decimal

DEFAULT_ROLE = "seller"


@dataclass(frozen=True)
class PriceRule:
    markup_percent: int
    round_to: int
    sees_purchase_price: bool = False


PRICE_RULES: dict[str, PriceRule] = {
    "seller": PriceRule(markup_percent=50, round_to=1000, sees_purchase_price=True),
    "customer": PriceRule(markup_percent=45, round_to=1000),
    "reseller": PriceRule(markup_percent=25, round_to=1000),
}


def price_rule(role: str) -> PriceRule:
    try:
        return PRICE_RULES[role]
    except KeyError as exc:
        raise ValueError(f"unknown role: {role!r}") from exc


def sale_price(purchase_price: float, role: str = DEFAULT_ROLE) -> int:
    """Compute a role's sale price: apply markup, then round up to the step."""
    rule = price_rule(role)
    if (
        isinstance(purchase_price, bool)
        or not isinstance(purchase_price, (int, float))
        or purchase_price <= 0
    ):
        raise ValueError("purchase_price must be a positive number")
    raw = Decimal(str(purchase_price)) * (100 + rule.markup_percent) / 100
    step = Decimal(rule.round_to)
    return int((raw / step).to_integral_value(rounding=ROUND_CEILING) * step)

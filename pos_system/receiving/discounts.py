"""Invoice discount maths for supplier purchase orders. No DB access.

Imports `sales.discounts` for the spread helper, which pulls in sales models at import time,
but nothing here reads or writes the database.

A discount is a list of steps applied in order. A percent step is taken off what is left
after the previous steps; an amount (₱) step is taken off as a fixed peso amount.
"""
from decimal import ROUND_HALF_UP, Decimal
from typing import NamedTuple

from sales.discounts import spread_by_share

PERCENT = 'percent'
AMOUNT = 'amount'
KIND_CHOICES = [(PERCENT, '%'), (AMOUNT, '₱')]
MAX_DISCOUNT_LINES = 10

CENT = Decimal('0.01')
ZERO = Decimal('0.00')


class DiscountStep(NamedTuple):
    kind: str
    value: Decimal


class DiscountError(Exception):
    """Message is shown to the user."""


def _money(x):
    return Decimal(x).quantize(CENT, rounding=ROUND_HALF_UP)


def apply_discounts(subtotal, steps):
    """Peso amount of each step, in order. Each percent is rounded before it is subtracted."""
    left = subtotal
    amounts = []
    for step in steps:
        if step.value <= 0:
            raise DiscountError('Enter a discount above zero.')
        if step.kind == PERCENT:
            amount = _money(left * step.value / 100)
        else:
            amount = _money(step.value)
        if amount > left:
            raise DiscountError('The discounts are more than the total.')
        amounts.append(amount)
        left -= amount
    return amounts


def spread(total_discount, line_totals):
    """Each line's share of the total discount, in proportion to its line total."""
    if total_discount == 0 or sum(line_totals, ZERO) == 0:
        return [ZERO] * len(line_totals)
    return spread_by_share(total_discount, line_totals, sum(line_totals, ZERO))


def step_label(kind, value):
    if kind == PERCENT:
        return f'Less {format(value.normalize(), "f")}%'
    return f'Less ₱{value:,.2f}'

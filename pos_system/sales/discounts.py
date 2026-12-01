"""Discount math. Pure: no DB writes, reads a dict-like POST only."""
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from .models import REASONS

CENT = Decimal('0.01')
ZERO = Decimal('0.00')
_REASON_CODES = {code for code, _ in REASONS}


class DiscountError(Exception):
    """Message is shown to the cashier."""


@dataclass(frozen=True)
class DiscountInput:
    kind: str       # 'amount' | 'percent'
    value: Decimal
    reason: str
    note: str


@dataclass
class Computed:
    line_own: list
    sale_amount: Decimal
    line_total: list
    total: Decimal


def _money(x):
    return Decimal(x).quantize(CENT, rounding=ROUND_HALF_UP)


def parse_discount(post, prefix):
    kind = (post.get(f'{prefix}disc_kind') or '').strip()
    raw = (post.get(f'{prefix}disc_value') or '').strip()
    if not kind or not raw:
        return None
    bad = DiscountError('Enter a discount above zero.')
    if kind not in ('amount', 'percent'):
        raise bad
    try:
        value = Decimal(raw)
        if not value.is_finite():
            raise bad
        value = _money(value)
    except InvalidOperation:
        raise bad
    if value <= 0:
        raise bad
    if kind == 'percent' and value > 100:
        raise DiscountError("A discount can't be more than 100%.")
    reason = (post.get(f'{prefix}disc_reason') or '').strip()
    if reason not in _REASON_CODES:
        raise DiscountError('Pick a reason for the discount.')
    note = (post.get(f'{prefix}disc_note') or '').strip()[:200]
    if reason == 'other' and not note:
        raise DiscountError('Add a note for Other.')
    return DiscountInput(kind, value, reason, note)


def _amount(inp, base):
    if inp.kind == 'percent':
        return _money(base * inp.value / 100)
    return _money(inp.value)


def compute(grosses, line_inputs, sale_input):
    grosses = [_money(g) for g in grosses]
    line_own = []
    for i, (g, inp) in enumerate(zip(grosses, line_inputs)):
        own = _amount(inp, g) if inp else ZERO
        if own > g:
            raise DiscountError(f'The discount on line {i + 1} is more than the line.')
        line_own.append(own)
    after = [g - o for g, o in zip(grosses, line_own)]
    remaining = sum(after, ZERO)

    sale_amount = ZERO
    if sale_input:
        sale_amount = _amount(sale_input, remaining)
        if sale_amount > remaining:
            raise DiscountError('The discount is more than the sale total.')

    shares = [ZERO] * len(after)
    if sale_amount > 0:
        shares = [_money(sale_amount * a / remaining) for a in after]
        rest = sale_amount - sum(shares, ZERO)
        if rest:
            big = max(range(len(after)), key=lambda i: (after[i], -i))
            shares[big] += rest
    line_total = [o + s for o, s in zip(line_own, shares)]
    return Computed(line_own, sale_amount, line_total, sum(line_total, ZERO))


def needs_approval(total_discount, gross, tenant):
    if total_discount <= 0:
        return False
    if total_discount > tenant.discount_limit_amount:
        return True
    if gross <= 0:
        return True
    return total_discount / gross * 100 > tenant.discount_limit_percent

def refund_share(item_discount, item_qty, already_refunded_qty, already_refunded_discount, qty):
    """Discount to give back with `qty` units of a line; the last units take the remainder."""
    if already_refunded_qty + qty == item_qty:
        return _money(item_discount - already_refunded_discount)
    return _money(item_discount * qty / item_qty)

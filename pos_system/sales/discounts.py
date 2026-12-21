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


def _cents(x):
    return int(x * 100)


def _spread(amount, after, remaining):
    """Each line's exact share rounded down to the centavo; the leftover centavos go one each
    to the largest fractional remainders, ties to the lowest line. Never below zero, never
    above the line, sums exactly."""
    total, whole = _cents(amount), _cents(remaining)
    parts = [divmod(total * _cents(a), whole) for a in after]
    cents = [floor for floor, _ in parts]
    leftover = total - sum(cents)
    for i in sorted(range(len(after)), key=lambda i: (-parts[i][1], i))[:leftover]:
        cents[i] += 1
    return [_money(Decimal(c) / 100) for c in cents]


spread_by_share = _spread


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
        shares = _spread(sale_amount, after, remaining)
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
    """Discount to give back with `qty` units of a line. The share is worked out on the
    cumulative quantity, rounded down to the centavo, so no refund gives back more than its
    units' share; the last units take the exact remainder."""
    if already_refunded_qty + qty == item_qty:
        return _money(item_discount - already_refunded_discount)
    upto = Decimal(_cents(_money(item_discount)) * (already_refunded_qty + qty) // item_qty) / 100
    return max(ZERO, _money(upto - already_refunded_discount))

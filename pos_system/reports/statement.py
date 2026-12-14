"""
Income statement for Data Management › Financial Statement: one period, set
beside the previous equal period.

The figures are the P&L's (reports/pnl.py), added up over the period instead
of shown per month, so the two always agree: sales count on the day they were
made, refunds on the day the money went back, cost of goods by reports/cogs.py,
indirect expenses on the day they were incurred. Sales and refunds are after
discount; "Discounts given" is information only.
"""
import calendar
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from expenses.models import CATEGORY_LABELS
from expenses.totals import totals_by_month

from .cogs import costs_by_month
from .ledger import ZERO
from .pnl import _collect

PRESETS = (
    ('this_month', 'This month'),
    ('last_month', 'Last month'),
    ('this_quarter', 'This quarter'),
    ('this_year', 'This year'),
    ('last_year', 'Last year'),
    ('custom', 'Custom'),
)
PRESET_LABELS = dict(PRESETS)
DEFAULT_PRESET = 'this_month'


def _last_day(year, month):
    return calendar.monthrange(year, month)[1]


def _shift(d, months, keep_month_end=False):
    """`d` moved by whole months, the day kept where the month has it (Mar 31 → Feb 28).
    With keep_month_end, a month's last day stays the last day (Nov 30 → Oct 31)."""
    total = d.year * 12 + d.month - 1 + months
    y, m = divmod(total, 12)
    m += 1
    if keep_month_end and d.day == _last_day(d.year, d.month):
        return date(y, m, _last_day(y, m))
    return date(y, m, min(d.day, _last_day(y, m)))


def periods(preset, today, start=None, end=None):
    """((first, last), (prev_first, prev_last), preset) for a preset, or for
    custom dates (either order, capped at today). Bad custom dates fall back to
    the default preset."""
    if preset == 'custom':
        if not (start and end):
            preset = DEFAULT_PRESET
        else:
            first, last = sorted((min(start, today), min(end, today)))
            days = (last - first).days + 1
            return (first, last), (first - timedelta(days=days), first - timedelta(days=1)), preset
    if preset not in PRESET_LABELS:
        preset = DEFAULT_PRESET

    month_start = today.replace(day=1)
    if preset == 'this_month':
        first, last, step = month_start, today, 1
    elif preset == 'last_month':
        last = month_start - timedelta(days=1)
        first, step = last.replace(day=1), 1
    elif preset == 'this_quarter':
        first, last, step = date(today.year, (today.month - 1) // 3 * 3 + 1, 1), today, 3
    elif preset == 'this_year':
        first, last, step = date(today.year, 1, 1), today, 12
    else:  # last_year
        first, last, step = date(today.year - 1, 1, 1), date(today.year - 1, 12, 31), 12
    # The same stretch one month, quarter or year earlier: Dec 1–14 against Nov 1–14.
    return (first, last), (_shift(first, -step), _shift(last, -step, keep_month_end=last != today)), preset


def figures(first, last):
    """The period's totals: sales, refunds, discounts, transactions, cost of
    goods (and what has no cost), expenses by category."""
    data, archive_missing = _collect(last, first)
    costs, cost_archive_missing = costs_by_month(first, last)
    spent = totals_by_month(first, last)

    out = {'sales': ZERO, 'refund_cost': ZERO, 'discounts': ZERO, 'txns': 0, 'refunds': 0,
           'cogs': ZERO, 'missing_units': 0, 'missing_sales': ZERO,
           'expenses': defaultdict(lambda: ZERO),
           'archive_unavailable': archive_missing or cost_archive_missing}
    for d in data.values():
        for k in ('sales', 'refund_cost', 'discounts', 'txns', 'refunds'):
            out[k] += d[k]
    for c in costs.values():
        out['cogs'] += c['cogs']
        out['missing_units'] += c['missing_units']
        out['missing_sales'] += c['missing_sales']
    for by_code in spent.values():
        for code, amount in by_code.items():
            out['expenses'][code if code in CATEGORY_LABELS else 'other'] += amount
    return out


def _pct(part, whole):
    return part * 100 / whole if whole > 0 else None


def build_statement(cur, prev):
    """Lines of the income statement for two periods' figures (see figures()).
    Deductions are negative. Each line: key, label, kind (money/pct/int), style
    (head, item, sub, total, grand, info), cur, prev."""
    lines = []

    def add(key, label, kind, style, fn):
        lines.append({'key': key, 'label': label, 'kind': kind, 'style': style,
                      'cur': fn(cur), 'prev': fn(prev)})

    def net(f):
        return f['sales'] - f['refund_cost']

    def gross(f):
        return net(f) - f['cogs']

    def opex(f):
        return sum(f['expenses'].values(), ZERO)

    def net_profit(f):
        return gross(f) - opex(f)

    add('h-revenue', 'Revenue', None, 'head', lambda f: None)
    add('sales', 'Sales', 'money', 'item', lambda f: f['sales'])
    add('refunds', 'Less: refunds', 'money', 'item', lambda f: -f['refund_cost'])
    add('net', 'Net sales', 'money', 'sub', net)

    add('h-cost', 'Cost of sales', None, 'head', lambda f: None)
    add('cogs', 'Cost of goods sold', 'money', 'item', lambda f: -f['cogs'])
    add('gross', 'Gross profit', 'money', 'total', gross)
    add('gross_margin', 'Gross margin', 'pct', 'info', lambda f: _pct(gross(f), net(f)))

    add('h-expenses', 'Indirect expenses', None, 'head', lambda f: None)
    codes = {c for f in (cur, prev) for c, v in f['expenses'].items() if v}
    if not codes:
        add('expenses-none', 'No expenses recorded', 'money', 'item', lambda f: ZERO)
    # Biggest this period first, then last period's, then by name.
    for code in sorted(codes, key=lambda c: (-cur['expenses'].get(c, ZERO), -prev['expenses'].get(c, ZERO),
                                             CATEGORY_LABELS[c])):
        add(f'expenses-{code}', CATEGORY_LABELS[code], 'money', 'item',
            lambda f, code=code: -f['expenses'].get(code, ZERO))
    add('expenses', 'Total indirect expenses', 'money', 'sub', lambda f: -opex(f))

    add('net_profit', 'Net profit', 'money', 'grand', net_profit)
    add('net_margin', 'Net margin', 'pct', 'info', lambda f: _pct(net_profit(f), net(f)))

    add('h-info', 'For information', None, 'head', lambda f: None)
    add('discounts', 'Discounts given (already taken off sales)', 'money', 'item', lambda f: f['discounts'])
    add('txns', 'Transactions', 'int', 'item', lambda f: f['txns'])
    add('refund_count', 'Refunds', 'int', 'item', lambda f: f['refunds'])

    for line in lines:
        line['change'], line['change_pct'] = _change(line)
    return lines


def _change(line):
    """(change, change in %) from the previous period. Percentages change in
    points, with no % of a %."""
    cur, prev = line['cur'], line['prev']
    if line['kind'] is None or cur is None or prev is None:
        return None, None
    diff = cur - prev
    if line['kind'] == 'pct':
        return diff, None
    return diff, (Decimal(diff) * 100 / abs(Decimal(prev)) if prev else None)


def fmt(value, kind):
    """Display text: money in accounting style, (₱1,234.00) for a negative."""
    if value is None:
        return '' if kind is None else '—'
    if kind == 'money':
        text = f"₱{abs(value):,.2f}"
        return f"({text})" if value < 0 else text
    if kind == 'pct':
        return f"{'−' if value < 0 else ''}{abs(value):.1f}%"
    return f"{value:,}"


def fmt_change(value, kind, pct):
    if value is None:
        return '', ''
    sign = '+' if value > 0 else ('−' if value < 0 else '')
    if kind == 'pct':
        return f"{sign}{abs(value):.1f} pts", ''
    amount = f"{sign}₱{abs(value):,.2f}" if kind == 'money' else f"{sign}{abs(value):,}"
    pct_text = '' if pct is None else f"{'+' if pct > 0 else ('−' if pct < 0 else '')}{abs(pct):.1f}%"
    return amount, pct_text


def range_text(first, last):
    """Dec 1 – 14, 2026 · Nov 1 – Dec 14, 2026 · Dec 1, 2025 – Jan 31, 2026 · Dec 14, 2026."""
    if first == last:
        return f"{first:%b} {first.day}, {first.year}"
    if first.year != last.year:
        return f"{first:%b} {first.day}, {first.year} – {last:%b} {last.day}, {last.year}"
    if first.month != last.month:
        return f"{first:%b} {first.day} – {last:%b} {last.day}, {last.year}"
    return f"{first:%b} {first.day} – {last.day}, {last.year}"

import re
from django.contrib import messages
from accounts.decorators import (
    dashboard_access_required, feature_required, get_user_role, manager_or_admin_required,
    pos_login_required,
)
from django.db.models import Q
from django.shortcuts import render, redirect, get_object_or_404

from customers.models import Customer
from customers.points import balance, balances, receipt_points, record_sale_points, refund_points
from batches.models import SaleItemBatch
from batches.queries import sellable_expression
from batches.services import NotEnoughGoodStock, add_batch, return_to_pieces, take_for_sale
from products.models import Product, Category, ProductUnit
from products.units import UNAVAILABLE, UnitError, resolve_unit, unit_payloads
from .discounts import DiscountError, _money, compute, needs_approval, parse_discount, refund_share
from .models import REASONS, Sale, SaleDiscount, SaleItem
from .money import line_net
from .payments import METHOD_LABELS, split_options, till_buttons
from .pins import ApprovalError, approvers, verify_approval
from .product_order import barcode_order
from .tax import receipt_tax
from .receipts import receipts_on
from products.images import images_on
from django.db import IntegrityError, transaction
from django.db.models import F, DecimalField, Prefetch

from django.db.models import Value, IntegerField, Q as DQ

import json
import uuid
from django.utils import timezone
from django.utils.timesince import timesince
from django.db.models import Sum, Count
from django.contrib.auth.models import User
from django.db.models.functions import TruncDate, Coalesce, Concat
from datetime import timedelta

from tenants.middleware import get_current_tenant_id
from tenants.models import Tenant
from django.http import Http404, JsonResponse

from decimal import Decimal, InvalidOperation
import logging

from django.urls import reverse
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_GET, require_POST


logger = logging.getLogger(__name__)


# ─── Dashboard ───────────────────────────────────────────────
def _print_context(request, title, period):
    """Header and file name for a Dashboard tab's PDF export (see partials/dashboard_print.html)."""
    store = Tenant.objects.filter(id=request.session.get('tenant_id')).values_list('name', flat=True).first()
    name = f"{store or 'POS'} - Dashboard {title} - {timezone.localdate():%Y-%m-%d}"
    return {
        'print_title': title,
        'print_period': period,
        'print_landscape': True,
        'print_filename_json': json.dumps(re.sub(r'[\\/:*?"<>|]', '', name)),
    }


def _custom_range(request, today):
    """(start, end) from ?from=&to= (either order, end capped at today), or None
    with an error message if they aren't two valid dates."""
    from datetime import date
    try:
        start = date.fromisoformat(request.GET.get('from', ''))
        end = date.fromisoformat(request.GET.get('to', ''))
    except ValueError:
        start = end = None
    if start and end:
        start, end = min(start, end), min(max(start, end), today)
        if start <= end:
            return start, end
    messages.error(request, 'Pick a start and end date for the custom range.')
    return None


@dashboard_access_required
def dashboard(request):
    """Tiles: period summaries across the top; the selected tile's products
    (or sale lines) underneath."""
    from reports.tiles import (
        DEFAULT_PRESET, PRESETS, build_periods, build_tiles, date_label, group_rows,
        order_items, product_rows,
    )

    today = timezone.localdate()
    preset = request.GET.get('preset', DEFAULT_PRESET)
    custom, custom_from, custom_to = None, request.GET.get('from', ''), request.GET.get('to', '')
    if preset == 'custom':
        custom = _custom_range(request, today)
        if custom is None:
            preset = DEFAULT_PRESET
    elif preset not in PRESETS:
        preset = DEFAULT_PRESET

    periods = build_periods(preset, today, custom)
    tiles, archive_unavailable = build_tiles(periods, today)

    try:
        selected = int(request.GET.get('tile', 0))
    except ValueError:
        selected = 0
    if not 0 <= selected < len(periods):
        selected = 0
    period = periods[selected]
    end = min(period.end, today)

    view = 'items' if request.GET.get('view') == 'items' else 'products'
    group = 'none' if request.GET.get('group') == 'none' else 'category'

    ctx = {
        'tiles': tiles,
        'selected': selected,
        'selected_title': period.title,
        'selected_dates': date_label(period.start, end),
        'presets': PRESETS.items(),
        'preset': preset,
        'custom_from': custom[0].isoformat() if custom else custom_from,
        'custom_to': custom[1].isoformat() if custom else custom_to,
        'today': today,
        'view': view,
        'group': group,
    }
    if view == 'items':
        ctx['lines'], ctx['line_total'] = order_items(period.start, end)
    else:
        rows, products_unavailable = product_rows(period.start, end)
        archive_unavailable = archive_unavailable or products_unavailable
        ctx['rows'] = rows
        ctx['groups'] = group_rows(rows) if group == 'category' else None
        ctx['totals'] = {
            'units': sum(r['units'] for r in rows),
            'refund_units': sum(r['refund_units'] for r in rows),
            'sales': sum((r['sales'] for r in rows), Decimal('0')),
            'refund_cost': sum((r['refund_cost'] for r in rows), Decimal('0')),
            'net': sum((r['net'] for r in rows), Decimal('0')),
        }
    ctx['archive_unavailable'] = archive_unavailable
    preset_label = PRESETS.get(preset) or f"Custom range {date_label(*custom)}"
    ctx.update(_print_context(
        request, 'Tiles',
        f"{preset_label} · table: {period.title}, {ctx['selected_dates']} · "
        f"{'Order items' if view == 'items' else 'Products'}",
    ))

    # Links keep the period choice; a tile or view switch only changes its own part.
    base = {'preset': preset}
    if preset == 'custom':
        base.update({'from': ctx['custom_from'], 'to': ctx['custom_to']})
    from urllib.parse import urlencode
    ctx['qs_tile'] = urlencode({**base, 'view': view, 'group': group})
    ctx['qs_view'] = urlencode({**base, 'tile': selected, 'group': group})
    ctx['qs_group'] = urlencode({**base, 'tile': selected, 'view': view})
    ctx.update(_reorder_panel(request.user))
    return render(request, 'sales/dashboard.html', ctx)


def _reorder_panel(user):
    """Up to 5 products needing reorder for the Dashboard panel: out of stock first,
    then the lowest stock for their level. Only for users with the Receiving switch."""
    if not getattr(getattr(user, 'profile', None), 'can_access_receiving', False):
        return {'reorder_items': [], 'reorder_total': 0}
    from products.stock_levels import needs_reorder_filter
    products = list(Product.objects.filter(needs_reorder_filter()).annotate(sellable=sellable_expression()))
    products.sort(key=lambda p: (p.sellable > 0, p.sellable / max(p.effective_reorder_level, 1), p.name.lower()))
    return {'reorder_items': products[:5], 'reorder_total': len(products)}


# ─── Dashboard: Chart tab ────────────────────────────────────
@dashboard_access_required
def charts(request):
    """One measure over time, a summary beside it, and breakdowns of the period."""
    from reports import charts as rc
    from reports.pnl import fmt
    from reports.tiles import date_label

    today = timezone.localdate()
    range_key = request.GET.get('range', rc.DEFAULT_RANGE)
    custom = None
    if range_key == 'custom':
        custom = _custom_range(request, today)
        if custom is None:
            range_key = rc.DEFAULT_RANGE
    elif range_key not in rc.RANGES:
        range_key = rc.DEFAULT_RANGE
    metric = request.GET.get('metric', rc.DEFAULT_METRIC)
    if metric not in rc.METRICS:
        metric = rc.DEFAULT_METRIC
    metric_label, metric_kind = rc.METRICS[metric]

    start, end, step = rc.range_dates(range_key, today, custom)
    series = rc.time_series(start, end, step, metric, today)
    parts = rc.breakdowns(start, end)

    for b in series['buckets']:
        b['text'] = fmt(b['value'], metric_kind)
    for t in series['ticks']:
        t['text'] = rc.tick_text(t['value'], metric_kind)

    latest = next((b for b in reversed(series['buckets']) if b['is_current']), series['buckets'][-1])
    summaries = [
        {'key': 'latest', 'label': latest['full'], 'rows': rc.summary(latest['fig'])},
        {'key': 'period', 'label': date_label(start, end),
         'rows': rc.summary(series['total'])},
    ]
    for sm in summaries:
        for r in sm['rows']:
            r['text'] = fmt(r['value'], r['kind'])

    range_label = rc.RANGES.get(range_key) or f"Custom range {date_label(start, end)}, by {step}"
    print_ctx = _print_context(request, 'Chart', f"{range_label} · chart: {metric_label}")

    base = {'range': range_key}
    if custom:
        base.update({'from': custom[0].isoformat(), 'to': custom[1].isoformat()})
    from urllib.parse import urlencode
    return render(request, 'sales/charts.html', {
        'ranges': rc.RANGES.items(),
        'range_key': range_key,
        'custom_from': custom[0].isoformat() if custom else request.GET.get('from', ''),
        'custom_to': custom[1].isoformat() if custom else request.GET.get('to', ''),
        'today': today,
        'metrics': [(k, v[0]) for k, v in rc.METRICS.items()],
        'metric': metric,
        'metric_label': metric_label,
        'step': step,
        'qs_metric': urlencode(base),
        'series': series,
        'summaries': summaries,
        'payments': rc.bars(series['payments'])[0],
        **{k: v for k, v in parts.items() if k != 'archive_unavailable'},
        'archive_unavailable': series['archive_unavailable'] or parts['archive_unavailable'],
        **print_ctx,
    })


# ─── Dashboard: P&L tab ──────────────────────────────────────
@feature_required('can_access_reports')
def pnl(request):
    import csv
    from django.http import HttpResponse
    from reports.pnl import DEFAULT_PERIOD, PERIODS, build_pnl, fmt

    try:
        months = int(request.GET.get('months', DEFAULT_PERIOD))
    except ValueError:
        months = DEFAULT_PERIOD
    if months not in PERIODS:
        months = DEFAULT_PERIOD

    today = timezone.localdate()
    table = build_pnl(today, months)
    for row in table['rows']:
        for r in (row, *row['children']):
            r['cells'] = [fmt(v, r['kind']) for v in r['values']]
            r['marked_cells'] = list(zip(r['cells'], r.get('missing') or [False] * len(r['cells'])))
            r['total_text'] = fmt(r['total'], r['kind'])

    if request.GET.get('format') == 'csv':
        response = HttpResponse(content_type='text/csv; charset=utf-8')
        response['Content-Disposition'] = f'attachment; filename="pnl-{today:%Y-%m-%d}.csv"'
        response.write('﻿')  # so Excel reads the peso sign
        writer = csv.writer(response)
        writer.writerow(['Parameter', *(c['label'] for c in table['columns']), 'Total'])
        for row in table['rows']:
            for r, prefix in ((row, ''), *((c, '  ') for c in row['children'])):
                writer.writerow([prefix + r['label'], *r['cells'], r['total_text']])
        return response

    return render(request, 'sales/pnl.html', {
        **table,
        'months': months,
        'periods': PERIODS,
        **_print_context(request, 'P&L', f'Last {months} months, by month'),
    })


def _cashier_today(user):
    """Completed sales rung up by this cashier today: (count, total)."""
    sales = Sale.objects.filter(cashier=user, status='completed', created_at__date=timezone.localdate())
    count = sales.count()
    total = SaleItem.objects.filter(sale__in=sales).aggregate(
        t=Coalesce(Sum(line_net()), Value(Decimal('0')), output_field=DecimalField())
    )['t']
    return {'today_count': count, 'today_total': total}

# ─── Checkout (shared by create_sale and resume_sale) ────────
ALLOWED_SALE_STATUSES = ('completed', 'pending')
PAYMENT_METHOD_CODES = {code for code, _ in Sale.PAYMENT_METHODS}
# Mirrors EWALLET_METHODS in templates/sales/create_sale.html
REFERENCE_REQUIRED_METHODS = {'gcash', 'maya', 'grabpay', 'bank_transfer'}
MAX_AMOUNT = Decimal('99999999.99')  # DecimalField(max_digits=10, decimal_places=2)
CENT = Decimal('0.01')
PRESERVED_KEYS = ('cart', 'customer', 'cash_tendered', 'payment_method', 'reference_number',
                  'sale_discount', 'split_method', 'split_amount')


def _good_stock_message(product, good, expired):
    """Why a tracked product can't cover a line: only expired stock left, or only N good ones."""
    tail = 'Only expired stock left.' if good == 0 and expired > 0 else f'Only {good} in stock.'
    return f'"{product.name}": {tail}'


def _record_batch_pieces(items, taken):
    """Write which batches each sale item came from; a product's pieces run across its items in cart order."""
    pools = {pid: [[b, n] for b, n in pieces] for pid, pieces in taken.items()}
    rows = []
    for item in items:
        need = item.base_quantity
        for entry in pools.get(item.product_id, ()):
            if need <= 0:
                break
            n = min(need, entry[1])
            if n:
                rows.append(SaleItemBatch(tenant_id=item.tenant_id, sale_item=item,
                                          batch=entry[0], base_quantity=n))
                entry[1] -= n
                need -= n
    SaleItemBatch.all_objects.bulk_create(rows)


def _restock_batches(item, base_quantity):
    """Put refunded units back in the batches the till took them from; whatever the item's
    pieces can't take back (sold before tracking, or already returned) becomes an undated batch."""
    pieces = list(item.batch_pieces.order_by('pk'))
    room = sum(p.base_quantity - p.refunded_quantity for p in pieces)
    back = min(base_quantity, room)
    if back:
        return_to_pieces(pieces, back)
    if base_quantity > back:
        add_batch(item.product, base_quantity - back, source='adjustment',
                  received_on=timezone.localdate())


class CheckoutError(Exception):
    """A checkout problem to show the cashier. The sale transaction is rolled back."""


FREEBIE_NO_CUSTOMER = 'Choose the customer before claiming a freebie.'
FREEBIE_POINTS_OFF = 'Customer points are turned off for this store.'
FREEBIE_GONE = '{name} is no longer a customer freebie. Remove it from the cart.'
FREEBIE_SHORT = '{customer} has {balance} points; these freebies need {needed}.'


TOP_SELLERS = 20


def _pos_screen_context(request):
    """Every active product for the POS tiles: the top sellers first (most sold
    first, each tagged with its rank), then everything else A to Z; or, when the store
    lists by barcode, strictly by barcode (sales/product_order.py). Plus what the
    till's discount panels need: the store's limits, its approvers and the reasons.
    With points on, also the freebies on offer and each customer's balance."""
    products = list(
        Product.objects
        .filter(is_active=True)
        .select_related('category')
        .prefetch_related(Prefetch('units', queryset=ProductUnit.all_objects.filter(is_active=True),
                                   to_attr='active_units'))
        .annotate(
            sellable=sellable_expression(),
            # In base units, so a case of 24 counts as 24.
            total_sold=Coalesce(
                Sum('saleitem__base_quantity', filter=DQ(saleitem__sale__status='completed')),
                Value(0), output_field=IntegerField()
            )
        )
        .order_by('name')
    )
    for product in products:
        # Cards of products sold in units carry them for the till's unit picker.
        product.units_json = json.dumps(unit_payloads(product, product.active_units)) if product.active_units else ''
    sold = sorted((p for p in products if p.total_sold > 0), key=lambda p: -p.total_sold)
    top = sold[:TOP_SELLERS]
    for rank, product in enumerate(top, start=1):
        product.best_rank = rank
    tenant = Tenant.objects.get(pk=get_current_tenant_id())
    if tenant.product_order == 'barcode':
        products = barcode_order(products)   # strictly by barcode; the top-seller tags still show
    else:
        top_ids = {p.pk for p in top}
        products = top + [p for p in products if p.pk not in top_ids]
    customers = list(Customer.objects.all())
    freebies, customer_points = [], {}
    if tenant.points_enabled:
        freebies = [
            {'id': p.pk, 'name': p.name, 'points': p.freebie_points,
             'stock': p.sellable_stock, 'base': p.base_unit}
            for p in sorted((p for p in products if p.is_freebie and p.freebie_points),
                            key=lambda p: (p.freebie_points, p.name))
        ]
        customer_points = balances([c.pk for c in customers])
    return {
        'products': products,
        'customers': customers,
        'points_on': tenant.points_enabled,
        'product_order': tenant.product_order,
        'freebies': freebies,
        'customer_points': customer_points,
        'categories': Category.objects.all(),
        # Fresh per screen load; the page reloads after every finished sale.
        'idempotency_key': str(uuid.uuid4()),
        'product_api_url': reverse('sales:product_lookup'),
        'payment_buttons': till_buttons(tenant),
        'split_options': split_options(tenant),
        'method_labels': METHOD_LABELS,
        'images_on': images_on(get_current_tenant_id()),
        **_discount_screen_context(request),
    }


def _discount_screen_context(request):
    tenant = Tenant.objects.get(pk=get_current_tenant_id())
    return {
        'discount_limits': {'percent': str(tenant.discount_limit_percent),
                            'amount': str(tenant.discount_limit_amount)},
        'approvers': [{'id': u.pk, 'name': u.get_full_name() or u.username}
                      for u in approvers(tenant.id)],
        'reasons': REASONS,
        'user_can_self_approve': _can_self_approve(request.user),
    }


def _pop_preserved(session):
    """Cart + form values stashed by a failed checkout, consumed once."""
    data = {k: session.pop(f'preserved_{k}', None) for k in PRESERVED_KEYS}
    cart = data.pop('cart')
    return {
        # Raw list; the template emits it with |json_script (never |safe),
        # so a product name can't close the <script> block.
        'preserved_cart': cart or None,
        **{f'preserved_{k}': v for k, v in data.items()},
    }


def _parse_lines(post):
    """
    [(product_id, unit_id, qty, factor, base)] from the cart's items-N-* fields; unit_id
    None is the product's base unit. `factor` is how many base units the cart showed the
    unit as (items-N-factor; None if not sent), so a unit edited since then is caught;
    `base` is the base unit the cart showed (items-N-base; '' if not sent), so a base line
    built before a split (kilo -> ½ kilo) is caught.
    Client prices are ignored. Repeats of a product in the same unit are merged into
    one line (in first-seen order). Freebie lines are left to _parse_freebies.
    """
    merged = {}
    for i in range(_posted_count(post)):
        line = _posted_line(post, i)
        if line is None:
            continue
        product_id, unit_id, qty, factor, base = line
        key = (product_id, unit_id)
        if key in merged:
            seen_qty, seen_factor, seen_base = merged[key]
            # Two lines of one unit showing different sizes: no factor or base matches.
            merged[key] = (seen_qty + qty, seen_factor if seen_factor == factor else 0,
                           seen_base if seen_base == base else MISMATCH)
        else:
            merged[key] = (qty, factor, base)
    return [(pid, unit_id, *rest) for (pid, unit_id), rest in merged.items()]


def _parse_freebies(post):
    """{product_id: (quantity, base shown)} from the cart's freebie lines, repeats summed.
    A freebie is always the base unit, so unit, price and discount fields are ignored."""
    merged = {}
    for i in range(_posted_count(post)):
        line = _posted_line(post, i, freebie=True)
        if line is None:
            continue
        product_id, _, qty, _, base = line
        seen_qty, seen_base = merged.get(product_id, (0, base))
        merged[product_id] = (seen_qty + qty, seen_base if seen_base == base else MISMATCH)
    return merged


def _resolve_freebies(freebies, products):
    """([(product, quantity)], ids no longer claimable as the cart showed them)."""
    resolved, gone = [], []
    for pid, (qty, base) in freebies.items():
        product = products.get(pid)
        if (product and product.is_active and product.is_freebie and product.freebie_points
                and base == product.base_unit):
            resolved.append((product, qty))
        else:
            gone.append(pid)
    return resolved, gone


def _posted_count(post):
    try:
        return min(int(post.get('items-TOTAL_FORMS', 0)), 1000)
    except ValueError:
        return 0


def _posted_line(post, i, freebie=False):
    """(product_id, unit_id, qty, factor, base) of the cart's items-i-* fields; None if
    unusable, or not the kind of line asked for (sold or freebie)."""
    if (post.get(f'items-{i}-freebie') == '1') != freebie:
        return None
    try:
        product_id = int(post.get(f'items-{i}-product', ''))
        qty = int(post.get(f'items-{i}-quantity', ''))
    except ValueError:
        return None
    if qty <= 0:
        return None
    unit_raw = (post.get(f'items-{i}-unit') or '').strip()
    try:
        unit_id = int(unit_raw) if unit_raw else None
    except ValueError:
        unit_id = 0  # matches no unit, so checkout refuses the line
    try:
        factor = int(post.get(f'items-{i}-factor', ''))
    except ValueError:
        factor = None
    base = (post.get(f'items-{i}-base') or '').strip()
    return product_id, unit_id, qty, factor, base


MISMATCH = '\x00'   # a base no product has


def _resolve_lines(lines, products):
    """
    ([(product, unit, qty)], {product_id: base quantity}, bad) for lines whose product is
    in `products`; unit None is the base unit. `bad` counts lines whose unit isn't one of
    the product's active units, or whose size changed since the cart showed it (a cart's
    "Case (24)" must not be charged as a case of 12), or a base line whose base unit
    changed since (2 kilos must not be sold as 2 half kilos): those are left out.
    """
    resolved, base_totals, bad = [], {}, 0
    for pid, unit_id, qty, factor, base in lines:
        product = products.get(pid)
        if product is None:
            continue
        try:
            unit = resolve_unit(product, unit_id)
        except UnitError:
            bad += 1
            continue
        if unit is not None and factor != unit.factor:
            bad += 1
            continue
        if unit is None and base and base != product.base_unit:
            bad += 1
            continue
        resolved.append((product, unit, qty))
        base_totals[pid] = base_totals.get(pid, 0) + qty * (unit.factor if unit else 1)
    return resolved, base_totals, bad


def _cart_unit_fields(product, unit):
    """What the New Sale cart needs to show and post a line of a product sold in units."""
    return {'unit_id': unit.pk if unit else None,
            'unit_name': unit.name if unit else product.base_unit,
            'factor': unit.factor if unit else 1,
            'base_unit': product.base_unit}


def _with_units(product_ids):
    """Ids of these products that have active units."""
    return set(ProductUnit.objects.filter(product_id__in=list(product_ids), is_active=True)
               .values_list('product_id', flat=True))


# ─── Discounts at checkout ───────────────────────────────────
DISC_FIELDS = ('disc_kind', 'disc_value', 'disc_reason', 'disc_note')
TWICE_DISCOUNTED = 'A product is in the cart twice with discounts. Remove one line.'
PRICES_CHANGED = 'Prices changed. Check the discount and try again.'


def _raw_discount(post, prefix):
    """The discount fields as the cashier typed them (given back on a refused checkout), or None."""
    raw = {f: (post.get(f'{prefix}{f}') or '').strip()[:200] for f in DISC_FIELDS}
    return raw if raw['disc_kind'] and raw['disc_value'] else None


def _line_discounts(post):
    """
    ({key: raw fields}, {key: DiscountInput}, first error message or None) for the cart's
    line discounts, keyed (product_id, unit_id) as _parse_lines merges lines. Raw fields are
    kept even when invalid, so the till can show the cashier what they typed.
    """
    raws, inputs, error = {}, {}, None
    for i in range(_posted_count(post)):
        line = _posted_line(post, i)
        raw = _raw_discount(post, f'items-{i}-')
        if line is None or raw is None:
            continue
        key = line[:2]
        if key in raws:
            error = error or TWICE_DISCOUNTED
            continue
        raws[key] = raw
        try:
            inputs[key] = parse_discount(post, f'items-{i}-')
        except DiscountError as exc:
            error = error or str(exc)
    return raws, inputs, error


def _line_key(product, unit):
    return product.pk, unit.pk if unit else None


def _discount_math(resolved, line_inputs, sale_input):
    """(gross total, Computed) for resolved lines at their current prices."""
    grosses = [(unit.price if unit else product.price) * qty for product, unit, qty in resolved]
    inputs = [line_inputs.get(_line_key(product, unit)) for product, unit, _ in resolved]
    return sum(grosses, Decimal('0.00')), compute(grosses, inputs, sale_input)


def _can_self_approve(user):
    return get_user_role(user) in ('manager', 'admin')


def _discount_approver(request, tenant, discount, gross):
    """
    The manager who approved this discount, or None when no approval is needed.
    Raises ApprovalError. Writes PIN attempt rows, so call it outside the checkout transaction.
    """
    if not needs_approval(discount, gross, tenant) or _can_self_approve(request.user):
        return None
    manager_id = (request.POST.get('approver') or '').strip()
    if not manager_id:
        raise ApprovalError("This discount needs a manager's PIN.")
    return verify_approval(cashier=request.user, manager_id=manager_id,
                           pin=request.POST.get('approver_pin') or '', tenant_id=tenant.id)


def _record_discounts(sale, items, line_inputs, sale_input, computed, given_by, approved_by):
    """One SaleDiscount per discount entered: each line's own, then the whole-sale one.
    A discount that rounds to P0.00 gave nothing away, so it leaves no row."""
    rows = [(item, line_inputs.get(_line_key(item.product, item.unit)), own)
            for item, own in zip(items, computed.line_own)]
    rows = [row for row in rows if row[1] and row[2] > 0]
    if sale_input and computed.sale_amount > 0:
        rows.append((None, sale_input, computed.sale_amount))
    for item, inp, amount in rows:
        SaleDiscount.objects.create(
            sale=sale, sale_item=item, kind=inp.kind, value=inp.value, amount=amount,
            reason=inp.reason, note=inp.note, given_by=given_by, approved_by=approved_by,
        )


def _settle_payment(sale, status, method, tendered_raw, reference, total,
                    split_method='', split_raw=''):
    """
    Set the split, cash, change and reference from server-side numbers only.
    Split sale: method is 'cash', split_amount of the total is paid by split_method,
    cash/change cover the rest and the reference is the e-payment's.
    """
    sale.split_method, sale.split_amount = '', Decimal('0.00')
    if status != 'completed':
        sale.cash_tendered = sale.change_given = sale.reference_number = None
        return

    if method == 'cash':
        cash_due = total
        if split_method:
            # Checked against the total after discounts, so some cash is always due.
            try:
                amount = Decimal(split_raw).quantize(CENT)
            except InvalidOperation:
                amount = None
            if amount is None or not amount.is_finite() or not 0 < amount < total or amount > MAX_AMOUNT:
                raise CheckoutError(f'Enter the {METHOD_LABELS[split_method]} amount; '
                                    'it must be less than the total.')
            if split_method in REFERENCE_REQUIRED_METHODS and not reference:
                raise CheckoutError('Enter the reference number to continue.')
            sale.split_method, sale.split_amount = split_method, amount
            cash_due = total - amount
        if not tendered_raw:
            tendered = cash_due  # blank = customer paid the exact amount
        else:
            try:
                tendered = Decimal(tendered_raw).quantize(CENT)
            except InvalidOperation:
                raise CheckoutError('Enter a valid cash amount.')
            if not tendered.is_finite() or tendered > MAX_AMOUNT:   # "NaN" parses and quantizes
                raise CheckoutError('Enter a valid cash amount.')
        if tendered < cash_due:
            raise CheckoutError(f'Cash received is less than the {"cash due" if split_method else "total"}.')
        sale.cash_tendered = tendered
        sale.change_given = tendered - cash_due
        sale.reference_number = reference or None
    else:
        if method in REFERENCE_REQUIRED_METHODS and not reference:
            raise CheckoutError('Enter the reference number to continue.')
        sale.cash_tendered = None
        sale.change_given = None
        sale.reference_number = reference or None


def _is_ajax(request):
    return request.headers.get('X-Requested-With') == 'XMLHttpRequest'


def _parse_idempotency_key(post):
    try:
        return uuid.UUID(post.get('idempotency_key', ''))
    except ValueError:
        return None


def _sale_done_response(request, sale, message=None):
    """Where the POS goes after a sale is recorded (or found already recorded)."""
    if sale.status == 'pending':
        if _is_ajax(request):
            return JsonResponse({'success': True, 'redirect': reverse('sales:pending_sales')})
        if message:
            messages.success(request, message)
        return redirect('sales:pending_sales')

    if _is_ajax(request):
        return JsonResponse({'success': True, 'sale_id': sale.pk})
    if message:
        messages.success(request, message)
    if not receipts_on(request.session.get('tenant_id')):
        return redirect('sales:create_sale')
    return redirect('sales:receipt', sale_id=sale.pk)


def _replayed_checkout(request):
    """
    If this checkout's key already produced a sale (double-click, or a retry
    after the first response was lost), answer as the first request did
    instead of recording the sale again. Returns None for a new checkout.
    """
    key = _parse_idempotency_key(request.POST)
    if key is None:
        return None
    sale = Sale.objects.filter(idempotency_key=key).first()
    return _sale_done_response(request, sale) if sale else None


def _checkout(request, pending_sale=None):
    """
    Validate and record a sale (new, or completing/re-holding a pending one).
    Prices, totals and change are always computed on the server.
    """
    replay = _replayed_checkout(request)
    if replay:
        return replay

    is_ajax = _is_ajax(request)
    idempotency_key = _parse_idempotency_key(request.POST)
    retry_url = (reverse('sales:resume_sale', args=[pending_sale.pk]) if pending_sale
                 else reverse('sales:create_sale'))

    status = request.POST.get('status', 'completed')
    payment_method = request.POST.get('payment_method', 'cash')
    tendered_raw = (request.POST.get('cash_tendered') or '').strip()
    reference = (request.POST.get('reference_number') or '').strip()[:100]
    split_method = (request.POST.get('split_method') or '').strip()  # blank = not a split
    split_raw = (request.POST.get('split_amount') or '').strip()
    customer_id = request.POST.get('customer') or None
    # Held sales keep no discounts: approval belongs to the moment of payment.
    discounting = status == 'completed'
    if discounting:
        disc_raws, disc_inputs, disc_error = _line_discounts(request.POST)
    else:
        disc_raws, disc_inputs, disc_error = {}, {}, None
    form_state = {
        'customer': customer_id,
        'cash_tendered': tendered_raw or None,
        'payment_method': payment_method,
        'reference_number': reference or None,
        'split_method': split_method or None,
        'split_amount': split_raw or None,
        'sale_discount': _raw_discount(request.POST, 'sale_') if discounting else None,
    }

    def fail(message, cart=()):
        if message:
            messages.error(request, message)
        request.session['preserved_cart'] = list(cart)
        for key, value in form_state.items():
            request.session[f'preserved_{key}'] = value
        if is_ajax:
            return JsonResponse({'success': False, 'reload': True})
        return redirect(retry_url)

    if status not in ALLOWED_SALE_STATUSES or payment_method not in PAYMENT_METHOD_CODES:
        return fail('Invalid sale request. Please try again.')
    # A split is cash plus one e-payment.
    if split_method and (payment_method != 'cash' or split_method == 'cash'
                         or split_method not in PAYMENT_METHOD_CODES):
        return fail('Invalid sale request. Please try again.')

    lines = _parse_lines(request.POST)
    freebies = _parse_freebies(request.POST)
    if not lines and not freebies:
        return fail('No valid items in the sale.')
    if not lines:
        # Nothing to pay: a P0 cash sale, whatever button was picked.
        payment_method, split_method, reference = 'cash', '', ''

    customer = None
    if customer_id and str(customer_id).isdigit():
        customer = Customer.objects.filter(pk=customer_id).first()

    # Pre-check stock so the cashier sees every shortfall at once, in base units summed
    # over every line of a product (a case and loose pieces share one stock).
    # (Re-enforced under row locks + the stock >= 0 DB constraint below.)
    product_ids = {line[0] for line in lines} | set(freebies)
    # Inactive ones are loaded too, so a refused freebie can be named and kept in the cart.
    found = Product.objects.filter(pk__in=product_ids).annotate(sellable=sellable_expression()).in_bulk()
    products = {pid: product for pid, product in found.items() if product.is_active}
    resolved, base_totals, bad_units = _resolve_lines(lines, products)
    for pid, (qty, _) in freebies.items():
        if pid in products:
            base_totals[pid] = base_totals.get(pid, 0) + qty
    with_units = _with_units(products)
    short = {pid for pid, need in base_totals.items()
             if status == 'completed' and products[pid].sellable_stock < need}
    cart = []
    for product, unit, qty in resolved:
        line = {
            'product_id': str(product.pk),
            'name': product.name,
            'quantity': qty,
            'unit_price': float(unit.price if unit else product.price),  # display only
            'stock': product.sellable_stock,
            'has_error': product.pk in short,
            'base_name': product.base_unit,
        }
        if product.pk in with_units:
            line.update(_cart_unit_fields(product, unit))
        line.update(disc_raws.get(_line_key(product, unit), {}))
        cart.append(line)
    for pid, (qty, _) in freebies.items():
        product = found.get(pid)
        if product is None:
            continue
        cart.append({
            'product_id': str(pid),
            'name': product.name,
            'quantity': qty,
            'unit_price': 0,
            'stock': product.sellable_stock,
            'has_error': pid in short,
            'base_name': product.base_unit,
            'freebie': True,
            'points': product.freebie_points or 0,
        })

    store = Tenant.objects.get(pk=get_current_tenant_id())
    if freebies:
        if customer is None:
            return fail(FREEBIE_NO_CUSTOMER, cart)
        if not store.points_enabled:
            return fail(FREEBIE_POINTS_OFF, cart)
        gone = _resolve_freebies(freebies, found)[1]
        if gone:
            name = found[gone[0]].name if gone[0] in found else 'A product'
            return fail(FREEBIE_GONE.format(name=name), cart)

    if bad_units:
        return fail(UNAVAILABLE, cart)

    off = store.disabled_payment_methods
    refused = next((m for m in (payment_method, split_method) if m in off), None)
    if refused:
        # The platform admin switched it off, perhaps after this till was opened.
        form_state.update(payment_method='cash', split_method=None, split_amount=None)
        return fail(f"{METHOD_LABELS[refused]} isn't accepted at this store. "
                    'Choose another payment method.', cart)

    if short:
        if not is_ajax:
            for pid, requested in base_totals.items():
                if pid not in short:
                    continue
                product = products[pid]
                if pid in with_units:
                    requested = f'{requested} {product.base_unit}s'
                messages.error(
                    request,
                    f'"{product.name}" — requested {requested}, '
                    f'{"only expired stock left" if product.track_batches and not product.sellable_stock and product.stock else f"only {product.sellable_stock} in stock"}. '
                    f'Reduce quantity or remove from cart.'
                )
        return fail(None, cart)

    # Discounts at today's prices, and the manager's OK if they go over the store's
    # limits. The PIN is checked before the transaction so a wrong try stays logged.
    sale_input, tenant, approver = None, None, None
    try:
        if disc_error:
            raise DiscountError(disc_error)
        if discounting:
            sale_input = parse_discount(request.POST, 'sale_')
        if disc_inputs or sale_input:
            tenant = Tenant.objects.get(pk=get_current_tenant_id())
            gross, computed = _discount_math(resolved, disc_inputs, sale_input)
            approver = _discount_approver(request, tenant, computed.total, gross)
    except (DiscountError, ApprovalError) as exc:
        return fail(str(exc), cart)

    try:
        with transaction.atomic():
            if pending_sale is None:
                sale = Sale(cashier=request.user)
            else:
                # Lock the pending sale so two terminals can't complete it twice.
                sale = Sale.objects.select_for_update().get(pk=pending_sale.pk, status='pending')
                sale.items.all().delete()  # pending sales never deducted stock
                sale.discounts.all().delete()
                if status == 'completed':
                    sale.created_at = timezone.now()

            sale.customer = customer
            sale.points_rate = (store.peso_per_point
                                if status == 'completed' and store.points_enabled and customer else None)
            sale.status = status
            sale.payment_method = payment_method
            # The store's tax as it stands now; a held sale gets it again when completed.
            sale.tax_type, sale.vat_rate = Tenant.objects.values_list(
                'tax_type', 'vat_rate').get(pk=get_current_tenant_id())
            if idempotency_key:
                sale.idempotency_key = idempotency_key  # unique: a concurrent duplicate fails here

            # Before any product lock, so two terminals can't spend the same points.
            # no_key: other sales to this customer only reference the row (their foreign
            # key check), so this mustn't block them or they could deadlock with us.
            if freebies and status == 'completed':
                locked_customer = Customer.objects.select_for_update(no_key=True).filter(
                    pk=customer.pk).first()
                if locked_customer is None:  # deleted since it was looked up above
                    raise CheckoutError(FREEBIE_NO_CUSTOMER)
            sale.save()

            # Lock every product in pk order (two checkouts sharing products can't
            # deadlock), then resolve the units again under the locks.
            locked = {}
            for pid in sorted(product_ids):
                try:
                    locked[pid] = Product.objects.select_for_update().get(pk=pid, is_active=True)
                except Product.DoesNotExist:
                    raise CheckoutError('A product in the sale no longer exists or is inactive.')
            resolved, base_totals, bad_units = _resolve_lines(lines, locked)
            if bad_units:
                raise CheckoutError(UNAVAILABLE)
            free, gone = _resolve_freebies(freebies, locked)
            if gone:
                raise CheckoutError(FREEBIE_GONE.format(name=locked[gone[0]].name))
            for product, qty in free:
                base_totals[product.pk] = base_totals.get(product.pk, 0) + qty
            if free and status == 'completed':
                needed = sum(product.freebie_points * qty for product, qty in free)
                have = balance(customer)  # read under the customer lock
                if have < needed:
                    raise CheckoutError(FREEBIE_SHORT.format(customer=customer.name,
                                                             balance=have, needed=needed))
            taken = {}  # product pk -> [(batch, base quantity), ...] the till took
            if status == 'completed':
                for pid in sorted(base_totals):
                    Product.objects.filter(pk=pid).update(stock=F('stock') - base_totals[pid])
                    if locked[pid].track_batches:
                        try:
                            taken[pid] = take_for_sale(locked[pid], base_totals[pid])
                        except NotEnoughGoodStock as exc:
                            raise CheckoutError(_good_stock_message(locked[pid], exc.good, exc.expired))

            # Again from the locked prices: a price change can't slip past the limits.
            try:
                gross, computed = _discount_math(resolved, disc_inputs, sale_input)
            except DiscountError as exc:
                raise CheckoutError(str(exc))
            if (tenant and approver is None and not _can_self_approve(request.user)
                    and needs_approval(computed.total, gross, tenant)):
                raise CheckoutError(PRICES_CHANGED)

            items = []
            for (product, unit, qty), discount in zip(resolved, computed.line_total):
                # Price and cost as they stand now; a held sale gets fresh ones when completed.
                # Both are per sold unit: a case costs 24 pieces' cost.
                factor = unit.factor if unit else 1
                price = unit.price if unit else product.price
                items.append(SaleItem.objects.create(
                    sale=sale, product=product, quantity=qty, unit=unit,
                    unit_name=unit.name if unit else product.base_unit,
                    unit_factor=factor, base_quantity=qty * factor, unit_price=price,
                    unit_cost=None if product.cost is None else round(product.cost * factor, 2),
                    discount=discount, earns_points=product.earns_points,
                ))
            _record_discounts(sale, items, disc_inputs, sale_input, computed,
                              given_by=request.user, approved_by=approver)
            # Freebies come after the discounts, so none can touch them.
            for product, qty in free:
                items.append(SaleItem.objects.create(
                    sale=sale, product=product, quantity=qty, unit_name=product.base_unit,
                    unit_factor=1, base_quantity=qty, unit_price=Decimal('0.00'),
                    unit_cost=None if product.cost is None else round(product.cost, 2),
                    points_used=product.freebie_points * qty, earns_points=False,
                ))
            _record_batch_pieces(items, taken)  # once, over every line that took stock
            total = gross - computed.total

            _settle_payment(sale, status, payment_method, tendered_raw, reference, total,
                            split_method, split_raw)
            if status == 'completed':
                sale.assign_or_number()
            sale.save()
            if status == 'completed' and customer:
                record_sale_points(sale, items, customer, sale.points_rate, request.user)

    except CheckoutError as exc:
        return fail(str(exc), cart)
    except Sale.DoesNotExist:
        messages.error(request, f'Sale #{pending_sale.pk} is no longer pending.')
        return redirect('sales:pending_sales')
    except IntegrityError:
        # A simultaneous duplicate of this checkout won the race: reply with its sale.
        replay = _replayed_checkout(request)
        if replay:
            return replay
        logger.exception('Checkout failed (pending_sale=%s)', getattr(pending_sale, 'pk', None))
        return fail('Sale could not be completed. Please try again.', cart)
    except Exception:
        logger.exception('Checkout failed (pending_sale=%s)', getattr(pending_sale, 'pk', None))
        return fail('Sale could not be completed. Please try again.', cart)

    if status == 'pending':
        verb = 'updated and kept on hold' if pending_sale else 'saved as pending'
        return _sale_done_response(request, sale, f'Sale #{sale.pk} {verb}.')
    return _sale_done_response(request, sale, f'Sale {sale.or_display} completed successfully.')


# ─── Product lookup for the POS screen ───────────────────────
PRODUCT_SEARCH_LIMIT = 20


def _product_payload(product, with_image=False):
    return {
        'image': product.image.url if with_image and product.image else '',
        'id': product.pk,
        'name': product.name,
        'price': str(product.price),
        'stock': product.sellable_stock,
        'barcode': product.barcode or '',
        'category': product.category.name if product.category else '',
        'band': product.stock_band,   # 'out' / 'low' / 'in', by the product's reorder level
        'base_unit': product.base_unit,
        'units': unit_payloads(product),
    }


@pos_login_required
@require_GET
def product_lookup(request):
    """
    The POS grid renders every active product; scans and searches that miss
    it (e.g. a product added since the page loaded) ask here. `?barcode=` is an exact match; `?q=` searches name,
    barcode and category. Active products of the current store only.
    """
    barcode = request.GET.get('barcode', '').strip()
    query = request.GET.get('q', '').strip()
    products = (Product.objects.filter(is_active=True).select_related('category')
                .annotate(sellable=sellable_expression()))
    scan_unit = None

    if barcode:
        hits = list(products.filter(barcode=barcode)[:1])
        if not hits:
            # A unit's barcode (a case) finds its product, and says which unit to add.
            unit = (ProductUnit.objects.filter(barcode=barcode, is_active=True, product__in=products)
                    .select_related('product__category').first())
            if unit:
                hits, scan_unit = [unit.product], unit.pk
        products = hits
    elif query:
        products = products.filter(
            Q(name__icontains=query) | Q(barcode__icontains=query) | Q(category__name__icontains=query)
        ).order_by('name')[:PRODUCT_SEARCH_LIMIT]
    else:
        products = []

    show = images_on(get_current_tenant_id())
    payloads = [_product_payload(p, show) for p in products]
    if scan_unit:
        payloads[0]['scan_unit'] = scan_unit
    return JsonResponse({'products': payloads})


# ─── Create Sale (POS) ───────────────────────────────────────
@sensitive_post_parameters('approver_pin')
@pos_login_required
def create_sale(request):
    if request.method == 'POST':
        return _checkout(request)

    return render(request, 'sales/create_sale.html', {
        **_pos_screen_context(request),
        **_pop_preserved(request.session),
        **_cashier_today(request.user),
    })

# ─── Product order on New Sale (managers set it for the store) ───
@manager_or_admin_required
@require_POST
def set_product_order(request):
    """Save how New Sale lists products, then back to it (the cart comes back from the draft)."""
    choice = request.POST.get('product_order', '')
    if choice in dict(Tenant.PRODUCT_ORDERS):
        Tenant.objects.filter(pk=get_current_tenant_id()).update(product_order=choice)
    return redirect('sales:create_sale')


# ─── Pending Sales ─────────────────────────────────────────────

@pos_login_required
def pending_sales(request):
    """List all pending sales (admin sees all, cashier sees only theirs)"""
    if request.user.is_superuser or request.user.profile.can_access_user_management:
        pending = Sale.objects.filter(status='pending').order_by('-created_at')
    else:
        pending = Sale.objects.filter(status='pending', cashier=request.user).order_by('-created_at')

    pending = list(pending.select_related('customer', 'cashier').prefetch_related('items__product'))
    for sale in pending:
        sale.held_for = timesince(sale.created_at, depth=1)  # "3 hours", not "3 hours, 10 minutes"
    return render(request, 'sales/pending_sales.html', {
        'pending_sales': pending,
        'held_total': sum((sale.total for sale in pending), Decimal('0')),
    })


@sensitive_post_parameters('approver_pin')
@pos_login_required
def resume_sale(request, pk):
    sale = get_object_or_404(Sale, pk=pk)

    # A retried completion arrives after the sale is no longer pending.
    if request.method == 'POST':
        replay = _replayed_checkout(request)
        if replay:
            return replay

    if sale.status != 'pending':
        messages.error(request, f'Sale #{pk} is no longer pending.')
        return redirect('sales:pending_sales')

    if not (
            request.user.is_superuser or request.user.profile.can_access_user_management or sale.cashier == request.user):
        messages.error(request, 'Permission denied.')
        return redirect('sales:pending_sales')

    if request.method == 'POST':
        return _checkout(request, pending_sale=sale)

    # Show what will actually be charged: checkout re-prices from the product,
    # so the cart must use today's price, not the price when the sale was held.
    # A line in a unit that is no longer sold is dropped like an inactive product.
    pending_cart, pending_removed = [], []
    items = list(sale.items.select_related('product', 'unit'))
    with_units = _with_units({item.product_id for item in items})
    points_on = Tenant.objects.values_list('points_enabled', flat=True).get(pk=get_current_tenant_id())
    for item in items:
        product, unit = item.product, item.unit
        if item.points_used:  # a freebie line
            # unit_factor > 1: a unit split moved it off the base unit.
            # No customer: deleted since the sale was held. A changed base unit: the
            # held line meant the old one.
            if (not (points_on and sale.customer_id and product.is_active and product.is_freebie)
                    or product.freebie_points is None
                    or item.unit_factor > 1 or item.unit_name != product.base_unit):
                pending_removed.append(f'{product.name} (freebie)')
                continue
            pending_cart.append({
                'product_id': str(product.pk),
                'name': product.name,
                'unit_price': 0,
                'quantity': item.quantity,
                'stock': product.sellable_stock,
                'price_changed': False,
                'base_name': product.base_unit,
                'freebie': True,
                'points': product.freebie_points,
            })
            continue
        if not product.is_active:
            pending_removed.append(product.name)
            continue
        # Its unit was deactivated, removed (the line still has the unit's factor), or
        # resized: the held "1 Case" meant 24, so it can't quietly become 12.
        # A base line whose base unit changed since it was held is gone too.
        if unit is None:
            unit_gone = item.unit_factor > 1 or bool(item.unit_name) and item.unit_name != product.base_unit
        else:
            unit_gone = not unit.is_active or unit.factor != item.unit_factor
        if unit_gone:
            pending_removed.append(f'{product.name} ({item.unit_name})')
            continue
        price = unit.price if unit else product.price
        line = {
            'product_id': str(product.pk),
            'name': product.name,
            'unit_price': float(price),  # display only
            'quantity': item.quantity,
            'stock': product.sellable_stock,
            'price_changed': price != item.unit_price,
            'base_name': product.base_unit,
        }
        if product.pk in with_units:
            line.update(_cart_unit_fields(product, unit))
        pending_cart.append(line)

    return render(request, 'sales/create_sale.html', {
        **_pos_screen_context(request),
        'pending_sale': sale,
        'pending_cart': pending_cart,
        'pending_removed': pending_removed,
        **_pop_preserved(request.session),
        **_cashier_today(request.user),
    })


@pos_login_required
def delete_pending(request, pk):
    """Delete a pending sale"""
    sale = get_object_or_404(Sale, pk=pk, status='pending')

    if not (
            request.user.is_superuser or request.user.profile.can_access_user_management or sale.cashier == request.user):
        messages.error(request, 'Permission denied.')
        return redirect('sales:pending_sales')

    if request.method == 'POST':
        sale.delete()
        messages.success(request, 'Pending sale deleted.')
        return redirect('sales:pending_sales')

    return render(request, 'sales/delete_pending.html', {'sale': sale})

# ─── Sale History ─────────────────────────────────────────────
from django.core.paginator import Paginator

from archive.history import TimelineList, archived_history, archived_summary

def _or_number_q(query):
    """Match an OR number typed as "OR-000012", "or12" or "12"."""
    digits = re.sub(r'^\s*or[\s#-]*', '', query, flags=re.I).strip()
    return Q(or_number=int(digits)) if digits.isdigit() else Q(pk__in=[])


@pos_login_required
def sale_history(request):
    sales = Sale.objects.filter(status__in=['completed', 'refunded']).order_by('-created_at')

    # Search filter
    query = request.GET.get('q', '')
    if query:
        sales = sales.annotate(
            cashier_full_name=Concat('cashier__first_name', Value(' '), 'cashier__last_name'),
        ).filter(
            Q(customer__name__icontains=query) |
            Q(cashier__username__icontains=query) |
            Q(cashier_full_name__icontains=query) |
            Q(pk__icontains=query) |
            Q(status__icontains=query) |
            _or_number_q(query)
        )

    # Date filter (shortcuts fill the range)
    date_from = request.GET.get('date_from', '')
    date_to   = request.GET.get('date_to', '')
    preset    = request.GET.get('range', '')
    today = timezone.localdate()
    presets = {
        'today':     (today, today),
        'yesterday': (today - timedelta(days=1), today - timedelta(days=1)),
        'week':      (today - timedelta(days=today.weekday()), today),
        'month':     (today.replace(day=1), today),
    }
    if preset in presets:
        start, end = presets[preset]
        date_from, date_to = start.isoformat(), end.isoformat()
    if date_from:
        sales = sales.filter(created_at__date__gte=date_from)
    if date_to:
        sales = sales.filter(created_at__date__lte=date_to)

    from datetime import date as _date
    def _fmt(d):
        try:
            return _date.fromisoformat(d)
        except (TypeError, ValueError):
            return None
    d_from, d_to = _fmt(date_from), _fmt(date_to)
    preset_names = {'today': 'Today', 'yesterday': 'Yesterday', 'week': 'This week', 'month': 'This month'}
    if d_from and d_to and d_from == d_to:
        span = f"{d_from:%b} {d_from.day}, {d_from.year}"
    elif d_from and d_to:
        span = (f"{d_from:%b} {d_from.day} – {d_to.day}, {d_to.year}" if (d_from.year, d_from.month) == (d_to.year, d_to.month)
                else f"{d_from:%b} {d_from.day}, {d_from.year} – {d_to:%b} {d_to.day}, {d_to.year}")
    elif d_from:
        span = f"From {d_from:%b} {d_from.day}, {d_from.year}"
    elif d_to:
        span = f"Until {d_to:%b} {d_to.day}, {d_to.year}"
    else:
        span = 'All dates'
    scope_label = f"{preset_names[preset]} · {span}" if preset in preset_names else span

    completed = sales.filter(status='completed')
    filtered_total = SaleItem.objects.filter(sale__in=completed).aggregate(
        t=Coalesce(Sum(line_net()), Value(Decimal('0')), output_field=DecimalField())
    )['t']
    # Less money already handed back on sales that are only partly refunded.
    from .models import RefundItem
    filtered_total -= RefundItem.objects.filter(refund__sale__in=completed).aggregate(
        t=Coalesce(Sum(line_net()), Value(Decimal('0')), output_field=DecimalField())
    )['t']
    filtered_count = completed.count()
    refunded_count = sales.filter(status='refunded').count()

    # Sales past the retention period live in the archive database; they
    # follow the main-database sales (they are always older).
    archived = archived_history(sales, query, d_from, d_to)
    arch_total, arch_count, arch_refunded = archived_summary(archived)
    filtered_total += arch_total
    filtered_count += arch_count
    refunded_count += arch_refunded

    timeline = TimelineList(
        sales.order_by('-created_at', '-pk').prefetch_related('items__product', 'refunds__items').select_related('customer', 'cashier'),
        archived,
    )
    sales = Paginator(timeline, 25).get_page(request.GET.get('page'))

    # Archived copies only hold the username: look up this page's full names at once.
    archived_rows = [s for s in sales.object_list if getattr(s, 'is_archived', False)]
    if archived_rows:
        names = {u.pk: u.get_full_name() for u in
                 User.objects.filter(pk__in={s.cashier_id for s in archived_rows if s.cashier_id})}
        for s in archived_rows:
            s._cashier_display = names.get(s.cashier_id) or s.cashier_name

    return render(request, 'sales/history.html', {
        'sales':          sales,
        'query':          query,
        'date_from':      date_from,
        'date_to':        date_to,
        'preset':         preset if preset in presets else '',
        'filtered_total': filtered_total,
        'filtered_count': filtered_count,
        'refunded_count': refunded_count,
        'scope_label':    scope_label,
        'archive_unavailable': archived is None,
    })

# ─── Refund/Void ─────────────────────────────────────────────

def _cash_left(sale, refunds):
    """Cash of a split sale not yet handed back by these refunds of it."""
    given = sum((r.total - r.split_amount for r in refunds), Decimal('0'))
    return max(sale.cash_paid - given, Decimal('0'))


def _give_back(sale, cash, e_amount):
    """'Give back ₱200.00 cash and ₱300.00 by GCash', leaving out a zero part."""
    parts = []
    if cash or not e_amount:
        parts.append(f'₱{cash:,.2f} cash')
    if e_amount:
        method = sale.split_method if sale.is_split else sale.payment_method
        parts.append(f'₱{e_amount:,.2f} by {METHOD_LABELS.get(method, method)}')
    return 'Give back ' + ' and '.join(parts)


@manager_or_admin_required
def refund_sale(request, pk):
    """Refund some or all of a sale's items. Each line says how many to return
    and whether they go back into stock; the sale turns 'refunded' once every
    item has been returned. A sale can be refunded in parts, on different days."""
    from .models import Refund, RefundItem

    sale = get_object_or_404(Sale, pk=pk)
    if sale.status != 'completed':
        # Pending sales were never paid; fully refunded ones have nothing left.
        messages.error(request, f'Sale {sale} is {sale.get_status_display().lower()} and cannot be refunded.')
        return redirect('sales:sale_history')

    def lines_for(sale_id):
        done = {sid: (q, d) for sid, q, d in
            RefundItem.objects.filter(sale_item__sale_id=sale_id).order_by()
            .values('sale_item_id').annotate(q=Sum('quantity'), d=Sum('discount')).values_list('sale_item_id', 'q', 'd')}
        return [
            {'item': item, 'refunded': done.get(item.pk, (0, 0))[0],
             'refunded_discount': done.get(item.pk, (0, 0))[1] or Decimal('0.00'),
             'left': item.quantity - done.get(item.pk, (0, 0))[0],
             'points_each': item.points_used // item.quantity,
             'paid_each': (_money(item.subtotal / item.quantity) if item.discount else None)}
            for item in SaleItem.objects.filter(sale_id=sale_id).select_related('product').order_by('pk')
        ]

    if request.method == 'POST':
        error = None
        with transaction.atomic():
            # Lock the sale so two refunds of it can't both use the same items.
            locked = Sale.objects.select_for_update().filter(pk=sale.pk, status='completed').first()
            if locked is None:
                error = f'Sale {sale} was already fully refunded.'
            else:
                lines = lines_for(sale.pk)
                picked = []
                for line in lines:
                    raw = request.POST.get(f'qty_{line["item"].pk}', '0').strip() or '0'
                    try:
                        qty = int(raw)
                    except ValueError:
                        qty = -1
                    if qty < 0 or qty > line['left']:
                        error = (f'{line["item"].product.name}: enter 0 to {line["left"]} '
                                 f'(only {line["left"]} left to refund).')
                        break
                    if qty:
                        picked.append((line, qty, request.POST.get(f'restock_{line["item"].pk}') == 'on'))
                if not error and not picked:
                    error = 'Enter how many of at least one item to refund.'

                if not error:
                    now = timezone.now()
                    refund = Refund.objects.create(sale=locked, refunded_by=request.user, refunded_at=now)
                    RefundItem.objects.bulk_create([
                        RefundItem(tenant_id=locked.tenant_id, refund=refund, sale_item=line['item'],
                                   quantity=qty, unit_price=line['item'].unit_price, restocked=restock,
                                   base_quantity=qty * line['item'].unit_factor,
                                   discount=refund_share(line['item'].discount, line['item'].quantity,
                                                         line['refunded'], line['refunded_discount'], qty))
                        for line, qty, restock in picked
                    ])
                    for line, qty, restock in picked:
                        if restock:
                            back = qty * line['item'].unit_factor
                            Product.objects.filter(pk=line['item'].product_id).update(stock=F('stock') + back)
                            if line['item'].product.track_batches:
                                _restock_batches(line['item'], back)
                    picked_qty = {line['item'].pk: qty for line, qty, _ in picked}
                    all_back = all(line['left'] == picked_qty.get(line['item'].pk, 0) for line in lines)
                    if all_back:
                        Sale.objects.filter(pk=locked.pk).update(
                            status='refunded', refunded_by=request.user, refunded_at=now,
                        )
                    amount = sum((line['item'].unit_price * qty - refund_share(
                        line['item'].discount, line['item'].quantity, line['refunded'],
                        line['refunded_discount'], qty) for line, qty, _ in picked), Decimal('0'))
                    # A split sale's money goes back in cash first.
                    cash = amount if locked.payment_method == 'cash' else Decimal('0')
                    if locked.is_split:
                        earlier = locked.refunds.exclude(pk=refund.pk).prefetch_related('items')
                        cash = min(amount, _cash_left(locked, earlier))
                        refund.split_amount = amount - cash
                        refund.save(update_fields=['split_amount'])
                    units = sum(qty for _, qty, _ in picked)
                    restocked = sum(qty for _, qty, r in picked if r)
                    taken_back, given_back = refund_points(locked, refund, request.user)

        if error:
            messages.error(request, error)
            return redirect('sales:refund_sale', pk=sale.pk)
        stock_note = ('all returned to stock' if restocked == units
                      else 'none returned to stock' if not restocked
                      else f'{restocked} returned to stock')
        messages.success(
            request,
            f'Refunded ₱{amount:,.2f} for {units} item{"s" if units != 1 else ""} '
            f'on {sale} ({stock_note}).{" The sale is now fully refunded." if all_back else ""} '
            f'{_give_back(locked, cash, amount - cash)}.'
            + (f' {-taken_back} point{"s" if taken_back != -1 else ""} taken back.' if taken_back else '')
            + (f' {given_back} freebie point{"s" if given_back != 1 else ""} returned.' if given_back else ''),
        )
        return redirect('sales:sale_history')

    lines = lines_for(sale.pk)
    refunds = sale.refunds.select_related('refunded_by').prefetch_related('items__sale_item__product')
    return render(request, 'sales/refund_confirm.html', {
        'sale': sale,
        'lines': lines,
        'refunds': refunds,
        'cash_left': _cash_left(sale, refunds) if sale.is_split else None,
        'left_total': sum((l['item'].unit_price * l['left'] - (l['item'].discount - l['refunded_discount'])
                          for l in lines), Decimal('0')),
    })


# ─── Receipt ─────────────────────────────────────────────

@pos_login_required
def receipt(request, sale_id):
    if not receipts_on(request.session.get('tenant_id')):
        raise Http404('Receipts are turned off for this store.')
    sale =get_object_or_404(Sale.objects.prefetch_related('items__product', 'discounts'), pk=sale_id)

    try:
        tenant_id = request.session.get('tenant_id')
        tenant = Tenant.objects.get(id=tenant_id)
    except Exception:
        return redirect('/accounts/login/')

    # One query for the discounts: each line gets its own, the rest is whole-sale.
    line_discounts, sale_discounts = {}, []
    for d in sale.discounts.all():
        if d.sale_item_id:
            line_discounts[d.sale_item_id] = d
        else:
            sale_discounts.append(d)
    for item in sale.items.all():
        item.line_discount = line_discounts.get(item.pk)

    # Lines name their unit only for products sold in units, so plain products read as before.
    unit_products = set(ProductUnit.objects.filter(product__saleitem__sale=sale)
                        .values_list('product_id', flat=True))

    return render(request, 'sales/receipt.html', {
        'sale': sale,
        'tenant': tenant,
        'unit_products': unit_products,
        'sale_discounts': sale_discounts,
        'tax': receipt_tax(sale),
        'points': receipt_points(sale),
    })
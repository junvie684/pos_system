"""Purchase order pages: place, edit, receive, cancel and void a PO; list and view them."""
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal

from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import DecimalField, ExpressionWrapper, F, Q, Sum
from django.http import JsonResponse, QueryDict
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from accounts.decorators import feature_required, manager_or_admin_required
from products.forms import ProductForm
from products.models import Category, Product, ProductUnit
from products.units import unit_payloads
from products.views import _cost_text, _save_product
from .forms import (DeliveryForm, OrderForm, ReceiveForm, parse_batch_details, parse_lines, parse_pk,
                    parse_discounts, parse_prices, parse_received_lines, parse_replacements, _unit_cost)
from .discounts import MAX_DISCOUNT_LINES
from .models import Delivery, DeliveryLine, ReturnLine, Supplier, SupplierReturn, amount_to_pay
from .returns import open_replacement_lines
from .services import (ReceivingError, VoidBlocked, cancel_order, correct_order, create_order,
                       edit_order, list_costs, receive_delivery, receive_order, void_delivery)

PRODUCT_SEARCH_LIMIT = 20


def _money(value):
    return '' if value is None else f'{value:.2f}'


def _cents(value):
    return value.quantize(Decimal('0.01'), ROUND_HALF_UP)


def _active_units(products):
    """{product id: [active ProductUnit]} for these products, in one query."""
    units = {}
    for unit in ProductUnit.objects.filter(product__in=products, is_active=True):
        units.setdefault(unit.product_id, []).append(unit)
    return units


def _product_payloads(products):
    """What the New delivery screen needs per product. cost is per base unit, kept at
    its stored precision; list_cost is the same before invoice discounts (services.list_cost),
    what an order line is pre-filled with; receiving_unit is the unit id to default the line to."""
    products = list(products)
    by_product = _active_units(products)
    list_cost = list_costs(products)
    payloads = []
    for product in products:
        units = by_product.get(product.pk, [])
        receiving = next((u for u in units if u.for_receiving), None)
        payloads.append({
            'id': product.pk,
            'name': product.name,
            'barcode': product.barcode or '',
            'price': _money(product.price),
            'cost': '' if product.cost is None else _cost_text(product.cost),
            'list_cost': '' if list_cost[product.pk] is None else _cost_text(list_cost[product.pk]),
            'stock': product.stock,
            'track_batches': product.track_batches,
            'base_unit': product.base_unit,
            'units': unit_payloads(product, units),
            'receiving_unit': receiving.pk if receiving else None,
        })
    return payloads


MAX_PREFILL_ITEMS = 200


def _prefill_lines(raw):
    """Lines handed over by the restock list as 'pid:qty,pid:qty'. Anything that isn't
    an active product of this store with a quantity of 1 or more is dropped, and so
    is a repeat of a product already listed. Nothing is saved here."""
    wanted = []
    for item in raw.split(',')[:MAX_PREFILL_ITEMS]:
        pid, _, qty = item.partition(':')
        pid, qty = parse_pk(pid), parse_pk(qty)
        if pid and qty and pid not in {p for p, _ in wanted}:
            wanted.append((pid, qty))
    products = Product.objects.filter(is_active=True).in_bulk([pid for pid, _ in wanted])
    quantities = dict(wanted)
    # The quantity is in base units, so the line starts on the base unit.
    return [{**payload, 'quantity': quantities[payload['id']], 'unit': None}
            for payload in _product_payloads(products[pid] for pid, _ in wanted if pid in products)]


def _restock_lines(supplier_id):
    """Every item on this supplier's restock list, at its suggested quantity, in the
    unit it is ordered in."""
    from .restock import restock_groups
    rows = [row for group in restock_groups(supplier_id=supplier_id) for row in group['rows']
            if row['order_quantity'] > 0]   # already fully on order: nothing to add
    payloads = _product_payloads(row['product'] for row in rows)
    return [{**payload, 'quantity': row['order_quantity'],
             'unit': row['order_unit'].pk if row['order_unit'] else None}
            for payload, row in zip(payloads, rows)]


@feature_required('can_access_receiving')
@require_GET
def product_lookup(request):
    """`?barcode=` is an exact match; `?q=` searches name and barcode. Active products only.
    A unit's barcode (a case) finds its product, with scan_unit set to that unit's id so the
    screen starts the line on it. Unlike the sale screen's lookup this returns cost, so it
    sits behind Receiving."""
    barcode = request.GET.get('barcode', '').strip()
    query = request.GET.get('q', '').strip()
    products = Product.objects.filter(is_active=True)
    scan_unit = None
    if barcode:
        hits = list(products.filter(barcode=barcode)[:1])
        if not hits:
            unit = (ProductUnit.objects.filter(barcode=barcode, is_active=True, product__in=products)
                    .select_related('product').first())
            if unit:
                hits, scan_unit = [unit.product], unit.pk
        products = hits
    elif query:
        products = (products.filter(Q(name__icontains=query) | Q(barcode__icontains=query))
                    .order_by('name')[:PRODUCT_SEARCH_LIMIT])
    else:
        products = []
    payloads = _product_payloads(products)
    if scan_unit:
        payloads[0]['scan_unit'] = scan_unit
    return JsonResponse({'products': payloads})


def _can_quick_add(user):
    """Managers and admins with Products access can add a product from the New delivery modal."""
    return (user.is_staff or user.is_superuser) and getattr(getattr(user, 'profile', None), 'can_access_products', False)


QUICK_ADD_FIELDS = ('name', 'category', 'price', 'barcode', 'base_unit')


@feature_required('can_access_receiving')
@require_POST
def quick_add_product(request):
    """Add a product from the New delivery modal, through the Products form and its checks
    (duplicate barcode, price...). Only what receiving needs: cost and stock come from the
    delivery line when the delivery is saved, so it starts with no cost and no stock.
    Answers with the product as the delivery screen's lookup gives it."""
    if not _can_quick_add(request.user):
        return JsonResponse({'success': False, 'errors': {'__all__': [{'message': "You can't add products."}]}},
                            status=403)
    data = {k: request.POST.get(k, '') for k in QUICK_ADD_FIELDS}
    data.update(stock='0', cost='', reorder_level='', reorder_quantity='', expiring_soon_days='')
    if request.POST.get('track_batches'):
        data['track_batches'] = 'on'
    form = ProductForm(data)
    if not form.is_valid():
        return JsonResponse({'success': False, 'errors': form.errors.get_json_data()})
    product = _save_product(form)
    return JsonResponse({'success': True, 'product': _product_payloads([product])[0]})


@feature_required('can_access_receiving')
def new_delivery(request):
    if request.method != 'POST':
        # The form lives in a modal on the Deliveries page: open it there, prefilled.
        return _render_delivery_list(request, QueryDict(), _new_delivery_context(request, opened=True))

    action = request.POST.get('action') or 'order'
    if action not in ('order', 'receive'):
        return JsonResponse({'success': False, 'errors': {'__all__': ['Choose Save as ordered or Receive now.']}})
    receiving = action == 'receive'
    # Save as ordered ignores the received-on date, invoice / DR # and batch fields.
    form = (DeliveryForm if receiving else OrderForm)(request.POST)
    lines, errors = parse_lines(request.POST)
    batch_details = {}
    if lines and receiving:
        batch_details, batch_errors = parse_batch_details(request.POST, lines)
        errors.update(batch_errors)
    discounts = []
    if receiving:   # Save as ordered never reads the discount fields
        discounts, discount_errors = parse_discounts(request.POST)
        errors.update(discount_errors)
    if not form.is_valid():
        errors.update({field: list(msgs) for field, msgs in form.errors.items()})
    if errors:
        return JsonResponse({'success': False, 'errors': errors})

    data = form.cleaned_data
    try:
        if receiving:
            order = receive_delivery(
                supplier=data['supplier'], delivered_on=data['delivered_on'],
                receipt_number=data['receipt_number'].strip(), notes=data['notes'].strip(),
                lines=lines, user=request.user, batch_details=batch_details,
                discounts=discounts,
            )
        else:
            order = create_order(supplier=data['supplier'], lines=lines, notes=data['notes'].strip(),
                                 user=request.user)
    except ReceivingError as exc:
        return JsonResponse({'success': False, 'errors': exc.errors})
    return JsonResponse({'success': True,
                         'redirect': reverse('receiving:delivery_detail', args=[order.pk])})


def _order_lines(order):
    """An ordered PO's lines as the modal's initial lines: ordered quantity, unit and price.
    order_base is the base unit the line was ordered in, so a split since is refused on
    save; so is a line whose unit (case) was switched off since, rather than its quantity
    silently turning into base units."""
    lines = list(order.lines.select_related('product').order_by('pk'))
    payloads = _product_payloads(line.product for line in lines)
    result = []
    for payload, line in zip(payloads, lines):
        unit_gone = line.unit_id is not None and line.unit_id not in {u['id'] for u in payload['units']}
        result.append({**payload, 'quantity': line.ordered_quantity, 'unit': line.unit_id,
                       'unit_cost': _money(line.ordered_unit_cost),
                       'order_base': (f'{line.unit_name} (no longer used)' if unit_gone
                                      else line.base_unit_at_order or payload['base_unit'])})
    return result


@feature_required('can_access_receiving')
def edit_po(request, pk):
    """GET opens the PO modal on the list, prefilled from the PO; POST saves it (JSON)."""
    order = get_object_or_404(Delivery.objects.select_related('supplier'), pk=pk, status=Delivery.ORDERED)
    if request.method != 'POST':
        context = _new_delivery_context(request)
        context.update({
            'editing': order,
            'suppliers_for_new': Supplier.objects.filter(Q(is_active=True) | Q(pk=order.supplier_id)),
            'selected_supplier': order.supplier_id,
            'initial_lines': _order_lines(order),
            'initial_notes': order.notes,
            'open_new_delivery': True,
        })
        return _render_delivery_list(request, QueryDict(), context)

    form = OrderForm(request.POST, keep_supplier=order.supplier)
    lines, errors = parse_lines(request.POST)
    if not form.is_valid():
        errors.update({field: list(msgs) for field, msgs in form.errors.items()})
    if errors:
        return JsonResponse({'success': False, 'errors': errors})
    data = form.cleaned_data
    try:
        edit_order(order, supplier=data['supplier'], lines=lines, notes=data['notes'].strip(), user=request.user)
    except ReceivingError as exc:
        return JsonResponse({'success': False, 'errors': exc.errors})
    return JsonResponse({'success': True, 'redirect': reverse('receiving:delivery_detail', args=[order.pk])})


def _receive_rows(lines, data, errors):
    """One row per line for the receive page: the values to show (what was posted, else
    the ordered figures), whether they differ from what was ordered, and their errors."""
    rows = []
    for i, line in enumerate(lines):
        qty_key, cost_key = f'line-{line.pk}-quantity', f'line-{line.pk}-unit_cost'
        ordered_cost = _money(line.ordered_unit_cost)
        quantity = data.get(qty_key, str(line.ordered_quantity)) if data else str(line.ordered_quantity)
        cost = data.get(cost_key, ordered_cost) if data else ordered_cost
        qty_value, cost_value = parse_pk(quantity), _unit_cost(cost)
        rows.append({
            'i': i, 'line': line, 'quantity': quantity, 'unit_cost': cost,
            'qty_diff': qty_value != line.ordered_quantity,
            'cost_diff': cost_value is None or ordered_cost != _money(cost_value),
            'total': None if qty_value is None or cost_value is None else qty_value * cost_value,
            'qty_error': ' '.join(errors.get(qty_key, [])),
            'cost_error': ' '.join(errors.get(cost_key, [])),
            'expiry': data.get(f'lines-{i}-expiry', '') if data else '',
            'batch_number': data.get(f'lines-{i}-batch_number', '') if data else '',
            'expiry_error': ' '.join(errors.get(f'lines-{i}-expiry', [])),
            'batch_error': ' '.join(errors.get(f'lines-{i}-batch_number', [])),
        })
    return rows


def _posted_discount_rows(data, errors):
    """The discount editor's rows as posted, with their errors, to show the page again."""
    rows = []
    for i in range(MAX_DISCOUNT_LINES):
        kind, value = data.get(f'discount-{i}-kind', ''), data.get(f'discount-{i}-value', '')
        if kind or value.strip():
            rows.append({'kind': kind, 'value': value, 'error': ' '.join(errors.get(f'discount-{i}-value', []))})
    return rows


@feature_required('can_access_receiving')
def receive_po(request, pk):
    """Confirm what arrived on an ordered PO: received quantities and actual prices."""
    order = get_object_or_404(Delivery.objects.select_related('supplier', 'ordered_by'), pk=pk)
    if order.status != Delivery.ORDERED:
        messages.info(request, f'{order.po_label} is {order.get_status_display().lower()}; '
                               'only an ordered purchase order can be received.')
        return redirect('receiving:delivery_detail', pk=order.pk)
    lines = list(order.lines.select_related('product').order_by('pk'))
    owed_lines = list(open_replacement_lines(order.supplier))
    errors = {}
    if request.method == 'POST':
        form = ReceiveForm(request.POST)
        received, errors = parse_received_lines(request.POST, order)
        # parse_batch_details reads lines-<i>-expiry/batch_number by the line's position.
        batch_details, batch_errors = parse_batch_details(
            request.POST, [(line.product, None, None, None) for line in lines])
        errors.update(batch_errors)
        discounts, discount_errors = parse_discounts(request.POST)
        errors.update(discount_errors)
        owed_entries, owed_errors = parse_replacements(request.POST, owed_lines, 'owed')
        errors.update(owed_errors)
        if not form.is_valid():
            errors.update({field: list(msgs) for field, msgs in form.errors.items()})
        if not errors:
            data = form.cleaned_data
            # A zero entry for a line someone else just closed would trip the service's check.
            replacements = {pk: entry for pk, entry in owed_entries.items() if entry[0] > 0}
            try:
                receive_order(order, received=received, delivered_on=data['delivered_on'],
                              receipt_number=data['receipt_number'].strip(), notes=data['notes'].strip(),
                              user=request.user, batch_details=batch_details, discounts=discounts,
                              replacements=replacements)
            except ReceivingError as exc:
                errors = exc.errors
            else:
                messages.success(request, f'{order.po_label} received. Its items were added to stock.')
                return redirect('receiving:delivery_detail', pk=order.pk)
    else:
        form = ReceiveForm(initial={'delivered_on': timezone.localdate(), 'notes': order.notes})
    rows = _receive_rows(lines, request.POST if request.method == 'POST' else None, errors)
    known = {f'line-{line.pk}-{f}' for line in lines for f in ('quantity', 'unit_cost')}
    known |= {f'lines-{i}-{f}' for i in range(len(lines)) for f in ('expiry', 'batch_number')}
    known |= {f'discount-{i}-value' for i in range(MAX_DISCOUNT_LINES)} | {'discounts'}
    posted = request.POST if request.method == 'POST' else {}
    for line in owed_lines:
        base = f'owed-{line.pk}'
        known |= {f'{base}-{f}' for f in ('quantity', 'expiry', 'batch_number')}
        line.posted_quantity = posted.get(f'{base}-quantity', '0')
        line.posted_expiry = posted.get(f'{base}-expiry', '')
        line.posted_batch_number = posted.get(f'{base}-batch_number', '')
        line.error = ' '.join(errors.get(f'{base}-quantity', []) + errors.get(f'{base}-expiry', [])
                              + errors.get(f'{base}-batch_number', []))
    return render(request, 'receiving/receive_order.html', {
        'owed_lines': owed_lines,
        'discount_rows': _posted_discount_rows(request.POST, errors) if request.method == 'POST' else [],
        'max_discount_lines': MAX_DISCOUNT_LINES,
        'discount_error': ' '.join(errors.get('discounts', [])),
        'order': order,
        'form': form,
        'rows': rows,
        'errors': errors,
        'general_errors': [m for key, msgs in errors.items() if key not in known
                           and key not in ('delivered_on', 'receipt_number', 'notes') for m in msgs],
        'total': sum((row['total'] for row in rows if row['total'] is not None), Decimal('0.00')),
    })


@manager_or_admin_required
@require_POST
def cancel_po(request, pk):
    order = get_object_or_404(Delivery, pk=pk)
    try:
        cancel_order(order, reason=request.POST.get('reason', ''), user=request.user)
    except ReceivingError as exc:
        messages.error(request, ' '.join(m for msgs in exc.errors.values() for m in msgs))
    else:
        messages.success(request, f'{order.po_label} cancelled.')
    return redirect('receiving:delivery_detail', pk=order.pk)


@manager_or_admin_required
def correct_po(request, pk):
    """Correct a received PO's actual prices and invoice discounts, with a reason."""
    order = get_object_or_404(Delivery.objects.select_related('supplier'), pk=pk)
    if order.status != Delivery.RECEIVED:
        messages.info(request, f'{order.po_label} is {order.get_status_display().lower()}; '
                               'only a received purchase order can be corrected.')
        return redirect('receiving:delivery_detail', pk=order.pk)
    lines = list(order.lines.filter(quantity__gt=0).select_related('product').order_by('pk'))
    errors, posted = {}, request.POST if request.method == 'POST' else None
    if posted is not None:
        prices, errors = parse_prices(posted, lines)
        discounts, discount_errors = parse_discounts(posted)
        errors.update(discount_errors)
        if not posted.get('reason', '').strip():
            errors['reason'] = ['Give a reason.']
        if not errors:
            try:
                correct_order(order, prices=prices, discounts=discounts,
                              reason=posted.get('reason', ''), user=request.user,
                              seen_event=parse_pk(posted.get('seen_event', '')))
            except ReceivingError as exc:
                errors = exc.errors
            else:
                messages.success(request, f'{order.po_label} corrected.')
                return redirect('receiving:delivery_detail', pk=order.pk)
    rows = []
    for line in lines:
        key = f'line-{line.pk}-unit_cost'
        cost = posted.get(key, '') if posted is not None else _money(line.unit_cost)
        value = _unit_cost(cost)
        rows.append({'line': line, 'unit_cost': cost, 'error': ' '.join(errors.get(key, [])),
                     'total': None if value is None else line.quantity * value})
    known = {f'line-{line.pk}-unit_cost' for line in lines} | {'reason', 'discounts'}
    known |= {f'discount-{i}-value' for i in range(MAX_DISCOUNT_LINES)}
    latest = order.events.order_by('-pk').values_list('pk', flat=True).first()
    return render(request, 'receiving/correct_order.html', {
        'order': order,
        # The newest event when the page was opened; kept across a failed post so a retry still checks it.
        'seen_event': (posted.get('seen_event', '') if posted is not None else latest) or '',
        'rows': rows,
        'discount_rows': (_posted_discount_rows(posted, errors) if posted is not None else
                          [{'kind': d.kind, 'value': f'{d.value:.2f}', 'error': ''} for d in order.discounts.all()]),
        'max_discount_lines': MAX_DISCOUNT_LINES,
        'discount_error': ' '.join(errors.get('discounts', [])),
        'reason': posted.get('reason', '') if posted is not None else '',
        'reason_error': ' '.join(errors.get('reason', [])),
        'general_errors': [m for key, msgs in errors.items() if key not in known for m in msgs],
        'total': sum((row['total'] for row in rows if row['total'] is not None), Decimal('0.00')),
    })


def _parse_date(raw):
    try:
        return datetime.strptime(raw, '%Y-%m-%d').date() if raw else None
    except ValueError:
        return None




def _new_delivery_context(request, opened=False):
    """What the New delivery modal needs. Opened from a link, the link's supplier and
    items (or the supplier's restock list) prefill it."""
    suppliers = Supplier.objects.filter(is_active=True)
    supplier_id = parse_pk(request.GET.get('supplier', '')) if opened else None
    return {
        'suppliers_for_new': suppliers,
        'selected_supplier': supplier_id if supplier_id and suppliers.filter(pk=supplier_id).exists() else None,
        'initial_lines': ((_restock_lines(supplier_id) if request.GET.get('restock') == '1' and supplier_id
                           else _prefill_lines(request.GET.get('items', ''))) if opened else []),
        'is_manager': request.user.is_staff or request.user.is_superuser,
        'can_quick_add': _can_quick_add(request.user),
        'categories': Category.objects.all() if _can_quick_add(request.user) else [],
        'open_new_delivery': opened,
        'editing': None,   # the ordered PO being edited (edit_po), else a new one
        'initial_notes': '',
        'discount_rows': [],   # a fresh modal starts with one blank less line
        'max_discount_lines': MAX_DISCOUNT_LINES,
    }


@feature_required('can_access_receiving')
def delivery_list(request):
    return _render_delivery_list(request, request.GET, _new_delivery_context(request))


def _render_delivery_list(request, params, extra):
    filters = {
        'supplier': parse_pk(params.get('supplier', '')),
        'product': parse_pk(params.get('product', '')),
        'date_from': _parse_date(params.get('date_from', '')),
        'date_to': _parse_date(params.get('date_to', '')),
        'status': params.get('status', '') if params.get('status', '') in dict(Delivery.STATUS_CHOICES) else '',
    }
    deliveries = Delivery.objects.select_related('supplier')
    if filters['status']:
        deliveries = deliveries.filter(status=filters['status'])
    if filters['supplier']:
        deliveries = deliveries.filter(supplier_id=filters['supplier'])
    if filters['product']:
        # A subquery, so the totals below still count every line of the delivery.
        deliveries = deliveries.filter(pk__in=DeliveryLine.objects.filter(product_id=filters['product'])
                                       .values('delivery_id'))
    # A received PO is dated by when it was received; one not received yet by when it was ordered.
    if filters['date_from']:
        deliveries = deliveries.filter(Q(delivered_on__gte=filters['date_from'])
                                       | Q(delivered_on__isnull=True, ordered_at__date__gte=filters['date_from']))
    if filters['date_to']:
        deliveries = deliveries.filter(Q(delivered_on__lte=filters['date_to'])
                                       | Q(delivered_on__isnull=True, ordered_at__date__lte=filters['date_to']))
    money = DecimalField(max_digits=14, decimal_places=2)
    # Both figures per row; the template shows ordered ones for ordered/cancelled POs and
    # received ones for received/voided POs.
    deliveries = deliveries.annotate(
        ordered_units=Sum('lines__ordered_quantity'),
        ordered_total=Sum(F('lines__ordered_quantity') * F('lines__ordered_unit_cost'), output_field=money),
        received_units=Sum('lines__quantity'),
        received_total=Sum(F('lines__quantity') * F('lines__unit_cost'), output_field=money),
    ).annotate(
        received_net=ExpressionWrapper(F('received_total') - F('discount_total'), output_field=money),
    ).order_by(*Delivery._meta.ordering)   # Meta ordering is dropped once a query aggregates

    page_obj = Paginator(deliveries, 25).get_page(params.get('page'))
    query = params.copy()
    query.pop('page', None)
    return render(request, 'receiving/delivery_list.html', {
        'deliveries': page_obj.object_list,
        'page_obj': page_obj,
        'page_query': query.urlencode(),
        'filters': filters,
        'raw': params,
        'suppliers': Supplier.objects.all(),
        'statuses': Delivery.STATUS_CHOICES,
        'filter_product': Product.objects.filter(pk=filters['product']).first() if filters['product'] else None,
        **extra,
    })


@feature_required('can_access_receiving')
def delivery_detail(request, pk):
    delivery = get_object_or_404(Delivery.objects.select_related(
        'supplier', 'recorded_by', 'voided_by', 'ordered_by', 'received_by', 'cancelled_by'), pk=pk)
    lines = list(delivery.lines.select_related('product', 'batch'))
    for line in lines:
        line.ordered_total = (None if line.ordered_unit_cost is None
                              else line.ordered_quantity * line.ordered_unit_cost)
    is_manager = request.user.is_staff or request.user.is_superuser
    received = delivery.status in (Delivery.RECEIVED, Delivery.VOIDED)
    subtotal = sum((line.line_total for line in lines), Decimal('0.00'))
    returns = list(delivery.returns.prefetch_related('lines'))
    for ret in returns:
        ret.value_total = sum((l.value for l in ret.lines.all()), Decimal('0.00'))
    counted = [r for r in returns if r.status in (SupplierReturn.DEDUCTING, SupplierReturn.DEDUCTED)]
    show_pay = received and delivery.status == Delivery.RECEIVED and any(
        r.method == SupplierReturn.DEDUCT and r.status != SupplierReturn.CANCELLED for r in returns)
    can_return = False
    if delivery.status == Delivery.RECEIVED:
        sent_back = dict(ReturnLine.objects.filter(delivery_line__delivery=delivery)
                         .exclude(supplier_return__status=SupplierReturn.CANCELLED).order_by()
                         .values_list('delivery_line').annotate(t=Sum('quantity')))
        can_return = any(line.quantity * line.unit_factor - sent_back.get(line.pk, 0) > 0 for line in lines)
    return render(request, 'receiving/delivery_detail.html', {
        'returns': returns,
        'counted_returns': counted,
        'amount_to_pay': amount_to_pay(delivery) if show_pay else None,
        'can_return': can_return,
        'delivery': delivery,
        'lines': lines,
        'received': received,
        # One condition for the "After discount" column and the discount footer: a PO received
        # at ₱0 with a % step stores ₱0 discount rows but has nothing to show.
        'has_discount': received and delivery.discount_total > 0,
        'subtotal': subtotal,
        'discounts': list(delivery.discounts.all()),
        'total': subtotal - delivery.discount_total,
        'ordered_total': sum((line.ordered_total for line in lines if line.ordered_total is not None),
                             Decimal('0.00')),
        # Compared as shown (2 dp): 10.4167 -> 10.42 is no visible rise.
        'cost_increases': [line for line in lines if received and line.quantity and line.previous_cost is not None
                           and _cents(line.cost_per_base) > _cents(line.previous_cost)],
        'is_ordered': delivery.status == Delivery.ORDERED,
        'can_cancel': is_manager and delivery.status == Delivery.ORDERED,
        'can_void': is_manager and delivery.status == Delivery.RECEIVED,
        'can_correct': is_manager and delivery.status == Delivery.RECEIVED,
        'can_edit_products': getattr(getattr(request.user, 'profile', None), 'can_access_products', False),
        'events': list(delivery.events.select_related('user', 'supplier_return')),
    })


@manager_or_admin_required
@require_POST
def void(request, pk):
    delivery = get_object_or_404(Delivery, pk=pk)
    try:
        void_delivery(delivery, user=request.user, reason=request.POST.get('reason', ''))
    except VoidBlocked as exc:
        messages.error(request, ' '.join(exc.messages + ['Fix the stock by hand instead.']))
    except ReceivingError as exc:
        messages.error(request, ' '.join(m for msgs in exc.errors.values() for m in msgs))
    else:
        messages.success(request, 'Purchase order voided. Its items were taken back off stock.')
    return redirect('receiving:delivery_detail', pk=delivery.pk)

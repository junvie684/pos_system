"""Returns to supplier: the new-return form, the return page, the Returns list."""
from decimal import Decimal

from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.decorators import feature_required, manager_or_admin_required
from .forms import parse_date, parse_replacements, parse_return_lines
from .models import Delivery, Replacement, SupplierReturn, amount_to_pay, returnable, shows_amount_to_pay
from .returns import cancel_return, create_return, mark_deducted, record_replacement
from .services import ReceivingError


def _flat(exc):
    return ' '.join(m for msgs in exc.errors.values() for m in msgs)


def _is_manager(user):
    return user.is_staff or user.is_superuser


@feature_required('can_access_receiving')
def new_return(request, pk):
    order = get_object_or_404(Delivery.objects.select_related('supplier'), pk=pk)
    if order.status != Delivery.RECEIVED or order.voided_at is not None:
        messages.error(request, f'{order.po_label} is {order.get_status_display().lower()}; '
                                'only a received purchase order can have returns.')
        return redirect('receiving:delivery_detail', pk=order.pk)

    rows = []
    po_lines = list(order.lines.filter(quantity__gt=0).select_related('product').order_by('pk'))
    for line in po_lines:
        can = returnable(line)
        if can > 0:
            rows.append({'line': line, 'can': can, 'returned': line.base_quantity - can,
                         'value': '', 'error': ''})
    posted = request.POST if request.method == 'POST' else None
    errors = {}
    if posted is not None:
        # Every PO line, not only those still returnable: a line returned in full since the
        # form opened gets create_return's "Only 0 ..." error instead of being dropped.
        quantities, errors = parse_return_lines(posted, po_lines)
        if not errors:
            try:
                ret = create_return(order, method=posted.get('method', ''), reason=posted.get('reason', ''),
                                    note=posted.get('note', ''), quantities=quantities, user=request.user)
            except ReceivingError as exc:
                errors = exc.errors
            else:
                messages.success(request, f'Return {ret.label} recorded. Its items were taken off stock.')
                return redirect('receiving:return_detail', pk=ret.pk)
        for row in rows:
            key = f'line-{row["line"].pk}-quantity'
            row['value'] = posted.get(key, '')
            row['error'] = ' '.join(errors.get(key, []))
    shown = {f'line-{r["line"].pk}-quantity' for r in rows}
    return render(request, 'receiving/return_form.html', {
        'order': order,
        'rows': rows,
        'method': (posted.get('method') if posted else '') or SupplierReturn.DEDUCT,
        'reason': posted.get('reason', '') if posted else '',
        'note': posted.get('note', '') if posted else '',
        'reasons': SupplierReturn.REASON_CHOICES,
        'errors': errors,
        'field_errors': {k: ' '.join(v) for k, v in errors.items() if k in ('reason', 'note', 'method')},
        'general_errors': [m for k, msgs in errors.items()
                           if k not in shown and k not in ('reason', 'note', 'method') for m in msgs],
    })


@feature_required('can_access_receiving')
def return_detail(request, pk):
    ret = get_object_or_404(SupplierReturn.objects.select_related(
        'order', 'order__supplier', 'created_by', 'deducted_by', 'cancelled_by'), pk=pk)
    lines = list(ret.lines.select_related('product'))
    replacements = list(Replacement.objects.filter(return_line__supplier_return=ret)
                        .select_related('came_with', 'batch', 'return_line__product').order_by('received_on', 'pk'))
    is_manager = _is_manager(request.user)
    return render(request, 'receiving/return_detail.html', {
        'ret': ret,
        'order': ret.order,
        'lines': lines,
        'total': sum((l.value for l in lines), Decimal('0.00')),
        'replacements': replacements,
        'events': list(ret.events.select_related('user')),
        'is_replacement': ret.method == SupplierReturn.REPLACEMENT,
        'can_replace': ret.status == SupplierReturn.FOR_REPLACEMENT,
        'owed_lines': [l for l in lines if l.remaining > 0],
        'can_deduct': is_manager and ret.status == SupplierReturn.DEDUCTING,
        'can_cancel': is_manager and ret.status in SupplierReturn.OPEN,
        'amount_to_pay': amount_to_pay(ret.order) if shows_amount_to_pay(ret.order) else None,
        'today': timezone.localdate(),
    })


@manager_or_admin_required
@require_POST
def deducted(request, pk):
    ret = get_object_or_404(SupplierReturn, pk=pk)
    day = parse_date(request.POST.get('deducted_on', ''))
    try:
        if day is None:
            raise ReceivingError({'deducted_on': ['Enter a valid date.']})
        mark_deducted(ret, deducted_on=day, reference=request.POST.get('reference', ''), user=request.user)
    except ReceivingError as exc:
        messages.error(request, _flat(exc))
    else:
        messages.success(request, f'{ret.label} marked deducted.')
    return redirect('receiving:return_detail', pk=ret.pk)


@feature_required('can_access_receiving')
@require_POST
def replacement(request, pk):
    ret = get_object_or_404(SupplierReturn, pk=pk)
    lines = list(ret.lines.select_related('product'))
    entries, errors = parse_replacements(request.POST, lines, 'rline')
    day = parse_date(request.POST.get('received_on', ''))
    if day is None:
        errors['received_on'] = ['Enter a valid date.']
    try:
        if errors:
            raise ReceivingError(errors)
        record_replacement(ret, entries=entries, received_on=day, user=request.user)
    except ReceivingError as exc:
        messages.error(request, _flat(exc))
    else:
        messages.success(request, f'Replacement recorded for {ret.label}.')
    return redirect('receiving:return_detail', pk=ret.pk)


@manager_or_admin_required
@require_POST
def cancel(request, pk):
    ret = get_object_or_404(SupplierReturn, pk=pk)
    try:
        cancel_return(ret, reason=request.POST.get('reason', ''), user=request.user)
    except ReceivingError as exc:
        messages.error(request, _flat(exc))
    else:
        messages.success(request, f'{ret.label} cancelled. Its unreplaced items went back on stock.')
    return redirect('receiving:return_detail', pk=ret.pk)


@feature_required('can_access_receiving')
def return_list(request):
    status = request.GET.get('status', '')
    valid = dict(SupplierReturn.STATUS_CHOICES)
    returns = SupplierReturn.objects.select_related('order', 'order__supplier')
    if status == 'open':
        returns = returns.filter(status__in=SupplierReturn.OPEN)
    elif status in valid:
        returns = returns.filter(status=status)
    else:
        status = 'all'
    returns = returns.annotate(total_value=Sum('lines__value')).order_by('-created_at', '-pk')
    page_obj = Paginator(returns, 25).get_page(request.GET.get('page'))
    query = request.GET.copy()
    query.pop('page', None)
    return render(request, 'receiving/return_list.html', {
        'returns': page_obj.object_list,
        'page_obj': page_obj,
        'page_query': query.urlencode(),
        'status': status,
        'statuses': [('all', 'All'), ('open', 'Open')] + list(SupplierReturn.STATUS_CHOICES),
    })

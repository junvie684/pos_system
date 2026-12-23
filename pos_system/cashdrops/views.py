from datetime import date, datetime, timedelta
from urllib.parse import urlencode

from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.decorators import feature_required
from cashdrops.forms import DropForm, VoidForm
from cashdrops.models import CashDrop
from cashdrops.services import drops_on, drops_total, record_drop, void_drop
from sales.pins import ApprovalError, verify_approval
from tenants.middleware import get_current_tenant_id
from tenants.models import Tenant
from tenants.store_users import store_profiles


def _is_manager(user):
    return user.is_staff or user.is_superuser


def _selected_day(raw):
    """The ?day= asked for; today when it is missing, unreadable or out of range."""
    today = timezone.localdate()
    try:
        day = datetime.strptime(raw, '%Y-%m-%d').date()
    except ValueError:
        return today
    return day if date(2000, 1, 1) <= day <= today else today


def _render_page(request, tenant, form):
    day = _selected_day(request.GET.get('day', ''))
    is_manager = _is_manager(request.user)

    # A cashier only ever sees their own drops; ?cashier= is for managers.
    cashier, selected_cashier, cashiers = request.user, '', []
    if is_manager:
        cashiers = [p.user for p in store_profiles(tenant)]
        wanted = request.GET.get('cashier', '')
        cashier = next((u for u in cashiers if str(u.pk) == wanted), None)
        selected_cashier = str(cashier.pk) if cashier else ''

    def query(d):
        params = {'day': d.isoformat()}
        if selected_cashier:
            params['cashier'] = selected_cashier
        return urlencode(params)

    drops = list(drops_on(day, cashier))
    saved = request.GET.get('saved', '')
    return render(request, 'cashdrops/cash_drops.html', {
        'drops': drops,
        'day_total': drops_total(day, cashier),
        'selected_date': day.isoformat(),
        'date_label': day.strftime('%B %d, %Y'),
        'prev_day_query': query(day - timedelta(days=1)),
        'next_day_query': query(day + timedelta(days=1)),
        'is_today': day == timezone.localdate(),
        'today': timezone.localdate().isoformat(),
        'is_manager': is_manager,
        'cashiers': cashiers,
        'selected_cashier': selected_cashier,
        'form': form,
        'no_approvers': not form.fields['collected_by'].queryset.exists(),
        'new_drop_id': next((d.pk for d in drops if str(d.pk) == saved), None),
    })


def _store():
    return Tenant.objects.get(pk=get_current_tenant_id())


@feature_required('can_access_shift_report')
def cash_drop_list(request):
    tenant = _store()
    return _render_page(request, tenant, DropForm(tenant=tenant, user=request.user))


@feature_required('can_access_shift_report')
@require_POST
def cash_drop_add(request):
    tenant = _store()
    form = DropForm(request.POST, tenant=tenant, user=request.user)
    if form.is_valid():
        data = form.cleaned_data
        try:
            # Outside any transaction, so a wrong-PIN try stays on record.
            # The lock is charged to whoever is at the screen, not the Cashier picked,
            # or a manager could switch cashiers to get fresh tries.
            verify_approval(cashier=request.user, manager_id=data['collected_by'].pk,
                            pin=data['pin'], tenant_id=tenant.id, purpose='cash_drop')
        except ApprovalError as e:
            form.add_error(None, str(e))
        else:
            drop = record_drop(
                tenant_id=tenant.id, cashier=data['cashier'], counter_no=data['counter_no'],
                amount=data['amount'], collected_by=data['collected_by'], recorded_by=request.user)
            messages.success(request, f'Cash drop of ₱{drop.amount:,.2f} saved')
            return redirect(f"{reverse('cashdrops:list')}?saved={drop.pk}")
    return _render_page(request, tenant, form)


@feature_required('can_access_shift_report')
@require_POST
def cash_drop_void(request, pk):
    # The store-scoped manager makes another store's drop a 404; void_drop does not check.
    drop = get_object_or_404(CashDrop.objects, pk=pk)
    form = VoidForm(request.POST)
    if not _is_manager(request.user):
        messages.error(request, 'Only a manager can void a drop.')
    elif not form.is_valid():
        messages.error(request, form.errors['reason'][0])
    else:
        try:
            void_drop(drop, by=request.user, reason=form.cleaned_data['reason'])
        except ValueError as e:
            messages.error(request, str(e))
        else:
            messages.success(request, f'Cash drop of ₱{drop.amount:,.2f} voided')
    day = timezone.localtime(drop.created_at).date()
    return redirect(f"{reverse('cashdrops:list')}?day={day.isoformat()}")


@feature_required('can_access_shift_report')
def cash_drop_slip(request, pk):
    drops = CashDrop.objects.all()
    if not _is_manager(request.user):
        drops = drops.filter(cashier=request.user)
    return render(request, 'cashdrops/slip.html', {
        'drop': get_object_or_404(drops, pk=pk),
        'store_name': _store().name,
    })

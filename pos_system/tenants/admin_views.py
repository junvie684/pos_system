from django.contrib.auth import login, logout
from django.contrib.auth.models import User
from accounts.throttle import ThrottledAuthenticationForm
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
import datetime
from decimal import Decimal, InvalidOperation
import logging

from django.db import DatabaseError, transaction
from django.db.models import Count, IntegerField, OuterRef, Subquery
from django.db.models.functions import Coalesce
from django.shortcuts import render, redirect, get_object_or_404
from django.utils import dateformat, timezone
from django.utils.text import slugify
from django.contrib import messages
from django.http import Http404, JsonResponse
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from .decorators import is_platform_admin, platform_admin_required, platform_permission_required
from . import store_users
from .models import (
    ARCHIVE_EVERY_MAX_DAYS, ARCHIVE_EVERY_MIN_DAYS, ARCHIVE_KEEP_MAX_DAYS, ARCHIVE_KEEP_MIN_DAYS, RETENTION_MAX_DAYS, RETENTION_MIN_DAYS, TAX_TYPES, TAX_VAT, Tenant,
)
from archive.services import archive_store, purge_archive, retention_status

logger = logging.getLogger(__name__)
from accounts.models import UserProfile
from sales.models import Sale
from expenses.models import Expense, ExpenseCategory
from cashdrops.models import CashDrop
from customers.models import PointsEntry
from sales.payments import SWITCHABLE, disabled_from_ticked
from products.models import Product
from receiving.models import Delivery, Supplier, SupplierReturn
from stock.models import StockAdjustment, StockCount


# ─── Helper: build profile permissions from User flags ───────
def _permissions_from_user(user, is_owner=False):
    """
    Single source of truth for deriving profile permission flags from
    Django's built-in is_staff / is_superuser flags.
    Pass is_owner=True when creating the first admin user for a store —
    that user always gets user_management access regardless of is_superuser.
    Mirrors the same helper in views.py.
    """
    return {
        'can_access_dashboard'      : user.is_staff or user.is_superuser,
        'can_access_products'       : user.is_staff or user.is_superuser,
        'can_access_categories'     : user.is_staff or user.is_superuser,
        'can_access_reports'        : user.is_staff or user.is_superuser,
        'can_access_user_management': user.is_superuser or is_owner,
        'can_access_pending_sales'  : user.is_staff or user.is_superuser,
        'can_access_shift_report'   : user.is_staff or user.is_superuser,
        'can_access_receiving'      : user.is_staff or user.is_superuser,
        'can_access_stock'          : user.is_staff or user.is_superuser,
    }


# ═══════════════════════════════════════════════════════════════
# DASHBOARD
# ═══════════════════════════════════════════════════════════════

@platform_permission_required('tenants.view_tenant')
def dashboard(request):
    """Every store with its head counts and last sale, in one query."""
    def per_store(model, **filters):
        rows = (model.all_objects.filter(tenant_id=OuterRef('id'), **filters)
                .order_by().values('tenant_id'))
        return Subquery(rows.annotate(n=Count('pk')).values('n'), output_field=IntegerField())

    last_sale = (Sale.all_objects.filter(tenant_id=OuterRef('id'), status__in=['completed', 'refunded'])
                 .order_by('-created_at').values('created_at')[:1])
    tenants = list(
        Tenant.objects.order_by('name').annotate(
            user_count=Coalesce(per_store(UserProfile), 0),
            sale_count=Coalesce(per_store(Sale, status__in=['completed', 'refunded']), 0),
            product_count=Coalesce(per_store(Product), 0),
            last_sale_at=Subquery(last_sale),
        )
    )
    active = sum(1 for t in tenants if t.is_active)
    return render(request, 'platform_admin/dashboard.html', {
        'stores'         : tenants,
        'total_stores'   : len(tenants),
        'active_stores'  : active,
        'inactive_stores': len(tenants) - active,
    })


def _unique_slug(name):
    """A slug from the store name, suffixed -2, -3... until unused."""
    base = slugify(name)[:45] or 'store'
    slug, n = base, 2
    while Tenant.objects.filter(slug=slug).exists():
        slug, n = f'{base}-{n}', n + 1
    return slug


# ═══════════════════════════════════════════════════════════════
# CREATE STORE
# ═══════════════════════════════════════════════════════════════

@platform_permission_required('tenants.add_tenant')
def create_store(request):
    if request.method == 'POST':
        name           = request.POST.get('name', '').strip()
        slug           = slugify(request.POST.get('slug', '').strip())
        address        = request.POST.get('address', '').strip()
        phone          = request.POST.get('phone', '').strip()
        tin            = request.POST.get('tin', '').strip()
        owner_email    = request.POST.get('owner_email', '').strip()
        owner_password = request.POST.get('owner_password', '').strip()

        errors = {}
        if not name:
            errors['name'] = 'Store name is required.'
        if not owner_email:
            errors['owner_email'] = 'Owner email is required.'
        if not owner_password:
            errors['owner_password'] = 'Owner password is required.'
        else:
            # Validate password strength — mirrors add_store_user
            try:
                validate_password(owner_password)
            except ValidationError as e:
                errors['owner_password'] = ' '.join(e.messages)
        if slug and Tenant.objects.filter(slug=slug).exists():
            errors['slug'] = 'Slug already exists.'

        if errors:
            if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                return JsonResponse({'success': False, 'errors': errors})
            for field, msg in errors.items():
                messages.error(request, msg)
            return redirect('platform_admin:dashboard')

        with transaction.atomic():
            tenant = Tenant.objects.create(
                name=name,
                slug=slug or _unique_slug(name),
                owner=owner_email,
                address=address,
                phone=phone,
                tin=tin,
                is_active=True,
            )

            # Derive a unique username from the email prefix
            base_username = owner_email.split('@')[0]
            username = base_username
            counter = 1
            while User.objects.filter(username=username).exists():
                username = f"{base_username}{counter}"
                counter += 1

            owner = User.objects.create_user(
                username=username,
                email=owner_email,
                password=owner_password,
                is_staff=True,
            )

            UserProfile.all_objects.create(
                user=owner,
                tenant_id=tenant.id,
                **_permissions_from_user(owner, is_owner=True),
            )

        messages.success(request, f'Store "{name}" created successfully.')
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': True})
        return redirect('platform_admin:dashboard')

    return redirect('platform_admin:dashboard')


# ═══════════════════════════════════════════════════════════════
# STORE DETAIL
# ═══════════════════════════════════════════════════════════════

@platform_permission_required('tenants.view_tenant')
def store_detail(request, tenant_id):
    tenant   = get_object_or_404(Tenant, id=tenant_id)
    # Platform sessions have no store in context, so the scoped manager returns
    # nothing; filter explicitly by the store being viewed.
    urls = _platform_user_urls(tenant.id)
    profiles = list(store_users.store_profiles(tenant))
    for p in profiles:
        p.urls = urls(p.user)

    paid = Sale.all_objects.filter(tenant_id=tenant.id, status__in=['completed', 'refunded'])
    last_sale = paid.order_by('-created_at').values_list('created_at', flat=True).first()
    return render(request, 'platform_admin/store_detail.html', {
        'tenant'       : tenant,
        'profiles'     : profiles,
        'add_user_url' : reverse('platform_admin:add_store_user', args=[tenant.id]),
        'product_count': Product.all_objects.filter(tenant_id=tenant.id).count(),
        'sale_count'   : paid.count(),
        'last_sale_at' : last_sale,
        'retention'    : retention_status(tenant),
        'retention_min': RETENTION_MIN_DAYS,
        'retention_max': RETENTION_MAX_DAYS,
        'archive_every_min': ARCHIVE_EVERY_MIN_DAYS,
        'archive_every_max': ARCHIVE_EVERY_MAX_DAYS,
        'archive_keep_min': ARCHIVE_KEEP_MIN_DAYS,
        'archive_keep_max': ARCHIVE_KEEP_MAX_DAYS,
        'next_archive_run': _next_run_label(tenant),
        'archive_hours': [(h, _hour_label(h)) for h in range(24)],
        'payment_options': [{'code': code, 'label': label, 'on': code not in tenant.disabled_payment_methods}
                            for code, label in SWITCHABLE],
    })


# ═══════════════════════════════════════════════════════════════
# EDIT STORE
# ═══════════════════════════════════════════════════════════════

@platform_permission_required('tenants.change_tenant')
def edit_store(request, tenant_id):
    tenant = get_object_or_404(Tenant, id=tenant_id)
    if request.method == 'POST':
        name    = request.POST.get('name', '').strip()
        slug    = request.POST.get('slug', '').strip()
        address = request.POST.get('address', '').strip()
        phone   = request.POST.get('phone', '').strip()
        tin     = request.POST.get('tin', '').strip()
        owner   = request.POST.get('owner', '').strip()

        errors = {}
        if not name:
            errors['name'] = 'Name is required.'
        if slug and Tenant.objects.filter(slug=slug).exclude(pk=tenant.pk).exists():
            errors['slug'] = 'Slug already exists.'

        if errors:
            if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                return JsonResponse({'success': False, 'errors': errors})
            for field, msg in errors.items():
                messages.error(request, msg)
            return _store_tab(tenant_id, 'details')

        tenant.name    = name
        tenant.slug    = slug or tenant.slug
        tenant.address = address
        tenant.phone   = phone
        tenant.tin     = tin
        tenant.owner   = owner
        tenant.save()

        messages.success(request, 'Store updated.')
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': True})
    return _store_tab(tenant_id, 'details')


def _store_tab(tenant_id, tab):
    """Back to the store page, on the tab the change was made from (#users, #settings, #data, #details)."""
    return redirect(reverse('platform_admin:store_detail', kwargs={'tenant_id': tenant_id}) + '#' + tab)


# ═══════════════════════════════════════════════════════════════
# TOGGLE STORE
# ═══════════════════════════════════════════════════════════════

@platform_permission_required('tenants.change_tenant')
def toggle_store(request, tenant_id):
    tenant = get_object_or_404(Tenant, id=tenant_id)
    if request.method == 'POST':
        tenant.is_active = not tenant.is_active
        tenant.save()
        status = 'activated' if tenant.is_active else 'deactivated'
        messages.success(request, f'Store "{tenant.name}" {status}.')
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': True, 'is_active': tenant.is_active})
    return _store_tab(tenant_id, 'details')


# ═══════════════════════════════════════════════════════════════
# DATA RETENTION
# ═══════════════════════════════════════════════════════════════

@platform_permission_required('tenants.change_tenant')
@require_POST
def update_retention(request, tenant_id):
    tenant = get_object_or_404(Tenant, id=tenant_id)
    try:
        days = int(request.POST.get('retention_days', ''))
    except ValueError:
        days = None
    if days is None or not RETENTION_MIN_DAYS <= days <= RETENTION_MAX_DAYS:
        return JsonResponse({'success': False, 'errors': {
            'retention_days': f'Enter a number of days from {RETENTION_MIN_DAYS} to {RETENTION_MAX_DAYS}.'}})
    try:
        every = int(request.POST.get('archive_every_days', tenant.archive_every_days))
    except ValueError:
        every = None
    if every is None or not ARCHIVE_EVERY_MIN_DAYS <= every <= ARCHIVE_EVERY_MAX_DAYS:
        return JsonResponse({'success': False, 'errors': {
            'archive_every_days': f'Run automatic archiving every {ARCHIVE_EVERY_MIN_DAYS} to '
                                  f'{ARCHIVE_EVERY_MAX_DAYS} days.'}})
    try:
        hour = int(request.POST.get('archive_hour', tenant.archive_hour))
    except ValueError:
        hour = None
    if hour is None or not 0 <= hour <= 23:
        return JsonResponse({'success': False, 'errors': {'archive_hour': 'Choose an hour of the day.'}})
    # Deleting old archived sales: the days only have to be valid while it's on.
    purge = request.POST.get('purge_archive') in ('1', 'true', 'on')
    try:
        keep = int(request.POST.get('archive_keep_days', tenant.archive_keep_days))
    except ValueError:
        keep = None
    if purge:
        if keep is None or not ARCHIVE_KEEP_MIN_DAYS <= keep <= ARCHIVE_KEEP_MAX_DAYS:
            return JsonResponse({'success': False, 'errors': {'archive_keep_days': (
                f'Keep archived sales for {ARCHIVE_KEEP_MIN_DAYS:,} days (5 years) to '
                f'{ARCHIVE_KEEP_MAX_DAYS:,} days.')}})
        if keep <= days:
            return JsonResponse({'success': False, 'errors': {'archive_keep_days': (
                f'Keep archived sales longer than sales stay in the main database: more than {days:,} days.')}})
    elif keep is None or not ARCHIVE_KEEP_MIN_DAYS <= keep <= ARCHIVE_KEEP_MAX_DAYS:
        keep = tenant.archive_keep_days   # off: an unused box can't block saving the rest
    tenant.retention_days = days
    tenant.archive_hour = hour
    tenant.archive_every_days = every
    tenant.auto_archive = request.POST.get('auto_archive') in ('1', 'true', 'on')
    tenant.purge_archive = purge
    tenant.archive_keep_days = keep
    tenant.save(update_fields=['retention_days', 'archive_hour', 'archive_every_days', 'auto_archive',
                               'purge_archive', 'archive_keep_days'])
    status = retention_status(tenant)
    return JsonResponse({
        'success': True,
        'retention_days': tenant.retention_days,
        'auto_archive': tenant.auto_archive,
        'archive_every_days': tenant.archive_every_days,
        'next_run': _next_run_label(tenant),
        'waiting': status['waiting'],
        'cutoff': dateformat.format(timezone.localtime(status['cutoff']), 'M j, Y'),
        'purge_archive': tenant.purge_archive,
        'archive_keep_days': tenant.archive_keep_days,
        'purge_waiting': status['purge_waiting'],
        'purge_cutoff': dateformat.format(timezone.localtime(status['purge_cutoff']), 'M j, Y'),
        'purge_oldest': (dateformat.format(timezone.localtime(status['purge_oldest']), 'M j, Y')
                         if status['purge_oldest'] else ''),
    })


def _hour_label(hour):
    return dateformat.format(datetime.time(hour), 'g:i A')


def _next_run_label(tenant):
    """When the hourly archive job will next archive this store, in words."""
    if not tenant.auto_archive:
        return 'Off'
    run = timezone.localtime(tenant.next_archive_run())
    today = timezone.localdate()
    day = ('Today' if run.date() == today else 'Tomorrow' if run.date() == today + datetime.timedelta(days=1)
           else dateformat.format(run, 'M j, Y'))
    return f'{day} at {_hour_label(run.hour)}'


@platform_permission_required('tenants.change_tenant')
@require_POST
def update_payment_options(request, tenant_id):
    """Save which non-cash payment methods this store's till offers. Cash is always on."""
    tenant = get_object_or_404(Tenant, id=tenant_id)
    tenant.disabled_payment_methods = disabled_from_ticked(request.POST.getlist('method'))
    tenant.save(update_fields=['disabled_payment_methods'])
    messages.success(request, 'Payment options saved.')
    return _store_tab(tenant_id, 'settings')


MAX_REORDER_LEVEL = 999_999


def _parse_store_settings(post, tenant):
    """(tax_type, vat_rate, default_reorder_level), or raise ValueError with the message to show."""
    tax_type = post.get('tax_type', '')
    if tax_type not in dict(TAX_TYPES):
        raise ValueError('Choose VAT-registered or Non-VAT.')
    vat_rate = tenant.vat_rate   # a non-VAT store keeps its last rate for if it registers again
    if tax_type == TAX_VAT:
        try:
            vat_rate = Decimal(post.get('vat_rate', '').strip())
        except InvalidOperation:
            vat_rate = None
        if (vat_rate is None or not vat_rate.is_finite() or not Decimal('0') <= vat_rate <= Decimal('100')
                or vat_rate.as_tuple().exponent < -2):
            raise ValueError('Enter a VAT rate from 0 to 100, with at most 2 decimals.')
    try:
        level = int(post.get('default_reorder_level', '').strip())
    except ValueError:
        level = None
    if level is None or not 0 <= level <= MAX_REORDER_LEVEL:
        raise ValueError(f'Enter a low-stock level from 0 to {MAX_REORDER_LEVEL:,}, as a whole number.')
    return tax_type, vat_rate.quantize(Decimal('0.01')), level


def _parse_expiring_days(post, tenant):
    """The store's "expiring soon" window, 1 to 365 whole days. Left out of the form: unchanged."""
    if 'expiring_soon_days' not in post:
        return tenant.expiring_soon_days
    raw = post['expiring_soon_days'].strip()
    if not raw.isdigit() or not 1 <= int(raw) <= 365:
        raise ValueError('Enter an expiring-soon window from 1 to 365 days.')
    return int(raw)


@platform_permission_required('tenants.change_tenant')
@require_POST
def update_store_settings(request, tenant_id):
    """Save the store's tax, default low-stock level and product images. Only the platform admin can.
    Past sales keep the tax they were rung with."""
    tenant = get_object_or_404(Tenant, id=tenant_id)
    try:
        tenant.tax_type, tenant.vat_rate, tenant.default_reorder_level = _parse_store_settings(request.POST, tenant)
        tenant.expiring_soon_days = _parse_expiring_days(request.POST, tenant)
    except ValueError as exc:
        messages.error(request, f'Store settings not saved. {exc}')
    else:
        # Off keeps uploaded photos; they come back when it's turned on again.
        tenant.product_images = request.POST.get('product_images') in ('1', 'on', 'true')
        tenant.receipts_enabled = request.POST.get('receipts_enabled') in ('1', 'on', 'true')
        tenant.save(update_fields=['tax_type', 'vat_rate', 'default_reorder_level', 'expiring_soon_days',
                                   'product_images', 'receipts_enabled'])
        messages.success(request, 'Store settings saved.')
    return _store_tab(tenant_id, 'settings')


@platform_permission_required('tenants.change_tenant')
@require_POST
def purge_archive_now(request, tenant_id):
    """Delete the store's archived sales past its archive retention now. Permanent, so
    the store's name must be typed to confirm, and deletion must be on for the store."""
    tenant = get_object_or_404(Tenant, id=tenant_id)
    if not tenant.purge_archive:
        messages.error(request, 'Turn on "Delete old archived sales" and save first. Nothing was deleted.')
    elif request.POST.get('confirm_name', '').strip() != tenant.name:
        messages.error(request, "The store name didn't match. Nothing was deleted.")
    else:
        try:
            gone = purge_archive(tenant)
        except DatabaseError:
            logger.exception('Archive purge failed for store %s', tenant.slug)
            messages.error(request, "Couldn't delete: the archive database isn't reachable. Nothing was deleted.")
        else:
            messages.success(request, f'Deleted {gone:,} archived sale{"s" if gone != 1 else ""} older than '
                                      f'{tenant.archive_keep_days:,} days.' if gone else
                             'Nothing to delete: no archived sales are past the archive retention period.')
    return _store_tab(tenant_id, 'data')


@platform_permission_required('tenants.change_tenant')
@require_POST
def archive_now(request, tenant_id):
    tenant = get_object_or_404(Tenant, id=tenant_id)
    try:
        moved = archive_store(tenant)
    except DatabaseError:
        logger.exception('Archive run failed for store %s', tenant.slug)
        messages.error(request, "Couldn't archive: the archive database isn't reachable. Nothing was moved.")
    else:
        messages.success(request, f'Moved {moved} sale{"s" if moved != 1 else ""} to the archive.'
                         if moved else 'Nothing to archive: no paid sales are past the retention period.')
    return _store_tab(tenant_id, 'data')


# ═══════════════════════════════════════════════════════════════
# DELETE STORE
# ═══════════════════════════════════════════════════════════════

@platform_permission_required('tenants.delete_tenant')
def delete_store(request, tenant_id):
    tenant = get_object_or_404(Tenant, id=tenant_id)
    if request.method == 'POST':
        name = tenant.name
        with transaction.atomic():
            # Collect the User PKs before deleting profiles so we can
            # remove the Django User rows too — otherwise they become
            # orphaned accounts with no tenant affiliation.
            user_pks = list(
                UserProfile.all_objects
                .filter(tenant_id=tenant.id)
                .values_list('user_id', flat=True)
            )
            UserProfile.all_objects.filter(tenant_id=tenant.id).delete()
            User.objects.filter(pk__in=user_pks).delete()
            Sale.all_objects.filter(tenant_id=tenant.id).delete()
            # Deliveries protect their products and suppliers, so they go first.
            SupplierReturn.all_objects.filter(tenant_id=tenant.id).delete()
            Delivery.all_objects.filter(tenant_id=tenant.id).delete()
            StockAdjustment.all_objects.filter(tenant_id=tenant.id).delete()
            StockCount.all_objects.filter(tenant_id=tenant.id).delete()
            Supplier.all_objects.filter(tenant_id=tenant.id).delete()
            Product.all_objects.filter(tenant_id=tenant.id).delete()
            Expense.all_objects.filter(tenant_id=tenant.id).delete()
            ExpenseCategory.all_objects.filter(tenant_id=tenant.id).delete()   # after their expenses (PROTECT)
            CashDrop.all_objects.filter(tenant_id=tenant.id).delete()
            PointsEntry.all_objects.filter(tenant_id=tenant.id).delete()
            tenant.delete()
        messages.success(request, f'Store "{name}" and all its data deleted.')
        return redirect('platform_admin:dashboard')
    return render(request, 'platform_admin/delete_confirm.html', {'tenant': tenant})


# ═══════════════════════════════════════════════════════════════
# ADD USER TO STORE
# ═══════════════════════════════════════════════════════════════

@platform_permission_required('accounts.add_userprofile')
@require_POST
def add_store_user(request, tenant_id):
    tenant = get_object_or_404(Tenant, id=tenant_id)
    ok, result = store_users.add_user(tenant, request.POST)
    if not ok:
        return JsonResponse({'success': False, 'errors': result})
    return JsonResponse({'success': True, 'user': _store_user_payload(*result)})


# ═══════════════════════════════════════════════════════════════
# REMOVE USER FROM STORE
# ═══════════════════════════════════════════════════════════════

@platform_permission_required('accounts.delete_userprofile')
@require_POST
def remove_store_user(request, tenant_id, user_id):
    tenant = get_object_or_404(Tenant, id=tenant_id)
    member = store_users.get_store_member(tenant, user_id) or _not_found()
    ok, result = store_users.remove_user(*member, acting_user=request.user)
    if not ok:
        return JsonResponse({'success': False, 'errors': result})
    return JsonResponse({'success': True, 'username': result})


# ═══════════════════════════════════════════════════════════════
# LOGIN / LOGOUT
# ═══════════════════════════════════════════════════════════════

@never_cache   # Back after signing in asks the server again, which sends a signed-in admin on
def platform_login(request):
    # ✅ Also check app_type so an admin session isn't mistaken for already-authed
    if (is_platform_admin(request.user)
            and not request.session.get('tenant_id')
            and request.session.get('app_type') == 'admin'):
        return redirect('platform_admin:dashboard')

    form = ThrottledAuthenticationForm(request, data=request.POST or None)
    if request.method == 'POST' and form.is_valid():
        user = form.get_user()
        # Store admins are superusers too; only store-less superusers may enter.
        if not is_platform_admin(user):
            form.add_error(None, 'This account does not have platform admin access.')
            return render(request, 'platform_admin/login.html', {'form': form})

        login(request, user)
        request.session.pop('tenant_id', None)
        request.session['app_type'] = 'admin'   # ← stamp it
        return redirect('platform_admin:dashboard')

    return render(request, 'platform_admin/login.html', {'form': form})


def platform_logout(request):
    # POST only, like the POS sign-out; a plain visit goes back to the console.
    if request.method != 'POST':
        return redirect('platform_admin:dashboard')
    logout(request)
    # logout() already flushes the session, but be explicit
    request.session.flush()
    return redirect('platform_admin:login')


# ─── Private helpers ─────────────────────────────────────────
# ═══════════════════════════════════════════════════════════════
# EDIT STORE USER
# ═══════════════════════════════════════════════════════════════

@platform_permission_required('accounts.change_userprofile')
@require_POST
def edit_store_user(request, tenant_id, user_id):
    tenant = get_object_or_404(Tenant, id=tenant_id)
    user, profile = store_users.get_store_member(tenant, user_id) or _not_found()
    ok, result = store_users.edit_user(tenant, user, profile, request.POST, request.user)
    if not ok:
        return JsonResponse({'success': False, 'errors': result})
    return JsonResponse({'success': True, 'user': _store_user_payload(*result)})


# ═══════════════════════════════════════════════════════════════
# RESET STORE USER PASSWORD
# ═══════════════════════════════════════════════════════════════

@platform_permission_required('accounts.change_userprofile')
@require_POST
def reset_store_user_password(request, tenant_id, user_id):
    tenant = get_object_or_404(Tenant, id=tenant_id)
    user, _ = store_users.get_store_member(tenant, user_id) or _not_found()
    ok, errors = store_users.reset_password(user, request.POST)
    return JsonResponse({'success': True} if ok else {'success': False, 'errors': errors})


# ─── Private helpers ─────────────────────────────────────────
def _not_found():
    raise Http404('No such user in this store.')


def _platform_user_urls(tenant_id):
    def urls(user):
        return {
            'edit_url'  : reverse('platform_admin:edit_store_user',           args=[tenant_id, user.pk]),
            'pw_url'    : reverse('platform_admin:reset_store_user_password', args=[tenant_id, user.pk]),
            'remove_url': reverse('platform_admin:remove_store_user',         args=[tenant_id, user.pk]),
        }
    return urls


def _store_user_payload(user, profile):
    return store_users.payload(user, profile, _platform_user_urls(profile.tenant_id))

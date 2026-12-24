# tenants/models.py
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
import uuid
from decimal import Decimal

# Paid sales older than this many days move to the pos_archive database.
# The floor keeps refunds, the cash closing report and month-over-month
# comparisons working on the main database.
RETENTION_MIN_DAYS = 90
RETENTION_MAX_DAYS = 3650
RETENTION_DEFAULT_DAYS = 365
# How often automatic archiving runs for a store, in days (1 = every night).
ARCHIVE_EVERY_MIN_DAYS = 1
ARCHIVE_EVERY_MAX_DAYS = 90
# Deleting archived sales: off unless the platform admin turns it on. Sales are tax
# records, so the shortest period allowed is 5 years.
ARCHIVE_KEEP_MIN_DAYS = 1825
ARCHIVE_KEEP_MAX_DAYS = 36500
ARCHIVE_KEEP_DEFAULT_DAYS = 3650

# Tax and low-stock defaults (the old fixed rules) for store settings.
TAX_VAT = 'vat'
TAX_NON_VAT = 'non_vat'
TAX_TYPES = [(TAX_VAT, 'VAT-registered'), (TAX_NON_VAT, 'Non-VAT')]
DEFAULT_VAT_RATE = Decimal('12.00')
DEFAULT_REORDER_LEVEL = 5


class Tenant(models.Model):
    id         = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=255)
    slug = models.SlugField(unique=True)
    owner = models.EmailField()
    address = models.CharField(max_length=500, blank=True)
    phone = models.CharField(max_length=50, blank=True)
    tin = models.CharField(max_length=50, blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    # ── Data retention ──
    retention_days   = models.PositiveIntegerField(
        default=RETENTION_DEFAULT_DAYS,
        validators=[MinValueValidator(RETENTION_MIN_DAYS), MaxValueValidator(RETENTION_MAX_DAYS)],
        help_text='Paid sales older than this many days move to the archive database.',
    )
    auto_archive     = models.BooleanField(
        default=False, help_text='Archive automatically when the nightly archive job runs.')
    archive_every_days = models.PositiveSmallIntegerField(
        default=1,
        validators=[MinValueValidator(ARCHIVE_EVERY_MIN_DAYS), MaxValueValidator(ARCHIVE_EVERY_MAX_DAYS)],
        help_text='Automatic archiving runs every this many days (1 = every night).',
    )
    archive_hour     = models.PositiveSmallIntegerField(
        default=2, validators=[MaxValueValidator(23)],
        help_text='Hour of the day (store time, 0-23) automatic archiving runs.',
    )
    last_archived_at = models.DateTimeField(null=True, blank=True)
    last_archive_count = models.PositiveIntegerField(default=0)

    # ── Archive retention: permanently delete archived sales past this age ──
    purge_archive    = models.BooleanField(
        default=False, help_text='Delete archived sales older than archive_keep_days (runs with automatic archiving).')
    archive_keep_days = models.PositiveIntegerField(
        default=ARCHIVE_KEEP_DEFAULT_DAYS,
        validators=[MinValueValidator(ARCHIVE_KEEP_MIN_DAYS), MaxValueValidator(ARCHIVE_KEEP_MAX_DAYS)],
        help_text='Archived sales older than this many days are deleted, when purge_archive is on.',
    )
    last_purged_at   = models.DateTimeField(null=True, blank=True)
    last_purge_count = models.PositiveIntegerField(default=0)

    # Highest OR number ever issued. Archived sales leave the main database, so
    # the next number can't be read from the sales table alone.
    last_or_number   = models.PositiveIntegerField(default=0)

    # Discounts: above either limit, a manager must approve.
    discount_limit_percent = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal('10.00'))
    discount_limit_amount  = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('100.00'))
    # Payment methods the platform admin switched off for this store (codes from
    # Sale.PAYMENT_METHODS). Empty = every method on. Cash is never in here.
    disabled_payment_methods = models.JSONField(default=list, blank=True)

    # ── Store settings (platform admin only) ──
    # Tax: a VAT-registered store's receipts break the VAT out of the (VAT-inclusive)
    # total at vat_rate; a non-VAT store's receipts show no VAT lines. Each sale keeps
    # the tax it was rung with (Sale.tax_type / vat_rate).
    tax_type = models.CharField(max_length=10, choices=TAX_TYPES, default=TAX_VAT)
    vat_rate = models.DecimalField(max_digits=5, decimal_places=2, default=DEFAULT_VAT_RATE,
                                   validators=[MinValueValidator(Decimal('0')), MaxValueValidator(Decimal('100'))])
    # Low stock: products without their own reorder level use this.
    default_reorder_level = models.PositiveIntegerField(default=DEFAULT_REORDER_LEVEL)
    # Product photos: off = no upload box and no photos on the till, Products list or
    # price checker. Photos already uploaded are kept for when it's turned on again.
    product_images = models.BooleanField(default=False)
    # Receipts: off = no receipt after a sale and no receipt links in Sales History, and the
    # receipt pages answer 404. Sales (and their OR numbers) are recorded as usual.
    receipts_enabled = models.BooleanField(default=True)
    # Batch tracking: a batch this close to its expiry date counts as "expiring soon".
    expiring_soon_days = models.PositiveIntegerField(default=30)
    # Customer points: off = sales earn nothing and no freebies are offered.
    # A sale earns one point per whole peso_per_point pesos of its earning products.
    points_enabled = models.BooleanField(default=False)
    peso_per_point = models.PositiveIntegerField(
        default=100, validators=[MinValueValidator(1), MaxValueValidator(100000)])
    # How New Sale lists products: by name (top sellers first, then A to Z) or strictly by
    # barcode (no barcode first). A manager switches it from the New Sale screen.
    PRODUCT_ORDERS = [('name', 'Name'), ('barcode', 'Barcode')]
    product_order = models.CharField(max_length=10, choices=PRODUCT_ORDERS, default='name')

    class Meta:
        # Remove the custom permissions list entirely.
        # Django automatically creates these for every model:
        #   tenants.add_tenant
        #   tenants.change_tenant
        #   tenants.delete_tenant
        #   tenants.view_tenant
        pass

    def next_archive_date(self):
        """First local date the next automatic run may happen, or None if any
        date will do (never archived). Counted from the last run, manual or
        automatic."""
        if not self.last_archived_at:
            return None
        from datetime import timedelta
        from django.utils import timezone
        return timezone.localdate(self.last_archived_at) + timedelta(days=self.archive_every_days)

    def archive_is_due(self, now=None):
        """True during the store's archive hour on a day the run is due. The
        archive job runs every hour; each store only takes the run at its hour."""
        from django.utils import timezone
        local = timezone.localtime(now)
        due = self.next_archive_date()
        return local.hour == self.archive_hour and (due is None or local.date() >= due)

    def next_archive_run(self, now=None):
        """Local datetime of the next automatic run (if auto-archive is on)."""
        from datetime import datetime, time, timedelta
        from django.utils import timezone
        local = timezone.localtime(now)
        day = max(self.next_archive_date() or local.date(), local.date())
        if day == local.date() and local.hour > self.archive_hour:
            day += timedelta(days=1)
        return timezone.make_aware(datetime.combine(day, time(self.archive_hour)))

    def __str__(self):
        return self.name
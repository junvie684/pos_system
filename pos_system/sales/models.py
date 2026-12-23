from decimal import Decimal

from django.db import models
from django.db.models import Max
from django.contrib.auth.models import User
from products.models import Product
from customers.models import Customer
from tenants.base_model import TenantModel
from tenants.models import DEFAULT_VAT_RATE, TAX_TYPES, TAX_VAT


REASONS = [
    ('promo', 'Promo'),
    ('damaged', 'Damaged item'),
    ('near_expiry', 'Near expiry'),
    ('suki', 'Suki / loyal customer'),
    ('price_match', 'Price match'),
    ('other', 'Other'),
]


class DiscountLabelMixin:
    """Shared by SaleDiscount and archive.ArchivedSaleDiscount (needs kind, value, reason, note)."""

    @property
    def label(self):
        """'Promo', 'Promo 10%' (percent), or 'Other: <note>'."""
        if self.reason == 'other':
            return f'Other: {self.note}' if self.note else 'Other'
        text = dict(REASONS).get(self.reason, self.reason)
        if self.kind == 'percent':
            pct = Decimal(self.value).normalize()
            text += f' {pct:f}%'
        return text


class SplitPaymentMixin:
    """Shared by Sale and archive.ArchivedSale (needs payment_method, split_method)."""

    @property
    def is_split(self):
        return bool(self.split_method)

    @property
    def split_label(self):
        """The e-payment half of a split sale, e.g. 'GCash'."""
        return dict(Sale.PAYMENT_METHODS).get(self.split_method, self.split_method)

    @property
    def cash_paid(self):
        """The part of the total paid in cash."""
        if self.payment_method != 'cash':
            return Decimal('0.00')
        return self.total - self.split_amount

    # Django replaces an inherited get_<field>_display with its own, so each
    # model also assigns this one in its class body.
    def get_payment_method_display(self):
        """'GCash', or 'Cash + GCash' for a split sale."""
        labels = dict(Sale.PAYMENT_METHODS)
        if self.is_split:
            return f'{labels["cash"]} + {self.split_label}'
        return labels.get(self.payment_method, self.payment_method)


class Sale(SplitPaymentMixin, TenantModel):
    STATUS = [('pending','Pending'),('completed','Completed'),('refunded','Refunded')]
    PAYMENT_METHODS = [
        ('cash', 'Cash'),
        ('gcash', 'GCash'),
        ('maya', 'Maya'),
        ('grabpay', 'GrabPay'),
        ('bank_transfer', 'Bank Transfer'),
        ('credit_card', 'Credit Card'),
        ('debit_card', 'Debit Card'),
    ]
    customer         = models.ForeignKey(Customer, on_delete=models.SET_NULL, null=True, blank=True)
    cashier          = models.ForeignKey(User, on_delete=models.SET_NULL, null=True)
    status           = models.CharField(max_length=20, choices=STATUS, default='completed')
    payment_method   = models.CharField(max_length=20, choices=PAYMENT_METHODS, default='cash')
    reference_number = models.CharField(max_length=100, blank=True, null=True)
    cash_tendered    = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    change_given     = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    # Split payment: payment_method is 'cash' and split_amount of the total was
    # paid by split_method instead. cash_tendered/change_given cover the cash part.
    split_method     = models.CharField(max_length=20, blank=True, db_default='', default='')
    split_amount     = models.DecimalField(max_digits=10, decimal_places=2,
                                           db_default=Decimal('0.00'), default=Decimal('0.00'))
    created_at       = models.DateTimeField(auto_now_add=True)
    refunded_by      = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True,
                                         related_name='refunds_processed')
    refunded_at      = models.DateTimeField(null=True, blank=True)
    # One per POS screen load; a resubmitted checkout (double-click, retry
    # after a dropped connection) carries the same key and maps to this sale.
    idempotency_key  = models.UUIDField(null=True, blank=True, unique=True, editable=False)
    # Official receipt serial: one running number per store, given only when a
    # sale is completed (held sales don't use one up, so there are no gaps).
    or_number        = models.PositiveIntegerField(null=True, blank=True, editable=False)
    # The store's tax when the sale was rung, so a later rate change never alters
    # its receipt. Sales from before store settings existed were 12% VAT.
    tax_type         = models.CharField(max_length=10, choices=TAX_TYPES, default=TAX_VAT)
    vat_rate         = models.DecimalField(max_digits=5, decimal_places=2, default=DEFAULT_VAT_RATE)
    # Pesos per point this sale earned at. None: it earns nothing (points off, or no customer).
    points_rate      = models.PositiveIntegerField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['tenant_id', 'or_number'], name='unique_or_number_per_store'),
        ]

    get_payment_method_display = SplitPaymentMixin.get_payment_method_display

    @property
    def or_display(self):
        return f"OR-{self.or_number:06d}" if self.or_number else ''

    @property
    def cashier_display(self):
        """The cashier's full name for screens and receipts; the username if no name is set."""
        if not self.cashier:
            return ''
        return self.cashier.get_full_name() or self.cashier.get_username()

    def assign_or_number(self):
        """Give this sale the store's next OR number. Call inside the checkout
        transaction: the store row lock makes terminals take numbers one at a
        time, and a rolled-back sale gives its number back."""
        from tenants.models import Tenant
        if self.or_number:
            return
        store = Tenant.objects.select_for_update().filter(pk=self.tenant_id).first()
        # The store's counter survives archiving; the table max covers numbers
        # issued before the counter existed.
        in_table = (Sale.all_objects.filter(tenant_id=self.tenant_id)
                    .aggregate(m=Max('or_number'))['m']) or 0
        self.or_number = max(in_table, store.last_or_number if store else 0) + 1
        if store:
            Tenant.objects.filter(pk=store.pk).update(last_or_number=self.or_number)

    @property
    def total(self):
        return sum(item.subtotal for item in self.items.all())

    @property
    def gross_total(self):
        return sum((item.gross for item in self.items.all()), start=Decimal('0.00'))

    @property
    def discount_total(self):
        return sum((item.discount for item in self.items.all()), start=Decimal('0.00'))

    @property
    def refunded_amount(self):
        """Money handed back so far (prefetch 'refunds__items' when listing)."""
        return sum((ri.subtotal for r in self.refunds.all() for ri in r.items.all()), start=0)

    @property
    def is_partly_refunded(self):
        return self.status == 'completed' and bool(self.refunded_amount)

    @property
    def kept_total(self):
        """What the customer paid, less everything refunded."""
        return self.total - self.refunded_amount

    def __str__(self):
        return self.or_display or f"Sale #{self.pk}"


class SaleItem(TenantModel):
    sale       = models.ForeignKey(Sale, related_name='items', on_delete=models.CASCADE)
    product    = models.ForeignKey(Product, on_delete=models.PROTECT)
    quantity   = models.PositiveIntegerField()
    unit_price = models.DecimalField(max_digits=10, decimal_places=2)
    # The product's cost (COGS per unit) when the sale was completed, so a later
    # cost change never rewrites past costs. None: sold before costs were saved,
    # or the product had no cost then.
    unit_cost  = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    # The unit sold (case, sack), frozen at sale time; base_quantity = quantity x unit_factor.
    unit        = models.ForeignKey('products.ProductUnit', on_delete=models.SET_NULL, null=True, blank=True)
    unit_name   = models.CharField(max_length=30, blank=True)
    unit_factor = models.PositiveIntegerField(default=1)
    base_quantity = models.PositiveIntegerField(default=0)
    # Pesos taken off this line, including its share of any whole-sale discount.
    discount    = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'))
    # Customer points: what a freebie line cost in points (the whole line, so per
    # unit is points_used // quantity), and whether this line earned, frozen when
    # the sale was completed.
    points_used  = models.PositiveIntegerField(db_default=0, default=0)
    earns_points = models.BooleanField(db_default=False, default=False)

    def save(self, *args, **kwargs):
        if not self.base_quantity:
            self.base_quantity = self.quantity * self.unit_factor
        super().save(*args, **kwargs)

    @property
    def gross(self):
        return self.quantity * self.unit_price

    @property
    def subtotal(self):
        return self.gross - self.discount


class SaleDiscount(DiscountLabelMixin, TenantModel):
    KINDS = [('amount', 'Amount'), ('percent', 'Percent')]
    sale        = models.ForeignKey(Sale, related_name='discounts', on_delete=models.CASCADE)
    sale_item   = models.ForeignKey(SaleItem, null=True, blank=True, related_name='discounts',
                                    on_delete=models.CASCADE)
    kind        = models.CharField(max_length=10, choices=KINDS)
    value       = models.DecimalField(max_digits=10, decimal_places=2)
    amount      = models.DecimalField(max_digits=10, decimal_places=2)
    reason      = models.CharField(max_length=20, choices=REASONS)
    note        = models.CharField(max_length=200, blank=True)
    given_by    = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True,
                                    related_name='discounts_given')
    approved_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True,
                                    related_name='discounts_approved')
    created_at  = models.DateTimeField(auto_now_add=True)


class DiscountPinAttempt(TenantModel):
    """A manager-PIN try at the till, kept for the Discounts report and the lockout."""
    PURPOSES = [('discount', 'Discount'), ('cash_drop', 'Cash drop')]
    cashier     = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True,
                                    related_name='discount_pin_attempts')
    manager     = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True,
                                    related_name='discount_pin_tries_on')
    succeeded   = models.BooleanField(default=False)
    pin_cleared = models.BooleanField(default=False)
    purpose     = models.CharField(max_length=20, choices=PURPOSES, default='discount')
    created_at  = models.DateTimeField(auto_now_add=True, db_index=True)


class Refund(TenantModel):
    """Money handed back for some or all of a sale's items, at one moment.
    A sale can have several (items returned on different days); it turns
    'refunded' once every item has been returned."""
    sale        = models.ForeignKey(Sale, related_name='refunds', on_delete=models.CASCADE)
    refunded_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True,
                                    related_name='refund_records')
    refunded_at = models.DateTimeField(db_index=True)
    # The part handed back by the sale's split_method; the rest was cash.
    split_amount = models.DecimalField(max_digits=10, decimal_places=2,
                                       db_default=Decimal('0.00'), default=Decimal('0.00'))

    class Meta:
        ordering = ['refunded_at', 'pk']

    # Shared with archive.ArchivedRefund so report tables render either one.
    @property
    def total(self):
        return sum((i.subtotal for i in self.items.all()), start=0)

    @property
    def refund_time(self):
        return self.refunded_at

    @property
    def or_display(self):
        return self.sale.or_display

    @property
    def sale_id_display(self):
        return self.sale_id

    @property
    def sale_created_at(self):
        return self.sale.created_at

    @property
    def customer(self):
        return self.sale.customer

    @property
    def given_by(self):
        """Who handed the money back; refunds from before that was recorded
        are put down to the sale's cashier."""
        return self.refunded_by or self.sale.cashier

    def get_payment_method_display(self):
        return self.sale.get_payment_method_display()

    @property
    def items_text(self):
        return ', '.join(f'{i.sale_item.product.name} ×{i.quantity}' for i in self.items.all())

    def __str__(self):
        return f"Refund #{self.pk} of {self.sale}"


class RefundItem(TenantModel):
    refund     = models.ForeignKey(Refund, related_name='items', on_delete=models.CASCADE)
    sale_item  = models.ForeignKey(SaleItem, related_name='refund_items', on_delete=models.CASCADE)
    quantity   = models.PositiveIntegerField()
    unit_price = models.DecimalField(max_digits=10, decimal_places=2)
    restocked  = models.BooleanField(default=True)
    base_quantity = models.PositiveIntegerField(default=0)
    # The share of the line's discount that goes with the refunded quantity.
    discount   = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'))

    def save(self, *args, **kwargs):
        if not self.base_quantity:
            self.base_quantity = self.quantity * self.sale_item.unit_factor
        super().save(*args, **kwargs)

    @property
    def subtotal(self):
        return self.quantity * self.unit_price - self.discount

    @property
    def product_name(self):
        return self.sale_item.product.name

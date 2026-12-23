from django.core.validators import MinValueValidator
from django.db import models
from tenants.base_model import TenantModel

class Category(TenantModel):
    name = models.CharField(max_length=100)
    def __str__(self): return self.name

class Product(TenantModel):
    name = models.CharField(max_length=200)
    category = models.ForeignKey(Category, on_delete=models.SET_NULL, null=True, blank=True)
    price = models.DecimalField(max_digits=10, decimal_places=2)
    # What the store pays for one unit: the cost of goods sold (COGS) per item.
    # Optional: products added before costs were recorded have none.
    cost = models.DecimalField(max_digits=12, decimal_places=4, null=True, blank=True,
                               validators=[MinValueValidator(0)])
    stock = models.PositiveIntegerField(default=0)
    # What one unit of `stock` is called (kilo, bottle, piece). Extra units are ProductUnit rows.
    base_unit = models.CharField(max_length=30, default='piece')
    # Reorder when stock falls to this (blank: the default of 5), and how many to order.
    reorder_level = models.PositiveIntegerField(null=True, blank=True)
    reorder_quantity = models.PositiveIntegerField(null=True, blank=True, validators=[MinValueValidator(1)])
    # Batch tracking: stock is held in batches with expiry dates, sold first-expiring-first.
    track_batches = models.BooleanField(default=False)
    # Overrides the store's "expiring soon" window for this product (blank: the store's).
    expiring_soon_days = models.PositiveIntegerField(null=True, blank=True)
    barcode = models.CharField(max_length=100, unique=True, blank=True, null=True)
    image = models.ImageField(upload_to='products/', blank=True, null=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    # Customer points: whether buying this earns points, and whether it can be
    # claimed as a freebie for freebie_points per base unit.
    earns_points = models.BooleanField(default=True)
    is_freebie = models.BooleanField(default=False)
    freebie_points = models.PositiveIntegerField(null=True, blank=True)

    def __str__(self): return self.name

    def is_in_stock(self): return self.sellable_stock > 0 and self.is_active

    # The reorder rule lives in products/stock_levels.py; these expose it to templates.
    @property
    def effective_reorder_level(self):
        from .stock_levels import effective_level
        return effective_level(self)

    @property
    def sellable_stock(self):
        """What can be sold or counts toward reordering: unexpired pieces of a tracked product,
        `stock` otherwise. Querysets annotate `sellable` (batches.queries.sellable_expression)
        so a list costs no query per product."""
        if 'sellable' in self.__dict__:
            return self.sellable
        if not self.track_batches:
            return self.stock
        from batches.services import sellable_total
        return sellable_total(self)

    @property
    def expired_stock(self):
        if not self.track_batches:
            return 0
        from batches.services import expired_total
        return expired_total(self)

    @property
    def stock_band(self):
        from .stock_levels import stock_band
        return stock_band(self)

    @property
    def needs_reorder(self):
        from .stock_levels import needs_reorder
        return needs_reorder(self)

    @property
    def suggested_order(self):
        from .stock_levels import suggested_order
        return suggested_order(self)


class ProductUnit(TenantModel):
    """A larger way to sell a product (case, sack): `factor` base units, at its own price."""
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='units')
    name = models.CharField(max_length=30)
    factor = models.PositiveIntegerField()
    price = models.DecimalField(max_digits=10, decimal_places=2)
    barcode = models.CharField(max_length=100, null=True, blank=True)
    is_active = models.BooleanField(default=True)
    for_receiving = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['factor', 'pk']

    def __str__(self): return f'{self.name} ({self.factor} {self.product.base_unit}s)'


class BaseUnitChange(TenantModel):
    """Record of a product's base unit being split (e.g. sack -> kilo, factor 25)."""
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name='base_unit_changes')
    old_base = models.CharField(max_length=30)
    new_base = models.CharField(max_length=30)
    factor = models.PositiveIntegerField()
    changed_by = models.ForeignKey('auth.User', on_delete=models.SET_NULL, null=True, blank=True)
    changed_at = models.DateTimeField(auto_now_add=True)
    archive_done = models.BooleanField(default=False)
    # Archive-DB rows of this product that existed at split time; apply_split_to_archive scales them.
    archived_item_ids = models.JSONField(default=list)
    archived_refund_item_ids = models.JSONField(default=list)

    class Meta:
        ordering = ['-changed_at', '-pk']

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
    cost = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True,
                               validators=[MinValueValidator(0)])
    stock = models.PositiveIntegerField(default=0)
    # Reorder when stock falls to this (blank: the default of 5), and how many to order.
    reorder_level = models.PositiveIntegerField(null=True, blank=True)
    reorder_quantity = models.PositiveIntegerField(null=True, blank=True, validators=[MinValueValidator(1)])
    barcode = models.CharField(max_length=100, unique=True, blank=True, null=True)
    image = models.ImageField(upload_to='products/', blank=True, null=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self): return self.name

    def is_in_stock(self): return self.stock > 0 and self.is_active

    # The reorder rule lives in products/stock_levels.py; these expose it to templates.
    @property
    def effective_reorder_level(self):
        from .stock_levels import effective_level
        return effective_level(self)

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
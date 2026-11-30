from django import forms
from tenants.middleware import get_current_tenant_id
from .models import Category, Product, ProductUnit
from .units import barcode_in_use

MAX_FACTOR = 10000


class ProductForm(forms.ModelForm):
    # Blank means "keep what it is" (a new product starts as 'piece').
    base_unit = forms.CharField(max_length=30, required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # The class-level queryset is built at import time, outside any store.
        # Rebuild it per form so it is scoped to the current store.
        self.fields['category'].queryset = Category.objects.all()

    def clean_barcode(self):
        code = (self.cleaned_data.get('barcode') or '').strip()
        owner = barcode_in_use(get_current_tenant_id(), code,
                               exclude_product_id=self.instance.pk)
        if owner:
            raise forms.ValidationError(f'That barcode is already used by {owner}.')
        return code or None

    def clean_base_unit(self):
        name = (self.cleaned_data.get('base_unit') or '').strip() or self.instance.base_unit or 'piece'
        if self.instance.pk and ProductUnit.all_objects.filter(
                product=self.instance, name__iexact=name).exists():
            raise forms.ValidationError(f'"{name}" is already one of this product\'s units.')
        return name

    class Meta:
        model = Product
        fields = ['name', 'category', 'price', 'cost', 'stock', 'reorder_level', 'reorder_quantity', 'barcode',
                  'base_unit']
        widgets = {
            'barcode': forms.TextInput(attrs={'placeholder': 'e.g. 123456789'}),
        }


class ProductUnitForm(forms.ModelForm):
    """Add or edit one extra unit of `product`."""

    class Meta:
        model = ProductUnit
        fields = ['name', 'factor', 'price', 'barcode', 'for_receiving']

    def __init__(self, *args, product, **kwargs):
        super().__init__(*args, **kwargs)
        self.product = product
        self.fields['factor'].error_messages.update(
            invalid=f'Enter a whole number from 2 to {MAX_FACTOR}.',
            required=f'Enter how many {product.base_unit}s it holds.')

    def clean_name(self):
        name = self.cleaned_data['name'].strip()
        if name.lower() == self.product.base_unit.lower():
            raise forms.ValidationError(f'That is already the base unit ({self.product.base_unit}).')
        clash = ProductUnit.all_objects.filter(product=self.product, name__iexact=name)
        if self.instance.pk:
            clash = clash.exclude(pk=self.instance.pk)
        if clash.exists():
            raise forms.ValidationError('This product already has a unit with that name.')
        return name

    def clean_factor(self):
        factor = self.cleaned_data['factor']
        if not 2 <= factor <= MAX_FACTOR:
            raise forms.ValidationError(f'Enter a whole number from 2 to {MAX_FACTOR}.')
        return factor

    def clean_price(self):
        price = self.cleaned_data['price']
        if price < 0:
            raise forms.ValidationError('Price cannot be negative.')
        return price

    def clean_barcode(self):
        code = (self.cleaned_data.get('barcode') or '').strip()
        owner = barcode_in_use(get_current_tenant_id(), code, exclude_unit_id=self.instance.pk)
        if owner:
            raise forms.ValidationError(f'That barcode is already used by {owner}.')
        return code or None

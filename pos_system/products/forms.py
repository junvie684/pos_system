from django import forms
from tenants.middleware import get_current_tenant_id
from .models import Category, Product, ProductUnit
from .images import images_on as store_images_on, process_upload
from .units import barcode_in_use

MAX_FACTOR = 10000


class ProductForm(forms.ModelForm):
    # Blank means "keep what it is" (a new product starts as 'piece').
    base_unit = forms.CharField(max_length=30, required=False)
    # Photo: only read when the store has product images on (see products/images.py).
    # No photo sent keeps the current one; remove_photo clears it.
    photo = forms.FileField(required=False)
    remove_photo = forms.BooleanField(required=False)
    # Batch tracking: the date and number for stock being put into a batch by this save (the
    # opening batch when the switch goes on, or stock raised by hand). Not product fields.
    opening_expiry = forms.DateField(required=False)
    opening_batch_number = forms.CharField(max_length=60, required=False)

    def clean_price(self):
        price = self.cleaned_data['price']
        if price < 0:
            raise forms.ValidationError('Price cannot be negative.')
        return price

    def clean_expiring_soon_days(self):
        days = self.cleaned_data.get('expiring_soon_days')
        if days is not None and days < 1:
            raise forms.ValidationError('Enter a whole number of 1 or more, or leave it blank.')
        return days

    def __init__(self, *args, images_on=None, **kwargs):
        super().__init__(*args, **kwargs)
        # The class-level queryset is built at import time, outside any store.
        # Rebuild it per form so it is scoped to the current store.
        self.fields['category'].queryset = Category.objects.all()
        # The import passes it in, so hundreds of forms don't each query it.
        self.images_on = (store_images_on(get_current_tenant_id())
                          if images_on is None else images_on)

    def clean_photo(self):
        upload = self.cleaned_data.get('photo')
        if not upload or not self.images_on:
            return None
        return process_upload(upload)

    def save(self, commit=True):
        product = super().save(commit=False)
        if self.images_on:
            new = self.cleaned_data.get('photo')
            if (new or self.cleaned_data.get('remove_photo')) and product.image:
                product.image.delete(save=False)   # the old file goes; nothing else points at it
                product.image = None
            if new:
                product.image.save(new.name, new, save=False)
        if commit:
            product.save()
            self.save_m2m()
        return product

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
                  'base_unit', 'track_batches', 'expiring_soon_days']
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
        if self.product.pk:     # a product not saved yet (the import) has no units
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

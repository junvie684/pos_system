from django import forms
from tenants.middleware import get_current_tenant_id
from .models import Category, Product
from .units import barcode_in_use

class ProductForm(forms.ModelForm):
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

    class Meta:
        model = Product
        fields = ['name', 'category', 'price', 'cost', 'stock', 'reorder_level', 'reorder_quantity', 'barcode']
        widgets = {
            'barcode': forms.TextInput(attrs={'placeholder': 'e.g. 123456789'}),
        }
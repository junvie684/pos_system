"""Saving a product from Add Product's form, shared with the product import."""
from django.db import transaction

from batches.switching import sync_after_save
from .models import Product


def save_product_form(form):
    """Save the product form and keep a tracked product's batches equal to its stock, in one
    transaction with the product row locked (so a sale at the same moment can't slip between)."""
    with transaction.atomic():
        before = None
        if form.instance.pk:
            before = Product.all_objects.select_for_update().get(pk=form.instance.pk)
        product = form.save()
        sync_after_save(
            product, was_tracked=bool(before and before.track_batches), old_stock=before.stock if before else 0,
            expiry_date=form.cleaned_data.get('opening_expiry'),
            batch_number=(form.cleaned_data.get('opening_batch_number') or '').strip())
    return product

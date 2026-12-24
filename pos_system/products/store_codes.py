"""In-store barcodes (EAN-13 starting with 2) for products without a manufacturer's one."""
from django.db import IntegrityError, transaction

from .barcodes import ean_check_digit
from .models import Product, ProductUnit

_FIRST_BODY = 200000000001
_ATTEMPTS = 5


def next_store_code():
    """The code after the highest store code of any store (Product.barcode is unique across
    all of them), skipping this store's unit barcodes."""
    highest = (Product.all_objects.filter(barcode__regex=r'^2[0-9]{12}$')
               .order_by('-barcode').values_list('barcode', flat=True).first())
    body = int(highest[:-1]) + 1 if highest else _FIRST_BODY
    unit_codes = set(ProductUnit.objects.values_list('barcode', flat=True))
    while (code := f'{body}{ean_check_digit(str(body))}') in unit_codes:
        body += 1
    return code


def assign_store_codes(products):
    """Give each product with a blank barcode a store code; returns how many were made.
    The caller holds the transaction."""
    made = 0
    for product in products:
        if (product.barcode or '').strip():
            continue
        for attempt in range(1, _ATTEMPTS + 1):
            code = next_store_code()
            try:
                with transaction.atomic():  # savepoint: a clash must not break the caller's
                    Product.all_objects.filter(pk=product.pk).update(barcode=code)
                break
            except IntegrityError:
                if attempt == _ATTEMPTS:
                    raise
        product.barcode = code
        made += 1
    return made

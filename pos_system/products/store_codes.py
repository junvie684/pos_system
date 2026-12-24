"""In-store barcodes (EAN-13 starting with 2) for products without a manufacturer's one."""
from django.db import IntegrityError, transaction

from .barcodes import ean_check_digit
from .models import Product, ProductUnit

_FIRST_BODY = 200000000001
_LAST_BODY = 299999999999
_ATTEMPTS = 5


def _free_codes():
    """Store codes free to use, lowest first: from after the highest store code of any store
    (Product.barcode is unique across all of them), skipping this store's unit barcodes. Once
    the 2 range is used up at the top (say a typed 2999999999999), the lowest free codes
    instead. Reads the database once, and once more if it wraps."""
    # The bounds let an index narrow the search before the regex.
    store_codes = (Product.all_objects
                   .filter(barcode__gte='2', barcode__lt='3', barcode__regex=r'^2[0-9]{12}$')
                   .values_list('barcode', flat=True))
    highest = store_codes.order_by('-barcode').first()
    body = int(highest[:-1]) + 1 if highest else _FIRST_BODY
    taken = set(ProductUnit.objects.values_list('barcode', flat=True))
    wrapped = False
    while True:
        if body > _LAST_BODY and not wrapped:
            body, wrapped = _FIRST_BODY, True
            taken.update(store_codes)
        code = f'{body}{ean_check_digit(str(body))}'
        if code not in taken:
            yield code
        body += 1


def next_store_code(codes=None):
    """The next free store code; pass one _free_codes() to take several without reading again."""
    return next(codes or _free_codes())


def assign_store_codes(products):
    """Give each product with a blank barcode a store code; returns how many were made.
    A barcode saved since the product was loaded is kept. The caller holds the transaction."""
    made = 0
    codes = _free_codes()  # reads nothing until the first code is taken
    code = None  # taken but not saved yet
    for product in products:
        expected = product.barcode
        if (expected or '').strip():
            continue
        for attempt in range(1, _ATTEMPTS + 1):
            code = code or next_store_code(codes)
            row = Product.all_objects.filter(pk=product.pk)
            unchanged = (row.filter(barcode__isnull=True) if expected is None
                         else row.filter(barcode=expected))
            try:
                with transaction.atomic():  # savepoint: a clash must not break the caller's
                    updated = unchanged.update(barcode=code)
            except IntegrityError:
                if attempt == _ATTEMPTS:
                    raise
                codes, code = _free_codes(), None  # someone else took it: read again
                continue
            if updated:
                product.barcode, code = code, None
                made += 1
                break
            expected = product.barcode = row.values_list('barcode', flat=True).first()
            if (expected or '').strip():
                break
    return made

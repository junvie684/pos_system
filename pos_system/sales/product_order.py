"""How New Sale lists products when the store sorts them by barcode."""
import re

_CHUNKS = re.compile(r'(\d+)')


def _natural(code):
    """Digits compare as numbers (2 before 10), letters ignoring case; numbers before letters.
    The text itself breaks ties, so 001, 01 and 1 always come out the same way."""
    return tuple((0, int(part), part) if part.isdigit() else (1, 0, part.lower())
                 for part in _CHUNKS.split(code) if part)


def _key(product):
    code = (product.barcode or '').strip()
    if not code:
        return (0, (), product.name.lower())
    return (1, _natural(code), product.name.lower())


def barcode_order(products):
    """Products with no barcode first (A to Z), then by barcode; a shared barcode goes A to Z."""
    return sorted(products, key=_key)

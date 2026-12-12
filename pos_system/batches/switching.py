"""Keeps a product's batches in step with a hand edit of the product (switch, stock field)."""
from django.utils import timezone

from batches.models import Batch
from batches.services import add_batch, batch_total, settle_difference


def sync_after_save(product, *, was_tracked, old_stock, expiry_date=None, batch_number=''):
    """Call inside the transaction that saved `product`, with its row locked.

    - Not tracked now: nothing (batches of a switched-off product sit dormant).
    - Newly tracked: with no batches yet, one opening batch holds all the stock; with batches
      from an earlier time, the difference since then is settled like a hand change.
    - Still tracked: a hand change of stock is settled (surplus -> a new batch with the
      optional date, shortage -> soonest-expiring first).
    """
    if not product.track_batches:
        return
    if was_tracked:
        settle_difference(product, product.stock - old_stock, expiry_date=expiry_date)
        return
    if Batch.all_objects.filter(tenant_id=product.tenant_id, product=product).exists():
        settle_difference(product, product.stock - batch_total(product), expiry_date=expiry_date)
    elif product.stock > 0:
        add_batch(product, product.stock, source='opening', received_on=timezone.localdate(),
                  expiry_date=expiry_date, batch_number=batch_number, unit_cost=product.cost)

from django.utils import timezone

from batches.models import Batch


def make_batch(tenant, product, remaining, expiry=None, received_on=None, number='', source='opening'):
    """A batch row for tests. Does not touch product.stock."""
    return Batch.all_objects.create(
        tenant_id=tenant.id, product=product, batch_number=number, expiry_date=expiry,
        received_on=received_on or timezone.localdate(),
        quantity_received=remaining, quantity_remaining=remaining, source=source,
    )

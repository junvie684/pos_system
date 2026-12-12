"""Query expressions for batch tracking."""
from django.db.models import Case, F, OuterRef, PositiveIntegerField, Q, Subquery, Sum, When
from django.db.models.functions import Coalesce
from django.utils import timezone

from batches.models import Batch


def sellable_expression(today=None):
    """Sellable stock for querysets: a tracked product's unexpired batch pieces, else `stock`."""
    today = today or timezone.localdate()
    good = (Batch.all_objects.filter(product=OuterRef('pk'), quantity_remaining__gt=0)
            .filter(Q(expiry_date__isnull=True) | Q(expiry_date__gt=today))
            .order_by().values('product').annotate(t=Sum('quantity_remaining')).values('t'))
    return Case(
        When(track_batches=True, then=Coalesce(Subquery(good, output_field=PositiveIntegerField()), 0)),
        default=F('stock'),
        output_field=PositiveIntegerField(),
    )

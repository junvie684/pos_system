from django.db.models import DecimalField, ExpressionWrapper, F


def line_net(prefix=''):
    """SQL for what a line was paid: quantity x unit_price - discount.
    prefix reaches the line through a relation, e.g. 'items__'."""
    return ExpressionWrapper(
        F(prefix + 'quantity') * F(prefix + 'unit_price') - F(prefix + 'discount'),
        output_field=DecimalField(max_digits=14, decimal_places=2),
    )

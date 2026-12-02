from datetime import date
from decimal import Decimal

from django.db.models import Sum

from .models import Expense


def totals_by_month(first, last):
    """{first day of month: {category code: total}} for the current store, first <= date <= last."""
    rows = (Expense.objects.filter(date__gte=first, date__lte=last)
            .values('date__year', 'date__month', 'category')
            .annotate(total=Sum('amount')))
    result = {}
    for row in rows:
        month = date(row['date__year'], row['date__month'], 1)
        result.setdefault(month, {})[row['category']] = row['total'] or Decimal('0')
    return result

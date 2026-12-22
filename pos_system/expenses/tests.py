from datetime import date, timedelta
from decimal import Decimal

from django.test import TestCase
from django.utils import timezone

from expenses.forms import ExpenseForm
from expenses.models import DEFAULT_CATEGORIES, Expense, ExpenseCategory
from expenses.totals import totals_by_month
from tenants.middleware import tenant_context
from tenants.test_utils import PASSWORD, make_platform_admin, make_tenant


LABELS = dict(DEFAULT_CATEGORIES)


def cat(store, code):
    """The store's starting category for an old code ('rent' -> Rent)."""
    return ExpenseCategory.all_objects.get(tenant_id=store.id, name=LABELS[code])


class ExpenseModelTests(TestCase):
    databases = {'default', 'archive'}

    def setUp(self):
        self.a = make_tenant('store-a')
        self.b = make_tenant('store-b')

    def add(self, store, when, category, name, amount):
        with tenant_context(store.id):
            Expense.objects.create(date=when, category=cat(store, category), name=name, amount=Decimal(amount))

    def test_form_rules(self):
        today = timezone.localdate()
        base = {'date': today, 'category': cat(self.a, 'rent').pk, 'name': 'Rent', 'amount': '15000', 'note': ''}
        with tenant_context(self.a.id):
            self._form_rules(base, today)

    def _form_rules(self, base, today):
        for bad in ('0', '-5', '100000000'):
            form = ExpenseForm({**base, 'amount': bad})
            self.assertIn('amount', form.errors, bad)
        self.assertIn('date', ExpenseForm({**base, 'date': today + timedelta(days=1)}).errors)
        self.assertIn('name', ExpenseForm({**base, 'name': ''}).errors)
        self.assertIn('category', ExpenseForm({**base, 'category': ''}).errors)
        form = ExpenseForm(base)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data['amount'], Decimal('15000.00'))

    def test_totals_by_month_groups_by_date_month_and_store(self):
        self.add(self.a, date(2026, 11, 30), 'rent', 'Rent', '15000')
        self.add(self.a, date(2026, 11, 3), 'electricity', 'Power', '2500.50')
        self.add(self.a, date(2026, 12, 1), 'rent', 'Rent', '15000')
        self.add(self.b, date(2026, 11, 10), 'rent', 'Rent', '9999')
        with tenant_context(self.a.id):
            result = totals_by_month(date(2026, 11, 1), date(2026, 12, 31))
        self.assertEqual(result, {
            date(2026, 11, 1): {'Rent': Decimal('15000.00'), 'Electricity': Decimal('2500.50')},
            date(2026, 12, 1): {'Rent': Decimal('15000.00')},
        })

    def test_deleting_a_store_deletes_its_expenses(self):
        self.add(self.a, date(2026, 11, 3), 'rent', 'Rent', '100')
        make_platform_admin()
        self.client.post('/platform/login/', {'username': 'platform', 'password': PASSWORD})
        self.client.post(f'/platform/store/{self.a.id}/delete/')
        self.assertEqual(Expense.all_objects.filter(tenant_id=self.a.id).count(), 0)

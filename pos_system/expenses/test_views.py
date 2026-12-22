from datetime import timedelta
from decimal import Decimal

from django.test import TestCase
from django.utils import timezone

from expenses.models import DEFAULT_CATEGORIES, Expense, ExpenseCategory
from tenants.middleware import tenant_context
from tenants.test_utils import make_tenant, make_user, pos_login


LABELS = dict(DEFAULT_CATEGORIES)


def cat(store, code):
    """The store's starting category for an old code ('rent' -> Rent)."""
    return ExpenseCategory.all_objects.get(tenant_id=store.id, name=LABELS[code])


class ExpenseViewTests(TestCase):
    databases = {'default', 'archive'}

    def setUp(self):
        self.a = make_tenant('store-a')
        self.b = make_tenant('store-b')
        self.manager = make_user(self.a, 'mgr-a', 'manager')
        self.admin = make_user(self.a, 'adm-a', 'admin')
        self.cashier = make_user(self.a, 'cash-a', 'cashier')
        self.today = timezone.localdate()

    def add(self, store, when, category, name, amount, note=''):
        with tenant_context(store.id):
            return Expense.objects.create(date=when, category=cat(store, category), name=name,
                                          amount=Decimal(amount), note=note)

    def payload(self, **over):
        return {'date': str(self.today), 'category': cat(self.a, 'rent').pk, 'name': 'Shop rent',
                'amount': '15000', 'note': '', **over}

    def test_cashier_is_refused(self):
        pos_login(self.client, self.cashier)
        self.assertEqual(self.client.get('/expenses/').status_code, 302)
        self.client.post('/expenses/add/', self.payload())
        self.assertEqual(Expense.all_objects.count(), 0)

    def test_manager_adds_edits_and_deletes(self):
        pos_login(self.client, self.manager)
        data = self.client.post('/expenses/add/', self.payload()).json()
        self.assertTrue(data['success'])
        with tenant_context(self.a.id):
            exp = Expense.objects.get()
        self.assertEqual(exp.amount, Decimal('15000.00'))
        self.assertEqual(exp.created_by, self.manager)
        self.assertEqual(data['expense']['pk'], exp.pk)

        self.client.logout()
        pos_login(self.client, self.admin)
        data = self.client.post(f'/expenses/{exp.pk}/edit/', self.payload(name='Rent Dec')).json()
        self.assertTrue(data['success'])
        with tenant_context(self.a.id):
            exp = Expense.objects.get()
        self.assertEqual(exp.name, 'Rent Dec')
        self.assertEqual(exp.updated_by, self.admin)
        self.assertEqual(exp.created_by, self.manager)

        data = self.client.post(f'/expenses/{exp.pk}/delete/').json()
        self.assertTrue(data['success'])
        self.assertEqual(Expense.all_objects.count(), 0)

    def test_list_shows_who_changed_an_expense(self):
        exp = self.add(self.a, self.today, 'rent', 'Shop rent', '100')
        Expense.all_objects.filter(pk=exp.pk).update(created_by=self.manager, updated_by=self.manager)
        pos_login(self.client, self.admin)
        page = self.client.get('/expenses/')
        self.assertContains(page, 'Added by mgr-a')
        self.assertNotContains(page, 'changed by')
        self.client.post(f'/expenses/{exp.pk}/edit/', self.payload(name='Rent Dec'))
        self.assertContains(self.client.get('/expenses/'), 'changed by adm-a')

    def test_add_refuses_bad_input(self):
        pos_login(self.client, self.manager)
        data = self.client.post('/expenses/add/', self.payload(amount='0')).json()
        self.assertFalse(data['success'])
        self.assertIn('amount', data['errors'])
        future = str(self.today + timedelta(days=1))
        data = self.client.post('/expenses/add/', self.payload(date=future)).json()
        self.assertFalse(data['success'])
        self.assertIn('date', data['errors'])
        self.assertEqual(Expense.all_objects.count(), 0)

    def test_list_defaults_to_this_month_and_filters(self):
        first = self.today.replace(day=1)
        last_end = first - timedelta(days=1)
        last_start = last_end.replace(day=1)
        self.add(self.a, first, 'rent', 'Shop rent', '100')
        self.add(self.a, first, 'supplies', 'Bags =SUM(A1)', '50')
        self.add(self.a, last_end, 'rent', 'Old rent', '999')
        pos_login(self.client, self.manager)

        resp = self.client.get('/expenses/')
        self.assertEqual(len(resp.context['expenses']), 2)
        self.assertEqual(resp.context['total'], Decimal('150.00'))
        self.assertEqual(resp.context['count'], 2)
        self.assertContains(resp, 'Bags =SUM(A1)')

        resp = self.client.get(f'/expenses/?category={cat(self.a, "supplies").pk}')
        self.assertEqual(len(resp.context['expenses']), 1)
        resp = self.client.get('/expenses/?q=shop')
        self.assertEqual(len(resp.context['expenses']), 1)
        resp = self.client.get(f'/expenses/?start={last_start}&end={last_end}')
        self.assertEqual([e.name for e in resp.context['expenses']], ['Old rent'])
        resp = self.client.get('/expenses/?start=nonsense&end=2020-99-99')
        self.assertEqual(resp.context['count'], 2)

    def test_other_store_is_invisible(self):
        theirs = self.add(self.b, self.today, 'rent', 'Their rent', '777')
        pos_login(self.client, self.manager)
        resp = self.client.get('/expenses/')
        self.assertEqual(resp.context['count'], 0)
        self.assertNotContains(resp, 'Their rent')
        self.assertEqual(self.client.post(f'/expenses/{theirs.pk}/edit/', self.payload()).status_code, 404)
        self.assertEqual(self.client.post(f'/expenses/{theirs.pk}/delete/').status_code, 404)
        theirs.refresh_from_db()
        self.assertEqual(theirs.name, 'Their rent')
        self.assertEqual(theirs.amount, Decimal('777.00'))

    def test_records_tab_shows_for_managers_only(self):
        pos_login(self.client, self.manager)
        self.assertContains(self.client.get('/customers/'), 'href="/expenses/"')
        self.client.logout()
        pos_login(self.client, self.cashier)
        self.assertNotContains(self.client.get('/customers/'), 'href="/expenses/"')

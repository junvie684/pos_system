from datetime import date
from decimal import Decimal

from django.test import TestCase

from expenses.models import DEFAULT_CATEGORIES, Expense, ExpenseCategory
from tenants.test_utils import make_tenant, make_user, pos_login


class ExpenseCategoryTests(TestCase):
    """Data Management › Expense Categories: each store's own list, like product categories."""
    databases = {'default', 'archive'}

    def setUp(self):
        self.a = make_tenant('store-a')
        self.b = make_tenant('store-b')
        self.manager = make_user(self.a, 'mgr-a', 'manager')
        pos_login(self.client, self.manager)

    def names(self, store):
        return list(ExpenseCategory.all_objects.filter(tenant_id=store.id).values_list('name', flat=True))

    def test_new_store_starts_with_the_default_list(self):
        self.assertEqual(sorted(self.names(self.a)), sorted(label for _, label in DEFAULT_CATEGORIES))
        self.assertEqual(len(self.names(self.b)), len(DEFAULT_CATEGORIES))

    def test_add_rename_and_delete(self):
        data = self.client.post('/expenses/categories/add/', {'name': '  Security   guard '}).json()
        self.assertTrue(data['ok'])
        self.assertEqual(data['name'], 'Security guard')
        pk = data['id']
        self.assertNotIn('Security guard', self.names(self.b))   # only this store's

        data = self.client.post(f'/expenses/categories/{pk}/edit/', {'name': 'Guard'}).json()
        self.assertEqual((data['ok'], data['name']), (True, 'Guard'))

        data = self.client.post(f'/expenses/categories/{pk}/delete/').json()
        self.assertTrue(data['ok'])
        self.assertNotIn('Guard', self.names(self.a))

    def test_names_are_unique_in_a_store_any_case(self):
        self.assertEqual(self.client.post('/expenses/categories/add/', {'name': 'rent'}).json(),
                         {'ok': False, 'error': 'Category already exists.'})
        water = ExpenseCategory.all_objects.get(tenant_id=self.a.id, name='Water')
        self.assertFalse(self.client.post(f'/expenses/categories/{water.pk}/edit/', {'name': 'RENT'}).json()['ok'])
        # Renaming to itself (a case change) is fine.
        self.assertTrue(self.client.post(f'/expenses/categories/{water.pk}/edit/', {'name': 'water'}).json()['ok'])
        self.assertFalse(self.client.post('/expenses/categories/add/', {'name': ' '}).json()['ok'])
        self.assertFalse(self.client.post('/expenses/categories/add/', {'name': 'x' * 61}).json()['ok'])

    def test_a_category_in_use_cannot_be_deleted(self):
        rent = ExpenseCategory.all_objects.get(tenant_id=self.a.id, name='Rent')
        Expense.all_objects.create(tenant_id=self.a.id, date=date(2026, 11, 1), category=rent, name='Rent',
                                   amount=Decimal('100'))
        data = self.client.post(f'/expenses/categories/{rent.pk}/delete/').json()
        self.assertFalse(data['ok'])
        self.assertIn('1 expense uses "Rent"', data['error'])
        self.assertTrue(ExpenseCategory.all_objects.filter(pk=rent.pk).exists())

    def test_page_lists_counts_and_new_categories_reach_the_expense_form(self):
        self.client.post('/expenses/categories/add/', {'name': 'Security guard'})
        page = self.client.get('/expenses/categories/')
        self.assertContains(page, 'Security guard')
        self.assertContains(page, 'Expense Categories')
        guard = ExpenseCategory.all_objects.get(tenant_id=self.a.id, name='Security guard')
        self.assertContains(self.client.get('/expenses/'), f'<option value="{guard.pk}">Security guard</option>')
        data = self.client.post('/expenses/add/', {'date': '2026-11-01', 'category': guard.pk, 'name': 'Guard',
                                                   'amount': '500', 'note': ''}).json()
        self.assertTrue(data['success'], data)
        self.assertEqual(data['expense']['category_label'], 'Security guard')

    def test_other_store_and_cashier_are_refused(self):
        theirs = ExpenseCategory.all_objects.get(tenant_id=self.b.id, name='Rent')
        self.assertEqual(self.client.post(f'/expenses/categories/{theirs.pk}/edit/', {'name': 'x'}).status_code, 404)
        self.assertEqual(self.client.post(f'/expenses/categories/{theirs.pk}/delete/').status_code, 404)
        # Another store's category can't be used on an expense either.
        data = self.client.post('/expenses/add/', {'date': '2026-11-01', 'category': theirs.pk, 'name': 'x',
                                                   'amount': '5', 'note': ''}).json()
        self.assertIn('category', data['errors'])
        self.client.logout()
        pos_login(self.client, make_user(self.a, 'cash-a', 'cashier'))
        self.assertEqual(self.client.get('/expenses/categories/').status_code, 302)
        self.client.post('/expenses/categories/add/', {'name': 'Sneaky'})
        self.assertNotIn('Sneaky', self.names(self.a))

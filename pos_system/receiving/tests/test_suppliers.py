from django.test import TestCase

from receiving.models import Supplier
from receiving.tests.helpers import make_supplier
from tenants.test_utils import make_tenant, make_user, pos_login


class SupplierPageTests(TestCase):
    databases = {'default', 'archive'}

    def setUp(self):
        self.tenant = make_tenant('store-a')
        self.manager = make_user(self.tenant, 'manager1', role='manager')
        pos_login(self.client, self.manager)

    def test_manager_adds_edits_and_deactivates(self):
        self.client.post('/receiving/suppliers/add/', {'name': 'Acme', 'contact_person': 'Ana', 'phone': '0917', 'note': ''})
        s = Supplier.all_objects.get(name='Acme')
        self.client.post(f'/receiving/suppliers/{s.pk}/edit/', {'name': 'Acme', 'contact_person': 'Ana', 'phone': '0999', 'note': ''})
        s.refresh_from_db()
        self.assertEqual(s.phone, '0999')
        self.client.post(f'/receiving/suppliers/{s.pk}/toggle/')
        s.refresh_from_db()
        self.assertFalse(s.is_active)
        self.client.post(f'/receiving/suppliers/{s.pk}/toggle/')
        s.refresh_from_db()
        self.assertTrue(s.is_active)

    def test_payment_term_saved_as_text_and_suggested(self):
        Supplier.all_objects.create(tenant_id=self.tenant.id, name='Old Co', payment_term='PDC 30 days')
        Supplier.all_objects.create(tenant_id=make_tenant('store-b').id, name='Theirs', payment_term='Secret')
        resp = self.client.get('/receiving/suppliers/add/')
        self.assertContains(resp, 'Contact person / agent')
        for term in ('Cash', 'GCash', 'PDC', 'PDC 30 days'):
            self.assertContains(resp, f'<option value="{term}">', html=True)
        self.assertNotContains(resp, 'Secret')
        self.client.post('/receiving/suppliers/add/', {'name': 'Acme', 'contact_person': 'Agent Ana',
                                                       'payment_term': '  gcash ', 'phone': '', 'note': ''})
        self.assertEqual(Supplier.all_objects.get(name='Acme').payment_term, 'gcash')
        resp = self.client.get('/receiving/suppliers/')
        self.assertContains(resp, 'Agent Ana')
        self.assertContains(resp, 'gcash')

    def test_duplicate_name_shows_error(self):
        make_supplier(self.tenant, 'Acme')
        resp = self.client.post('/receiving/suppliers/add/', {'name': 'acme ', 'contact_person': '', 'phone': '', 'note': ''})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'A supplier with this name already exists.')
        self.assertEqual(Supplier.all_objects.count(), 1)

    def test_stockman_cannot_manage_suppliers(self):
        stockman = make_user(self.tenant, 'stock1', can_access_receiving=True)
        self.client.post('/accounts/logout/')
        pos_login(self.client, stockman)
        self.assertEqual(self.client.get('/receiving/suppliers/').status_code, 302)
        resp = self.client.post('/receiving/suppliers/add/', {'name': 'Sneaky'})
        self.assertEqual(resp.status_code, 302)
        self.assertFalse(Supplier.all_objects.exists())

    def test_other_stores_supplier_is_404(self):
        theirs = make_supplier(make_tenant('store-b'), 'Bolt')
        self.assertEqual(self.client.get(f'/receiving/suppliers/{theirs.pk}/edit/').status_code, 404)

    def test_list_shows_inactive_marked(self):
        make_supplier(self.tenant, 'Old Co', is_active=False)
        resp = self.client.get('/receiving/suppliers/')
        self.assertContains(resp, 'Old Co')
        self.assertContains(resp, 'Inactive')

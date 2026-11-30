from decimal import Decimal

from django.db import IntegrityError, transaction
from django.db.models import ProtectedError
from django.test import TestCase
from django.utils import timezone

from receiving.models import Delivery, DeliveryLine, Supplier
from receiving.tests.helpers import make_delivery, make_supplier
from tenants.middleware import tenant_context
from tenants.models import Tenant
from tenants.test_utils import PASSWORD, make_platform_admin, make_product, make_tenant


class SupplierModelTests(TestCase):
    def setUp(self):
        self.a = make_tenant('store-a')
        self.b = make_tenant('store-b')

    def test_supplier_names_unique_per_store_ignoring_case(self):
        make_supplier(self.a, 'Acme')
        with self.assertRaises(IntegrityError), transaction.atomic():
            make_supplier(self.a, 'ACME')
        make_supplier(self.b, 'Acme')   # another store may use the same name

    def test_store_only_sees_its_own_suppliers(self):
        make_supplier(self.a, 'Acme')
        make_supplier(self.b, 'Bolt')
        with tenant_context(self.a.id):
            self.assertEqual(list(Supplier.objects.values_list('name', flat=True)), ['Acme'])


class DeliveryModelTests(TestCase):
    databases = {'default', 'archive'}

    def setUp(self):
        self.tenant = make_tenant('store-a')
        self.supplier = make_supplier(self.tenant)
        self.soap = make_product(self.tenant, 'Soap')
        self.rice = make_product(self.tenant, 'Rice')

    def test_total_cost_and_voided_flag(self):
        d = make_delivery(self.tenant, self.supplier, [(self.soap, 3, '10.00'), (self.rice, 2, '2.50')])
        with tenant_context(self.tenant.id):   # related rows are store-scoped
            self.assertEqual(d.total_cost, Decimal('35.00'))
        self.assertFalse(d.is_voided)
        d.voided_at = timezone.now()
        self.assertTrue(d.is_voided)

    def test_product_with_deliveries_cannot_be_deleted(self):
        make_delivery(self.tenant, self.supplier, [(self.soap, 1, '1.00')])
        with self.assertRaises(ProtectedError):
            self.soap.delete()

    def test_delete_store_removes_receiving_data(self):
        make_delivery(self.tenant, self.supplier, [(self.soap, 1, '1.00')])
        make_platform_admin()
        self.client.post('/platform/login/', {'username': 'platform', 'password': PASSWORD})
        self.client.post(f'/platform/store/{self.tenant.id}/delete/')
        self.assertFalse(Tenant.objects.filter(pk=self.tenant.pk).exists())
        self.assertFalse(Supplier.all_objects.exists())
        self.assertFalse(Delivery.all_objects.exists())
        self.assertFalse(DeliveryLine.all_objects.exists())

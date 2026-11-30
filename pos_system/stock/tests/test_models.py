from decimal import Decimal

from django.db import IntegrityError, transaction
from django.db.models import ProtectedError
from django.test import TestCase

from stock.models import StockAdjustment, StockCount, StockCountLine
from stock.tests.helpers import make_adjustment, make_count
from tenants.middleware import tenant_context
from tenants.models import Tenant
from tenants.test_utils import PASSWORD, make_platform_admin, make_product, make_tenant


class StockModelTests(TestCase):
    databases = {'default', 'archive'}

    def setUp(self):
        self.tenant = make_tenant('store-a')
        self.soap = make_product(self.tenant, 'Soap')
        self.rice = make_product(self.tenant, 'Rice')

    def test_adjustment_value(self):
        self.assertEqual(make_adjustment(self.tenant, self.soap, -3, cost='12.50').value, Decimal('37.50'))
        self.assertIsNone(make_adjustment(self.tenant, self.soap, -3).value)

    def test_count_line_difference(self):
        count = make_count(self.tenant, [self.soap, self.rice])
        with tenant_context(self.tenant.id):
            soap_line, rice_line = sorted(count.lines.all(), key=lambda l: l.product.name, reverse=True)
        soap_line.expected, soap_line.counted = 10, 7
        self.assertEqual(soap_line.difference, -3)
        self.assertTrue(soap_line.is_counted)
        self.assertIsNone(rice_line.difference)
        self.assertFalse(rice_line.is_counted)
        self.assertTrue(count.is_open)

    def test_one_line_per_product_per_count(self):
        count = make_count(self.tenant, [self.soap])
        with self.assertRaises(IntegrityError), transaction.atomic():
            StockCountLine.all_objects.create(tenant_id=self.tenant.id, count=count, product=self.soap)

    def test_products_with_adjustments_or_count_lines_cannot_be_deleted(self):
        make_adjustment(self.tenant, self.soap, -1)
        make_count(self.tenant, [self.rice])
        for product in (self.soap, self.rice):
            with self.assertRaises(ProtectedError):
                product.delete()

    def test_delete_store_removes_stock_data(self):
        count = make_count(self.tenant, [self.soap])
        make_adjustment(self.tenant, self.soap, -1, reason='count', count=count)
        make_platform_admin()
        self.client.post('/platform/login/', {'username': 'platform', 'password': PASSWORD})
        self.client.post(f'/platform/store/{self.tenant.id}/delete/')
        self.assertFalse(Tenant.objects.filter(pk=self.tenant.pk).exists())
        self.assertFalse(StockAdjustment.all_objects.exists())
        self.assertFalse(StockCount.all_objects.exists())
        self.assertFalse(StockCountLine.all_objects.exists())

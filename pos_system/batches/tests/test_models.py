from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from batches.models import Batch
from batches.tests.helpers import make_batch
from tenants.middleware import tenant_context
from tenants.test_utils import make_product, make_tenant


class BatchModelTests(TestCase):
    def setUp(self):
        self.tenant = make_tenant('store-a')
        self.product = make_product(self.tenant, 'Milk', stock=0)

    def test_batch_defaults_and_is_expired(self):
        today = timezone.localdate()
        b = make_batch(self.tenant, self.product, 5, expiry=today)
        self.assertTrue(b.is_expired)
        b.expiry_date = today + timedelta(days=1)
        self.assertFalse(b.is_expired)
        b.expiry_date = None
        self.assertFalse(b.is_expired)
        self.assertEqual(b.quantity_received, 5)
        self.assertEqual(b.source, 'opening')

    def test_batch_is_tenant_scoped(self):
        make_batch(self.tenant, self.product, 5)
        other = make_tenant('store-b')
        with tenant_context(other.id):
            self.assertEqual(Batch.objects.count(), 0)
        with tenant_context(self.tenant.id):
            self.assertEqual(Batch.objects.count(), 1)

    def test_product_defaults_untracked(self):
        self.assertFalse(self.product.track_batches)
        self.assertIsNone(self.product.expiring_soon_days)

    def test_tenant_expiring_soon_default_is_30(self):
        self.assertEqual(self.tenant.expiring_soon_days, 30)

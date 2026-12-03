"""Store settings: the platform admin sets each store's tax (VAT rate or non-VAT) and its
default low-stock level. Receipts follow the tax each sale was rung with."""
from datetime import timedelta
from decimal import Decimal

from django.test import TestCase
from django.utils import timezone

from archive.models import ArchivedSale
from archive.services import archive_store
from products.models import Product
from products.stock_levels import needs_reorder_filter
from sales.models import Sale
from sales.tax import rate_text
from tenants.middleware import tenant_context
from tenants.models import Tenant
from tenants.test_utils import (PASSWORD, make_platform_admin, make_product, make_tenant, make_user,
                                pos_login, sale_post)

BOTH_DBS = {'default', 'archive'}


class ReceiptTaxTests(TestCase):
    def setUp(self):
        self.tenant = make_tenant('store-a')
        self.cashier = make_user(self.tenant, 'cash1')
        self.product = make_product(self.tenant, price='112.00', stock=50)
        pos_login(self.client, self.cashier)

    def ring(self):
        self.client.post('/new/', sale_post([(self.product, 1, '112.00')], cash_tendered='112.00',
                                            change_given='0.00'))
        return Sale.all_objects.filter(tenant_id=self.tenant.id).latest('pk')

    def settings(self, **fields):
        Tenant.objects.filter(pk=self.tenant.pk).update(**fields)

    def test_vat_store_receipt_breaks_out_the_vat(self):
        sale = self.ring()
        self.assertEqual((sale.tax_type, sale.vat_rate), ('vat', Decimal('12.00')))
        resp = self.client.get(f'/receipt/{sale.pk}/')
        self.assertContains(resp, 'VAT (12%)')
        self.assertContains(resp, '₱100.00')   # VATable sale: 112 / 1.12
        self.assertContains(resp, '₱12.00')    # VAT

    def test_store_rate_is_used(self):
        self.settings(vat_rate=Decimal('10.00'))
        sale = self.ring()
        resp = self.client.get(f'/receipt/{sale.pk}/')
        self.assertContains(resp, 'VAT (10%)')
        self.assertContains(resp, '₱101.82')   # 112 / 1.10

    def test_non_vat_store_receipt_has_no_vat_lines(self):
        self.settings(tax_type='non_vat')
        sale = self.ring()
        self.assertEqual(sale.tax_type, 'non_vat')
        resp = self.client.get(f'/receipt/{sale.pk}/')
        self.assertNotContains(resp, 'VATable sale')
        self.assertNotContains(resp, 'VAT (')

    def test_changing_the_setting_never_alters_an_old_receipt(self):
        old = self.ring()
        self.settings(tax_type='non_vat')
        self.assertContains(self.client.get(f'/receipt/{old.pk}/'), 'VAT (12%)')
        self.settings(tax_type='vat', vat_rate=Decimal('10.00'))
        self.assertContains(self.client.get(f'/receipt/{old.pk}/'), 'VAT (12%)')

    def test_rate_text(self):
        self.assertEqual([rate_text(Decimal(r)) for r in ('12.00', '12.50', '0.00', '7.25')],
                         ['12', '12.5', '0', '7.25'])


class ArchivedReceiptTaxTests(TestCase):
    databases = BOTH_DBS

    def setUp(self):
        self.tenant = make_tenant('store-a')
        Tenant.objects.filter(pk=self.tenant.pk).update(retention_days=90)
        self.tenant.refresh_from_db()
        self.cashier = make_user(self.tenant, 'cash1')
        self.product = make_product(self.tenant, price='112.00', stock=50)
        pos_login(self.client, self.cashier)

    def archived(self, **tax):
        self.client.post('/new/', sale_post([(self.product, 1, '112.00')], cash_tendered='112.00',
                                            change_given='0.00'))
        sale = Sale.all_objects.filter(tenant_id=self.tenant.id).latest('pk')
        Sale.all_objects.filter(pk=sale.pk).update(created_at=timezone.now() - timedelta(days=120), **tax)
        archive_store(self.tenant)
        return ArchivedSale.all_objects.get(pk=sale.pk)

    def test_archiving_keeps_the_tax(self):
        copy = self.archived(vat_rate=Decimal('10.00'))
        self.assertEqual((copy.tax_type, copy.vat_rate), ('vat', Decimal('10.00')))
        self.assertContains(self.client.get(f'/archive/{copy.pk}/receipt/'), 'VAT (10%)')

    def test_archived_non_vat_receipt_has_no_vat_lines(self):
        copy = self.archived(tax_type='non_vat')
        resp = self.client.get(f'/archive/{copy.pk}/receipt/')
        self.assertEqual(resp.status_code, 200)
        self.assertNotContains(resp, 'VATable sale')


class DefaultLowStockLevelTests(TestCase):
    def setUp(self):
        self.tenant = make_tenant('store-a')
        self.other = make_tenant('store-b')
        Tenant.objects.filter(pk=self.tenant.pk).update(default_reorder_level=20)
        self.plain = make_product(self.tenant, name='Noodles', stock=15)            # no level of its own
        self.own = make_product(self.tenant, name='Hammer', stock=15)
        Product.all_objects.filter(pk=self.own.pk).update(reorder_level=3)
        self.own.refresh_from_db()
        self.elsewhere = make_product(self.other, name='Noodles', stock=15)

    def test_product_without_a_level_uses_the_store_default(self):
        self.assertEqual(self.plain.effective_reorder_level, 20)
        self.assertEqual(self.plain.stock_band, 'low')
        self.assertTrue(self.plain.needs_reorder)
        self.assertEqual(self.plain.suggested_order, 25)   # up to twice the level

    def test_own_level_still_wins(self):
        self.assertEqual(self.own.effective_reorder_level, 3)
        self.assertEqual(self.own.stock_band, 'in')

    def test_other_store_keeps_its_own_default(self):
        self.assertEqual(self.elsewhere.effective_reorder_level, 5)
        self.assertEqual(self.elsewhere.stock_band, 'in')

    def test_queryset_rule_matches(self):
        with tenant_context(self.tenant.id):
            self.assertEqual(list(Product.objects.filter(needs_reorder_filter())), [self.plain])
        with tenant_context(self.other.id):
            self.assertEqual(list(Product.objects.filter(needs_reorder_filter())), [])

    def test_till_and_restock_list_use_it(self):
        pos_login(self.client, make_user(self.tenant, 'mgr', role='manager'))
        self.assertContains(self.client.get('/new/'), '15 left')   # Noodles shows as low on the till
        restock = self.client.get('/receiving/restock/')
        self.assertContains(restock, 'Noodles')
        self.assertNotContains(restock, 'Hammer')
        Tenant.objects.filter(pk=self.tenant.pk).update(default_reorder_level=5)
        self.assertNotContains(self.client.get('/new/'), '15 left')
        self.assertNotContains(self.client.get('/receiving/restock/'), 'Noodles')

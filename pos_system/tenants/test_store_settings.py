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


class PlatformStoreSettingsTests(TestCase):
    databases = BOTH_DBS   # the store page shows archive figures

    def setUp(self):
        self.tenant = make_tenant('store-a')
        self.other = make_tenant('store-b')
        make_platform_admin()
        self.client.post('/platform/login/', {'username': 'platform', 'password': PASSWORD})
        self.url = f'/platform/store/{self.tenant.id}/settings/'

    def save(self, **fields):
        data = {'tax_type': 'vat', 'vat_rate': '12', 'default_reorder_level': '5', **fields}
        return self.client.post(self.url, data, follow=True)

    def test_defaults_are_the_old_fixed_rules(self):
        self.assertEqual((self.tenant.tax_type, self.tenant.vat_rate, self.tenant.default_reorder_level),
                         ('vat', Decimal('12.00'), 5))

    def test_store_page_shows_the_card(self):
        resp = self.client.get(f'/platform/store/{self.tenant.id}/')
        self.assertContains(resp, 'Store settings')
        self.assertContains(resp, 'name="vat_rate"')
        self.assertContains(resp, 'name="default_reorder_level"')

    def test_saving_vat_rate_and_level(self):
        resp = self.save(vat_rate='12.5', default_reorder_level='20')
        self.assertContains(resp, 'Store settings saved.')
        self.tenant.refresh_from_db()
        self.assertEqual((self.tenant.tax_type, self.tenant.vat_rate, self.tenant.default_reorder_level),
                         ('vat', Decimal('12.50'), 20))
        other = Tenant.objects.get(pk=self.other.pk)
        self.assertEqual((other.vat_rate, other.default_reorder_level), (Decimal('12.00'), 5))

    def test_non_vat_keeps_the_last_rate(self):
        self.save(vat_rate='10')
        self.save(tax_type='non_vat', vat_rate='not used')
        self.tenant.refresh_from_db()
        self.assertEqual((self.tenant.tax_type, self.tenant.vat_rate), ('non_vat', Decimal('10.00')))

    def test_bad_values_are_refused_and_nothing_saves(self):
        for fields, message in [
            ({'tax_type': 'bogus'}, 'Choose VAT-registered or Non-VAT.'),
            ({'vat_rate': '101'}, 'Enter a VAT rate from 0 to 100, with at most 2 decimals.'),
            ({'vat_rate': '12.345'}, 'Enter a VAT rate from 0 to 100, with at most 2 decimals.'),
            ({'vat_rate': 'abc'}, 'Enter a VAT rate from 0 to 100, with at most 2 decimals.'),
            ({'vat_rate': '-1'}, 'Enter a VAT rate from 0 to 100, with at most 2 decimals.'),
            ({'default_reorder_level': '-1'}, 'Enter a low-stock level from 0 to 999,999, as a whole number.'),
            ({'default_reorder_level': '1.5'}, 'Enter a low-stock level from 0 to 999,999, as a whole number.'),
        ]:
            with self.subTest(fields=fields):
                resp = self.save(**{'default_reorder_level': '30', **fields})
                self.assertContains(resp, message)
                self.tenant.refresh_from_db()
                self.assertEqual((self.tenant.tax_type, self.tenant.vat_rate, self.tenant.default_reorder_level),
                                 ('vat', Decimal('12.00'), 5))

    def test_store_staff_cannot_change_it(self):
        self.client.logout()
        pos_login(self.client, make_user(self.tenant, 'mgr', role='manager'))
        self.client.post(self.url, {'tax_type': 'non_vat', 'default_reorder_level': '50'})
        self.tenant.refresh_from_db()
        self.assertEqual((self.tenant.tax_type, self.tenant.default_reorder_level), ('vat', 5))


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


class StorePageLayoutTests(TestCase):
    databases = BOTH_DBS

    def setUp(self):
        self.tenant = make_tenant('store-a')
        make_platform_admin()
        self.client.post('/platform/login/', {'username': 'platform', 'password': PASSWORD})
        self.page = f'/platform/store/{self.tenant.id}/'

    def test_page_has_the_four_tabs_with_every_section(self):
        resp = self.client.get(self.page)
        for tab in ('users', 'settings', 'data', 'details'):
            self.assertContains(resp, f'id="tab-{tab}"')
            self.assertContains(resp, f'id="panel-{tab}"')
        for card in ('Users', 'Payment options', 'Store settings', 'Data retention', 'Store details', 'Store status'):
            self.assertContains(resp, card)

    def test_saves_come_back_to_their_tab(self):
        resp = self.client.post(f'{self.page}settings/',
                                {'tax_type': 'vat', 'vat_rate': '12', 'default_reorder_level': '5'})
        self.assertEqual(resp['Location'], f'{self.page}#settings')
        resp = self.client.post(f'{self.page}payments/', {'method': ['gcash']})
        self.assertEqual(resp['Location'], f'{self.page}#settings')
        resp = self.client.post(f'/platform/store/{self.tenant.id}/archive/')
        self.assertIn('#data', resp['Location'])


class UserMenuPinLinkTests(TestCase):
    """The discount PIN belongs to the store screens; the platform menu doesn't offer it."""
    databases = BOTH_DBS

    def test_platform_menu_has_no_pin_link(self):
        make_tenant('store-a')
        make_platform_admin()
        self.client.post('/platform/login/', {'username': 'platform', 'password': PASSWORD})
        self.assertNotContains(self.client.get('/platform/'), 'My discount PIN')

    def test_store_manager_still_has_it(self):
        tenant = make_tenant('store-a')
        pos_login(self.client, make_user(tenant, 'mgr', role='manager'))
        self.assertContains(self.client.get('/new/'), 'My discount PIN')

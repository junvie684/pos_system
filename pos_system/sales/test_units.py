"""Selling in units (a case of 24 soaps) at the till, on held sales and on the receipt."""
from decimal import Decimal

from django.test import TestCase

from products.models import Product, ProductUnit
from products.units import UNAVAILABLE
from sales.models import RefundItem, Sale, SaleItem
from tenants.middleware import tenant_context
from tenants.test_utils import make_product, make_sale, make_tenant, make_user, pos_login, sale_post

CASE_BARCODE = '4800000000999'


def unit_post(lines, **kwargs):
    """lines: (product, qty, unit or None); sale_post plus each line's items-N-unit and,
    for unit lines, the items-N-factor the cart showed (the unit's factor as passed)."""
    data = sale_post([(product, qty, '0') for product, qty, _ in lines], **kwargs)
    for i, (_, _, unit) in enumerate(lines):
        data[f'items-{i}-unit'] = str(unit.pk) if unit else ''
        if unit:
            data[f'items-{i}-factor'] = str(unit.factor)
    return data


class UnitSaleTestBase(TestCase):
    def setUp(self):
        self.tenant = make_tenant('store-a')
        self.cashier = make_user(self.tenant, 'cashier1')
        self.soap = make_product(self.tenant, name='Soap', price='25.00', stock=50)
        Product.all_objects.filter(pk=self.soap.pk).update(cost=Decimal('10.4167'))
        self.case = ProductUnit.all_objects.create(
            tenant_id=self.tenant.id, product=self.soap, name='Case', factor=24,
            price=Decimal('500.00'), barcode=CASE_BARCODE)
        pos_login(self.client, self.cashier)

    def sale_total(self):
        with tenant_context(self.tenant.id):
            return Sale.objects.get().total

    def stock(self, product=None):
        return Product.all_objects.get(pk=(product or self.soap).pk).stock


class SellInUnitsTests(UnitSaleTestBase):
    def test_sell_a_case(self):
        self.client.post('/new/', unit_post([(self.soap, 1, self.case)], cash_tendered='500.00'))
        self.assertEqual(self.stock(), 26)
        item = SaleItem.all_objects.get()
        self.assertEqual((item.quantity, item.unit_id, item.unit_name, item.unit_factor, item.base_quantity),
                         (1, self.case.pk, 'Case', 24, 24))
        self.assertEqual(item.unit_price, Decimal('500.00'))
        self.assertEqual(item.unit_cost, Decimal('250.00'))
        self.assertEqual(self.sale_total(), Decimal('500.00'))

    def test_base_line_snapshots_the_base_unit(self):
        self.client.post('/new/', unit_post([(self.soap, 2, None)], cash_tendered='50.00'))
        item = SaleItem.all_objects.get()
        self.assertEqual((item.unit_id, item.unit_name, item.unit_factor, item.base_quantity),
                         (None, 'piece', 1, 2))
        self.assertEqual((item.unit_price, item.unit_cost), (Decimal('25.00'), Decimal('10.42')))

    def test_base_and_case_share_stock(self):
        resp = self.client.post('/new/', unit_post(
            [(self.soap, 1, self.case), (self.soap, 30, None)], cash_tendered='1250.00'), follow=True)
        self.assertContains(resp, 'requested 54 pieces, only 50 in stock')
        self.assertFalse(Sale.all_objects.exists())
        self.assertFalse(SaleItem.all_objects.exists())
        self.assertEqual(self.stock(), 50)

    def test_case_and_pieces_are_two_lines(self):
        self.client.post('/new/', unit_post(
            [(self.soap, 1, self.case), (self.soap, 20, None), (self.soap, 6, None)], cash_tendered='1150.00'))
        self.assertEqual(self.stock(), 0)
        lines = sorted(SaleItem.all_objects.values_list('unit_name', 'quantity', 'base_quantity'))
        self.assertEqual(lines, [('Case', 1, 24), ('piece', 26, 26)])
        self.assertEqual(self.sale_total(), Decimal('1150.00'))

    def test_foreign_or_inactive_unit_refused(self):
        rice = make_product(self.tenant, name='Rice', price='50.00', stock=500)
        sack = ProductUnit.all_objects.create(
            tenant_id=self.tenant.id, product=rice, name='Sack', factor=25, price=Decimal('1200.00'))
        resp = self.client.post('/new/', unit_post([(self.soap, 1, sack)], cash_tendered='1200.00'), follow=True)
        self.assertContains(resp, UNAVAILABLE)

        ProductUnit.all_objects.filter(pk=self.case.pk).update(is_active=False)
        resp = self.client.post('/new/', unit_post([(self.soap, 1, self.case)], cash_tendered='500.00'), follow=True)
        self.assertContains(resp, UNAVAILABLE)

        data = unit_post([(self.soap, 1, None)], cash_tendered='25.00')
        data['items-0-unit'] = 'case'
        resp = self.client.post('/new/', data, follow=True)
        self.assertContains(resp, UNAVAILABLE)

        self.assertFalse(Sale.all_objects.exists())
        self.assertEqual((self.stock(), self.stock(rice)), (50, 500))

    def test_factor_edited_after_the_cart_was_built_is_refused(self):
        data = unit_post([(self.soap, 1, self.case)], cash_tendered='500.00')   # cart showed 24
        ProductUnit.all_objects.filter(pk=self.case.pk).update(factor=12)
        resp = self.client.post('/new/', data, follow=True)
        self.assertContains(resp, UNAVAILABLE)
        self.assertFalse(Sale.all_objects.exists())
        self.assertEqual(self.stock(), 50)

    def test_unit_line_without_its_factor_is_refused(self):
        data = unit_post([(self.soap, 1, self.case)], cash_tendered='500.00')
        del data['items-0-factor']
        resp = self.client.post('/new/', data, follow=True)
        self.assertContains(resp, UNAVAILABLE)
        self.assertFalse(Sale.all_objects.exists())
        self.assertEqual(self.stock(), 50)


class TillUnitsTests(UnitSaleTestBase):
    def test_unit_barcode_in_payload_and_lookup(self):
        [hit] = self.client.get('/api/products/', {'barcode': CASE_BARCODE}).json()['products']
        self.assertEqual(hit['id'], self.soap.pk)
        self.assertEqual(hit['scan_unit'], self.case.pk)
        self.assertEqual(hit['base_unit'], 'piece')
        self.assertEqual(hit['units'], [{'id': self.case.pk, 'name': 'Case', 'factor': 24,
                                         'price': '500.00', 'barcode': CASE_BARCODE}])

        Product.all_objects.filter(pk=self.soap.pk).update(barcode='4800000000111')
        [hit] = self.client.get('/api/products/', {'barcode': '4800000000111'}).json()['products']
        self.assertIsNone(hit.get('scan_unit'))

        ProductUnit.all_objects.filter(pk=self.case.pk).update(is_active=False)
        self.assertEqual(self.client.get('/api/products/', {'barcode': CASE_BARCODE}).json()['products'], [])

    def test_grid_cards_carry_units_only_when_the_product_has_some(self):
        plain = make_product(self.tenant, name='Candle', price='15.00', stock=5)
        page = self.client.get('/new/').content.decode()
        soap_card = page[page.index(f'data-id="{self.soap.pk}"'):][:900]
        plain_card = page[page.index(f'data-id="{plain.pk}"'):][:900]
        self.assertIn('data-units=', soap_card)
        self.assertIn(CASE_BARCODE, soap_card)
        self.assertNotIn('data-units=', plain_card.split('</button>')[0])

    def test_held_sale_keeps_unit(self):
        self.client.post('/new/', unit_post([(self.soap, 1, self.case)], status='pending'))
        held = Sale.all_objects.get(status='pending')
        self.assertEqual(self.stock(), 50)

        ctx = self.client.get(f'/pending/{held.pk}/resume/').context
        [line] = ctx['pending_cart']
        self.assertEqual((line['product_id'], line['unit_id'], line['unit_name'], line['factor']),
                         (str(self.soap.pk), self.case.pk, 'Case', 24))
        self.assertEqual((line['quantity'], line['unit_price'], line['price_changed']), (1, 500.0, False))

        ProductUnit.all_objects.filter(pk=self.case.pk).update(is_active=False)
        ctx = self.client.get(f'/pending/{held.pk}/resume/').context
        self.assertEqual(ctx['pending_cart'], [])
        self.assertEqual(ctx['pending_removed'], ['Soap (Case)'])

    def test_factor_edited_while_held_removes_the_line(self):
        self.client.post('/new/', unit_post([(self.soap, 1, self.case), (self.soap, 2, None)], status='pending'))
        held = Sale.all_objects.get(status='pending')
        ProductUnit.all_objects.filter(pk=self.case.pk).update(factor=12)
        ctx = self.client.get(f'/pending/{held.pk}/resume/').context
        self.assertEqual([(line['unit_name'], line['quantity']) for line in ctx['pending_cart']], [('piece', 2)])
        self.assertEqual(ctx['pending_removed'], ['Soap (Case)'])

    def test_completing_a_held_case_deducts_its_base_quantity(self):
        self.client.post('/new/', unit_post([(self.soap, 1, self.case)], status='pending'))
        held = Sale.all_objects.get(status='pending')
        self.client.post(f'/pending/{held.pk}/resume/', unit_post([(self.soap, 1, self.case)], cash_tendered='500.00'))
        held.refresh_from_db()
        self.assertEqual(held.status, 'completed')
        self.assertEqual(self.stock(), 26)

    def test_receipt_shows_unit_only_when_needed(self):
        self.client.post('/new/', unit_post([(self.soap, 1, self.case), (self.soap, 2, None)], cash_tendered='550.00'))
        receipt = self.client.get(f'/receipt/{Sale.all_objects.get().pk}/').content.decode()
        self.assertIn('1 Case × ₱500.00', receipt)
        self.assertIn('2 piece × ₱25.00', receipt)

        ProductUnit.all_objects.filter(pk=self.case.pk).update(factor=12)   # history keeps 24
        receipt = self.client.get(f'/receipt/{Sale.all_objects.get().pk}/').content.decode()
        self.assertIn('1 Case × ₱500.00', receipt)
        item = SaleItem.all_objects.get(unit_name='Case')
        self.assertEqual((item.unit_factor, item.base_quantity), (24, 24))

        candle = make_product(self.tenant, name='Candle', price='15.00', stock=5)
        sale = make_sale(self.tenant, self.cashier, candle, qty=2)
        receipt = self.client.get(f'/receipt/{sale.pk}/').content.decode()
        self.assertIn('<div class="item-sub fig">2 × ₱15.00</div>', receipt)

    def test_best_sellers_rank_by_base_quantity(self):
        rice = make_product(self.tenant, name='Rice', price='50.00', stock=500)
        cases = Sale.all_objects.create(tenant_id=self.tenant.id, cashier=self.cashier, status='completed')
        SaleItem.all_objects.create(tenant_id=self.tenant.id, sale=cases, product=self.soap, quantity=2,
                                    unit=self.case, unit_name='Case', unit_factor=24,
                                    unit_price=Decimal('500.00'))
        make_sale(self.tenant, self.cashier, rice, qty=30)
        products = self.client.get('/new/').context['products']
        self.assertEqual([(p.name, p.best_rank) for p in products[:2]], [('Soap', 1), ('Rice', 2)])


class RefundUnitsTests(UnitSaleTestBase):
    databases = {'default', 'archive'}

    def setUp(self):
        super().setUp()
        self.manager = make_user(self.tenant, 'manager1', role='manager')
        self.client.post('/new/', unit_post([(self.soap, 2, self.case)], cash_tendered='1000.00'))
        self.client.logout()
        pos_login(self.client, self.manager)
        self.item = SaleItem.all_objects.get()
        self.url = f'/refund/{self.item.sale_id}/'

    def refund(self, qty, restock=True):
        data = {f'qty_{self.item.pk}': str(qty)}
        if restock:
            data[f'restock_{self.item.pk}'] = 'on'
        return self.client.post(self.url, data, follow=True)

    def test_refund_a_case_restocks_24(self):
        self.assertEqual(self.stock(), 2)
        self.refund(1)
        self.assertEqual(self.stock(), 26)
        refund_item = RefundItem.all_objects.get()
        self.assertEqual((refund_item.quantity, refund_item.base_quantity), (1, 24))

    def test_refund_uses_snapshot_factor(self):
        ProductUnit.all_objects.filter(pk=self.case.pk).update(factor=12)
        self.refund(1)
        self.assertEqual(self.stock(), 26)
        self.assertEqual(RefundItem.all_objects.get().base_quantity, 24)

    def test_refund_without_restock_leaves_stock(self):
        self.refund(1, restock=False)
        self.assertEqual(self.stock(), 2)

    def test_refund_page_shows_unit(self):
        resp = self.client.get(self.url)
        self.assertContains(resp, '2 Case')


class BaseChangedTests(UnitSaleTestBase):
    """A base-unit line built before the base changed (split kilo -> ½ kilo) is refused."""
    databases = {'default', 'archive'}

    def setUp(self):
        super().setUp()
        self.manager = make_user(self.tenant, 'manager1', role='manager')
        rice = make_product(self.tenant, name='Rice', price='50.00', stock=10)
        Product.all_objects.filter(pk=rice.pk).update(base_unit='kilo')
        self.rice = Product.all_objects.get(pk=rice.pk)

    def cart(self, **kwargs):
        """A till cart of 2 kilos of rice, as the cart posts it (with the base it showed)."""
        data = unit_post([(self.rice, 2, None)], cash_tendered='100.00', **kwargs)
        data['items-0-base'] = 'kilo'
        return data

    def split(self):
        from products.split import split_base_unit
        split_base_unit(self.rice, new_base='½ kilo', factor=2, user=self.manager)

    def test_base_line_built_before_a_split_is_refused(self):
        data = self.cart()
        self.split()
        resp = self.client.post('/new/', data, follow=True)
        self.assertContains(resp, UNAVAILABLE)
        self.assertFalse(Sale.all_objects.exists())
        self.assertFalse(SaleItem.all_objects.exists())
        self.assertEqual(self.stock(self.rice), 20)

    def test_base_line_with_the_current_base_sells(self):
        self.client.post('/new/', self.cart())
        self.assertEqual(self.stock(self.rice), 8)

    def test_completing_a_held_sale_after_a_split_is_refused(self):
        self.client.post('/new/', self.cart(status='pending'))
        held = Sale.all_objects.get(status='pending')
        data = self.cart()   # the resumed cart, built before the split
        self.split()
        resp = self.client.post(f'/pending/{held.pk}/resume/', data, follow=True)
        self.assertContains(resp, UNAVAILABLE)
        held.refresh_from_db()
        self.assertEqual(held.status, 'pending')
        self.assertEqual(self.stock(self.rice), 20)

    def test_held_base_line_whose_base_changed_is_removed(self):
        self.client.post('/new/', self.cart(status='pending'))
        held = Sale.all_objects.get(status='pending')
        [line] = self.client.get(f'/pending/{held.pk}/resume/').context['pending_cart']
        self.assertEqual(line['base_name'], 'kilo')

        Product.all_objects.filter(pk=self.rice.pk).update(base_unit='gram')
        ctx = self.client.get(f'/pending/{held.pk}/resume/').context
        self.assertEqual(ctx['pending_cart'], [])
        self.assertEqual(ctx['pending_removed'], ['Rice (kilo)'])


class HistoryUnitsTests(UnitSaleTestBase):
    databases = {'default', 'archive'}

    def test_lists_name_the_unit_of_a_case(self):
        self.client.post('/new/', unit_post([(self.soap, 1, self.case), (self.soap, 2, None)], status='pending'))
        held = Sale.all_objects.get()
        for url in ('/pending/', f'/pending/{held.pk}/delete/'):
            page = self.client.get(url).content.decode()
            self.assertIn('×1 Case', page, url)
            self.assertIn('×2<', page.replace(' ', '').replace('\n', '').replace('\r', ''), url)
            self.assertNotIn('×2 piece', page, url)

    def test_history_names_the_unit_of_a_case(self):
        self.client.post('/new/', unit_post([(self.soap, 1, self.case)], cash_tendered='500.00'))
        manager = make_user(self.tenant, 'manager1', role='manager')
        self.client.logout()
        pos_login(self.client, manager)
        self.assertContains(self.client.get('/history/'), '×1 Case')

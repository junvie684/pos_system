"""Checkout records discounts: the server prices every peso and checks approval."""
from decimal import Decimal
from unittest import mock

from django.contrib.messages import get_messages
from django.test import TestCase

from accounts.models import UserProfile
from products.models import Product
from sales.models import REASONS, DiscountPinAttempt, Sale, SaleDiscount, SaleItem
from sales.pins import set_pin
from tenants.middleware import tenant_context
from tenants.test_utils import make_product, make_sale, make_tenant, make_user, pos_login, sale_post

KEY = '6f1c7a52-0d4e-4c55-9a43-1f0a5d6f3b21'


def line_disc(data, i, kind, value, reason='promo', note=''):
    data.update({f'items-{i}-disc_kind': kind, f'items-{i}-disc_value': value,
                 f'items-{i}-disc_reason': reason, f'items-{i}-disc_note': note})
    return data


def sale_disc(data, kind, value, reason='promo', note=''):
    data.update({'sale_disc_kind': kind, 'sale_disc_value': value,
                 'sale_disc_reason': reason, 'sale_disc_note': note})
    return data


class DiscountCheckoutTests(TestCase):
    def setUp(self):
        # Store limits: defaults 10% / P100.00.
        self.tenant = make_tenant('store-a')
        self.cashier = make_user(self.tenant, 'cash')
        self.other_cashier = make_user(self.tenant, 'cash2')
        self.manager = make_user(self.tenant, 'mgr', role='manager')
        set_pin(UserProfile.all_objects.get(user=self.manager), '1234')
        self.product = make_product(self.tenant, name='Rice', price='100.00', stock=10)
        self.soap = make_product(self.tenant, name='Soap', price='50.00', stock=10)

    def post(self, data, url='/new/'):
        return self.client.post(url, data)

    def total(self, sale):
        with tenant_context(self.tenant.id):
            return sale.total

    def messages(self, resp):
        return [str(m) for m in get_messages(resp.wsgi_request)]

    def one_line(self, kind, value, **kw):
        return line_disc(sale_post([(self.product, 1, '100.00')], **kw), 0, kind, value)

    # ── allowed without a PIN ──
    def test_small_discount_needs_no_pin(self):
        pos_login(self.client, self.cashier)
        self.post(self.one_line('percent', '5', cash_tendered='100.00'))
        sale = Sale.all_objects.get()
        item = SaleItem.all_objects.get(sale=sale)
        self.assertEqual(item.discount, Decimal('5.00'))
        self.assertEqual(self.total(sale), Decimal('95.00'))
        self.assertEqual(sale.change_given, Decimal('5.00'))
        disc = SaleDiscount.all_objects.get()
        self.assertEqual((disc.sale_item_id, disc.kind, disc.value, disc.amount, disc.reason),
                         (item.pk, 'percent', Decimal('5.00'), Decimal('5.00'), 'promo'))
        self.assertEqual(disc.given_by, self.cashier)
        self.assertIsNone(disc.approved_by)
        self.assertFalse(DiscountPinAttempt.all_objects.exists())

    # ── over the limit ──
    def test_over_limit_without_approver_refused(self):
        pos_login(self.client, self.cashier)
        resp = self.post(self.one_line('percent', '20', cash_tendered='100.00'))
        self.assertFalse(Sale.all_objects.exists())
        self.assertIn("This discount needs a manager's PIN.", self.messages(resp))
        self.assertEqual(Product.all_objects.get(pk=self.product.pk).stock, 10)

    def test_over_limit_with_right_pin_records_approver(self):
        pos_login(self.client, self.cashier)
        data = self.one_line('percent', '20', cash_tendered='100.00')
        data.update(approver=str(self.manager.pk), approver_pin='1234')
        self.post(data)
        sale = Sale.all_objects.get()
        self.assertEqual(self.total(sale), Decimal('80.00'))
        self.assertEqual(sale.change_given, Decimal('20.00'))
        disc = SaleDiscount.all_objects.get()
        self.assertEqual(disc.approved_by, self.manager)
        self.assertEqual(disc.given_by, self.cashier)

    def test_wrong_pin_keeps_cart_and_discounts(self):
        pos_login(self.client, self.cashier)
        data = sale_disc(self.one_line('percent', '20', cash_tendered='100.00'), 'amount', '1')
        data.update(approver=str(self.manager.pk), approver_pin='9999')
        resp = self.post(data)
        self.assertFalse(Sale.all_objects.exists())
        self.assertIn('Wrong PIN.', self.messages(resp))
        session = self.client.session
        cart = session['preserved_cart']
        self.assertEqual(cart[0]['disc_value'], '20')
        self.assertEqual(cart[0]['disc_kind'], 'percent')
        self.assertEqual(cart[0]['disc_reason'], 'promo')
        self.assertEqual(session['preserved_sale_discount'],
                         {'disc_kind': 'amount', 'disc_value': '1', 'disc_reason': 'promo', 'disc_note': ''})
        # The failed try survives the refused checkout.
        self.assertEqual(DiscountPinAttempt.all_objects.filter(succeeded=False).count(), 1)
        # And the till gets it back once.
        page = self.client.get('/new/')
        self.assertEqual(page.context['preserved_sale_discount']['disc_value'], '1')
        self.assertEqual(page.context['preserved_cart'][0]['disc_value'], '20')

    def test_manager_rings_up_without_pin(self):
        pos_login(self.client, self.manager)
        self.post(self.one_line('percent', '50', cash_tendered='50.00'))
        sale = Sale.all_objects.get()
        self.assertEqual(self.total(sale), Decimal('50.00'))
        disc = SaleDiscount.all_objects.get()
        self.assertEqual(disc.given_by, self.manager)
        self.assertIsNone(disc.approved_by)
        self.assertFalse(DiscountPinAttempt.all_objects.exists())

    def test_freebie_line_needs_pin_and_zero_sale_is_allowed(self):
        pos_login(self.client, self.cashier)
        data = self.one_line('percent', '100', cash_tendered='0')
        resp = self.post(data)
        self.assertFalse(Sale.all_objects.exists())
        self.assertIn("This discount needs a manager's PIN.", self.messages(resp))
        data.update(approver=str(self.manager.pk), approver_pin='1234')
        self.post(data)
        sale = Sale.all_objects.get()
        self.assertEqual(self.total(sale), Decimal('0.00'))
        self.assertTrue(sale.or_number)

    def test_price_drop_before_the_locks_needs_approval_again(self):
        # P10 off P100 is at the limit (10%); if the price drops to P50 before the
        # sale is written, it's 20% and the unapproved discount must be refused.
        from sales import views
        real = views._discount_math

        def price_drops_after_precheck(*args):
            result = real(*args)
            Product.all_objects.filter(pk=self.product.pk).update(price=Decimal('50.00'))
            return result

        pos_login(self.client, self.cashier)
        calls = iter([price_drops_after_precheck, real])
        with mock.patch.object(views, '_discount_math', side_effect=lambda *a: next(calls)(*a)):
            resp = self.post(self.one_line('amount', '10', cash_tendered='100.00'))
        self.assertFalse(Sale.all_objects.exists())
        self.assertIn('Prices changed. Check the discount and try again.', self.messages(resp))
        self.assertEqual(Product.all_objects.get(pk=self.product.pk).stock, 10)

    # ── whole-sale discount ──
    def test_whole_sale_discount_spread_into_lines(self):
        pos_login(self.client, self.cashier)
        data = sale_post([(self.product, 1, '100.00'), (self.soap, 1, '50.00')], cash_tendered='200.00')
        line_disc(data, 1, 'amount', '5', reason='damaged')
        sale_disc(data, 'amount', '9')    # after line: 100 + 45 = 145 -> 9 spread 6.21 / 2.79
        self.post(data)
        sale = Sale.all_objects.get()
        rice = SaleItem.all_objects.get(sale=sale, product=self.product)
        soap = SaleItem.all_objects.get(sale=sale, product=self.soap)
        self.assertEqual(rice.discount, Decimal('6.21'))
        self.assertEqual(soap.discount, Decimal('7.79'))
        self.assertEqual(self.total(sale), Decimal('136.00'))
        self.assertEqual(sale.change_given, Decimal('64.00'))
        whole = SaleDiscount.all_objects.get(sale_item__isnull=True)
        self.assertEqual((whole.kind, whole.value, whole.amount), ('amount', Decimal('9.00'), Decimal('9.00')))
        own = SaleDiscount.all_objects.get(sale_item=soap)
        self.assertEqual((own.amount, own.reason), (Decimal('5.00'), 'damaged'))
        self.assertEqual(sum(d.amount for d in SaleDiscount.all_objects.all()),
                         rice.discount + soap.discount)

    def test_same_product_twice_with_discounts_refused(self):
        pos_login(self.client, self.cashier)
        data = sale_post([(self.product, 1, '100.00'), (self.product, 1, '100.00')], cash_tendered='200.00')
        line_disc(data, 0, 'amount', '1')
        line_disc(data, 1, 'amount', '1')
        resp = self.post(data)
        self.assertFalse(Sale.all_objects.exists())
        self.assertIn('A product is in the cart twice with discounts. Remove one line.', self.messages(resp))

    def test_discount_on_one_of_two_merged_lines_applies_to_merged_line(self):
        pos_login(self.client, self.cashier)
        data = sale_post([(self.product, 1, '100.00'), (self.product, 1, '100.00')], cash_tendered='200.00')
        line_disc(data, 1, 'percent', '5')
        self.post(data)
        item = SaleItem.all_objects.get()
        self.assertEqual((item.quantity, item.discount), (2, Decimal('10.00')))

    # ── held sales ──
    def test_held_sale_drops_discounts(self):
        pos_login(self.client, self.cashier)
        data = sale_disc(self.one_line('percent', '50', status='pending'), 'amount', '10')
        self.post(data)
        sale = Sale.all_objects.get()
        self.assertEqual(sale.status, 'pending')
        self.assertEqual(SaleItem.all_objects.get(sale=sale).discount, Decimal('0.00'))
        self.assertFalse(SaleDiscount.all_objects.exists())

    def test_resumed_sale_records_discount(self):
        pending = make_sale(self.tenant, self.cashier, self.product, status='pending')
        pos_login(self.client, self.cashier)
        self.post(self.one_line('amount', '10', cash_tendered='90.00'), url=f'/pending/{pending.pk}/resume/')
        pending.refresh_from_db()
        self.assertEqual(pending.status, 'completed')
        self.assertEqual(self.total(pending), Decimal('90.00'))
        self.assertEqual(SaleDiscount.all_objects.get().sale, pending)

    # ── tampering ──
    def test_tampered_discounts_are_refused(self):
        pos_login(self.client, self.cashier)
        cases = [
            self.one_line('percent', '150', cash_tendered='100.00'),
            self.one_line('amount', '-5', cash_tendered='100.00'),
            self.one_line('amount', 'NaN', cash_tendered='100.00'),
            self.one_line('amount', 'Infinity', cash_tendered='100.00'),
            self.one_line('amount', '100.01', cash_tendered='100.00'),
            self.one_line('bogus', '5', cash_tendered='100.00'),
            line_disc(sale_post([(self.product, 1, '100.00')], cash_tendered='100.00'), 0, 'amount', '5',
                      reason='hacked'),
            sale_disc(sale_post([(self.product, 1, '100.00')], cash_tendered='100.00'), 'amount', '101'),
            {**self.one_line('percent', '20', cash_tendered='100.00'),
             'approver': str(self.other_cashier.pk), 'approver_pin': '1234'},
            {**self.one_line('percent', '20', cash_tendered='100.00'),
             'approver': 'abc', 'approver_pin': '1234'},
            {**self.one_line('percent', '20', cash_tendered='100.00'),
             'approver': str(self.cashier.pk), 'approver_pin': '1234'},
        ]
        for data in cases:
            with self.subTest(data=data):
                self.post(data)
                self.assertFalse(Sale.all_objects.exists())
                self.assertFalse(SaleDiscount.all_objects.exists())
        self.assertEqual(Product.all_objects.get(pk=self.product.pk).stock, 10)

    # ── replays ──
    def test_replay_returns_existing_sale_without_pin(self):
        pos_login(self.client, self.cashier)
        data = self.one_line('percent', '20', cash_tendered='100.00')
        data.update(approver=str(self.manager.pk), approver_pin='1234', idempotency_key=KEY)
        ajax = {'HTTP_X_REQUESTED_WITH': 'XMLHttpRequest'}
        first = self.client.post('/new/', data, **ajax)
        attempts = DiscountPinAttempt.all_objects.count()
        data['approver_pin'] = '0000'
        retry = self.client.post('/new/', data, **ajax)
        self.assertEqual(first.json(), retry.json())
        self.assertEqual(Sale.all_objects.count(), 1)
        self.assertEqual(SaleDiscount.all_objects.count(), 1)
        self.assertEqual(DiscountPinAttempt.all_objects.count(), attempts)

    # ── till screen ──
    def test_screen_context_has_limits_and_approvers(self):
        pos_login(self.client, self.cashier)
        ctx = self.client.get('/new/').context
        self.assertEqual(ctx['discount_limits'], {'percent': '10.00', 'amount': '100.00'})
        self.assertEqual(ctx['approvers'], [{'id': self.manager.pk, 'name': 'mgr'}])
        self.assertEqual(list(ctx['reasons']), list(REASONS))
        self.assertFalse(ctx['user_can_self_approve'])
        self.assertIsNone(ctx['preserved_sale_discount'])

        self.client.post('/accounts/logout/')
        pos_login(self.client, self.manager)
        self.assertTrue(self.client.get('/new/').context['user_can_self_approve'])

    def test_resume_screen_has_discount_context(self):
        pending = make_sale(self.tenant, self.cashier, self.product, status='pending')
        pos_login(self.client, self.cashier)
        ctx = self.client.get(f'/pending/{pending.pk}/resume/').context
        self.assertIn('discount_limits', ctx)
        self.assertIn('approvers', ctx)

    def test_till_renders_discount_controls(self):
        pos_login(self.client, self.cashier)
        html = self.client.get('/new/').content.decode()
        self.assertIn('id="discount-panel"', html)
        self.assertIn('id="approval-panel"', html)
        for _, label in REASONS:
            self.assertIn(label, html)
        self.assertIn('data-limit-percent="10.00"', html)
        self.assertIn('data-limit-amount="100.00"', html)
        # The approval list offers the store's managers with a PIN.
        self.assertIn(f'<option value="{self.manager.pk}">mgr</option>', html)

    # -- nothing worth recording --
    def test_discount_that_rounds_to_zero_writes_no_row(self):
        coin = make_product(self.tenant, name='Candy', price='0.40', stock=10)
        pos_login(self.client, self.cashier)
        data = sale_post([(coin, 1, '0.40')], cash_tendered='1.00')
        sale_disc(data, 'percent', '1')       # 1% of 0.40 = 0.004 -> 0.00
        self.post(data)
        sale = Sale.all_objects.get()
        self.assertEqual(sale.status, 'completed')
        self.assertEqual(self.total(sale), Decimal('0.40'))
        self.assertFalse(SaleDiscount.all_objects.exists())

    def test_line_discount_that_rounds_to_zero_writes_no_row(self):
        coin = make_product(self.tenant, name='Candy', price='0.40', stock=10)
        pos_login(self.client, self.cashier)
        self.post(line_disc(sale_post([(coin, 1, '0.40')], cash_tendered='1.00'), 0, 'percent', '1'))
        self.assertEqual(Sale.all_objects.get().status, 'completed')
        self.assertFalse(SaleDiscount.all_objects.exists())

    # -- PIN kept out of error reports --
    def test_checkout_hides_approver_pin_from_error_reports(self):
        pending = make_sale(self.tenant, self.cashier, self.product, status='pending')
        pos_login(self.client, self.cashier)
        for url in ('/new/', f'/pending/{pending.pk}/resume/'):
            with self.subTest(url=url):
                resp = self.post({'approver_pin': '1234'}, url=url)
                self.assertEqual(list(resp.wsgi_request.sensitive_post_parameters), ['approver_pin'])

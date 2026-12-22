import re
from datetime import timedelta
from decimal import Decimal

from django.contrib.messages import get_messages
from django.test import TestCase
from django.utils import timezone

from archive.models import ArchivedRefund, ArchivedSale
from archive.services import archive_store
from sales.models import Refund, Sale, SaleItem
from tenants.middleware import tenant_context
from tenants.models import Tenant
from tenants.test_utils import (make_product, make_refund, make_sale, make_tenant, make_user, pos_login,
                                sale_post)


class SplitSaleModelTests(TestCase):
    databases = {'default', 'archive'}

    def setUp(self):
        self.store = make_tenant('store-a')
        self.cashier = make_user(self.store, 'till1')
        self.product = make_product(self.store, price='100.00', stock=100)

    def sale(self, **fields):
        """A completed sale of 1,000.00."""
        sale = make_sale(self.store, self.cashier, self.product, qty=10)
        Sale.all_objects.filter(pk=sale.pk).update(**fields)
        return Sale.all_objects.get(pk=sale.pk)

    def lines_loaded(self, sale):
        """Total reads the lines through the store-scoped manager."""
        with tenant_context(self.store.id):
            return Sale.objects.prefetch_related('items').get(pk=sale.pk)

    def test_defaults_are_not_split(self):
        new = Sale()
        self.assertEqual((new.split_method, new.split_amount, new.is_split), ('', Decimal('0'), False))
        self.assertEqual(Refund().split_amount, Decimal('0'))
        saved = self.sale()
        self.assertEqual((saved.split_method, saved.split_amount, saved.is_split), ('', Decimal('0'), False))

    def test_split_label(self):
        split = self.sale(split_method='gcash', split_amount=Decimal('300.00'))
        self.assertTrue(split.is_split)
        self.assertEqual(split.get_payment_method_display(), 'Cash + GCash')
        self.assertEqual(self.sale(payment_method='gcash').get_payment_method_display(), 'GCash')

    def test_cash_paid(self):
        split = self.sale(split_method='gcash', split_amount=Decimal('300.00'))
        self.assertEqual(self.lines_loaded(split).cash_paid, Decimal('700.00'))
        self.assertEqual(self.lines_loaded(self.sale()).cash_paid, Decimal('1000.00'))
        self.assertEqual(self.lines_loaded(self.sale(payment_method='gcash')).cash_paid, Decimal('0'))

    def test_archive_copies_split(self):
        Tenant.objects.filter(pk=self.store.pk).update(retention_days=90)
        self.store.refresh_from_db()
        sale = self.sale(split_method='gcash', split_amount=Decimal('300.00'),
                         created_at=timezone.now() - timedelta(days=120))
        refund = make_refund(sale, qty=8)  # 800.00 back: 700.00 cash, 100.00 GCash
        Refund.all_objects.filter(pk=refund.pk).update(split_amount=Decimal('100.00'))

        self.assertEqual(archive_store(self.store), 1)

        copy = ArchivedSale.all_objects.get(pk=sale.pk)
        self.assertEqual((copy.split_method, copy.split_amount, copy.is_split),
                         ('gcash', Decimal('300.00'), True))
        self.assertEqual(copy.get_payment_method_display(), 'Cash + GCash')
        self.assertEqual(ArchivedRefund.all_objects.get(sale_id=sale.pk).split_amount, Decimal('100.00'))


class SplitCheckoutTests(TestCase):
    """Checkout takes cash plus one e-payment; every sale here totals 1,000."""

    def setUp(self):
        self.store = make_tenant('store-a')
        self.manager = make_user(self.store, 'mgr', role='manager')  # may discount without a PIN
        self.product = make_product(self.store, price='1000.00', stock=10)
        pos_login(self.client, self.manager)

    def post(self, status='completed', payment_method='cash', cash_tendered='', reference_number='1234',
             split_method='gcash', split_amount='300', **extra):
        data = sale_post([(self.product, 1, '1000.00')], status=status, payment_method=payment_method,
                         cash_tendered=cash_tendered, reference_number=reference_number)
        data.update({'split_method': split_method, 'split_amount': split_amount, **extra})
        return self.client.post('/new/', data)

    def assert_refused(self, resp, message, keeps_cart=True):
        self.assertEqual([str(m) for m in get_messages(resp.wsgi_request)], [message])
        self.assertFalse(Sale.all_objects.exists())
        if keeps_cart:
            self.assertEqual(self.client.session['preserved_cart'][0]['product_id'], str(self.product.pk))

    def test_split_cash_and_gcash(self):
        self.post(cash_tendered='1000')
        sale = Sale.all_objects.get()
        self.assertEqual(
            (sale.status, sale.payment_method, sale.split_method, sale.split_amount,
             sale.cash_tendered, sale.change_given, sale.reference_number),
            ('completed', 'cash', 'gcash', Decimal('300.00'),
             Decimal('1000.00'), Decimal('300.00'), '1234'))

    def test_split_blank_cash_is_exact(self):
        self.post()
        sale = Sale.all_objects.get()
        self.assertEqual((sale.cash_tendered, sale.change_given), (Decimal('700.00'), Decimal('0.00')))

    def test_split_amount_must_be_below_total(self):
        for raw in ('1000', '0', '', 'abc', '-5', 'NaN', 'Infinity', '999.999', '0.001', '1e100'):
            with self.subTest(split_amount=raw):
                resp = self.post(split_amount=raw)
                self.assert_refused(resp, 'Enter the GCash amount; it must be less than the total.')
                self.assertEqual(self.client.session['preserved_split_method'], 'gcash')
                self.assertEqual(self.client.session['preserved_split_amount'], raw or None)
                self.client.cookies.pop('messages', None)

    def test_split_needs_reference(self):
        self.assert_refused(self.post(reference_number=''), 'Enter the reference number to continue.')

    def test_split_cash_short(self):
        self.assert_refused(self.post(cash_tendered='600'), 'Cash received is less than the cash due.')

    def test_split_invalid_cash(self):
        self.assert_refused(self.post(cash_tendered='abc'), 'Enter a valid cash amount.')

    def test_split_after_discount_rejected(self):
        resp = self.post(sale_disc_kind='amount', sale_disc_value='700', sale_disc_reason='promo')
        self.assert_refused(resp, 'Enter the GCash amount; it must be less than the total.')
        self.product.refresh_from_db()
        self.assertEqual(self.product.stock, 10)

    def test_split_method_disabled(self):
        Tenant.objects.filter(pk=self.store.pk).update(disabled_payment_methods=['gcash'])
        self.assert_refused(self.post(), "GCash isn't accepted at this store. Choose another payment method.")
        # Not restored into the till: the method is no longer offered.
        self.assertIsNone(self.client.session['preserved_split_method'])
        self.assertIsNone(self.client.session['preserved_split_amount'])

    def test_split_requires_cash_method(self):
        self.assert_refused(self.post(payment_method='maya'), 'Invalid sale request. Please try again.',
                            keeps_cart=False)

    def test_split_method_must_be_a_known_e_payment(self):
        for code in ('cash', 'bogus'):
            with self.subTest(split_method=code):
                self.assert_refused(self.post(split_method=code), 'Invalid sale request. Please try again.',
                                    keeps_cart=False)
                self.client.cookies.pop('messages', None)

    def test_pending_ignores_split(self):
        self.post(status='pending')
        sale = Sale.all_objects.get()
        self.assertEqual((sale.status, sale.split_method, sale.split_amount), ('pending', '', Decimal('0')))

    def test_paying_a_held_sale_with_a_split(self):
        self.post(status='pending')
        held = Sale.all_objects.get()
        data = sale_post([(self.product, 1, '1000.00')], cash_tendered='1000', reference_number='1234')
        data.update({'split_method': 'gcash', 'split_amount': '300'})

        self.client.post(f'/pending/{held.pk}/resume/', data)

        sale = Sale.all_objects.get()   # the held sale itself, not a second one
        self.assertEqual(
            (sale.pk, sale.status, sale.payment_method, sale.split_method, sale.split_amount,
             sale.cash_tendered, sale.change_given, sale.reference_number),
            (held.pk, 'completed', 'cash', 'gcash', Decimal('300.00'),
             Decimal('1000.00'), Decimal('300.00'), '1234'))


class SplitTillTests(TestCase):
    """The till page: the Split button, its panel and what comes back after a refusal."""

    def setUp(self):
        self.store = make_tenant('store-a')
        self.cashier = make_user(self.store, 'till1')
        self.product = make_product(self.store, price='1000.00', stock=10)
        pos_login(self.client, self.cashier)

    def options(self, html):
        """The value and text of every #split-method option."""
        select = re.search(r'<select id="split-method".*?</select>', html, re.S).group(0)
        return re.findall(r'<option value="([^"]+)"[^>]*>([^<]+)</option>', select)

    def test_split_button_when_ewallet_enabled(self):
        resp = self.client.get('/new/')
        self.assertContains(resp, 'data-pm="split"')
        self.assertContains(resp, 'id="split-panel"')
        options = self.options(resp.content.decode())
        self.assertIn(('gcash', 'GCash'), options)
        self.assertIn(('maya', 'Maya'), options)
        self.assertNotIn('cash', [code for code, _ in options])
        # Button text is short; the messages use the full method name, as the server does.
        self.assertContains(resp, '<option value="bank_transfer" data-label="Bank Transfer">Bank</option>')

    def test_split_lists_only_enabled_methods(self):
        Tenant.objects.filter(pk=self.store.pk).update(
            disabled_payment_methods=[c for c, _ in Sale.PAYMENT_METHODS if c not in ('cash', 'maya')])
        self.assertEqual(self.options(self.client.get('/new/').content.decode()), [('maya', 'Maya')])

    def test_no_split_button_cash_only(self):
        Tenant.objects.filter(pk=self.store.pk).update(
            disabled_payment_methods=[c for c, _ in Sale.PAYMENT_METHODS if c != 'cash'])
        resp = self.client.get('/new/')
        self.assertNotContains(resp, 'data-pm="split"')
        self.assertNotContains(resp, 'id="split-panel"')

    def test_preserved_split_restored(self):
        data = sale_post([(self.product, 1, '1000.00')], reference_number='1234')
        data.update({'split_method': 'gcash', 'split_amount': '1000'})
        self.client.post('/new/', data)
        resp = self.client.get('/new/')
        self.assertEqual((resp.context['preserved_split_method'], resp.context['preserved_split_amount']),
                         ('gcash', '1000'))
        self.assertContains(resp, 'restoreSplit("gcash", "1000");')

    def test_held_sale_from_the_till_carries_no_split(self):
        resp = self.client.get('/new/')
        for field in ('split_method', 'split_amount'):
            self.assertContains(resp, f'<input type="hidden" name="{field}"')
        # Hold empties both hidden fields and posts 'cash' for a split, before it submits.
        # There is no JS test runner, so check the statements in the served source.
        hold = re.search(r"function saveAsPending\(\).*?getElementById\('sale-form'\)\.submit\(\);",
                         resp.content.decode(), re.S).group(0)
        self.assertIn("getElementById('form-split-method').value = '';", hold)
        self.assertIn("getElementById('form-split-amount').value = '';", hold)
        self.assertIn("getElementById('form-payment-method').value = isSplit() ? 'cash' :", hold)
        # What that Hold posts is stored without a split.
        data = sale_post([(self.product, 1, '1000.00')], status='pending')
        data.update({'split_method': '', 'split_amount': ''})
        self.client.post('/new/', data)
        sale = Sale.all_objects.get()
        self.assertEqual((sale.status, sale.payment_method, sale.split_method, sale.split_amount),
                         ('pending', 'cash', '', Decimal('0')))


class SplitReceiptAndRefundTests(TestCase):
    """The receipt shows both payments; refunds come out of the cash first."""
    databases = {'default', 'archive'}

    def setUp(self):
        self.store = make_tenant('store-a')
        self.manager = make_user(self.store, 'mgr', role='manager')
        self.products = [make_product(self.store, name=n, price='500.00', stock=10)
                         for n in ('Soap', 'Rice', 'Oil')]
        pos_login(self.client, self.manager)

    def sell(self, lines=2, split_amount='300', payment_method='cash', cash_tendered=''):
        """A checkout of `lines` items at 500 each, split with GCash unless split_amount is ''."""
        data = sale_post([(p, 1, '500.00') for p in self.products[:lines]], payment_method=payment_method,
                         cash_tendered=cash_tendered,
                         reference_number='' if payment_method == 'cash' and not split_amount else '1234')
        data.update({'split_method': 'gcash' if split_amount else '', 'split_amount': split_amount})
        self.client.post('/new/', data)
        return Sale.all_objects.latest('pk')

    def refund(self, sale, line):
        """Refund the sale's nth line; returns (the Refund, the success message)."""
        item = SaleItem.all_objects.filter(sale=sale).order_by('pk')[line]
        self.client.cookies.pop('messages', None)
        resp = self.client.post(f'/refund/{sale.pk}/', {f'qty_{item.pk}': '1'})
        message = [str(m) for m in get_messages(resp.wsgi_request)][-1]
        return Refund.all_objects.filter(sale=sale).latest('pk'), message

    def assert_receipt_shows_split(self, html):
        rows = re.findall(r'<div class="row[^"]*"><span>([^<]*)</span><span[^>]*>([^<]*)</span></div>',
                          re.search(r'<div class="pay">.*?\n  </div>', html, re.S).group(0))
        self.assertEqual(rows, [
            ('Payment', 'Cash + GCash'), ('GCash', '₱300.00'), ('Ref #', '1234'),
            ('Cash due', '₱700.00'), ('Cash', '₱1,000.00'), ('Change', '₱300.00'),
        ])

    def test_receipt_shows_split(self):
        sale = self.sell(cash_tendered='1000')
        self.assert_receipt_shows_split(self.client.get(f'/receipt/{sale.pk}/').content.decode())

    def test_archived_receipt_shows_split(self):
        sale = self.sell(cash_tendered='1000')
        Tenant.objects.filter(pk=self.store.pk).update(retention_days=90)
        self.store.refresh_from_db()
        Sale.all_objects.filter(pk=sale.pk).update(created_at=timezone.now() - timedelta(days=120))
        self.assertEqual(archive_store(self.store), 1)
        resp = self.client.get(f'/archive/{sale.pk}/receipt/')
        self.assert_receipt_shows_split(resp.content.decode())

    def test_receipt_non_split_has_no_split_rows(self):
        sale = self.sell(split_amount='', cash_tendered='1000')
        resp = self.client.get(f'/receipt/{sale.pk}/')
        self.assertNotContains(resp, 'Cash due')
        self.assertNotContains(resp, '<span>GCash</span>')

    def test_refund_cash_first_then_ewallet(self):
        sale = self.sell()
        first, message = self.refund(sale, 0)
        self.assertEqual(first.split_amount, Decimal('0.00'))
        self.assertTrue(message.endswith(' Give back ₱500.00 cash.'), message)
        second, message = self.refund(sale, 1)
        self.assertEqual(second.split_amount, Decimal('300.00'))
        self.assertTrue(message.endswith(' Give back ₱200.00 cash and ₱300.00 by GCash.'), message)

    def test_refund_after_cash_is_used_up(self):
        sale = self.sell(lines=3, split_amount='1000')  # 500 cash, 1,000 GCash
        self.refund(sale, 0)
        second, message = self.refund(sale, 1)
        self.assertEqual(second.split_amount, Decimal('500.00'))
        self.assertTrue(message.endswith(' Give back ₱500.00 by GCash.'), message)

    def test_refund_non_split_zero(self):
        for method, words in (('cash', 'Give back ₱500.00 cash.'), ('gcash', 'Give back ₱500.00 by GCash.')):
            with self.subTest(method=method):
                sale = self.sell(lines=1, split_amount='', payment_method=method)
                refund, message = self.refund(sale, 0)
                self.assertEqual(refund.split_amount, Decimal('0.00'))
                self.assertTrue(message.endswith(f' {words}'), message)

    def test_refund_page_states_cash_left(self):
        sale = self.sell()
        rule = 'Money goes back in cash first (₱{} cash left on this sale), then by GCash.'
        self.assertContains(self.client.get(f'/refund/{sale.pk}/'), rule.format('700.00'))
        self.refund(sale, 0)
        self.assertContains(self.client.get(f'/refund/{sale.pk}/'), rule.format('200.00'))

    def test_refund_page_non_split_has_no_rule(self):
        sale = self.sell(split_amount='')
        self.assertNotContains(self.client.get(f'/refund/{sale.pk}/'), 'Money goes back in cash first')

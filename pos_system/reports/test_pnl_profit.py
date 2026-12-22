from datetime import date, datetime
from decimal import Decimal

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from expenses.models import DEFAULT_CATEGORIES, Expense, ExpenseCategory
from products.models import Product
from sales.models import Sale, SaleItem
from tenants.middleware import tenant_context
from tenants.test_utils import make_product, make_refund, make_sale, make_tenant, make_user, pos_login

from .pnl import build_pnl, fmt

TODAY = date(2026, 11, 20)
KEYS = ['sales', 'units', 'txns', 'refunds', 'refund_cost', 'net', 'discounts', 'cogs', 'gross',
        'expenses', 'net_profit', 'margin', 'roi', 'avg', 'units_per', 'refund_rate']


def at(month, day=10):
    return timezone.make_aware(datetime(2026, month, day, 10, 0))


def row(table, key):
    for r in table['rows']:
        if r['key'] == key:
            return r
        for c in r['children']:
            if c['key'] == key:
                return c
    raise KeyError(key)


class PnlProfitTests(TestCase):
    databases = {'default', 'archive'}

    def setUp(self):
        self.store = make_tenant('store-a')
        self.cashier = make_user(self.store, 'till1')
        self.manager = make_user(self.store, 'mgr', role='manager')

    def sale(self, product, qty, when, unit_cost=None):
        sale = make_sale(self.store, self.cashier, product, qty=qty)
        Sale.all_objects.filter(pk=sale.pk).update(created_at=when)
        if unit_cost is not None:
            SaleItem.all_objects.filter(sale=sale).update(unit_cost=Decimal(unit_cost))
        return sale

    def expense(self, when, category, amount, name='x'):
        return Expense.all_objects.create(tenant_id=self.store.id, date=when, category=ExpenseCategory.all_objects.get(
            tenant_id=self.store.id, name=dict(DEFAULT_CATEGORIES)[category]),
                                          name=name, amount=Decimal(amount))

    def pnl(self, today=TODAY, months=3):
        with tenant_context(self.store.id):
            return build_pnl(today, months)

    def test_profit_rows_for_a_month(self):
        p = make_product(self.store, name='Thing', price='100.00', stock=100)
        sale = self.sale(p, 10, at(11), unit_cost='60')
        make_refund(sale, when=at(11, 12), qty=1, restocked=True)
        self.expense(date(2026, 11, 5), 'rent', '200')
        self.expense(date(2026, 11, 6), 'electricity', '50')
        t = self.pnl()
        self.assertEqual(row(t, 'net')['values'][0], Decimal('900'))
        self.assertEqual(row(t, 'cogs')['values'][0], Decimal('-540'))
        self.assertEqual(row(t, 'gross')['values'][0], Decimal('360'))
        self.assertEqual(row(t, 'expenses')['values'][0], Decimal('-250'))
        self.assertEqual([c['key'] for c in row(t, 'expenses')['children']],
                         ['expenses-rent', 'expenses-electricity'])
        self.assertEqual(row(t, 'expenses-rent')['values'][0], Decimal('-200'))
        self.assertEqual(row(t, 'expenses-electricity')['values'][0], Decimal('-50'))
        self.assertEqual(row(t, 'net_profit')['values'][0], Decimal('110'))
        self.assertAlmostEqual(float(row(t, 'margin')['values'][0]), 12.22, places=2)
        self.assertAlmostEqual(float(row(t, 'roi')['values'][0]), 13.92, places=2)
        self.assertAlmostEqual(float(row(t, 'roi')['total']), 13.92, places=2)

    def test_order_of_rows(self):
        self.assertEqual([r['key'] for r in self.pnl()['rows']], KEYS)

    def test_empty_month_margin_and_roi(self):
        self.expense(date(2026, 10, 5), 'rent', '100')
        t = self.pnl()
        self.assertIsNone(row(t, 'margin')['values'][1])
        self.assertEqual(row(t, 'roi')['values'][1], -100)
        self.assertIsNone(row(t, 'margin')['values'][2])
        self.assertIsNone(row(t, 'roi')['values'][2])

    def test_roi_is_none_when_cost_base_is_negative(self):
        p = make_product(self.store, name='Thing', price='100.00', stock=100)
        old = self.sale(p, 5, at(8), unit_cost='60')  # before the 3-month window
        self.sale(p, 2, at(11), unit_cost='60')
        make_refund(old, when=at(11, 12), qty=5, restocked=True)
        t = self.pnl()
        self.assertLess(row(t, 'net_profit')['values'][0], 0)
        self.assertGreater(row(t, 'cogs')['values'][0], 0)  # shown negated: cost of goods is negative
        self.assertIsNone(row(t, 'roi')['values'][0])
        self.assertIsNone(row(t, 'roi')['total'])

    def test_fmt_negative_pct_and_dec_use_minus_sign(self):
        self.assertEqual(fmt(Decimal('-12.5'), 'pct'), '−12.50%')
        self.assertEqual(fmt(Decimal('-1.5'), 'dec'), '−1.50')
        self.assertEqual(fmt(Decimal('12.5'), 'pct'), '12.50%')

    def test_rows_use_the_stores_own_category_names(self):
        self.expense(date(2026, 11, 5), 'rent', '70')
        self.expense(date(2026, 11, 6), 'other', '30')
        ExpenseCategory.all_objects.filter(tenant_id=self.store.id, name='Rent').update(name='Stall rent')
        guard = ExpenseCategory.all_objects.create(tenant_id=self.store.id, name='Security guard')
        Expense.all_objects.create(tenant_id=self.store.id, date=date(2026, 11, 7), category=guard,
                                   name='Guard', amount=Decimal('50'))
        t = self.pnl()
        kids = row(t, 'expenses')['children']
        self.assertEqual([(c['key'], c['label'], c['values'][0]) for c in kids], [
            ('expenses-stall-rent', 'Stall rent', Decimal('-70')),
            ('expenses-security-guard', 'Security guard', Decimal('-50')),
            ('expenses-other', 'Other', Decimal('-30')),
        ])
        self.assertEqual(row(t, 'expenses')['values'][0], Decimal('-150'))

    def test_missing_cost_note(self):
        free = make_product(self.store, name='Free', price='40.00', stock=100)
        self.sale(free, 3, timezone.now())
        today = timezone.localdate()
        t = self.pnl(today)
        self.assertEqual(t['missing_cost']['units'], 3)
        self.assertEqual(t['missing_cost']['sales'], Decimal('120.00'))
        self.assertEqual(len(t['missing_cost']['months']), 1)
        self.assertEqual(row(t, 'cogs')['missing'], [True, False, False])
        self.assertEqual(row(t, 'sales')['missing'], [False, False, False])
        pos_login(self.client, self.manager)
        page = self.client.get('/pnl/')
        self.assertContains(page, 'Profit is overstated')
        self.assertContains(page, reverse('products:product_list'))

        Product.all_objects.filter(pk=free.pk).update(cost=Decimal('10'))
        self.assertIsNone(self.pnl(today)['missing_cost'])
        self.assertNotContains(self.client.get('/pnl/'), 'Profit is overstated')

    def test_csv_has_new_rows(self):
        self.expense(timezone.localdate(), 'rent', '100', name='Secret landlord')
        pos_login(self.client, self.manager)
        body = self.client.get('/pnl/?format=csv').content.decode('utf-8')
        lines = [ln.split(',')[0] for ln in body.splitlines()]
        for label in ('Cost of goods', 'Gross profit', 'Indirect expenses', '  Rent', 'Net profit',
                      'Margin', 'ROI'):
            self.assertIn(label, lines)
        self.assertNotIn('Secret landlord', body)

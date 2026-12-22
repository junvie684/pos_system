from datetime import date, datetime
from decimal import Decimal
from unittest import mock

from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from expenses.models import DEFAULT_CATEGORIES, Expense, ExpenseCategory
from sales.models import Sale, SaleItem
from tenants.middleware import tenant_context
from tenants.test_utils import make_product, make_refund, make_sale, make_tenant, make_user, pos_login

from .pnl import build_pnl
from .statement import build_statement, figures, fmt, periods, range_text


def at(month, day=10, year=2026):
    return timezone.make_aware(datetime(year, month, day, 10, 0))


def line(lines, key):
    return next(l for l in lines if l['key'] == key)


class PeriodTests(SimpleTestCase):
    def check(self, preset, today, cur, prev, **custom):
        got_cur, got_prev, _ = periods(preset, today, custom.get('start'), custom.get('end'))
        self.assertEqual((got_cur, got_prev), (cur, prev))

    def test_this_month_against_the_same_days_last_month(self):
        self.check('this_month', date(2026, 12, 14),
                   (date(2026, 12, 1), date(2026, 12, 14)), (date(2026, 11, 1), date(2026, 11, 14)))
        # A day the previous month doesn't have stops at its end.
        self.check('this_month', date(2026, 3, 31),
                   (date(2026, 3, 1), date(2026, 3, 31)), (date(2026, 2, 1), date(2026, 2, 28)))

    def test_last_month_against_the_whole_month_before(self):
        self.check('last_month', date(2026, 12, 14),
                   (date(2026, 11, 1), date(2026, 11, 30)), (date(2026, 10, 1), date(2026, 10, 31)))

    def test_quarter_and_years(self):
        self.check('this_quarter', date(2026, 12, 14),
                   (date(2026, 10, 1), date(2026, 12, 14)), (date(2026, 7, 1), date(2026, 9, 14)))
        self.check('this_year', date(2026, 12, 14),
                   (date(2026, 1, 1), date(2026, 12, 14)), (date(2025, 1, 1), date(2025, 12, 14)))
        self.check('last_year', date(2026, 12, 14),
                   (date(2025, 1, 1), date(2025, 12, 31)), (date(2024, 1, 1), date(2024, 12, 31)))

    def test_custom_against_the_equal_stretch_before(self):
        self.check('custom', date(2026, 12, 14),
                   (date(2026, 12, 1), date(2026, 12, 10)), (date(2026, 11, 21), date(2026, 11, 30)),
                   start=date(2026, 12, 10), end=date(2026, 12, 1))   # either order
        # Capped at today.
        self.check('custom', date(2026, 12, 14),
                   (date(2026, 12, 13), date(2026, 12, 14)), (date(2026, 12, 11), date(2026, 12, 12)),
                   start=date(2026, 12, 13), end=date(2027, 1, 5))

    def test_unknown_or_incomplete_falls_back_to_this_month(self):
        for preset, start in (('nonsense', None), ('custom', None), ('custom', date(2026, 12, 1))):
            _, _, used = periods(preset, date(2026, 12, 14), start, None)
            self.assertEqual(used, 'this_month')

    def test_texts(self):
        self.assertEqual(range_text(date(2026, 12, 1), date(2026, 12, 14)), 'Dec 1 – 14, 2026')
        self.assertEqual(range_text(date(2026, 11, 21), date(2026, 12, 4)), 'Nov 21 – Dec 4, 2026')
        self.assertEqual(range_text(date(2025, 12, 1), date(2026, 1, 31)), 'Dec 1, 2025 – Jan 31, 2026')
        self.assertEqual(fmt(Decimal('-1234.5'), 'money'), '(₱1,234.50)')
        self.assertEqual(fmt(Decimal('12.345'), 'pct'), '12.3%')


class StatementTests(TestCase):
    databases = {'default', 'archive'}

    def setUp(self):
        self.store = make_tenant('store-a')
        self.cashier = make_user(self.store, 'till1')
        self.manager = make_user(self.store, 'mgr', role='manager')
        p = make_product(self.store, name='Thing', price='100.00', stock=100)
        # November: 10 sold at cost 60, 1 refunded back to the shelf; rent and power.
        sale = self.sale(p, 10, at(11), '60')
        make_refund(sale, when=at(11, 12), qty=1, restocked=True)
        self.expense(date(2026, 11, 5), 'rent', '200')
        self.expense(date(2026, 11, 6), 'electricity', '50')
        # October: 5 sold at cost 60, rent.
        self.sale(p, 5, at(10), '60')
        self.expense(date(2026, 10, 5), 'rent', '200')

    def sale(self, product, qty, when, unit_cost):
        sale = make_sale(self.store, self.cashier, product, qty=qty)
        Sale.all_objects.filter(pk=sale.pk).update(created_at=when)
        SaleItem.all_objects.filter(sale=sale).update(unit_cost=Decimal(unit_cost))
        return sale

    def expense(self, when, category, amount):
        Expense.all_objects.create(tenant_id=self.store.id, date=when, category=ExpenseCategory.all_objects.get(
            tenant_id=self.store.id, name=dict(DEFAULT_CATEGORIES)[category]), name='x',
                                   amount=Decimal(amount))

    def statement(self, first, last, prev_first, prev_last):
        with tenant_context(self.store.id):
            return build_statement(figures(first, last), figures(prev_first, prev_last))

    def test_lines_for_a_month_against_the_one_before(self):
        lines = self.statement(date(2026, 11, 1), date(2026, 11, 30), date(2026, 10, 1), date(2026, 10, 31))
        expect = {'sales': ('1000', '500'), 'refunds': ('-100', '0'), 'net': ('900', '500'),
                  'cogs': ('-540', '-300'), 'gross': ('360', '200'),
                  'expenses-rent': ('-200', '-200'), 'expenses-electricity': ('-50', '0'),
                  'expenses': ('-250', '-200'), 'net_profit': ('110', '0')}
        for key, (cur, prev) in expect.items():
            l = line(lines, key)
            self.assertEqual((l['cur'], l['prev']), (Decimal(cur), Decimal(prev)), key)
        self.assertEqual(line(lines, 'net_profit')['change'], Decimal('110'))
        self.assertIsNone(line(lines, 'net_profit')['change_pct'])   # nothing to compare with
        self.assertEqual(line(lines, 'net')['change_pct'], Decimal('80'))
        self.assertAlmostEqual(float(line(lines, 'net_margin')['cur']), 12.22, places=2)
        self.assertEqual((line(lines, 'txns')['cur'], line(lines, 'refund_count')['cur']), (1, 1))

    def test_agrees_with_the_pnl(self):
        lines = self.statement(date(2026, 10, 1), date(2026, 11, 30), date(2026, 8, 1), date(2026, 9, 30))
        with tenant_context(self.store.id):
            pnl = build_pnl(date(2026, 11, 30), 2)
        totals = {r['key']: r['total'] for r in pnl['rows']}
        for key in ('net', 'cogs', 'gross', 'expenses', 'net_profit'):
            self.assertEqual(line(lines, key)['cur'], totals[key], key)

    def test_page_and_csv(self):
        pos_login(self.client, self.manager)
        with mock.patch('reports.views_statement.timezone.localdate', return_value=date(2026, 12, 14)):
            page = self.client.get('/reports/statement/?period=last_month')
            self.assertEqual(page.status_code, 200)
            self.assertContains(page, 'Income statement')
            self.assertContains(page, 'Nov 1 – 30, 2026')
            self.assertContains(page, '(₱540.00)')
            self.assertContains(page, 'Financial Statement')
            self.assertContains(page, 'exportPdf()')
            csv = self.client.get('/reports/statement/?period=last_month&format=csv')
        self.assertEqual(csv['Content-Type'], 'text/csv; charset=utf-8')
        self.assertIn('Income statement - 2026-11-01 to 2026-11-30.csv', csv['Content-Disposition'])
        body = csv.content.decode('utf-8-sig')
        self.assertIn('Net profit,110.00,0.00,110.00,', body)
        self.assertIn('Cost of goods sold,-540.00,-300.00,-240.00,-80.0', body)

    def test_needs_reports_access(self):
        user = make_user(self.store, 'noreports', can_access_reports=False, can_access_dashboard=True)
        pos_login(self.client, user)
        self.assertEqual(self.client.get('/reports/statement/').status_code, 302)
        self.assertNotContains(self.client.get('/customers/'), 'Financial Statement')

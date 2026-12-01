"""Every report counts what was paid: money figures are after discount."""
from datetime import timedelta
from decimal import Decimal

from django.test import TestCase
from django.utils import timezone

from sales.models import Refund, RefundItem, Sale, SaleDiscount, SaleItem
from tenants.middleware import tenant_context
from tenants.test_utils import make_product, make_sale, make_tenant, make_user, pos_login


def dec(value):
    return Decimal(str(value))


def row(table, key):
    return next(r for r in table['rows'] if r['key'] == key)


class DiscountedSaleReportTests(TestCase):
    """One sale: 2 x 50.00 with 20.00 off the line, so 80.00 was paid."""
    databases = {'default', 'archive'}

    def setUp(self):
        self.store = make_tenant('store-a')
        self.manager = make_user(self.store, 'mgr', role='manager')
        self.cashier = make_user(self.store, 'till1')
        self.product = make_product(self.store, name='Pandesal', price='50.00', stock=100)
        self.sale = make_sale(self.store, self.cashier, self.product, qty=2)
        self.item = SaleItem.all_objects.get(sale=self.sale)
        SaleItem.all_objects.filter(pk=self.item.pk).update(discount=dec('20.00'))
        self.item.refresh_from_db()
        SaleDiscount.all_objects.create(
            tenant_id=self.store.id, sale=self.sale, sale_item=self.item, kind='amount',
            value=dec('20.00'), amount=dec('20.00'), reason='promo',
            given_by=self.cashier, approved_by=self.manager)
        self.today = timezone.localdate()
        pos_login(self.client, self.manager)

    def refund_all(self):
        refund = Refund.all_objects.create(tenant_id=self.store.id, sale=self.sale,
                                           refunded_by=self.manager, refunded_at=timezone.now())
        RefundItem.all_objects.create(tenant_id=self.store.id, refund=refund, sale_item=self.item,
                                      quantity=2, unit_price=dec('50.00'), discount=dec('20.00'))
        Sale.all_objects.filter(pk=self.sale.pk).update(status='refunded', refunded_at=timezone.now(),
                                                        refunded_by=self.manager)

    def pnl(self, months=3):
        from reports.pnl import build_pnl
        with tenant_context(self.store.id):
            return build_pnl(self.today, months)

    def test_every_report_counts_paid_amount(self):
        from products.figures import figures
        from reports.charts import by_cashier, by_clock
        from reports.ledger import discounts_given
        from reports.performance import collect
        from reports.tiles import product_rows
        from sales.views import _cashier_today

        # Dashboard: Today tile
        tile = self.client.get('/').context['tiles'][0]
        self.assertEqual(tile['sales'], dec('80.00'))
        self.assertEqual(tile['net'], dec('80.00'))

        # P&L
        table = self.pnl()
        self.assertEqual(row(table, 'sales')['total'], dec('80.00'))
        self.assertEqual(row(table, 'net')['total'], dec('80.00'))
        self.assertEqual(row(table, 'discounts')['total'], dec('20.00'))
        page = self.client.get('/pnl/')
        self.assertContains(page, 'Discounts given')

        # Daily report
        ctx = self.client.get('/reports/').context
        self.assertEqual((ctx['gross_sales'], ctx['total']), (dec('80.00'), dec('80.00')))

        # Shift report: totals and the Discounts row, for all and for the cashier
        for params in ({}, {'cashier': self.cashier.pk}):
            resp = self.client.get('/reports/shift_report/', params)
            self.assertEqual(resp.context['total_sales'], 80.0)
            self.assertEqual((resp.context['discount_count'], resp.context['discount_total']), (1, 20.0))
            self.assertContains(resp, 'Discounts')
        other = make_user(self.store, 'till2')
        resp = self.client.get('/reports/shift_report/', {'cashier': other.pk})
        self.assertEqual((resp.context['discount_count'], resp.context['discount_total']), (0, 0.0))

        with tenant_context(self.store.id):
            # Analytics: performance
            data = collect('today', timezone.now() + timedelta(minutes=1))
            self.assertEqual(data['so_far'].revenue, dec('80.00'))
            # Product figures
            self.assertEqual(figures(self.today, self.today).revenue, dec('80.00'))
            # Dashboard product table, charts
            rows, _ = product_rows(self.today, self.today)
            self.assertEqual(rows[0]['sales'], dec('80.00'))
            self.assertEqual([a for _, a, _ in by_cashier(self.today, self.today)], [dec('80.00')])
            hours, _ = by_clock(self.today, self.today)
            self.assertEqual(sum(hours.values()), dec('80.00'))
            # The till's "today" figure
            self.assertEqual(_cashier_today(self.cashier)['today_total'], dec('80.00'))
            self.assertEqual(discounts_given(self.today, self.today), (1, dec('20.00')))

        # Product history page
        ctx = self.client.get(f'/products/{self.product.pk}/history/').context
        self.assertEqual(ctx['totals']['total_revenue'], dec('80.00'))

        # Sales history
        self.assertEqual(self.client.get('/history/').context['filtered_total'], dec('80.00'))

    def test_refund_of_discounted_sale_nets_to_zero(self):
        from reports.ledger import discounts_given
        from reports.tiles import product_rows

        self.refund_all()

        tile = self.client.get('/').context['tiles'][0]
        self.assertEqual((tile['sales'], tile['refund_cost'], tile['net']),
                         (dec('80.00'), dec('80.00'), dec('0.00')))

        table = self.pnl()
        self.assertEqual(row(table, 'net')['total'], dec('0.00'))
        self.assertEqual(row(table, 'discounts')['total'], dec('20.00'))

        ctx = self.client.get('/reports/').context
        self.assertEqual((ctx['refunds_total'], ctx['total']), (dec('80.00'), dec('0.00')))

        ctx = self.client.get('/reports/shift_report/').context
        self.assertEqual(ctx['total_refunds'], 80.0)
        self.assertEqual((ctx['discount_count'], ctx['discount_total']), (1, 20.0))

        with tenant_context(self.store.id):
            rows, _ = product_rows(self.today, self.today)
            self.assertEqual(rows[0]['net'], dec('0.00'))
            self.assertEqual(discounts_given(self.today, self.today), (1, dec('20.00')))

    def test_archived_discount_counted(self):
        from archive.services import archive_store
        from products.figures import figures
        from reports.ledger import discounts_given
        from reports.tiles import product_rows

        when = timezone.now() - timedelta(days=400)
        Sale.all_objects.filter(pk=self.sale.pk).update(created_at=when)
        archive_store(self.store)
        self.assertFalse(Sale.all_objects.filter(pk=self.sale.pk).exists())
        day = timezone.localtime(when).date()

        table = self.pnl(months=24)
        self.assertEqual(row(table, 'sales')['total'], dec('80.00'))
        self.assertEqual(row(table, 'discounts')['total'], dec('20.00'))

        ctx = self.client.get('/reports/', {'day': day.isoformat()}).context
        self.assertEqual(ctx['total'], dec('80.00'))

        with tenant_context(self.store.id):
            self.assertEqual(discounts_given(day, day), (1, dec('20.00')))
            rows, _ = product_rows(day, day)
            self.assertEqual(rows[0]['sales'], dec('80.00'))
            self.assertEqual(figures(day, day, include_archive=True).revenue, dec('80.00'))

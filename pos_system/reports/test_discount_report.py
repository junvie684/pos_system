import csv
import io
from datetime import datetime
from decimal import Decimal

from django.test import TestCase
from django.utils import timezone

from sales.models import DiscountPinAttempt, Sale, SaleDiscount, SaleItem
from tenants.test_utils import make_product, make_refund, make_sale, make_tenant, make_user, pos_login


def at(day, hour=10):
    return timezone.make_aware(datetime(2026, 3, day, hour, 0))


class DiscountReportTests(TestCase):
    databases = {'default', 'archive'}

    def setUp(self):
        self.tenant = make_tenant('store-a')
        self.manager = make_user(self.tenant, 'mgr', role='manager')
        self.cashier = make_user(self.tenant, 'cash1')
        self.cashier2 = make_user(self.tenant, 'cash2')
        self.product = make_product(self.tenant, name='Soap', price='50.00', stock=100)
        pos_login(self.client, self.manager)

    def discount(self, cashier, amount, reason='promo', whole=False, day=10, approver=None, note=''):
        sale = make_sale(self.tenant, cashier, self.product, qty=2)
        Sale.all_objects.filter(pk=sale.pk).update(created_at=at(day), or_number=sale.pk)
        item = SaleItem.all_objects.get(sale=sale)
        SaleDiscount.all_objects.create(
            tenant_id=self.tenant.id, sale=sale, sale_item=None if whole else item,
            kind='amount', value=Decimal(amount), amount=Decimal(amount), reason=reason, note=note,
            given_by=cashier, approved_by=approver)
        return sale

    def get(self, **params):
        return self.client.get('/reports/discounts/', {'from': '2026-03-10', 'to': '2026-03-10', **params})

    def test_report_lists_discounts_with_approver_and_totals(self):
        self.discount(self.cashier, '5.00', approver=self.manager)
        self.discount(self.cashier2, '10.00', reason='damaged', whole=True)
        resp = self.get()
        ctx = resp.context
        self.assertEqual(len(ctx['rows']), 2)
        by_amount = {r['amount']: r for r in ctx['rows']}
        self.assertEqual(by_amount[Decimal('5.00')]['item'], 'Soap')
        self.assertEqual(by_amount[Decimal('5.00')]['approved_by'], 'mgr')
        self.assertEqual(by_amount[Decimal('5.00')]['reason_label'], 'Promo')
        self.assertEqual(by_amount[Decimal('10.00')]['item'], 'Whole sale')
        self.assertEqual(by_amount[Decimal('10.00')]['approved_by'], '')
        self.assertEqual(ctx['total'], Decimal('15.00'))
        self.assertEqual(dict(ctx['by_reason']), {'Promo': Decimal('5.00'), 'Damaged item': Decimal('10.00')})
        self.assertEqual(dict(ctx['by_cashier']), {'cash1': Decimal('5.00'), 'cash2': Decimal('10.00')})
        self.assertContains(resp, 'Whole sale')

    def test_filters_by_cashier_and_reason(self):
        self.discount(self.cashier, '5.00')
        self.discount(self.cashier2, '10.00', reason='damaged')
        rows = self.get(cashier=self.cashier2.pk).context['rows']
        self.assertEqual([r['amount'] for r in rows], [Decimal('10.00')])
        rows = self.get(reason='promo').context['rows']
        self.assertEqual([r['amount'] for r in rows], [Decimal('5.00')])
        self.assertEqual(self.get(cashier=self.cashier.pk, reason='damaged').context['rows'], [])

    def test_outside_range_excluded_and_refund_state(self):
        self.discount(self.cashier, '5.00', day=9)
        part = self.discount(self.cashier, '6.00')
        make_refund(part, qty=1)
        full = self.discount(self.cashier, '7.00')
        make_refund(full)
        rows = {r['amount']: r['refund_state'] for r in self.get().context['rows']}
        self.assertEqual(rows, {Decimal('6.00'): 'Part refunded', Decimal('7.00'): 'Refunded'})

    def test_csv_export_columns(self):
        self.discount(self.cashier, '5.00', reason='other', note='torn box', approver=self.manager)
        resp = self.get(export='csv')
        self.assertEqual(resp['Content-Type'].split(';')[0], 'text/csv')
        data = list(csv.reader(io.StringIO(resp.content.decode())))
        self.assertEqual(data[0], ['Date', 'Time', 'OR', 'Cashier', 'Item', 'Reason', 'Note',
                                   'Amount', 'Approved by', 'Refund'])
        self.assertEqual(data[1][0], '2026-03-10')
        self.assertEqual(data[1][3:], ['cash1', 'Soap', 'Other', 'torn box', '5.00', 'mgr', ''])

    def test_csv_export_blocks_formulas(self):
        self.discount(self.cashier, '5.00', reason='other', note='=1+1')
        data = list(csv.reader(io.StringIO(self.get(export='csv').content.decode())))
        self.assertEqual(data[1][6], "'=1+1")

    def test_failed_attempts_listed(self):
        DiscountPinAttempt.all_objects.create(tenant_id=self.tenant.id, cashier=self.cashier,
                                              manager=self.manager, succeeded=False, pin_cleared=True)
        DiscountPinAttempt.all_objects.create(tenant_id=self.tenant.id, cashier=self.cashier2,
                                              manager=self.manager, succeeded=True)
        today = timezone.localdate().isoformat()
        resp = self.client.get('/reports/discounts/', {'from': today, 'to': today})
        self.assertEqual(len(resp.context['attempts']), 1)
        self.assertContains(resp, 'PIN cleared')

    def test_cashier_without_reports_access_redirected(self):
        self.client.logout()
        pos_login(self.client, self.cashier)   # cashiers have no reports access by default
        resp = self.get()
        self.assertEqual(resp.status_code, 302)

    def test_includes_archived(self):
        from archive.models import ArchivedSale, ArchivedSaleDiscount, ArchivedSaleItem
        tid = self.tenant.id
        sale = ArchivedSale.objects.create(
            tenant_id=tid, id=900, or_number=77, status='completed', payment_method='cash',
            total=Decimal('90.00'), created_at=at(10), cashier_id=self.cashier.pk, cashier_name='cash1')
        item = ArchivedSaleItem.objects.create(
            tenant_id=tid, sale=sale, product_name='Shampoo', quantity=1, unit_price=Decimal('100.00'),
            discount=Decimal('10.00'))
        ArchivedSaleDiscount.objects.create(
            tenant_id=tid, sale=sale, sale_item=item, kind='amount', value=Decimal('10.00'),
            amount=Decimal('10.00'), reason='promo', given_by_name='cash1', approved_by_name='mgr',
            created_at=at(10))
        self.discount(self.cashier, '5.00')
        ctx = self.get().context
        self.assertEqual(ctx['total'], Decimal('15.00'))
        arch = [r for r in ctx['rows'] if r['item'] == 'Shampoo'][0]
        self.assertEqual((arch['or_display'], arch['cashier'], arch['approved_by']),
                         ('OR-000077', 'cash1', 'mgr'))
        self.assertFalse(ctx['archive_unavailable'])

    def test_other_store_discounts_and_attempts_stay_out(self):
        other = make_tenant('store-b')
        o_mgr = make_user(other, 'mgr-b', role='manager')
        o_cash = make_user(other, 'cash-b')
        o_prod = make_product(other, name='Bleach', price='80.00', stock=10)
        o_sale = make_sale(other, o_cash, o_prod)
        Sale.all_objects.filter(pk=o_sale.pk).update(created_at=at(10), or_number=o_sale.pk)
        SaleDiscount.all_objects.create(
            tenant_id=other.id, sale=o_sale, sale_item=SaleItem.all_objects.get(sale=o_sale),
            kind='amount', value=Decimal('40.00'), amount=Decimal('40.00'), reason='promo',
            given_by=o_cash, approved_by=o_mgr)
        DiscountPinAttempt.all_objects.create(tenant_id=other.id, cashier=o_cash, manager=o_mgr,
                                              succeeded=False, pin_cleared=True)
        self.discount(self.cashier, '5.00')
        resp = self.get()
        ctx = resp.context
        self.assertEqual([r['amount'] for r in ctx['rows']], [Decimal('5.00')])
        self.assertEqual(ctx['total'], Decimal('5.00'))
        self.assertEqual(dict(ctx['by_cashier']), {'cash1': Decimal('5.00')})
        self.assertNotIn(o_cash, list(ctx['cashiers']))
        self.assertNotContains(resp, 'Bleach')
        today = timezone.localdate().isoformat()
        resp = self.client.get('/reports/discounts/', {'from': today, 'to': today})
        self.assertEqual(len(resp.context['attempts']), 0)
        self.assertNotContains(resp, 'cash-b')

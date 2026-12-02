from datetime import date, datetime
from decimal import Decimal

from django.test import TestCase
from django.utils import timezone

from products.figures import figures
from products.models import Product, ProductUnit
from sales.models import Refund, Sale, SaleItem
from tenants.middleware import tenant_context
from tenants.test_utils import make_product, make_refund, make_sale, make_tenant, make_user

from .ledger import sales_made, total_of


def at(month, day=15, hour=10):
    return timezone.make_aware(datetime(2026, month, day, hour, 0))


NOV = date(2026, 11, 1)
OCT = date(2026, 10, 1)


class CostsByMonthTests(TestCase):
    databases = {'default', 'archive'}

    def setUp(self):
        self.tenant = make_tenant('store-a')
        self.cashier = make_user(self.tenant, 'cash1')

    def product(self, name, price='50.00', cost=None):
        p = make_product(self.tenant, name=name, price=price, stock=100)
        if cost is not None:
            Product.all_objects.filter(pk=p.pk).update(cost=Decimal(cost))
        return p

    def sale(self, product, qty, when, unit_cost=None):
        sale = make_sale(self.tenant, self.cashier, product, qty=qty)
        Sale.all_objects.filter(pk=sale.pk).update(created_at=when)
        if unit_cost is not None:
            SaleItem.all_objects.filter(sale=sale).update(unit_cost=Decimal(unit_cost))
        return Sale.all_objects.get(pk=sale.pk)

    def costs(self, first=OCT, last=date(2026, 11, 30)):
        from .cogs import costs_by_month
        with tenant_context(self.tenant.id):
            return costs_by_month(first, last)

    def test_saved_cost_then_todays_cost_then_missing(self):
        a = self.product('A')
        b = self.product('B', cost='10')
        c = self.product('C')
        self.sale(a, 2, at(11), unit_cost='30')
        self.sale(b, 3, at(11))
        self.sale(c, 4, at(11))
        data, archive_unavailable = self.costs()
        self.assertFalse(archive_unavailable)
        self.assertEqual(data[NOV]['cogs'], Decimal('90.00'))
        self.assertEqual(data[NOV]['missing_units'], 4)
        self.assertEqual(data[NOV]['missing_sales'], Decimal('200.00'))
        self.assertNotIn(OCT, data)

    def test_case_and_pieces_cost_by_their_own_quantities(self):
        p = self.product('Soda', price='25.00', cost='20')
        case = ProductUnit.all_objects.create(tenant_id=self.tenant.id, product=p, name='Case',
                                              factor=12, price=Decimal('280.00'))
        sale = self.sale(p, 5, at(11))     # loose: no saved cost, today's cost 20 → 100
        SaleItem.all_objects.create(tenant_id=self.tenant.id, sale=sale, product=p, unit=case,
                                    quantity=1, unit_factor=12, unit_price=Decimal('280.00'),
                                    unit_cost=Decimal('240.00'))
        data, _ = self.costs()
        self.assertEqual(data[NOV]['cogs'], Decimal('340.00'))
        self.assertEqual(data[NOV]['missing_units'], 0)

    def _refunded(self, restocked):
        p = self.product('A', cost='99')    # saved cost wins over today's
        sale = self.sale(p, 2, at(10), unit_cost='30')
        make_refund(sale, when=at(11, day=3), qty=1, restocked=restocked)

    def test_restocked_refund_returns_cost_in_refund_month(self):
        self._refunded(restocked=True)
        data, _ = self.costs()
        self.assertEqual(data[OCT]['cogs'], Decimal('60.00'))
        self.assertEqual(data[NOV]['cogs'], Decimal('-30.00'))

    def test_not_restocked_refund_keeps_its_cost(self):
        self._refunded(restocked=False)
        data, _ = self.costs()
        self.assertEqual(data[OCT]['cogs'], Decimal('60.00'))
        self.assertEqual(data.get(NOV, {'cogs': Decimal('0')})['cogs'], Decimal('0'))

    def test_restocked_refund_without_saved_cost_uses_todays_cost(self):
        p = self.product('A', cost='12')
        sale = self.sale(p, 2, at(10))
        make_refund(sale, when=at(11, day=3), qty=1)
        data, _ = self.costs()
        self.assertEqual(data[OCT]['cogs'], Decimal('24.00'))
        self.assertEqual(data[NOV]['cogs'], Decimal('-12.00'))
        self.assertEqual(data[NOV]['missing_units'], 0)

    def _archived_sale(self, sale_id=900, when=None, refunded=False):
        from archive.models import ArchivedSale, ArchivedSaleItem
        sale = ArchivedSale.objects.create(
            tenant_id=self.tenant.id, id=sale_id, or_number=77, status='completed', payment_method='cash',
            total=Decimal('100.00'), created_at=when or at(11), cashier_id=self.cashier.pk, cashier_name='cash1')
        ArchivedSaleItem.objects.create(
            tenant_id=self.tenant.id, sale=sale, product_id=555, product_name='Shampoo', quantity=2,
            unit_price=Decimal('50.00'), unit_cost=Decimal('25.00'), unit_factor=1, base_quantity=2)
        return sale

    def test_archived_sales_count(self):
        a = self.product('A')
        self.sale(a, 1, at(11), unit_cost='10')
        self._archived_sale()
        data, archive_unavailable = self.costs()
        self.assertFalse(archive_unavailable)
        self.assertEqual(data[NOV]['cogs'], Decimal('60.00'))

    def test_archived_restocked_refund_takes_cost_of_its_sale_line(self):
        from archive.models import ArchivedRefund, ArchivedRefundItem
        sale = self._archived_sale(when=at(10))
        refund = ArchivedRefund.objects.create(tenant_id=self.tenant.id, sale=sale, refunded_at=at(11, day=2),
                                               total=Decimal('50.00'))
        ArchivedRefundItem.objects.create(tenant_id=self.tenant.id, refund=refund, product_id=555,
                                          product_name='Shampoo', quantity=1, unit_price=Decimal('50.00'),
                                          restocked=True, base_quantity=1)
        ArchivedRefundItem.objects.create(tenant_id=self.tenant.id, refund=refund, product_id=555,
                                          product_name='Shampoo', quantity=1, unit_price=Decimal('50.00'),
                                          restocked=False, base_quantity=1)
        data, _ = self.costs()
        self.assertEqual(data[OCT]['cogs'], Decimal('50.00'))
        self.assertEqual(data[NOV]['cogs'], Decimal('-25.00'))

    def test_archive_unreachable_gives_main_figures(self):
        from unittest import mock

        from django.db import DatabaseError
        a = self.product('A')
        self.sale(a, 1, at(11), unit_cost='10')
        with mock.patch('reports.cogs.archived_sales_made', side_effect=DatabaseError('down')), \
                self.assertLogs('reports.cogs', 'ERROR'):
            data, archive_unavailable = self.costs()
        self.assertTrue(archive_unavailable)
        self.assertEqual(data[NOV]['cogs'], Decimal('10.00'))

    def test_matches_products_tab_gross_profit(self):
        a = self.product('A', price='50.00')
        b = self.product('B', price='80.00')
        self.sale(a, 3, at(11, day=4), unit_cost='30')
        self.sale(b, 2, at(11, day=20), unit_cost='45.50')
        first, last = NOV, date(2026, 11, 30)
        data, _ = self.costs(first, last)
        with tenant_context(self.tenant.id):
            net_sales = total_of(sales_made(first, last))
            gross_profit = figures(first, last).gross_profit
        self.assertEqual(net_sales - data[NOV]['cogs'], gross_profit)
        self.assertFalse(Refund.all_objects.exists())

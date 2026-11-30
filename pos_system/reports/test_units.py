"""Reports count units sold in base units (a case of 24 is 24), money stays quantity x price."""
from datetime import timedelta
from decimal import Decimal

from django.utils import timezone

from archive.models import ArchivedRefundItem, ArchivedSaleItem
from archive.services import archive_store
from products.figures import figures
from reports.pnl import build_pnl
from reports.tiles import product_rows
from sales.models import Sale
from sales.test_units import UnitSaleTestBase, unit_post
from tenants.middleware import tenant_context
from tenants.models import Tenant
from tenants.test_utils import make_user, pos_login


class UnitReportTests(UnitSaleTestBase):
    databases = {'default', 'archive'}

    def setUp(self):
        super().setUp()
        self.client.post('/new/', unit_post([(self.soap, 1, self.case)], cash_tendered='500.00'))
        self.client.post('/new/', unit_post([(self.soap, 6, None)], cash_tendered='150.00'))
        self.manager = make_user(self.tenant, 'manager1', role='manager')
        self.client.logout()
        pos_login(self.client, self.manager)
        self.today = timezone.localdate()

    def test_product_history_totals(self):
        resp = self.client.get(f'/products/{self.soap.pk}/history/')
        totals = resp.context['totals']
        self.assertEqual(totals['total_units'], 30)
        self.assertEqual(totals['total_revenue'], Decimal('650.00'))
        self.assertEqual(sum(e['units_sold'] for e in resp.context['history']), 30)

    def test_cogs_of_the_case_sale(self):
        with tenant_context(self.tenant.id):
            fig = figures(self.today, self.today, product=self.soap)
        self.assertEqual(fig.units, 30)
        # 250.00 for the case + 6 x 10.42
        self.assertEqual(fig.total_cost, Decimal('250.00') + 6 * Decimal('10.42'))

    def test_dashboard_products_and_refunds_in_base_units(self):
        self.client.post(f'/refund/{Sale.all_objects.order_by('pk').first().pk}/', {
            f'qty_{self.case_item().pk}': '1', f'restock_{self.case_item().pk}': 'on'})
        with tenant_context(self.tenant.id):
            rows, _ = product_rows(self.today, self.today)
        row = next(r for r in rows if r['name'] == 'Soap')
        self.assertEqual((row['units'], row['refund_units']), (30, 24))
        self.assertEqual(row['sales'], Decimal('650.00'))
        self.assertEqual(row['refund_cost'], Decimal('500.00'))

    def case_item(self):
        from sales.models import SaleItem
        return SaleItem.all_objects.get(unit_name='Case')

    def test_pnl_units(self):
        with tenant_context(self.tenant.id):
            data = build_pnl(self.today)
        units = next(r for r in data['rows'] if r['key'] == 'units')
        self.assertEqual(units['total'], 30)

    def test_archive_copies_units_and_reports_keep_them(self):
        self.client.post(f'/refund/{self.case_item().sale_id}/', {f'qty_{self.case_item().pk}': '1'})
        Sale.all_objects.update(created_at=timezone.now() - timedelta(days=200))
        Tenant.objects.filter(pk=self.tenant.pk).update(retention_days=90)
        self.tenant.refresh_from_db()
        self.assertEqual(archive_store(self.tenant), 2)
        case = ArchivedSaleItem.all_objects.get(unit_name='Case')
        self.assertEqual((case.quantity, case.unit_factor, case.base_quantity), (1, 24, 24))
        self.assertEqual(ArchivedRefundItem.all_objects.get().base_quantity, 24)

        today = timezone.localdate()
        start = today - timedelta(days=201)
        with tenant_context(self.tenant.id):
            rows, _ = product_rows(start, today)
        row = next(r for r in rows if r['name'] == 'Soap')
        self.assertEqual((row['units'], row['refund_units']), (30, 24))

    def test_archived_sales_keep_units_in_history_and_cogs(self):
        Sale.all_objects.update(created_at=timezone.now() - timedelta(days=200))
        Tenant.objects.filter(pk=self.tenant.pk).update(retention_days=90)
        self.tenant.refresh_from_db()
        self.assertEqual(archive_store(self.tenant), 2)
        start = self.today - timedelta(days=201)
        with tenant_context(self.tenant.id):
            fig = figures(start, self.today, product=self.soap, include_archive=True)
        self.assertEqual(fig.units, 30)
        self.assertEqual(fig.total_cost, Decimal('250.00') + 6 * Decimal('10.42'))

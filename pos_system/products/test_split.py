"""Splitting a product's base unit (kilo -> ½ kilo) rescales its numbers and its history."""
from decimal import Decimal
from unittest import mock

from django.db import DatabaseError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from archive.models import ArchivedRefund, ArchivedRefundItem, ArchivedSale, ArchivedSaleItem
from products.models import BaseUnitChange, Product, ProductUnit
from products.split import apply_split_to_archive, split_base_unit
from products.units import UnitError
from receiving.models import Delivery, DeliveryLine
from receiving.services import void_delivery
from receiving.tests.helpers import make_delivery, make_supplier
from sales.models import RefundItem, SaleItem
from stock.models import StockAdjustment, StockCount, StockCountLine
from stock.tests.helpers import make_adjustment, make_count
from tenants.test_utils import make_product, make_refund, make_sale, make_tenant, make_user, pos_login

HALF = '½ kilo'


class SplitTestBase(TestCase):
    databases = {'default', 'archive'}

    def setUp(self):
        self.tenant = make_tenant('store-a')
        self.manager = make_user(self.tenant, 'manager1', role='manager')
        pos_login(self.client, self.manager)
        rice = make_product(self.tenant, 'Rice', price='55.00', stock=100)
        Product.all_objects.filter(pk=rice.pk).update(
            base_unit='kilo', cost=Decimal('50.0000'), reorder_level=10, reorder_quantity=40, barcode='4801')
        self.rice = Product.all_objects.get(pk=rice.pk)
        self.sack = ProductUnit.all_objects.create(
            tenant_id=self.tenant.id, product=self.rice, name='Sack', factor=25, price=Decimal('1300.00'))
        self.sale = make_sale(self.tenant, self.manager, self.rice, qty=3)
        make_refund(self.sale, qty=1)
        self.delivery = make_delivery(self.tenant, make_supplier(self.tenant), [(self.rice, 2, '50.00')])
        DeliveryLine.all_objects.update(previous_cost=Decimal('48.0000'))
        make_adjustment(self.tenant, self.rice, -2, cost='50.0000')
        archived = ArchivedSale.all_objects.create(
            id=99999, tenant_id=self.tenant.id, status='completed', payment_method='cash',
            total=Decimal('220.00'), created_at=timezone.now())
        self.archived_item = ArchivedSaleItem.all_objects.create(
            tenant_id=self.tenant.id, sale=archived, product_id=self.rice.pk, product_name='Rice',
            quantity=4, unit_price=Decimal('55.00'), unit_name='kilo', unit_factor=1, base_quantity=4)
        refund = ArchivedRefund.all_objects.create(tenant_id=self.tenant.id, sale=archived,
                                                   refunded_at=timezone.now())
        self.archived_refund_item = ArchivedRefundItem.all_objects.create(
            tenant_id=self.tenant.id, refund=refund, product_id=self.rice.pk, product_name='Rice',
            quantity=1, unit_price=Decimal('55.00'), base_quantity=1)
        self.url = reverse('products:split_base_unit', args=[self.rice.pk])

    def split(self):
        return self.client.post(self.url, {'new_base': HALF, 'factor': '2'})


class SplitTests(SplitTestBase):
    def test_split_scales_everything(self):
        applied = make_count(self.tenant, [self.rice])
        StockCountLine.all_objects.filter(count=applied).update(expected=100, counted=98)
        StockCount.all_objects.filter(pk=applied.pk).update(status='applied')

        resp = self.split()
        self.assertRedirects(resp, reverse('products:units', args=[self.rice.pk]))

        rice = Product.all_objects.get(pk=self.rice.pk)
        self.assertEqual((rice.stock, rice.price, rice.cost, rice.reorder_level, rice.reorder_quantity),
                         (200, Decimal('27.50'), Decimal('25.0000'), 20, 80))
        self.assertEqual(rice.base_unit, HALF)
        self.assertIsNone(rice.barcode)
        self.sack.refresh_from_db()
        self.assertEqual(self.sack.factor, 50)
        kilo = ProductUnit.all_objects.get(product=rice, name='kilo')
        self.assertEqual((kilo.factor, kilo.price, kilo.barcode, kilo.is_active),
                         (2, Decimal('55.00'), '4801', True))

        item = SaleItem.all_objects.get(sale=self.sale)
        self.assertEqual((item.quantity, item.unit_factor, item.base_quantity), (3, 2, 6))
        self.assertEqual((item.unit, item.unit_name), (kilo, 'kilo'))
        self.assertEqual(item.unit_price, Decimal('55.00'))
        refund_item = RefundItem.all_objects.get()
        self.assertEqual((refund_item.quantity, refund_item.base_quantity), (1, 2))
        adjustment = StockAdjustment.all_objects.get()
        self.assertEqual((adjustment.quantity_change, adjustment.unit_cost), (-4, Decimal('25.0000')))
        self.assertEqual(adjustment.value, Decimal('100.00'))
        line = DeliveryLine.all_objects.get()
        self.assertEqual((line.quantity, line.unit_factor, line.unit_cost), (2, 2, Decimal('50.00')))
        self.assertEqual((line.unit, line.unit_name), (kilo, 'kilo'))
        self.assertEqual(line.previous_cost, Decimal('24.0000'))
        count_line = StockCountLine.all_objects.get(count=applied)
        self.assertEqual((count_line.expected, count_line.counted), (200, 196))

        change = BaseUnitChange.all_objects.get()
        self.assertEqual((change.old_base, change.new_base, change.factor, change.changed_by),
                         ('kilo', HALF, 2, self.manager))

        history = self.client.get(reverse('products:product_history', args=[self.rice.pk]))
        self.assertEqual(history.context['totals']['total_units'], 6)
        self.assertContains(history, 'kilo → ½ kilo')

    def test_held_sale_resumes_in_the_old_base(self):
        held = make_sale(self.tenant, self.manager, self.rice, qty=3, status='pending')
        self.split()
        resp = self.client.get(reverse('sales:resume_sale', args=[held.pk]))
        self.assertEqual(resp.context['pending_removed'], [])
        line = resp.context['pending_cart'][0]
        self.assertEqual((line['quantity'], line['unit_name'], line['factor']), (3, 'kilo', 2))

    def test_voiding_a_delivery_from_before_the_split(self):
        self.split()
        void_delivery(Delivery.all_objects.get(), user=self.manager, reason='wrong supplier')
        rice = Product.all_objects.get(pk=self.rice.pk)
        self.assertEqual((rice.stock, rice.cost), (196, Decimal('24.0000')))

    def test_refused_when_archive_unreachable(self):
        with mock.patch('products.split.ArchivedSaleItem.all_objects.using', side_effect=DatabaseError):
            resp = self.split()
        self.assertContains(resp, 'The archive can&#x27;t be reached; nothing was changed. Try again later.')
        rice = Product.all_objects.get(pk=self.rice.pk)
        self.assertEqual((rice.stock, rice.base_unit, rice.barcode), (100, 'kilo', '4801'))
        self.assertEqual(SaleItem.all_objects.get().base_quantity, 3)
        self.assertEqual(ProductUnit.all_objects.get().factor, 25)
        self.assertFalse(BaseUnitChange.all_objects.exists())

    def test_refused_when_a_unit_would_get_too_big(self):
        resp = self.client.post(self.url, {'new_base': 'gram', 'factor': '500'})
        self.assertEqual(resp.context['errors']['factor'],
                         ['Too big: 1 Sack would hold 12500 grams, and a unit can hold at most 10000.'])
        self.assertEqual(Product.all_objects.get(pk=self.rice.pk).base_unit, 'kilo')
        self.split()
        self.assertEqual(Product.all_objects.get(pk=self.rice.pk).base_unit, HALF)

    def test_none_stays_none(self):
        Product.all_objects.filter(pk=self.rice.pk).update(cost=None, reorder_level=None,
                                                          reorder_quantity=None, barcode=None)
        DeliveryLine.all_objects.update(previous_cost=None)
        StockAdjustment.all_objects.update(unit_cost=None)
        self.split()
        self.assertIsNone(DeliveryLine.all_objects.get().previous_cost)
        self.assertIsNone(StockAdjustment.all_objects.get().unit_cost)
        rice = Product.all_objects.get(pk=self.rice.pk)
        self.assertEqual((rice.cost, rice.reorder_level, rice.reorder_quantity), (None, None, None))
        self.assertIsNone(ProductUnit.all_objects.get(product=rice, name='kilo').barcode)

    def test_price_and_cost_round_half_up(self):
        Product.all_objects.filter(pk=self.rice.pk).update(price=Decimal('0.05'), cost=Decimal('0.0001'))
        split_base_unit(Product.all_objects.get(pk=self.rice.pk), new_base=HALF, factor=2, user=self.manager)
        rice = Product.all_objects.get(pk=self.rice.pk)
        self.assertEqual((rice.price, rice.cost), (Decimal('0.03'), Decimal('0.0001')))

    def test_archive_step_scales_once(self):
        self.split()
        self.archived_item.refresh_from_db()
        self.assertEqual((self.archived_item.unit_factor, self.archived_item.base_quantity), (2, 8))
        self.archived_refund_item.refresh_from_db()
        self.assertEqual(self.archived_refund_item.base_quantity, 2)
        change = BaseUnitChange.all_objects.get()
        self.assertTrue(change.archive_done)
        self.assertEqual(change.archived_item_ids, [self.archived_item.pk])
        self.assertEqual(change.archived_refund_item_ids, [self.archived_refund_item.pk])

        self.assertEqual(apply_split_to_archive(change), 0)
        self.archived_item.refresh_from_db()
        self.assertEqual(self.archived_item.base_quantity, 8)

    def test_archive_failure_can_be_retried(self):
        with mock.patch('products.views_units.apply_split_to_archive', side_effect=RuntimeError('down')),                 self.assertLogs('products.views_units', 'ERROR'):
            resp = self.split()
        self.assertRedirects(resp, self.url)
        self.assertEqual(Product.all_objects.get(pk=self.rice.pk).stock, 200)
        self.assertContains(self.client.get(self.url), "Archived sales weren't updated yet.")
        self.archived_item.refresh_from_db()
        self.assertEqual(self.archived_item.base_quantity, 4)

        resp = self.client.post(self.url, {'retry': '1'})
        self.assertRedirects(resp, reverse('products:units', args=[self.rice.pk]))
        self.archived_item.refresh_from_db()
        self.assertEqual(self.archived_item.base_quantity, 8)
        self.assertTrue(BaseUnitChange.all_objects.get().archive_done)

    def test_refused_on_open_count(self):
        make_count(self.tenant, [self.rice], name='Aisle 3')
        resp = self.split()
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Rice is on the open count &quot;Aisle 3&quot;. Apply or cancel it first.')
        with self.assertRaises(UnitError) as caught:
            split_base_unit(self.rice, new_base=HALF, factor=2, user=self.manager)
        self.assertEqual(caught.exception.errors['__all__'],
                         ['Rice is on the open count "Aisle 3". Apply or cancel it first.'])
        rice = Product.all_objects.get(pk=self.rice.pk)
        self.assertEqual((rice.stock, rice.base_unit, rice.barcode), (100, 'kilo', '4801'))
        self.assertEqual(SaleItem.all_objects.get().base_quantity, 3)
        self.assertFalse(BaseUnitChange.all_objects.exists())

    def test_validation(self):
        for new_base, factor in [('', '2'), ('x' * 31, '2'), ('KILO', '2'), ('sack', '2'),
                                 (HALF, '1'), (HALF, '10001'), (HALF, '2.5'), (HALF, 'x')]:
            with self.subTest(new_base=new_base, factor=factor):
                resp = self.client.post(self.url, {'new_base': new_base, 'factor': factor})
                self.assertEqual(resp.status_code, 200)
                self.assertTrue(resp.context['errors'])
        self.assertEqual(Product.all_objects.get(pk=self.rice.pk).base_unit, 'kilo')
        self.assertFalse(BaseUnitChange.all_objects.exists())

    def test_managers_only(self):
        for role in ('cashier', 'stockman'):
            with self.subTest(role=role):
                user = make_user(self.tenant, f'{role}1', role='cashier', can_access_products=True)
                self.client.logout()
                pos_login(self.client, user)
                self.assertRedirects(self.client.get(self.url), reverse('sales:dashboard'),
                                     fetch_redirect_response=False)
                self.split()
                self.assertEqual(Product.all_objects.get(pk=self.rice.pk).base_unit, 'kilo')
        units = self.client.get(reverse('products:units', args=[self.rice.pk]))
        self.assertNotContains(units, self.url)

    def test_products_switch_needed(self):
        manager = make_user(self.tenant, 'manager2', role='manager', can_access_products=False)
        self.client.logout()
        pos_login(self.client, manager)
        self.split()
        self.assertEqual(Product.all_objects.get(pk=self.rice.pk).base_unit, 'kilo')

    def test_preview_warns(self):
        self.assertContains(self.client.get(reverse('products:units', args=[self.rice.pk])), self.url)
        resp = self.client.get(self.url, {'new_base': HALF, 'factor': '2'})
        self.assertContains(resp, "This can't be undone.")
        for text in ['100 kilos', '200 ½ kilos', '₱55.00', '₱27.50', '₱50.00', '₱25.00',
                     '1 Sack = 25 kilos', '1 Sack = 50 ½ kilos', '1 kilo = 2 ½ kilos']:
            self.assertContains(resp, text)
        self.assertEqual(Product.all_objects.get(pk=self.rice.pk).stock, 100)

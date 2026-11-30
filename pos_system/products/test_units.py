from decimal import Decimal

from django.test import TestCase

from sales.models import SaleItem
from products.forms import ProductForm
from products.models import Product, ProductUnit
from products.units import UnitError, barcode_in_use, format_stock, resolve_unit, unit_payloads
from tenants.middleware import tenant_context
from tenants.test_utils import make_product, make_sale, make_tenant, make_user


def make_unit(tenant, product, name='Sack', factor=25, price='500.00', **kw):
    return ProductUnit.all_objects.create(
        tenant_id=tenant.id, product=product, name=name, factor=factor, price=Decimal(price), **kw)


class UnitTests(TestCase):
    def setUp(self):
        self.tenant = make_tenant('store-a')
        self.cashier = make_user(self.tenant, 'cash1')

    def kilo_product(self, stock):
        p = make_product(self.tenant, 'Rice', stock=stock)
        Product.all_objects.filter(pk=p.pk).update(base_unit='kilo')
        return Product.all_objects.get(pk=p.pk)

    def test_backfilled_lines_read_as_base_unit(self):
        sale = make_sale(self.tenant, self.cashier, make_product(self.tenant), qty=3)
        item = SaleItem.all_objects.get(sale=sale)
        self.assertEqual(item.unit_factor, 1)
        self.assertEqual(item.base_quantity, 3)

    def test_barcode_in_use_checks_products_and_units_both_ways(self):
        soap = make_product(self.tenant, 'Soap')
        Product.all_objects.filter(pk=soap.pk).update(barcode='111')
        rice = make_product(self.tenant, 'Rice')
        unit = make_unit(self.tenant, rice, barcode='222')
        tid = self.tenant.id
        self.assertEqual(barcode_in_use(tid, '111'), 'Soap')
        self.assertEqual(barcode_in_use(tid, '222'), 'Rice')
        self.assertIsNone(barcode_in_use(tid, '333'))
        self.assertIsNone(barcode_in_use(tid, ''))
        self.assertIsNone(barcode_in_use(tid, '111', exclude_product_id=soap.pk))
        self.assertIsNone(barcode_in_use(tid, '222', exclude_unit_id=unit.pk))

    def test_barcode_in_use_is_per_store(self):
        other = make_tenant('store-b')
        rice = make_product(other, 'Rice')
        make_unit(other, rice, barcode='222')
        self.assertIsNone(barcode_in_use(self.tenant.id, '222'))
        self.assertEqual(barcode_in_use(other.id, '222'), 'Rice')

    def test_product_form_refuses_a_unit_barcode(self):
        soap = make_product(self.tenant, 'Soap')
        make_unit(self.tenant, soap, name='Box', barcode='999')
        with tenant_context(self.tenant.id):
            form = ProductForm({'name': 'Shampoo', 'price': '10.00', 'stock': '1', 'barcode': '999'})
            self.assertFalse(form.is_valid())
            self.assertEqual(form.errors['barcode'], ['That barcode is already used by Soap.'])

    def test_format_stock(self):
        self.assertEqual(format_stock(make_product(self.tenant, 'Pen', stock=5)), '5 pieces')
        rice = self.kilo_product(307)
        make_unit(self.tenant, rice)
        self.assertEqual(format_stock(rice), '307 kilos · 12 sacks + 7 kilos')
        self.assertEqual(format_stock(rice, 300), '300 kilos · 12 sacks')
        self.assertEqual(format_stock(rice, 1), '1 kilo')
        self.assertEqual(format_stock(rice, 24), '24 kilos')
        self.assertEqual(format_stock(rice, 25), '25 kilos · 1 sack')

    def test_resolve_unit(self):
        rice = self.kilo_product(10)
        other = make_product(self.tenant, 'Soap')
        sack = make_unit(self.tenant, rice)
        foreign = make_unit(self.tenant, other, name='Box', factor=12)
        dead = make_unit(self.tenant, rice, name='Bag', factor=5, is_active=False)
        self.assertIsNone(resolve_unit(rice, None))
        self.assertEqual(resolve_unit(rice, sack.pk), sack)
        for bad in (foreign.pk, dead.pk, 99999):
            with self.assertRaises(UnitError) as ctx:
                resolve_unit(rice, bad)
            self.assertEqual(ctx.exception.errors, {'__all__': [
                'A unit in the sale is no longer available. Please re-add the item.']})

    def test_unit_payloads(self):
        rice = self.kilo_product(10)
        sack = make_unit(self.tenant, rice, barcode='222')
        make_unit(self.tenant, rice, name='Bag', factor=5, is_active=False)
        self.assertEqual(unit_payloads(rice), [
            {'id': sack.pk, 'name': 'Sack', 'factor': 25, 'price': '500.00', 'barcode': '222'}])

    def test_cost_keeps_four_decimals(self):
        p = make_product(self.tenant)
        Product.all_objects.filter(pk=p.pk).update(cost=Decimal('10.4167'))
        self.assertEqual(Product.all_objects.get(pk=p.pk).cost, Decimal('10.4167'))

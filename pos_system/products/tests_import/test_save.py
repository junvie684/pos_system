from datetime import date
from decimal import Decimal
from unittest.mock import patch

from django.db import IntegrityError, connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from batches.models import Batch
from products import import_save
from products.import_check import check_rows
from products.import_file import COLUMNS, SheetRow
from products.import_save import ImportSaveError, import_rows
from products.models import Category, Product, ProductUnit
from tenants.middleware import tenant_context
from tenants.test_utils import make_category, make_product, make_tenant


def row(number=2, **values):
    cells = {key: '' for key, _ in COLUMNS}
    cells.update({'name': f'Item {number}', 'price': '10'})
    cells.update(values)
    return SheetRow(number, cells)


class ImportRowsTests(TestCase):
    def setUp(self):
        self.store = make_tenant('store-a')

    def check(self, *rows):
        with tenant_context(self.store.id):
            return check_rows(list(rows), self.store.id)

    def save(self, result):
        with tenant_context(self.store.id):
            return import_rows(result)

    def products(self):
        return Product.all_objects.filter(tenant_id=self.store.id)

    def categories(self):
        return Category.all_objects.filter(tenant_id=self.store.id)

    def test_store_photo_setting_is_read_once_per_import(self):
        result = self.check(row(2), row(3), row(4))
        with CaptureQueriesContext(connection) as queries:
            self.save(result)
        self.assertEqual(sum('product_images' in q['sql'] for q in queries.captured_queries), 1)

    def test_imports_products_categories_and_pack(self):
        result = self.check(
            row(2, name='Chips', category='Snacks', price='15.50', cost='12.25', stock='40',
                unit='pack', barcode='111', reorder_level='8', reorder_quantity='24'),
            row(3, name='Soda', pack_name='case', pack_size='24', pack_price='400.00'),
            row(4, name='Soap'))
        self.assertEqual(self.save(result), (3, 1))
        chips = self.products().get(name='Chips')
        with tenant_context(self.store.id):
            self.assertEqual(chips.category.name, 'Snacks')
        self.assertEqual(
            (chips.price, chips.cost, chips.stock, chips.base_unit, chips.barcode,
             chips.reorder_level, chips.reorder_quantity),
            (Decimal('15.50'), Decimal('12.25'), 40, 'pack', '111', 8, 24))
        unit = ProductUnit.all_objects.get(product__name='Soda')
        self.assertEqual((unit.tenant_id, unit.name, unit.factor, unit.price, unit.for_receiving),
                         (self.store.id, 'case', 24, Decimal('400.00'), False))
        self.assertEqual(self.products().count(), 3)

    def test_tracked_product_gets_opening_batch(self):
        result = self.check(row(2, track_expiry='yes', stock='10', expiry_date='2027-06-30',
                                batch_number='LOT9'))
        self.save(result)
        batch = Batch.all_objects.get(tenant_id=self.store.id)
        self.assertEqual(
            (batch.source, batch.quantity_remaining, batch.expiry_date, batch.batch_number),
            ('opening', 10, date(2027, 6, 30), 'LOT9'))

    def test_category_spelling_from_first_row(self):
        result = self.check(row(2, category='noodles'), row(3, category='Noodles'))
        self.assertEqual(self.save(result), (2, 1))
        category = self.categories().get()
        self.assertEqual(category.name, 'noodles')
        self.assertEqual(self.products().filter(category=category).count(), 2)

    def test_existing_category_is_reused_whatever_the_case(self):
        category = make_category(self.store, 'Noodles')
        self.assertEqual(self.save(self.check(row(2, category=' NOODLES '))), (1, 0))
        self.assertEqual(self.products().get().category_id, category.pk)
        self.assertEqual(self.categories().count(), 1)

    def test_category_added_after_the_check_is_not_duplicated(self):
        result = self.check(row(2, category='Noodles'))
        category = make_category(self.store, 'noodles')
        self.assertEqual(self.save(result), (1, 0))
        self.assertEqual(self.products().get().category_id, category.pk)
        self.assertEqual(self.categories().count(), 1)

    def test_fix_and_skipped_rows_not_saved(self):
        make_product(self.store, name='Old')
        result = self.check(row(2, name='Old'), row(3, price='', category='Bad'), row(4))
        self.assertEqual(self.save(result), (1, 0))
        self.assertEqual(sorted(self.products().values_list('name', flat=True)),
                         ['Item 4', 'Old'])
        self.assertEqual(self.categories().count(), 0)

    def assertNothingSaved(self):
        self.assertEqual(Batch.all_objects.count(), 0)
        self.assertEqual(ProductUnit.all_objects.count(), 0)
        self.assertEqual(self.categories().count(), 0)

    def assertSaveFails(self, result, message, cause):
        with self.assertLogs('products.import_save', 'ERROR'):
            with self.assertRaises(ImportSaveError) as caught:
                self.save(result)
        self.assertEqual(str(caught.exception), message)
        self.assertIsInstance(caught.exception.__cause__, cause)

    def test_failure_mid_import_saves_nothing(self):
        result = self.check(
            row(2, category='Snacks', stock='5', track_expiry='yes',
                pack_name='case', pack_size='24', pack_price='400'),
            row(3))
        real = import_save.save_product_form
        calls = []

        def fail_on_second(form):
            calls.append(form)
            if len(calls) == 2:
                raise IntegrityError('duplicate barcode')
            return real(form)

        with patch('products.import_save.save_product_form', side_effect=fail_on_second):
            self.assertSaveFails(
                result, 'another product or barcode changed while importing', IntegrityError)
        self.assertEqual(self.products().count(), 0)
        self.assertNothingSaved()

    def test_unexpected_failure_is_logged_and_not_shown(self):
        result = self.check(row(2, category='Snacks'))
        with patch('products.import_save.save_product_form', side_effect=KeyError('snacks')):
            self.assertSaveFails(result, 'something went wrong while saving', KeyError)
        self.assertEqual(self.products().count(), 0)
        self.assertNothingSaved()

    def test_row_no_longer_valid_names_the_row(self):
        result = self.check(row(2, category='Snacks'), row(3, barcode='222'))
        other = make_product(self.store, name='Added meanwhile')
        Product.all_objects.filter(pk=other.pk).update(barcode='222')
        with self.assertRaisesMessage(
                ImportSaveError, 'row 3: Barcode: That barcode is already used by Added meanwhile.'):
            self.save(result)
        self.assertEqual(self.products().count(), 1)
        self.assertNothingSaved()

    def test_pack_no_longer_valid_names_the_row(self):
        result = self.check(row(2, category='Snacks', pack_name='case', pack_size='24',
                                pack_price='400', pack_barcode='333'))
        other = make_product(self.store, name='Added meanwhile')
        Product.all_objects.filter(pk=other.pk).update(barcode='333')
        with self.assertRaisesMessage(
                ImportSaveError,
                'row 2: Pack barcode: That barcode is already used by Added meanwhile.'):
            self.save(result)
        self.assertEqual(self.products().count(), 1)
        self.assertNothingSaved()

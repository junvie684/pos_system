from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from products.import_check import check_rows
from products.import_file import COLUMNS, SheetRow
from products.models import Product, ProductUnit
from tenants.middleware import tenant_context
from tenants.test_utils import make_category, make_product, make_tenant

COKE_CODE = '4801981118502'


def row(number=2, **values):
    cells = {key: '' for key, _ in COLUMNS}
    cells.update({'name': f'Item {number}', 'price': '10'})
    cells.update(values)
    return SheetRow(number, cells)


class CheckRowsTests(TestCase):
    def setUp(self):
        self.store = make_tenant('store-a')
        self.other = make_tenant('store-b')
        coke = make_product(self.store, name='Coke Mismo 295ml')
        Product.all_objects.filter(pk=coke.pk).update(barcode=COKE_CODE)
        make_category(self.store, 'Noodles')
        theirs = make_product(self.other, name='Their Soap')
        Product.all_objects.filter(pk=theirs.pk).update(barcode='999000111')

    def check(self, *rows):
        with tenant_context(self.store.id):
            return check_rows(list(rows), self.store.id)

    def one(self, **values):
        return self.check(row(**values)).rows[0]

    def assertFix(self, checked, start):
        self.assertEqual(checked.status, 'fix')
        self.assertTrue(checked.problem.startswith(start), checked.problem)

    def test_good_row_is_ready_and_new_category_listed(self):
        result = self.check(row(2, category='Snacks'), row(3, category='noodles'),
                            row(4, category=' SNACKS '), row(5, category='Drinks', price=''))
        self.assertEqual([r.number for r in result.ready], [2, 3, 4])
        self.assertEqual(result.new_categories, ['Snacks'])
        first = result.rows[0]
        self.assertEqual(first.category_name, 'Snacks')
        self.assertEqual(first.product_data['category'], '')
        self.assertEqual(first.product_data['stock'], '0')
        self.assertIsNone(first.pack_data)
        self.assertEqual(first.reasons, [])

    def test_existing_name_skipped_even_with_bad_price(self):
        checked = self.one(name=' coke mismo 295ML ', price='')
        self.assertEqual(checked.status, 'skipped')
        self.assertEqual(checked.reasons, ['"coke mismo 295ML" is already a product'])

    def test_existing_barcode_skipped(self):
        checked = self.one(name='New thing', barcode=COKE_CODE)
        self.assertEqual(checked.status, 'skipped')
        self.assertTrue(checked.problem.startswith('That barcode is already used by'))

    def test_inactive_product_and_pack_barcode_of_store_skip(self):
        with tenant_context(self.store.id):
            coke = Product.objects.get(barcode=COKE_CODE)
            Product.objects.filter(pk=coke.pk).update(is_active=False)
            ProductUnit.objects.create(product=coke, name='case', factor=12, price=100,
                                       barcode='CASE-1')
        result = self.check(row(2, name='Coke Mismo 295ml'), row(3, barcode='CASE-1'))
        self.assertEqual([r.status for r in result.rows], ['skipped', 'skipped'])

    def test_reupload_is_all_skipped(self):
        result = self.check(row(2, name='Coke Mismo 295ml'),
                            row(3, name='COKE MISMO 295ML'))
        self.assertEqual(result.ready, [])
        self.assertEqual(result.fix, [])
        self.assertEqual(len(result.skipped), 2)

    def test_required_and_type_errors(self):
        self.assertEqual(self.one(price='').reasons, ['Price is empty'])
        self.assertEqual(self.one(name='').reasons, ['Name is empty'])
        self.assertFix(self.one(stock='1.5'), 'Stock: ')
        self.assertFix(self.one(expiry_date='soon'), 'Expiry date: ')
        both = self.one(price='', stock='1.5')
        self.assertEqual(len(both.reasons), 2)
        self.assertIn('Price is empty; Stock: ', both.problem)

    def test_negative_price_is_refused(self):
        self.assertEqual(self.one(price='-1').reasons, ['Price: Price cannot be negative.'])

    def test_long_category_name_is_refused(self):
        self.assertFix(self.one(category='x' * 101), 'Category: ')

    def test_track_expiry_words(self):
        for word, on in (('YES', 'on'), ('n', ''), ('1', 'on'), ('True', 'on'), ('False', '')):
            checked = self.one(track_expiry=word)
            self.assertEqual(checked.status, 'ready', word)
            self.assertEqual(checked.product_data['track_batches'], on, word)
        self.assertEqual(self.one(track_expiry='maybe').reasons,
                         ['Track expiry: use yes or no'])

    def test_tracked_without_expiry_is_ready(self):
        self.assertEqual(self.one(track_expiry='yes', stock='10').status, 'ready')

    def test_pack_rules(self):
        good = self.one(pack_name='case', pack_size='24', pack_price='400')
        self.assertEqual(good.status, 'ready')
        self.assertEqual(good.pack_data, {'name': 'case', 'factor': '24', 'price': '400',
                                          'barcode': '', 'for_receiving': ''})
        self.assertFix(self.one(pack_name='case', pack_size='1', pack_price='400'),
                       'Pack size: ')
        self.assertEqual(self.one(pack_name='case').reasons,
                         ['Pack size is empty', 'Pack price is empty'])
        self.assertEqual(self.one(pack_size='24').reasons, ['Pack name is empty'])
        self.assertFix(self.one(unit='sachet', pack_name='Sachet', pack_size='24',
                                pack_price='400'), 'Pack name: ')

    def test_in_file_duplicate_barcode_and_name(self):
        result = self.check(row(9, barcode='4800888141125'), row(22, barcode='4800888141125'),
                            row(30, name='Twin'), row(31, name='TWIN'))
        self.assertEqual([r.reasons for r in result.rows], [
            ['barcode 4800888141125 is on row 22 too'],
            ['barcode 4800888141125 is on row 9 too'],
            ['the same name is on row 31 too'],
            ['the same name is on row 30 too'],
        ])

    def test_product_and_pack_barcodes_share_one_namespace(self):
        result = self.check(
            row(2, barcode='555'),
            row(3, pack_name='case', pack_size='6', pack_price='50', pack_barcode='555'))
        self.assertEqual([r.status for r in result.rows], ['fix', 'fix'])

    def test_skipped_rows_do_not_count_as_duplicates(self):
        result = self.check(row(2, name='Coke Mismo 295ml', barcode='777'),
                            row(3, barcode='777'))
        self.assertEqual([r.status for r in result.rows], ['skipped', 'ready'])

    def test_same_barcode_for_product_and_its_own_pack(self):
        checked = self.one(barcode='555', pack_name='case', pack_size='6', pack_price='50',
                           pack_barcode='555')
        self.assertEqual(checked.reasons,
                         ['Pack barcode: That barcode is already used by Item 2.'])

    def test_pack_barcode_taken_is_fix_not_skipped(self):
        self.assertFix(self.one(pack_name='case', pack_size='6', pack_price='50',
                                pack_barcode=COKE_CODE), 'Pack barcode: ')

    def test_other_store_barcode_is_fix_without_naming_it(self):
        message = 'barcode 999000111 is already in use; leave it blank or use another'
        checked = self.one(barcode='999000111')
        self.assertEqual((checked.status, checked.reasons), ('fix', [message]))
        self.assertNotIn('Store-B', checked.problem)
        self.assertNotIn('Their Soap', checked.problem)
        pack = self.one(pack_name='case', pack_size='6', pack_price='50',
                        pack_barcode='999000111')
        self.assertEqual(pack.reasons, [message])

    def test_other_store_pack_barcode_on_a_pack_is_fine(self):
        theirs = Product.all_objects.get(barcode='999000111')
        ProductUnit.all_objects.create(tenant_id=self.other.id, product=theirs, name='box',
                                       factor=6, price=10, barcode='BOX-9')
        self.assertEqual(self.one(barcode='BOX-9').status, 'ready')
        pack = self.one(pack_name='case', pack_size='6', pack_price='50', pack_barcode='BOX-9')
        self.assertEqual(pack.status, 'ready')

    def test_expiry_date_and_batch_need_track_expiry(self):
        date_reason = 'Expiry date needs Track expiry set to yes'
        batch_reason = 'Batch no. needs Track expiry set to yes'
        for word in ('', 'no'):
            self.assertEqual(self.one(track_expiry=word, expiry_date='2027-06-30').reasons,
                             [date_reason], word)
        self.assertEqual(self.one(batch_number='B1').reasons, [batch_reason])
        self.assertEqual(self.one(expiry_date='2027-06-30', batch_number='B1').reasons,
                         [date_reason, batch_reason])
        self.assertEqual(self.one(track_expiry='yes', expiry_date='2027-06-30',
                                  batch_number='B1', stock='5').status, 'ready')

    def test_excel_errors_are_not_data(self):
        for value in ('#N/A', '#REF!', '#VALUE!', '#DIV/0!', '#NAME?', '#NUM!', '#NULL!',
                      '#SPILL!', '#CALC!', '#GETTING_DATA'):
            checked = self.one(name=value)
            self.assertEqual((checked.status, checked.reasons),
                             ('fix', [f'Name has an Excel error ({value})']))
        result = self.check(row(2, category='#REF!'), row(3, barcode='#N/A'),
                            row(4, barcode='#N/A'), row(5, price='#VALUE!'),
                            row(6, pack_name='case', pack_size='#N/A', pack_price='5'))
        self.assertEqual([r.reasons for r in result.rows], [
            ['Category has an Excel error (#REF!)'],
            ['Barcode has an Excel error (#N/A)'],
            ['Barcode has an Excel error (#N/A)'],
            ['Price has an Excel error (#VALUE!)'],
            ['Pack size has an Excel error (#N/A)'],
        ])
        self.assertEqual({r.status for r in result.rows}, {'fix'})
        self.assertEqual(result.new_categories, [])

    def test_existing_name_still_skipped_despite_excel_error(self):
        self.assertEqual(self.one(name='Coke Mismo 295ml', price='#N/A').status, 'skipped')

    def test_name_error_is_fix_even_if_a_product_has_that_name(self):
        make_product(self.store, name='#N/A')
        self.assertEqual(self.one(name='#N/A').status, 'fix')

    def test_barcode_shortened_by_excel(self):
        def message(column, value):
            return (f'{column} was shortened by Excel ({value}); '
                    'format the column as Text and type it again')
        result = self.check(row(2, barcode='4.80777E+12'), row(3, barcode='4.80777E+12'),
                            row(4, pack_name='case', pack_size='6', pack_price='50',
                                pack_barcode='5e12'))
        self.assertEqual([r.reasons for r in result.rows], [
            [message('Barcode', '4.80777E+12')],
            [message('Barcode', '4.80777E+12')],
            [message('Pack barcode', '5e12')],
        ])

    def test_store_photo_setting_is_read_once_per_check(self):
        rows = [row(n, pack_name='case', pack_size='6', pack_price='50') for n in range(2, 52)]
        with CaptureQueriesContext(connection) as queries:
            self.assertEqual(len(self.check(*rows).ready), 50)
        self.assertEqual(sum('product_images' in q['sql'] for q in queries.captured_queries), 1)

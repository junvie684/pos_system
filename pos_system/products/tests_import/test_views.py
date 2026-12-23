import io
import os
import shutil
import tempfile
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

from django.contrib.messages import get_messages
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import Client, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from openpyxl import load_workbook

from products import import_store, views_import
from products.import_save import ImportSaveError
from products.models import Product
from tenants.test_utils import make_product, make_tenant, make_user, pos_login

XLSX = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
GOOD = ('Chips,15,4', 'Soda,20,6', 'Soap,30,2')
BAD = 'Broken,,1'


def csv_upload(*lines, name='products.csv'):
    return SimpleUploadedFile(name, '\n'.join(('Name,Price,Stock',) + lines).encode())


class ImportTestCase(TestCase):
    databases = '__all__'

    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder, True)
        override = override_settings(PRODUCT_IMPORT_DIR=Path(self.folder) / 'imports')
        override.enable()
        self.addCleanup(override.disable)
        self.store = make_tenant('store-a')
        self.manager = make_user(self.store, 'mgr', role='manager')
        pos_login(self.client, self.manager)

    def check(self, *lines):
        return self.client.post('/products/import/check/', {'file': csv_upload(*lines)})

    def token(self):
        return self.client.session['product_import']['token']

    def confirm(self, client=None, token=None):
        return (client or self.client).post('/products/import/confirm/',
                                            {'token': token or self.token()})

    def fix_rows(self, client=None, token=None):
        return (client or self.client).get('/products/import/fix-rows.xlsx',
                                           {'token': token or self.token()})

    def names(self):
        return set(Product.all_objects.filter(tenant_id=self.store.id)
                   .values_list('name', flat=True))


class ImportViewTests(ImportTestCase):
    def test_page_and_template_download(self):
        page = self.client.get('/products/import/')
        self.assertContains(page, 'Download template')
        self.assertContains(page, 'accept=".xlsx,.csv"')
        template = self.client.get('/products/import/template.xlsx')
        self.assertEqual(template['Content-Type'], XLSX)
        self.assertEqual(template['Content-Disposition'],
                         'attachment; filename="products-template.xlsx"')

    def test_check_shows_preview_and_saves_nothing(self):
        page = self.check(*GOOD, BAD)
        self.assertContains(page, '3 ready')
        self.assertContains(page, '1 need fixing')
        self.assertContains(page, 'Import 3 products')
        self.assertContains(page, 'Download rows to fix')
        self.assertContains(page, 'Upload another file')
        self.assertEqual(self.names(), set())
        self.assertEqual(self.client.session['product_import']['ready'], 3)
        self.assertEqual(self.client.session['product_import']['filename'], 'products.csv')

    def test_preview_lists_fix_then_skipped_then_ready(self):
        make_product(self.store, name='Soap')
        body = self.check('Chips,15,4', 'Soap,30,2', BAD).content.decode()
        self.assertLess(body.index('Broken'), body.index('Soap'))
        self.assertLess(body.index('Soap'), body.index('Chips'))

    def test_preview_without_ready_rows_has_no_import_button(self):
        make_product(self.store, name='Soap')
        page = self.check('Soap,30,2')
        self.assertContains(page, '1 already in the system (skipped)')
        self.assertNotContains(page, '/products/import/confirm/')
        self.assertNotRegex(page.content.decode(), r'Import \d')
        self.assertNotContains(page, 'Download rows to fix')

    def test_confirm_imports_and_shows_done(self):
        self.check(*GOOD, BAD)
        response = self.confirm()
        self.assertRedirects(response, '/products/import/', fetch_redirect_response=False)
        self.assertEqual(self.names(), {'Chips', 'Soda', 'Soap'})
        page = self.client.get('/products/import/')
        self.assertContains(page, '3 products imported, 0 new categories.')
        self.assertContains(page, 'Download rows to fix')
        self.assertNotContains(page, 'added meanwhile')
        # Shown once.
        self.assertNotContains(self.client.get('/products/import/'), 'products imported')

    def test_confirm_twice_does_not_claim_rows_were_added_meanwhile(self):
        self.check(*GOOD)
        self.confirm()
        self.confirm()
        page = self.client.get('/products/import/')
        self.assertNotContains(page, 'added meanwhile')
        self.assertEqual(len(self.names()), 3)

    def test_fix_rows_download_after_import(self):
        self.check(*GOOD, BAD)
        self.confirm()
        self.client.get('/products/import/')
        response = self.fix_rows()
        self.assertEqual(response['Content-Type'], XLSX)
        self.assertEqual(response['Content-Disposition'],
                         'attachment; filename="rows-to-fix.xlsx"')
        lines = list(load_workbook(io.BytesIO(response.content)).active.values)
        self.assertEqual(len(lines), 2)
        row = dict(zip(lines[0], lines[1]))
        self.assertEqual(row['Name'], 'Broken')
        self.assertEqual(row['Problem'], 'Price is empty')

    def test_meanwhile_count(self):
        self.check(*GOOD)
        make_product(self.store, name='Soap')
        self.confirm()
        page = self.client.get('/products/import/')
        self.assertContains(page, '2 products imported')
        self.assertContains(page, '1 row was skipped because it was added meanwhile.')

    def test_done_text_for_one(self):
        self.client.post('/products/import/check/', {'file': SimpleUploadedFile(
            'p.csv', b'Name,Price,Category\nChips,15,Snacks')})
        self.confirm()
        self.assertContains(self.client.get('/products/import/'),
                            '1 product imported, 1 new category.')

    def test_meanwhile_count_plural(self):
        self.check(*GOOD)
        make_product(self.store, name='Soap')
        make_product(self.store, name='Soda')
        self.confirm()
        page = self.client.get('/products/import/')
        self.assertContains(page, '1 product imported, 0 new categories.')
        self.assertContains(page, '2 rows were skipped because they were added meanwhile.')

    def test_confirm_locks_the_store_before_checking_again(self):
        # Two sends of one confirm must not both pass the check.
        self.check(*GOOD)
        events = []
        check = views_import.check_rows

        def spy_check(*args):
            events.append('check')
            return check(*args)

        with patch.object(views_import, 'lock_imports_for_store', events.append), \
                patch.object(views_import, 'check_rows', spy_check):
            self.confirm()
        self.assertEqual(events[:2], [str(self.store.id), 'check'])

    def test_file_errors_shown(self):
        response = self.client.post(
            '/products/import/check/',
            {'file': SimpleUploadedFile('old.xls', b'x')})
        self.assertContains(
            response, 'Save the file as .xlsx (Excel Workbook) or .csv and upload it again.')
        self.assertContains(response, 'Download template')
        self.assertNotIn('product_import', self.client.session)

    def test_check_without_a_file_goes_back(self):
        response = self.client.post('/products/import/check/')
        self.assertRedirects(response, '/products/import/', fetch_redirect_response=False)

    def assertExpired(self, response):
        self.assertRedirects(response, '/products/import/', fetch_redirect_response=False)
        self.assertEqual([str(m) for m in get_messages(response.wsgi_request)][-1],
                         views_import.EXPIRED_MESSAGE)

    def test_token_belongs_to_the_session(self):
        self.check(*GOOD, BAD)
        token = self.token()
        other_store = make_tenant('store-b')
        for user in (make_user(self.store, 'mgr-2', role='manager'),
                     make_user(other_store, 'mgr-b', role='manager')):
            client = Client()
            pos_login(client, user)
            self.assertExpired(self.confirm(client, token))
            self.assertExpired(self.fix_rows(client, token))
        self.assertFalse(Product.all_objects.exists())

    def test_another_store_cannot_open_the_file_even_with_its_token_in_session(self):
        self.check(*GOOD, BAD)
        client = Client()
        pos_login(client, make_user(make_tenant('store-b'), 'mgr-b', role='manager'))
        session = client.session
        session['product_import'] = dict(self.client.session['product_import'])
        session.save()
        self.assertExpired(self.confirm(client, self.token()))
        self.assertExpired(self.fix_rows(client, self.token()))
        self.assertFalse(Product.all_objects.exists())

    def test_old_tab_token_is_refused(self):
        self.check(*GOOD)
        for response in (self.confirm(token='x' * 22), self.fix_rows(token='x' * 22)):
            self.assertExpired(response)
        self.assertEqual(self.names(), set())

    def test_expired_upload_asks_for_the_file_again(self):
        self.check(*GOOD, BAD)
        shutil.rmtree(self.folder)
        for response in (self.confirm(), self.fix_rows()):
            self.assertRedirects(response, '/products/import/', fetch_redirect_response=False)
        self.assertContains(self.client.get('/products/import/'), 'Upload the file again.')
        self.assertEqual(self.names(), set())

    def test_save_failure_message(self):
        self.check(*GOOD)
        with patch('products.views_import.import_rows', side_effect=ImportSaveError('boom')):
            response = self.confirm()
        self.assertRedirects(response, '/products/import/', fetch_redirect_response=False)
        self.assertEqual(
            [str(m) for m in get_messages(response.wsgi_request)],
            ["Nothing was imported: boom. Your file wasn't changed; try again."])
        self.assertNotIn('done', self.client.session['product_import'])

    def test_products_list_has_import_button(self):
        self.assertContains(self.client.get('/products/'), 'href="/products/import/"')

    def test_access_switch(self):
        self.check(*GOOD)
        token = self.token()
        self.manager.profile.can_access_products = False
        self.manager.profile.save()
        responses = [self.client.get('/products/import/'),
                     self.client.get('/products/import/template.xlsx'),
                     self.check(*GOOD),
                     self.confirm(token=token),
                     self.fix_rows(token=token)]
        for response in responses:
            self.assertEqual(response.status_code, 302)
            self.assertNotIn('import', response['Location'])
        self.assertEqual(self.names(), set())


class ImportStoreTests(ImportTestCase):
    def save(self, tenant_id='t1', name='Sheet.CSV'):
        return import_store.save_upload(SimpleUploadedFile(name, b'Name,Price'), tenant_id)

    def age(self, hours):
        for path in (Path(self.folder) / 'imports').iterdir():
            then = time.time() - hours * 3600
            os.utime(path, (then, then))

    def test_round_trip_keeps_the_extension(self):
        token = self.save()
        upload = import_store.open_upload(token, 't1')
        self.assertTrue(upload.name.endswith('.csv'))
        self.assertEqual(upload.read(), b'Name,Price')

    def test_another_store_cannot_open_it(self):
        self.assertIsNone(import_store.open_upload(self.save(), 't2'))

    def test_bad_tokens(self):
        self.save()
        for token in ('', None, 'short', '../' * 8, '*' * 22, 'a' * 22):
            with self.subTest(token=token):
                self.assertIsNone(import_store.open_upload(token, 't1'))

    def test_an_old_subfolder_does_not_break_uploading(self):
        self.save()
        (Path(self.folder) / 'imports' / 'stray').mkdir()
        self.age(25)
        token = self.save()
        self.assertIsNotNone(import_store.open_upload(token, 't1'))

    def test_old_files_expire_and_are_deleted(self):
        token = self.save()
        self.age(25)
        self.assertIsNone(import_store.open_upload(token, 't1'))
        self.save()
        self.assertEqual(len(list((Path(self.folder) / 'imports').iterdir())), 1)


class ImportLockTests(TestCase):
    def test_no_lock_statement_on_sqlite(self):
        with CaptureQueriesContext(connection) as queries:
            import_store.lock_imports_for_store('t1')
        self.assertEqual(len(queries), 0)

    def test_advisory_lock_on_postgres(self):
        postgres = MagicMock(vendor='postgresql')
        with patch.object(import_store, 'connection', postgres):
            import_store.lock_imports_for_store('t1')
        cursor = postgres.cursor.return_value.__enter__.return_value
        cursor.execute.assert_called_once_with(
            'SELECT pg_advisory_xact_lock(hashtext(%s))', ['product-import:t1'])

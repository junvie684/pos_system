"""Product photos: taken and shown only when the platform admin turned "Product images"
on for the store. Uploads are checked, shrunk and saved as WebP; turning it off hides
photos but keeps the files."""
import os
import shutil
import tempfile
from io import BytesIO

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from PIL import Image

from products.images import MAX_SIDE
from products.models import Product
from tenants.models import Tenant
from tenants.test_utils import (PASSWORD, make_platform_admin, make_product, make_tenant, make_user,
                                pos_login)

AJAX = {'HTTP_X_REQUESTED_WITH': 'XMLHttpRequest'}
MEDIA = tempfile.mkdtemp(prefix='pos-test-media-')


def picture(name='photo.jpg', size=(1200, 900), fmt='JPEG'):
    buf = BytesIO()
    Image.new('RGB', size, (200, 80, 40)).save(buf, fmt)
    return SimpleUploadedFile(name, buf.getvalue(), content_type=f'image/{fmt.lower()}')


@override_settings(MEDIA_ROOT=MEDIA)
class ProductImageTests(TestCase):
    databases = {'default', 'archive'}   # the Products page shows archive figures

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA, ignore_errors=True)

    def setUp(self):
        self.tenant = make_tenant('store-a')
        self.manager = make_user(self.tenant, 'mgr', role='manager')
        pos_login(self.client, self.manager)

    def turn_on(self, on=True):
        Tenant.objects.filter(pk=self.tenant.pk).update(product_images=on)

    def post(self, url, **fields):
        data = {'name': 'Ensaymada', 'category': '', 'price': '25.00', 'cost': '', 'stock': '10',
                'barcode': '', **fields}
        return self.client.post(url, data, **AJAX).json()

    def add(self, **fields):
        data = self.post('/products/add/', **fields)
        self.assertTrue(data['success'], data)
        return data, Product.all_objects.get(pk=data['product']['pk'])

    # ── Off (the default) ──
    def test_off_by_default_no_photo_box_and_uploads_ignored(self):
        self.assertFalse(self.tenant.product_images)
        self.assertNotContains(self.client.get('/products/'), 'id="add-photo"')
        data, product = self.add(photo=picture())
        self.assertFalse(product.image)
        self.assertEqual(data['product']['image'], '')

    def test_off_hides_photos_but_keeps_the_file(self):
        self.turn_on()
        _, product = self.add(photo=picture())
        path = product.image.path
        self.turn_on(False)
        self.assertNotContains(self.client.get('/products/'), product.image.url)
        self.assertNotContains(self.client.get('/new/'), product.image.url)
        lookup = self.client.get('/api/products/', {'q': 'Ensay'})
        self.assertEqual(lookup.json()['products'][0]['image'], '')
        self.assertTrue(os.path.exists(path))
        self.turn_on()
        self.assertContains(self.client.get('/products/'), product.image.url)

    # ── On ──
    def test_on_shows_the_photo_box(self):
        self.turn_on()
        resp = self.client.get('/products/')
        self.assertContains(resp, 'id="add-photo"')
        self.assertContains(resp, 'id="edit-photo"')

    def test_upload_is_shrunk_and_saved_as_webp(self):
        self.turn_on()
        data, product = self.add(photo=picture(size=(2400, 1200)))
        self.assertTrue(product.image.name.endswith('.webp'))
        self.assertEqual(data['product']['image'], product.image.url)
        with Image.open(product.image.path) as img:
            self.assertEqual(img.format, 'WEBP')
            self.assertEqual(max(img.size), MAX_SIDE)
            self.assertEqual(img.size, (600, 300))

    def test_png_and_webp_are_accepted(self):
        self.turn_on()
        for fmt, name in (('PNG', 'a.png'), ('WEBP', 'b.webp')):
            _, product = self.add(name=name, photo=picture(name, fmt=fmt))
            self.assertTrue(product.image)

    def test_replacing_deletes_the_old_file(self):
        self.turn_on()
        _, product = self.add(photo=picture())
        old = product.image.path
        data = self.post(f'/products/edit/{product.pk}/', photo=picture('new.jpg'))
        self.assertTrue(data['success'])
        product.refresh_from_db()
        self.assertFalse(os.path.exists(old))
        self.assertTrue(os.path.exists(product.image.path))

    def test_editing_without_a_photo_keeps_it(self):
        self.turn_on()
        _, product = self.add(photo=picture())
        name = product.image.name
        self.post(f'/products/edit/{product.pk}/', price='30.00')
        product.refresh_from_db()
        self.assertEqual(product.image.name, name)

    def test_remove_clears_it_and_deletes_the_file(self):
        self.turn_on()
        _, product = self.add(photo=picture())
        path = product.image.path
        data = self.post(f'/products/edit/{product.pk}/', remove_photo='1')
        self.assertEqual(data['product']['image'], '')
        product.refresh_from_db()
        self.assertFalse(product.image)
        self.assertFalse(os.path.exists(path))

    def test_a_fake_picture_is_refused(self):
        self.turn_on()
        fake = SimpleUploadedFile('virus.jpg', b'not really a picture', content_type='image/jpeg')
        data = self.post('/products/add/', photo=fake)
        self.assertFalse(data['success'])
        self.assertEqual(data['errors']['photo'][0]['message'], 'Choose a JPG, PNG or WebP picture.')
        self.assertFalse(Product.all_objects.filter(tenant_id=self.tenant.id).exists())

    def test_a_gif_is_refused(self):
        self.turn_on()
        data = self.post('/products/add/', photo=picture('a.gif', fmt='GIF'))
        self.assertEqual(data['errors']['photo'][0]['message'], 'Choose a JPG, PNG or WebP picture.')

    def test_over_five_mb_is_refused(self):
        self.turn_on()
        big = SimpleUploadedFile('big.jpg', b'\xff' * (5 * 1024 * 1024 + 1), content_type='image/jpeg')
        data = self.post('/products/add/', photo=big)
        self.assertEqual(data['errors']['photo'][0]['message'], 'Choose a picture of 5 MB or less.')

    def test_till_and_price_checker_show_it_when_on(self):
        self.turn_on()
        _, product = self.add(photo=picture(), barcode='4800000000017')
        self.assertContains(self.client.get('/new/'), f'<span class="pc-img"><img src="{product.image.url}"')
        self.assertEqual(self.client.get('/api/products/', {'q': 'Ensay'}).json()['products'][0]['image'],
                         product.image.url)
        kiosk = self.client.get(f'/price-check/{self.tenant.slug}/api/4800000000017/')
        self.assertTrue(kiosk.json()['image'].endswith(product.image.url))

    def test_price_checker_hides_it_when_off(self):
        self.turn_on()
        self.add(photo=picture(), barcode='4800000000024')
        self.turn_on(False)
        kiosk = self.client.get(f'/price-check/{self.tenant.slug}/api/4800000000024/')
        self.assertTrue(kiosk.json()['found'])
        self.assertIsNone(kiosk.json()['image'])

    def test_another_store_keeps_its_own_setting(self):
        self.turn_on()
        other = make_tenant('store-b')
        self.client.logout()
        pos_login(self.client, make_user(other, 'mgr2', role='manager'))
        self.assertNotContains(self.client.get('/products/'), 'id="add-photo"')


class PlatformProductImagesSwitchTests(TestCase):
    databases = {'default', 'archive'}

    def setUp(self):
        self.tenant = make_tenant('store-a')
        make_platform_admin()
        self.client.post('/platform/login/', {'username': 'platform', 'password': PASSWORD})
        self.url = f'/platform/store/{self.tenant.id}/settings/'
        self.base = {'tax_type': 'vat', 'vat_rate': '12', 'default_reorder_level': '5'}

    def test_card_shows_the_switch(self):
        self.assertContains(self.client.get(f'/platform/store/{self.tenant.id}/'), 'name="product_images"')

    def test_switch_turns_on_and_off(self):
        self.client.post(self.url, {**self.base, 'product_images': '1'})
        self.tenant.refresh_from_db()
        self.assertTrue(self.tenant.product_images)
        self.client.post(self.url, self.base)
        self.tenant.refresh_from_db()
        self.assertFalse(self.tenant.product_images)

    def test_store_staff_cannot_change_it(self):
        self.client.logout()
        pos_login(self.client, make_user(self.tenant, 'mgr', role='manager'))
        self.client.post(self.url, {**self.base, 'product_images': '1'})
        self.tenant.refresh_from_db()
        self.assertFalse(self.tenant.product_images)

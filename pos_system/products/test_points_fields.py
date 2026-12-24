"""The product's customer points fields: the form, the Add/Edit page and the unit split."""
from django.test import TestCase
from django.urls import reverse

from products.forms import ProductForm
from products.import_check import check_rows
from products.import_file import COLUMNS, SheetRow
from products.import_save import import_rows
from products.models import Product
from products.split import split_base_unit
from tenants.middleware import tenant_context
from tenants.test_utils import make_product, make_tenant, make_user, pos_login

NEEDS_POINTS = 'Enter the points needed (1 to 1000000).'
SPLIT_NOTICE = 'Customer freebie will be turned off. Set Points needed again for the new unit size.'


class PointsFieldTestBase(TestCase):
    databases = {'default', 'archive'}

    def setUp(self):
        self.tenant = make_tenant('store-a')
        self.manager = make_user(self.tenant, 'manager1', role='manager')
        pos_login(self.client, self.manager)
        self.soap = make_product(self.tenant, 'Soap', price='50.00', stock=10)

    def make_freebie(self, points=40):
        Product.all_objects.filter(pk=self.soap.pk).update(
            is_freebie=True, freebie_points=points, earns_points=False)
        self.soap = Product.all_objects.get(pk=self.soap.pk)

    def points_of(self, product):
        product = Product.all_objects.get(pk=product.pk)
        return product.earns_points, product.is_freebie, product.freebie_points

    def data(self, **extra):
        return {'name': 'Soap', 'price': '50.00', 'stock': '10', **extra}

    def edit(self, **extra):
        return self.client.post(reverse('products:edit_product', args=[self.soap.pk]), self.data(**extra),
                                HTTP_X_REQUESTED_WITH='XMLHttpRequest')


class ProductFormPointsTests(PointsFieldTestBase):
    def test_product_freebie_needs_points(self):
        for raw in ('', '0', '1000001', '2.5', '-1', 'abc', '9' * 5000):
            with self.subTest(raw=raw[:10]):
                body = self.edit(points_section='1', is_freebie='on', freebie_points=raw).json()
                self.assertFalse(body['success'])
                self.assertEqual([e['message'] for e in body['errors']['freebie_points']], [NEEDS_POINTS])
        self.assertEqual(self.points_of(self.soap), (True, False, None))

    def test_points_limits_are_accepted(self):
        for raw in ('1', '1000000'):
            with self.subTest(raw=raw):
                self.assertTrue(self.edit(points_section='1', is_freebie='on', freebie_points=raw).json()['success'])
                self.assertEqual(self.points_of(self.soap)[2], int(raw))

    def test_bad_points_dont_block_a_product_that_is_not_a_freebie(self):
        self.assertTrue(self.edit(points_section='1', freebie_points='abc').json()['success'])
        self.assertEqual(self.points_of(self.soap), (False, False, None))

    def test_product_saves_points_fields(self):
        body = self.edit(points_section='1', is_freebie='on', freebie_points='50').json()
        self.assertEqual(self.points_of(self.soap), (False, True, 50))
        self.assertEqual((body['product']['earns_points'], body['product']['is_freebie'],
                          body['product']['freebie_points']), (False, True, 50))

    def test_add_product_saves_points_fields(self):
        response = self.client.post(
            reverse('products:add_product'),
            self.data(name='Mug', points_section='1', earns_points='on', is_freebie='on', freebie_points='7'),
            HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertTrue(response.json()['success'])
        self.assertEqual(self.points_of(Product.all_objects.get(name='Mug')), (True, True, 7))

    def test_form_without_points_section_keeps_values(self):
        with tenant_context(self.tenant.id):
            new = ProductForm(self.data(name='Mug'))
            self.assertTrue(new.is_valid(), new.errors)
            self.assertEqual(self.points_of(new.save()), (True, False, None))
        self.make_freebie()
        with tenant_context(self.tenant.id):
            form = ProductForm(self.data(), instance=Product.objects.get(pk=self.soap.pk))
            self.assertTrue(form.is_valid(), form.errors)
            form.save()
        self.assertEqual(self.points_of(self.soap), (False, True, 40))

    def test_import_keeps_earns_points(self):
        cells = {key: '' for key, _ in COLUMNS}
        cells.update(name='Chips', price='10')
        with tenant_context(self.tenant.id):
            import_rows(check_rows([SheetRow(2, cells)], self.tenant.id))
        self.assertEqual(self.points_of(Product.all_objects.get(name='Chips')), (True, False, None))

    def test_product_page_has_the_points_section(self):
        self.make_freebie()
        page = self.client.get(reverse('products:product_list'))
        for text in ('Customer points', 'id="add-points-section"', 'id="edit-points-section"',
                     'data-earns="0"', 'data-freebie="1"', 'data-freebie-points="40"'):
            self.assertContains(page, text)


class SplitFreebieTests(PointsFieldTestBase):
    def test_split_turns_freebie_off(self):
        self.make_freebie()
        with tenant_context(self.tenant.id):
            split_base_unit(self.soap, new_base='half', factor=2, user=self.manager)
        self.assertEqual(self.points_of(self.soap)[1:], (False, None))

    def test_preview_of_a_freebie_shows_the_notice(self):
        url = reverse('products:split_base_unit', args=[self.soap.pk])
        query = {'new_base': 'half', 'factor': '2'}
        self.assertNotContains(self.client.get(url, query), SPLIT_NOTICE)
        self.make_freebie()
        self.assertContains(self.client.get(url, query), SPLIT_NOTICE)

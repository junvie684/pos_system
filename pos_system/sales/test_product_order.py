"""The store's product order on New Sale: by name (top sellers first) or strictly by barcode."""
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from sales.product_order import barcode_order
from tenants.models import Tenant
from tenants.test_utils import make_product, make_sale, make_tenant, make_user, pos_login


class P:
    """Just enough of a product for the sort."""
    def __init__(self, name, barcode=None):
        self.name, self.barcode = name, barcode


def names(products):
    return [p.name for p in products]


class BarcodeOrderTests(SimpleTestCase):
    def test_short_codes_sort_as_numbers(self):
        got = barcode_order([P('ten', '10'), P('two', '2'), P('one', '1')])
        self.assertEqual(names(got), ['one', 'two', 'ten'])

    def test_no_barcode_first_a_to_z(self):
        got = barcode_order([P('Zinc', '5'), P('soap'), P('Apple', ''), P('Bread')])
        self.assertEqual(names(got), ['Apple', 'Bread', 'soap', 'Zinc'])

    def test_shared_barcode_a_to_z_by_name(self):
        got = barcode_order([P('Pear', '7'), P('apple', '7'), P('First', '3')])
        self.assertEqual(names(got), ['First', 'apple', 'Pear'])

    def test_long_product_codes_keep_plain_order(self):
        codes = ['4800016644115', '4800016001231', '0123456789012', '4806502164061']
        got = barcode_order([P(c, c) for c in codes])
        self.assertEqual(names(got), sorted(codes))

    def test_letters_then_numbers(self):
        got = barcode_order([P('b1', 'B1'), P('a12', 'A12'), P('a2', 'a2'), P('n9', '9')])
        self.assertEqual(names(got), ['n9', 'a2', 'a12', 'b1'])

    def test_leading_zeros_do_not_crash_and_stay_stable(self):
        got = barcode_order([P('x', '01'), P('y', '1'), P('z', '001')])
        self.assertEqual(names(got), ['z', 'x', 'y'])


class ScreenOrderTests(TestCase):
    databases = {'default', 'archive'}

    def setUp(self):
        self.tenant = make_tenant('store-a')
        self.manager = make_user(self.tenant, 'manager1', role='manager')
        self.cashier = make_user(self.tenant, 'cashier1')
        self.apple = make_product(self.tenant, 'Apple')
        self.bread = make_product(self.tenant, 'Bread')
        self.corn = make_product(self.tenant, 'Corn')
        self.dates = make_product(self.tenant, 'Dates')
        for product, code in ((self.apple, '10'), (self.bread, '2'), (self.corn, None)):
            product.barcode = code
            product.save(update_fields=['barcode'])
        make_sale(self.tenant, self.cashier, self.apple, qty=5)   # Apple is the top seller

    def screen(self, user):
        pos_login(self.client, user)
        return self.client.get(reverse('sales:create_sale'))

    def set_order(self, value):
        Tenant.objects.filter(pk=self.tenant.pk).update(product_order=value)

    def test_new_stores_list_by_name(self):
        self.assertEqual(Tenant.objects.get(pk=self.tenant.pk).product_order, 'name')

    def test_name_order_unchanged_top_seller_first(self):
        response = self.screen(self.cashier)
        self.assertEqual(names(response.context['products']), ['Apple', 'Bread', 'Corn', 'Dates'])
        self.assertEqual(response.context['products'][0].best_rank, 1)

    def test_barcode_order_no_barcode_first_then_numbers_top_seller_not_pinned(self):
        self.set_order('barcode')
        response = self.screen(self.cashier)
        self.assertEqual(names(response.context['products']), ['Corn', 'Dates', 'Bread', 'Apple'])
        apple = next(p for p in response.context['products'] if p.name == 'Apple')
        self.assertEqual(apple.best_rank, 1)   # the tag still shows
        self.assertContains(response, 'Top seller #1')

    def test_manager_sees_the_switch_cashier_does_not(self):
        self.assertContains(self.screen(self.manager), 'id="product-order"')
        self.client.logout()
        self.assertNotContains(self.screen(self.cashier), 'id="product-order"')

    def test_manager_switches_to_barcode_and_back(self):
        pos_login(self.client, self.manager)
        url = reverse('sales:product_order')
        response = self.client.post(url, {'product_order': 'barcode'})
        self.assertRedirects(response, reverse('sales:create_sale'), fetch_redirect_response=False)
        self.assertEqual(Tenant.objects.get(pk=self.tenant.pk).product_order, 'barcode')
        self.client.post(url, {'product_order': 'name'})
        self.assertEqual(Tenant.objects.get(pk=self.tenant.pk).product_order, 'name')

    def test_cashier_cannot_switch(self):
        pos_login(self.client, self.cashier)
        self.client.post(reverse('sales:product_order'), {'product_order': 'barcode'})
        self.assertEqual(Tenant.objects.get(pk=self.tenant.pk).product_order, 'name')

    def test_unknown_value_changes_nothing(self):
        pos_login(self.client, self.manager)
        response = self.client.post(reverse('sales:product_order'), {'product_order': 'price'})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(Tenant.objects.get(pk=self.tenant.pk).product_order, 'name')

    def test_get_is_refused(self):
        pos_login(self.client, self.manager)
        self.assertEqual(self.client.get(reverse('sales:product_order')).status_code, 405)

    def test_switch_only_changes_own_store(self):
        other = make_tenant('store-b')
        pos_login(self.client, self.manager)
        self.client.post(reverse('sales:product_order'), {'product_order': 'barcode'})
        self.assertEqual(Tenant.objects.get(pk=other.pk).product_order, 'name')

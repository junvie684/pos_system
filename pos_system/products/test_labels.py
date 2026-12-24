import re

from django.contrib.messages import get_messages
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from products.models import Product
from receiving.models import Delivery, DeliveryLine
from receiving.tests.helpers import make_delivery, make_supplier
from tenants.test_utils import make_product, make_tenant, make_user, pos_login

RANGE_ERROR = 'Labels: enter a whole number from 0 to 1000.'
NOTHING_ERROR = 'Set at least one label to print.'
CAP_ERROR = 'Print at most 1000 labels at a time.'


class LabelsTestCase(TestCase):
    databases = {'default', 'archive'}

    def setUp(self):
        self.tenant = make_tenant()
        pos_login(self.client, make_user(self.tenant, 'boss', role='manager'))

    def product(self, name, barcode=None, price='50.00', tenant=None):
        product = make_product(tenant or self.tenant, name=name, price=price)
        if barcode:
            Product.all_objects.filter(pk=product.pk).update(barcode=barcode)
            product.barcode = barcode
        return product

    def barcode(self, product):
        return Product.all_objects.get(pk=product.pk).barcode

    def delivery(self, lines):
        """lines: [(product, quantity, unit_factor)]."""
        delivery = make_delivery(self.tenant, make_supplier(self.tenant),
                                 [(product, qty, 1) for product, qty, _ in lines])
        for product, _, factor in lines:
            DeliveryLine.all_objects.filter(delivery=delivery, product=product).update(unit_factor=factor)
        return delivery

    def post(self, counts):
        """counts: {product: what was typed in its box}."""
        data = {'ids': ','.join(str(p.pk) for p in counts)}
        data.update({f'count-{p.pk}': value for p, value in counts.items()})
        return self.client.post(reverse('products:labels'), data)

    def boxes(self, response):
        """{product pk: value} of the count boxes on the page."""
        return {int(pk): value for pk, value in
                re.findall(r'name="count-(\d+)"[^>]*?value="([^"]*)"', response.content.decode())}


class LabelsPageTests(LabelsTestCase):
    def test_inventory_pick_starts_at_one(self):
        soap, salt = self.product('Soap'), self.product('Salt', barcode='10')
        response = self.client.get(reverse('products:labels'), {'ids': f'{soap.pk},{salt.pk}'})
        self.assertEqual(self.boxes(response), {soap.pk: '1', salt.pk: '1'})
        self.assertContains(response, 'No barcode, one will be made')

    def test_no_products_picked(self):
        response = self.client.get(reverse('products:labels'), {'ids': 'x,999999999999999999999'})
        self.assertContains(response, 'No products picked.')
        self.assertContains(response, reverse('products:product_list'))
        self.assertContains(response, 'Back to Inventory')

    def test_delivery_counts(self):
        tuna = self.product('Tuna', barcode='4800016644115')
        rice = self.product('Rice')
        bread = self.product('Bread', barcode='10')
        delivery = self.delivery([(tuna, 2, 24), (rice, 5, 1), (bread, 6, 1)])
        response = self.client.get(reverse('products:labels'), {'delivery': delivery.pk})
        self.assertEqual(self.boxes(response), {tuna.pk: '0', rice.pk: '5', bread.pk: '6'})

    def test_delivery_must_be_received(self):
        delivery = self.delivery([(self.product('Soap'), 1, 1)])
        for changes in ({'status': Delivery.ORDERED},
                        {'status': Delivery.VOIDED, 'voided_at': timezone.now()}):
            Delivery.all_objects.filter(pk=delivery.pk).update(**changes)
            response = self.client.get(reverse('products:labels'), {'delivery': delivery.pk})
            self.assertRedirects(response, reverse('receiving:delivery_list'), fetch_redirect_response=False)
            self.assertIn('That purchase order has no received stock to label.',
                          [str(m) for m in get_messages(response.wsgi_request)])

    def test_other_store_ids_are_ignored(self):
        other = self.product('Theirs', tenant=make_tenant('store-b'))
        mine = self.product('Mine')
        response = self.client.get(reverse('products:labels'), {'ids': f'{other.pk},{mine.pk}'})
        self.assertEqual(self.boxes(response), {mine.pk: '1'})
        self.assertNotContains(response, 'Theirs')
        self.post({other: '3', mine: '1'})
        self.assertIsNone(self.barcode(other))
        self.assertEqual(self.client.session['label_job'], [[mine.pk, 1]])

    def test_post_makes_codes_only_for_counted(self):
        first, second = self.product('First'), self.product('Second')
        response = self.post({first: '2', second: '0'})
        self.assertRedirects(response, reverse('products:labels_print'), fetch_redirect_response=False)
        self.assertEqual(self.barcode(first), '2000000000015')
        self.assertIsNone(self.barcode(second))
        self.assertEqual(self.client.session['label_job'], [[first.pk, 2]])

    def test_counts_validated(self):
        first, second = self.product('First'), self.product('Second')
        cases = [('-1', '1', RANGE_ERROR), ('1001', '1', RANGE_ERROR), ('abc', '1', RANGE_ERROR),
                 ('', '1', RANGE_ERROR), ('0', '0', NOTHING_ERROR), ('600', '401', CAP_ERROR)]
        for one, two, error in cases:
            with self.subTest(one=one, two=two):
                response = self.post({first: one, second: two})
                self.assertContains(response, error)
                self.assertEqual(self.boxes(response), {first.pk: one, second.pk: two})
                self.assertNotIn('label_job', self.client.session)
                self.assertIsNone(self.barcode(first))
                self.assertIsNone(self.barcode(second))

    def test_delivery_over_cap_is_not_clamped(self):
        rice, salt = self.product('Rice'), self.product('Salt')
        delivery = self.delivery([(rice, 25, 24)])
        response = self.client.get(reverse('products:labels'), {'delivery': delivery.pk})
        self.assertEqual(self.boxes(response), {rice.pk: '600'})
        self.assertContains(self.post({rice: '600', salt: '401'}), CAP_ERROR)

    def test_total_counts_rows_over_the_limit(self):
        rice = self.product('Rice')
        delivery = self.delivery([(rice, 50, 24)])
        total = '<span class="fig" id="lb-total" aria-live="polite">1200</span>'
        response = self.client.get(reverse('products:labels'), {'delivery': delivery.pk})
        self.assertEqual(self.boxes(response), {rice.pk: '1200'})
        self.assertContains(response, total)
        response = self.post({rice: '1200'})
        self.assertContains(response, RANGE_ERROR)
        self.assertContains(response, total)

    def test_unprintable_code_is_skipped(self):
        # 'SKU-00123' is too wide for the label.
        bad, good = self.product('Bad', barcode='SKU-00123'), self.product('Good')
        response = self.client.get(reverse('products:labels'), {'ids': str(bad.pk)})
        self.assertContains(response, "Can't print this barcode")
        self.assertRegex(response.content.decode(), rf'name="count-{bad.pk}"[^>]* disabled')
        self.assertContains(self.post({bad: '3', good: '0'}), NOTHING_ERROR)
        self.post({bad: '3', good: '1'})
        self.assertEqual(self.client.session['label_job'], [[good.pk, 1]])


    def test_posted_pick_shows_the_page_and_makes_no_codes(self):
        products = [self.product(f'Item {i}') for i in range(400)]
        response = self.client.post(reverse('products:labels'), {
            'step': 'pick', 'ids': ','.join(str(p.pk) for p in products)})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.boxes(response), {p.pk: '1' for p in products})
        self.assertNotContains(response, 'role="alert"')
        self.assertFalse(Product.all_objects.filter(barcode__isnull=False).exists())
        self.assertNotIn('label_job', self.client.session)


class PrintPageTests(LabelsTestCase):
    def test_print_page(self):
        soap, salt = self.product('Soap'), self.product('Salt', barcode='10')
        self.post({soap: '2', salt: '1'})
        response = self.client.get(reverse('products:labels_print'))
        html = response.content.decode()
        self.assertEqual(html.count('class="label"'), 3)
        self.assertEqual(html.count('<symbol '), 2)
        self.assertEqual(html.count(f'<use href="#b{soap.pk}"'), 2)
        self.assertIn('@page', html)
        self.assertIn('size: 40mm 30mm', html)
        self.assertIn('window.print()', html)
        user_pk = self.client.session['_auth_user_id']
        self.assertIn(f"sessionStorage.removeItem('safepos-label-pick-{user_pk}')", html)
        self.assertTemplateNotUsed(response, 'base.html')

    def test_print_page_escapes_and_formats(self):
        tuna = self.product('<b>Tuna</b> & Co', price='12345.00')
        self.post({tuna: '1'})
        response = self.client.get(reverse('products:labels_print'))
        self.assertContains(response, '&lt;b&gt;')
        self.assertNotContains(response, '<b>Tuna')
        self.assertContains(response, '₱12,345.00')

    def test_print_page_drops_deleted_products(self):
        soap, salt = self.product('Soap'), self.product('Salt')
        self.post({soap: '1', salt: '1'})
        Product.all_objects.filter(pk=soap.pk).delete()
        response = self.client.get(reverse('products:labels_print'))
        self.assertEqual(response.content.decode().count('class="label"'), 1)

    def test_print_page_strips_the_code(self):
        salt = self.product('Salt', barcode=' 10 ')
        self.post({salt: '1'})
        response = self.client.get(reverse('products:labels_print'))
        self.assertContains(response, '<span class="label-code">10</span>')

    def test_nothing_left_to_print_says_so(self):
        soap, salt = self.product('Soap'), self.product('Salt', barcode='10')
        self.post({soap: '1', salt: '1'})
        Product.all_objects.filter(pk=soap.pk).delete()
        Product.all_objects.filter(pk=salt.pk).update(barcode='SKU-00123')  # too wide
        response = self.client.get(reverse('products:labels_print'))
        self.assertRedirects(response, reverse('products:product_list'), fetch_redirect_response=False)
        self.assertEqual([str(m) for m in get_messages(response.wsgi_request)], ['Nothing left to print.'])

    def test_print_without_job_redirects(self):
        response = self.client.get(reverse('products:labels_print'))
        self.assertRedirects(response, reverse('products:product_list'), fetch_redirect_response=False)


class LabelsAccessTests(LabelsTestCase):
    def test_print_without_job_and_no_products_access_goes_to_deliveries(self):
        self.client.logout()
        pos_login(self.client, make_user(self.tenant, 'stocker', can_access_receiving=True))
        response = self.client.get(reverse('products:labels_print'))
        self.assertRedirects(response, reverse('receiving:delivery_list'), fetch_redirect_response=False)

    def test_access(self):
        self.client.logout()
        pos_login(self.client, make_user(self.tenant, 'till'))
        for name in ('products:labels', 'products:labels_print'):
            response = self.client.get(reverse(name))
            self.assertRedirects(response, reverse('sales:dashboard'), fetch_redirect_response=False)
            self.assertIn("You don't have access to Products.",
                          [str(m) for m in get_messages(response.wsgi_request)])
        self.client.logout()
        pos_login(self.client, make_user(self.tenant, 'stocker', can_access_receiving=True))
        response = self.client.get(reverse('products:labels'))
        self.assertContains(response, 'Back to purchase orders')
        self.assertNotContains(response, 'Back to Inventory')

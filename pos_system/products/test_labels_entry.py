import re

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from receiving.models import Delivery
from receiving.tests.helpers import make_delivery, make_supplier
from tenants.test_utils import make_product, make_tenant, make_user, pos_login


class LabelEntryPointTests(TestCase):
    databases = {'default', 'archive'}

    def setUp(self):
        self.tenant = make_tenant()
        pos_login(self.client, make_user(self.tenant, 'boss', role='manager'))
        self.soap = make_product(self.tenant, name='Soap')

    def test_inventory_has_pick_boxes(self):
        url = reverse('products:product_list')
        active = self.client.get(url)
        self.assertContains(active, 'aria-label="Pick Soap for labels"')
        self.assertContains(active, 'id="pick-bar"')
        self.assertContains(active, 'aria-label="Select all shown for labels"')
        form = re.search(r'<form method="post" action="%s" id="pick-form">.*?</form>' % reverse('products:labels'),
                         active.content.decode(), re.S)
        self.assertIsNotNone(form)
        self.assertIn('name="csrfmiddlewaretoken"', form[0])
        self.assertIn('name="step" value="pick"', form[0])
        self.assertIn('name="ids"', form[0])
        self.assertIn('Print labels', form[0])

        self.soap.is_active = False
        self.soap.save()
        inactive = self.client.get(url, {'show_inactive': '1'})
        self.assertContains(inactive, 'Soap')
        self.assertNotContains(inactive, 'aria-label="Pick Soap for labels"')
        self.assertNotContains(inactive, 'id="pick-bar"')

    def test_delivery_button_only_when_received(self):
        delivery = make_delivery(self.tenant, make_supplier(self.tenant), [(self.soap, 2, 1)])
        page = reverse('receiving:delivery_detail', args=[delivery.pk])
        link = f'href="{reverse("products:labels")}?delivery={delivery.pk}"'
        self.assertContains(self.client.get(page), link)

        for change in ({'status': Delivery.ORDERED}, {'status': Delivery.VOIDED},
                       {'status': Delivery.RECEIVED, 'voided_at': timezone.now()}):
            with self.subTest(change):
                Delivery.all_objects.filter(pk=delivery.pk).update(**change)
                response = self.client.get(page)
                self.assertEqual(response.status_code, 200)
                self.assertNotContains(response, link)

"""The store's Customer points settings page."""
from django.contrib.messages import get_messages
from django.test import TestCase
from django.urls import reverse

from tenants.models import Tenant
from tenants.test_utils import make_tenant, make_user, pos_login

BAD_RATE = 'Pesos per point: enter a whole number from 1 to 100000.'


class PointsSettingsTests(TestCase):
    def setUp(self):
        self.tenant = make_tenant('store-a')
        self.manager = make_user(self.tenant, 'manager1', role='manager')
        self.cashier = make_user(self.tenant, 'cashier1')
        self.url = reverse('customers:points_settings')

    def stored(self):
        tenant = Tenant.objects.get(pk=self.tenant.pk)
        return tenant.points_enabled, tenant.peso_per_point

    def test_settings_manager_only(self):
        pos_login(self.client, self.cashier)
        for response in (self.client.get(self.url),
                         self.client.post(self.url, {'points_enabled': 'on', 'peso_per_point': '50'})):
            self.assertRedirects(response, reverse('sales:dashboard'), fetch_redirect_response=False)
        self.assertEqual(self.stored(), (False, 100))

    def test_settings_saves(self):
        pos_login(self.client, self.manager)
        response = self.client.post(self.url, {'points_enabled': 'on', 'peso_per_point': '50'})
        self.assertRedirects(response, self.url, fetch_redirect_response=False)
        self.assertEqual(self.stored(), (True, 50))
        self.assertIn('Customer points settings saved.',
                      [str(m) for m in get_messages(response.wsgi_request)])
        page = self.client.get(self.url)
        self.assertContains(page, 'value="50"')
        self.assertContains(page, 'checked')

    def test_settings_unticked_turns_points_off(self):
        Tenant.objects.filter(pk=self.tenant.pk).update(points_enabled=True)
        pos_login(self.client, self.manager)
        self.client.post(self.url, {'peso_per_point': '100000'})
        self.assertEqual(self.stored(), (False, 100000))

    def test_settings_rejects_bad_rate(self):
        pos_login(self.client, self.manager)
        for raw in ('0', '100001', '2.5', 'abc', '', '-5', '²', '9' * 5000):
            with self.subTest(raw=raw[:10]):
                response = self.client.post(self.url, {'points_enabled': 'on', 'peso_per_point': raw})
                self.assertContains(response, BAD_RATE)
                self.assertEqual(self.stored(), (False, 100))

    def test_customer_list_links_to_settings_for_managers_only(self):
        pos_login(self.client, self.manager)
        self.assertContains(self.client.get(reverse('customers:customer_list')), f'href="{self.url}"')
        self.client.logout()
        pos_login(self.client, self.cashier)
        self.assertNotContains(self.client.get(reverse('customers:customer_list')), self.url)

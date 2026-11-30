from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from products.models import Product
from tenants.test_utils import make_product, make_tenant, make_user, pos_login


class ReorderAlertTests(TestCase):
    databases = {'default', 'archive'}   # the dashboard reads the archive too

    def setUp(self):
        self.tenant = make_tenant('store-a')
        self.soap = make_product(self.tenant, 'Soap', stock=3)
        self.rice = make_product(self.tenant, 'Rice', stock=0)
        self.salt = make_product(self.tenant, 'Salt', stock=50)

    def login(self, username, **kwargs):
        self.client.post('/accounts/logout/')
        pos_login(self.client, make_user(self.tenant, username, **kwargs))

    def queries(self, url):
        with CaptureQueriesContext(connection) as ctx:
            self.client.get(url)
        return len(ctx.captured_queries)

    def test_badge_counts_for_receiving_users_only(self):
        self.login('stock1', can_access_receiving=True)
        self.assertContains(self.client.get('/new/'), 'aria-label="2 items need reordering"')
        self.login('till1')
        resp = self.client.get('/new/')
        self.assertNotContains(resp, 'need reordering')
        before = self.queries('/new/')
        Product.all_objects.filter(pk=self.salt.pk).update(stock=1)
        self.assertEqual(self.queries('/new/'), before)

    def test_badge_hidden_when_nothing_low(self):
        Product.all_objects.update(stock=100)
        self.login('stock1', can_access_receiving=True)
        self.assertNotContains(self.client.get('/new/'), 'need reordering')

    def test_dashboard_panel_order_and_link(self):
        self.login('manager1', role='manager')
        resp = self.client.get('/')
        self.assertContains(resp, 'Needs reordering')
        self.assertEqual([p.name for p in resp.context['reorder_items']], ['Rice', 'Soap'])
        self.assertContains(resp, 'See restock list (2)')
        self.assertContains(resp, 'href="/receiving/restock/"')

    def test_dashboard_panel_hidden_without_receiving(self):
        self.login('manager2', role='manager', can_access_receiving=False)
        resp = self.client.get('/')
        self.assertEqual(resp.status_code, 200)
        self.assertNotContains(resp, 'Needs reordering')

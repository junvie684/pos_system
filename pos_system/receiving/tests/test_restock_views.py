import csv
import io
from datetime import timedelta
from decimal import Decimal

from django.test import TestCase
from django.utils import timezone

from products.models import Product
from receiving.models import Supplier
from receiving.tests.helpers import make_delivery, make_supplier
from tenants.test_utils import make_product, make_tenant, make_user, pos_login


class RestockViewTests(TestCase):
    databases = {'default', 'archive'}

    def setUp(self):
        self.tenant = make_tenant('store-a')
        self.today = timezone.localdate()
        self.acme = make_supplier(self.tenant, 'Acme')
        self.bolt = make_supplier(self.tenant, 'Bolt')
        self.soap = self.product('Soap', stock=3, level=10, cost='12.50', barcode='4801')
        self.rice = self.product('Rice', stock=0)
        self.salt = self.product('Salt', stock=2)
        make_delivery(self.tenant, self.acme, [(self.soap, 1, '12.50')], delivered_on=self.today - timedelta(days=2))
        make_delivery(self.tenant, self.bolt, [(self.rice, 1, '1')])
        self.stockman = make_user(self.tenant, 'stock1', can_access_receiving=True)
        pos_login(self.client, self.stockman)

    def product(self, name, stock, level=None, cost=None, barcode=None):
        p = make_product(self.tenant, name, stock=stock)
        Product.all_objects.filter(pk=p.pk).update(reorder_level=level, barcode=barcode,
                                                   cost=None if cost is None else Decimal(cost))
        return Product.all_objects.get(pk=p.pk)

    def names(self, query=''):
        resp = self.client.get('/receiving/restock/' + query)
        self.assertEqual(resp.status_code, 200)
        return [r['product'].name for g in resp.context['groups'] for r in g['rows']]

    def test_stockman_sees_grouped_list(self):
        resp = self.client.get('/receiving/restock/')
        for text in ('Acme', 'Bolt', 'No supplier yet', '(default)', 'Restock list'):
            self.assertContains(resp, text)
        self.assertEqual(self.names(), ['Soap', 'Rice', 'Salt'])

    def test_without_switch_refused(self):
        self.client.post('/accounts/logout/')
        pos_login(self.client, make_user(self.tenant, 'till1'))
        self.assertEqual(self.client.get('/receiving/restock/').status_code, 302)
        self.assertEqual(self.client.get('/receiving/restock/?format=csv').status_code, 302)

    def test_filters_and_bad_values_ignored(self):
        self.assertEqual(self.names(f'?supplier={self.acme.pk}'), ['Soap'])
        self.assertEqual(self.names('?out=1'), ['Rice'])
        self.assertEqual(self.names('?supplier=%C2%B2'), ['Soap', 'Rice', 'Salt'])
        self.assertEqual(self.names('?supplier=999999'), [])

    def test_csv(self):
        resp = self.client.get('/receiving/restock/?format=csv')
        self.assertEqual(resp['Content-Type'], 'text/csv')
        self.assertIn(f'restock-{self.today:%Y-%m-%d}.csv', resp['Content-Disposition'])
        rows = list(csv.reader(io.StringIO(resp.content.decode('utf-8-sig'))))
        self.assertEqual(rows[0], ['Supplier', 'Product', 'Barcode', 'Stock', 'Reorder level',
                                   'Suggested order', 'Order quantity', 'Order unit', 'Unit cost',
                                   'Last delivery'])
        self.assertEqual(rows[1], ['Acme', 'Soap', '4801', '3', '10', '17', '17', 'piece', '12.50',
                                   (self.today - timedelta(days=2)).isoformat()])
        self.assertEqual(rows[3][:2], ['', 'Salt'])
        self.assertEqual(len(rows), 4)

    def test_start_delivery_only_for_active_suppliers(self):
        Supplier.all_objects.filter(pk=self.bolt.pk).update(is_active=False)
        resp = self.client.get('/receiving/restock/')
        self.assertContains(resp, f'/receiving/new/?supplier={self.acme.pk}&amp;restock=1')
        self.assertNotContains(resp, f'supplier={self.bolt.pk}&amp;restock')
        self.assertContains(resp, 'Start purchase order', count=1)

    def test_empty_state(self):
        Product.all_objects.update(stock=100)
        self.assertContains(self.client.get('/receiving/restock/'), 'Nothing needs reordering')

    def test_start_delivery_link_names_the_supplier_only(self):
        # The group is worked out again on New delivery, so the link stays short
        # however many items the supplier has.
        resp = self.client.get('/receiving/restock/')
        self.assertContains(resp, f'href="/receiving/new/?supplier={self.acme.pk}&amp;restock=1"')
        self.assertNotContains(resp, 'items=')

    def test_restock_prefill_has_every_item_of_a_big_group(self):
        extra = [self.product(f'Item {i:03d}', stock=1) for i in range(210)]
        for p in extra:
            make_delivery(self.tenant, self.acme, [(p, 1, '1')])
        resp = self.client.get(f'/receiving/new/?supplier={self.acme.pk}&restock=1')
        lines = resp.context['initial_lines']
        self.assertEqual(len(lines), 211)
        self.assertEqual((lines[-1]['name'], lines[-1]['quantity']), ('Soap', 17))
        self.assertContains(resp, f'<option value="{self.acme.pk}" selected>')

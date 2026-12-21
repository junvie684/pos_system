from datetime import timedelta
from decimal import Decimal

from django.test import TestCase
from django.utils import timezone

from products.models import Product
from receiving.models import Delivery
from receiving.restock import restock_groups
from receiving.tests.helpers import make_delivery, make_supplier
from tenants.middleware import tenant_context
from tenants.test_utils import make_product, make_tenant

D = Decimal


class RestockQueryTests(TestCase):
    def setUp(self):
        self.tenant = make_tenant('store-a')
        self.today = timezone.localdate()
        self.acme = make_supplier(self.tenant, 'Acme')
        self.bolt = make_supplier(self.tenant, 'Bolt')
        self.soap = self.product('Soap', stock=3, level=10, cost='12.50')
        self.rice = self.product('Rice', stock=2, cost=None)
        self.salt = self.product('Salt', stock=0)
        make_delivery(self.tenant, self.acme, [(self.soap, 1, '12.50')], delivered_on=self.today - timedelta(days=7))
        make_delivery(self.tenant, self.acme, [(self.rice, 1, '1')], delivered_on=self.today - timedelta(days=1))
        make_delivery(self.tenant, self.bolt, [(self.soap, 1, '12.50')], delivered_on=self.today)
        voided = make_delivery(self.tenant, self.bolt, [(self.rice, 1, '1')], delivered_on=self.today)
        Delivery.all_objects.filter(pk=voided.pk).update(voided_at=timezone.now(), status=Delivery.VOIDED)
        ctx = tenant_context(self.tenant.id)
        ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)

    def product(self, name, stock, level=None, quantity=None, cost=None, active=True):
        p = make_product(self.tenant, name, stock=stock)
        Product.all_objects.filter(pk=p.pk).update(
            reorder_level=level, reorder_quantity=quantity, is_active=active,
            cost=None if cost is None else D(cost))
        return Product.all_objects.get(pk=p.pk)

    def shape(self, groups):
        return [(g['supplier'].name if g['supplier'] else None, [r['product'].name for r in g['rows']]) for g in groups]

    def test_groups_by_latest_non_voided_supplier(self):
        self.assertEqual(self.shape(restock_groups()), [('Acme', ['Rice']), ('Bolt', ['Soap']), (None, ['Salt'])])

    def test_rows_values(self):
        bolt = restock_groups()[1]
        [soap] = bolt['rows']
        self.assertEqual((soap['stock'], soap['level'], soap['level_is_default']), (3, 10, False))
        self.assertEqual((soap['suggested'], soap['unit_cost'], soap['last_delivered_on']), (17, D('12.50'), self.today))
        [salt] = restock_groups()[2]['rows']
        self.assertEqual((salt['level'], salt['level_is_default'], salt['last_delivered_on']), (5, True, None))

    def test_estimate_skips_uncosted(self):
        acme, bolt, none = restock_groups()
        self.assertEqual((bolt['estimate'], bolt['uncosted']), (D('212.50'), 0))
        # Rice has no cost of its own but was last received at ₱1: its list cost.
        [rice] = acme['rows']
        self.assertEqual((rice['unit_cost'], acme['estimate'], acme['uncosted']),
                         (D('1.0000'), rice['suggested'] * D('1.0000'), 0))
        # Salt: never received and no cost.
        self.assertEqual((none['estimate'], none['uncosted']), (D('0.00'), 1))

    def test_excludes_ok_and_inactive(self):
        self.product('Plenty', stock=50)
        self.product('Dead', stock=0, active=False)
        names = [r['product'].name for g in restock_groups() for r in g['rows']]
        self.assertNotIn('Plenty', names)
        self.assertNotIn('Dead', names)

    def test_filters(self):
        self.assertEqual(self.shape(restock_groups(supplier_id=self.acme.pk)), [('Acme', ['Rice'])])
        self.assertEqual(self.shape(restock_groups(out_only=True)), [(None, ['Salt'])])

    def test_query_count_flat(self):
        # Products, receiving units, suppliers, and the store's default low-stock level.
        with self.assertNumQueries(4):
            restock_groups()
        for i in range(12):
            p = self.product(f'Extra {i}', stock=1)
            make_delivery(self.tenant, self.bolt if i % 2 else self.acme, [(p, 1, '1')])
        with self.assertNumQueries(4):
            restock_groups()

    def order_case(self, qty=2):
        from products.models import ProductUnit
        from receiving import services
        p = self.product('Cola', stock=0, level=15)
        case = ProductUnit.all_objects.create(tenant_id=self.tenant.id, product=p, name='Case',
                                              factor=12, price=D('500.00'))
        order = services.create_order(supplier=self.acme, lines=[(p, case, qty, D('100'))], notes='', user=None)
        return p, order

    def cola_row(self):
        return next(r for g in restock_groups() for r in g['rows'] if r['product'].name == 'Cola')

    def test_on_order_lowers_suggestion(self):
        self.order_case()
        row = self.cola_row()
        self.assertEqual((row['on_order'], row['suggested']), (24, 6))

    def test_fully_ordered_stays_listed_at_zero(self):
        self.order_case(qty=3)
        row = self.cola_row()
        self.assertEqual((row['on_order'], row['suggested'], row['order_quantity']), (36, 0, 0))

    def test_cancelled_and_received_not_on_order(self):
        from receiving import services
        p, order = self.order_case()
        services.cancel_order(order, reason='no', user=None)
        self.assertEqual((self.cola_row()['on_order'], self.cola_row()['suggested']), (0, 30))
        make_delivery(self.tenant, self.acme, [(p, 1, '1')])
        self.assertEqual(self.cola_row()['on_order'], 0)

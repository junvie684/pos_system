"""0006 turns existing deliveries into numbered, already-received purchase orders."""
import uuid
from datetime import date
from decimal import Decimal

from django.contrib.auth.models import User
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase

from products.models import Product

BEFORE = [('receiving', '0005_payment_term_text')]
AFTER = [('receiving', '0007_po_number_unique')]


class PurchaseOrderMigrationTests(TransactionTestCase):
    databases = {'default', 'archive'}

    def tearDown(self):
        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate(executor.loader.graph.leaf_nodes())

    def test_existing_deliveries_become_received_pos(self):
        executor = MigrationExecutor(connection)
        executor.migrate(BEFORE)
        old = executor.loader.project_state(BEFORE).apps
        tenant, other = uuid.uuid4(), uuid.uuid4()
        user = User.objects.create_user('u', password='x')
        Supplier = old.get_model('receiving', 'Supplier')
        Delivery = old.get_model('receiving', 'Delivery')
        Line = old.get_model('receiving', 'DeliveryLine')
        supplier = Supplier.objects.create(tenant_id=tenant, name='Acme')
        product = Product.all_objects.create(tenant_id=tenant, name='Rice', price=Decimal('10'), base_unit='sack')
        dec = Delivery.objects.create(tenant_id=tenant, supplier=supplier, delivered_on=date(2026, 12, 1),
                                      recorded_by_id=user.pk)
        nov = Delivery.objects.create(tenant_id=tenant, supplier=supplier, delivered_on=date(2026, 11, 1),
                                      recorded_by_id=user.pk, voided_at='2026-11-02T00:00:00Z')
        other_supplier = Supplier.objects.create(tenant_id=other, name='Other')
        other_product = Product.all_objects.create(tenant_id=other, name='Salt', price=Decimal('5'), base_unit='pack')
        elsewhere = Delivery.objects.create(tenant_id=other, supplier=other_supplier,
                                            delivered_on=date(2026, 12, 5), recorded_by_id=user.pk)
        Line.objects.create(tenant_id=other, delivery=elsewhere, product_id=other_product.pk, quantity=1,
                            unit_cost=Decimal('2.00'))
        for d in (dec, nov):
            Line.objects.create(tenant_id=tenant, delivery=d, product_id=product.pk, quantity=4,
                                unit_cost=Decimal('7.50'))

        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate(AFTER)
        apps = executor.loader.project_state(AFTER).apps
        New, NewLine = apps.get_model('receiving', 'Delivery'), apps.get_model('receiving', 'DeliveryLine')
        n, d = New.objects.get(pk=nov.pk), New.objects.get(pk=dec.pk)
        self.assertEqual((n.po_number, n.status), (1, 'voided'))
        self.assertEqual((d.po_number, d.status), (2, 'received'))
        o = New.objects.get(pk=elsewhere.pk)
        self.assertEqual((o.po_number, o.status), (1, 'received'))   # each store restarts at 1
        for po in (n, d):
            self.assertEqual(po.ordered_at, po.recorded_at)
            self.assertEqual(po.received_at, po.recorded_at)
            self.assertEqual(po.received_by_id, po.recorded_by_id)
            self.assertEqual(po.ordered_by_id, po.recorded_by_id)
        for line in NewLine.objects.all():
            self.assertEqual((line.ordered_quantity, line.ordered_unit_cost), (line.quantity, line.unit_cost))
            self.assertEqual(line.base_unit_at_order, {product.pk: 'sack', other_product.pk: 'pack'}[line.product_id])
        # 0007 adds the per-store unique number.
        with self.assertRaises(IntegrityError), transaction.atomic():
            New.objects.create(tenant_id=tenant, supplier_id=supplier.pk, po_number=1,
                               recorded_by_id=user.pk)

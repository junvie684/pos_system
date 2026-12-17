from django.contrib.auth.models import User
from django.test import TestCase

from receiving.models import Delivery, DeliveryLine, log_event, received_lines
from receiving.tests.helpers import make_supplier
from tenants.middleware import tenant_context
from tenants.test_utils import make_product, make_tenant


def make_po(tenant, supplier, status=Delivery.ORDERED):
    return Delivery.all_objects.create(tenant_id=tenant.id, supplier=supplier, status=status)


class PurchaseOrderModelTests(TestCase):
    def setUp(self):
        self.a = make_tenant('store-a')
        self.b = make_tenant('store-b')
        self.sup_a = make_supplier(self.a)
        self.sup_b = make_supplier(self.b)

    def test_po_numbers_count_up_per_store(self):
        first = make_po(self.a, self.sup_a)
        second = make_po(self.a, self.sup_a)
        other = make_po(self.b, self.sup_b)
        self.assertEqual((first.po_number, second.po_number, other.po_number), (1, 2, 1))
        self.assertEqual(first.po_label, 'PO-0001')

    def test_cancelled_number_not_reused(self):
        first = make_po(self.a, self.sup_a)
        first.status = Delivery.CANCELLED
        first.save()
        self.assertEqual(make_po(self.a, self.sup_a).po_number, 2)

    def test_received_lines_skips_ordered_cancelled_voided_and_zero(self):
        product = make_product(self.a, 'Rice')
        kept = None
        for status in (Delivery.ORDERED, Delivery.CANCELLED, Delivery.VOIDED, Delivery.RECEIVED):
            po = make_po(self.a, self.sup_a, status)
            line = DeliveryLine.all_objects.create(tenant_id=self.a.id, delivery=po, product=product,
                                                   quantity=5, unit_cost=1)
            if status == Delivery.RECEIVED:
                kept = line
        zero_po = make_po(self.a, self.sup_a, Delivery.RECEIVED)
        DeliveryLine.all_objects.create(tenant_id=self.a.id, delivery=zero_po, product=product,
                                        quantity=0, unit_cost=1)
        self.assertEqual(list(received_lines(all_stores=True)), [kept])

    def test_log_event_records_user_and_data(self):
        user = User.objects.create_user('u', password='x')
        po = make_po(self.a, self.sup_a)
        log_event(po, 'created', user, note='x', lines=2)
        with tenant_context(self.a.id):
            event = po.events.get()
        self.assertEqual((event.data, event.user, event.note), ({'lines': 2}, user, 'x'))


class ArrivedMeansReceivedTests(TestCase):
    databases = {'default', 'archive'}

    def setUp(self):
        from tenants.test_utils import make_user
        self.t = make_tenant('store-a')
        self.manager = make_user(self.t, 'manager1', role='manager')
        self.acme = make_supplier(self.t, 'Acme')
        self.bolt = make_supplier(self.t, 'Bolt')
        self.soap = make_product(self.t, 'Soap', stock=0)

    def add_line(self, supplier, status, qty, day):
        po = Delivery.all_objects.create(tenant_id=self.t.id, supplier=supplier, status=status,
                                         delivered_on=day)
        return DeliveryLine.all_objects.create(tenant_id=self.t.id, delivery=po, product=self.soap,
                                               quantity=qty, unit_cost=1, ordered_quantity=qty)

    def test_ordered_po_does_not_count_as_last_supplier(self):
        from datetime import date
        from receiving.restock import restock_groups
        from products.models import Product
        Product.all_objects.filter(pk=self.soap.pk).update(stock=0, reorder_level=5)
        self.add_line(self.acme, Delivery.RECEIVED, 5, date(2026, 1, 1))
        self.add_line(self.bolt, Delivery.ORDERED, 5, date(2026, 2, 1))
        with tenant_context(self.t.id):
            names = [(g['supplier'].name if g['supplier'] else None) for g in restock_groups()
                     if any(r['product'].pk == self.soap.pk for r in g['rows'])]
        self.assertEqual(names, ['Acme'])

    def test_latest_line_ignores_ordered_and_zero_lines(self):
        from datetime import date
        from receiving.services import latest_line
        kept = self.add_line(self.acme, Delivery.RECEIVED, 5, date(2026, 1, 1))
        self.add_line(self.bolt, Delivery.ORDERED, 5, date(2026, 2, 1))
        self.add_line(self.bolt, Delivery.RECEIVED, 0, date(2026, 3, 1))
        self.assertEqual(latest_line(self.soap), kept)

    def test_product_history_lists_only_received(self):
        from datetime import date
        from tenants.test_utils import pos_login
        kept = self.add_line(self.acme, Delivery.RECEIVED, 5, date(2026, 1, 1))
        self.add_line(self.bolt, Delivery.ORDERED, 5, date(2026, 2, 1))
        self.add_line(self.bolt, Delivery.CANCELLED, 5, date(2026, 3, 1))
        pos_login(self.client, self.manager)
        resp = self.client.get(f'/products/{self.soap.pk}/history/')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(list(resp.context['deliveries']), [kept])

    def test_void_sets_status_and_refuses_ordered(self):
        from datetime import date
        from receiving.services import ReceivingError, receive_delivery, void_delivery
        from decimal import Decimal
        with tenant_context(self.t.id):
            d = receive_delivery(supplier=self.acme, delivered_on=date(2026, 1, 1), receipt_number='',
                                 notes='', lines=[(self.soap, None, 5, Decimal('2.00'))], user=self.manager)
            self.assertEqual(d.status, Delivery.RECEIVED)
            self.assertEqual(d.received_by, self.manager)
            self.assertEqual(d.lines.get().ordered_quantity, 5)
            void_delivery(d, user=self.manager, reason='Oops')
            d.refresh_from_db()
            self.assertEqual(d.status, Delivery.VOIDED)
            self.assertEqual(list(d.events.values_list('kind', flat=True)), ['created_received', 'voided'])
            self.assertEqual(d.events.get(kind='voided').note, 'Oops')
            with self.assertRaises(ReceivingError):
                void_delivery(d, user=self.manager, reason='Again')
        po = Delivery.all_objects.create(tenant_id=self.t.id, supplier=self.acme)
        with tenant_context(self.t.id):
            with self.assertRaises(ReceivingError) as ctx:
                void_delivery(po, user=self.manager, reason='x')
        self.assertEqual(ctx.exception.errors,
                         {'__all__': ['Only a received purchase order can be voided.']})

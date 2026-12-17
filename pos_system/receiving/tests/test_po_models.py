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

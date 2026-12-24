from decimal import Decimal
from types import SimpleNamespace

from django.test import TestCase

from customers.models import ADJUSTMENT, CLAIMED, EARNED, Customer, PointsEntry
from customers.points import add_entry, balance, balances, earning_amount, points_for
from tenants.middleware import tenant_context
from tenants.test_utils import PASSWORD, make_platform_admin, make_product, make_sale, make_tenant, make_user


class PointsLedgerTests(TestCase):
    def setUp(self):
        self.store = make_tenant('store-a')
        self.cashier = make_user(self.store, 'till1')
        self.customer = self.make_customer('Aling Nena')

    def make_customer(self, name, store=None):
        return Customer.all_objects.create(tenant_id=(store or self.store).id, name=name)

    def test_balance_is_sum_of_entries(self):
        self.assertEqual(balance(self.customer), 0)
        add_entry(self.customer, 10, EARNED)
        add_entry(self.customer, -3, CLAIMED)
        self.assertEqual(balance(self.customer), 7)

    def test_balances_one_query(self):
        other = self.make_customer('Mang Jose')
        add_entry(self.customer, 10, EARNED)
        add_entry(self.customer, -3, CLAIMED)
        with tenant_context(self.store.id), self.assertNumQueries(1):
            result = balances([self.customer.pk, other.pk])
        self.assertEqual(result, {self.customer.pk: 7, other.pk: 0})

    def test_points_for_floors(self):
        self.assertEqual(points_for(Decimal('299.99'), 100), 2)
        self.assertEqual(points_for(Decimal('99.99'), 100), 0)
        self.assertEqual(points_for(Decimal('500'), None), 0)
        self.assertEqual(points_for(Decimal('-500'), 100), 0)

    def test_earning_amount_skips_non_earning(self):
        lines = [
            SimpleNamespace(earns_points=True, unit_price=Decimal('100'), quantity=2, discount=Decimal('10')),
            SimpleNamespace(earns_points=False, unit_price=Decimal('50'), quantity=1, discount=Decimal('0')),
        ]
        self.assertEqual(earning_amount(lines), Decimal('190'))

    def test_add_entry_zero_writes_nothing(self):
        self.assertIsNone(add_entry(self.customer, 0, ADJUSTMENT))
        self.assertFalse(PointsEntry.all_objects.exists())

    def test_add_entry_copies_sale_and_user(self):
        sale = make_sale(self.store, self.cashier, make_product(self.store))
        sale.or_number = 42
        entry = add_entry(self.customer, 5, EARNED, user=self.cashier, sale=sale, reason='Opening')
        entry = PointsEntry.all_objects.get(pk=entry.pk)
        self.assertEqual(
            (entry.tenant_id, entry.sale_id, entry.or_number, entry.created_by, entry.created_by_name,
             entry.reason),
            (self.store.id, sale.pk, 42, self.cashier, 'till1', 'Opening'))

    def test_delete_store_deletes_points(self):
        other = make_tenant('store-b')
        add_entry(self.customer, 5, EARNED, user=self.cashier)
        kept = add_entry(self.make_customer('Mang Jose', other), 5, EARNED)
        make_platform_admin()
        self.client.post('/platform/login/', {'username': 'platform', 'password': PASSWORD})
        self.client.post(f'/platform/store/{self.store.id}/delete/')
        self.assertEqual(list(PointsEntry.all_objects.all()), [kept])

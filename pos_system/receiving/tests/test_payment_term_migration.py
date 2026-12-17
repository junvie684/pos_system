"""0005 turns each supplier's chosen PaymentTerm into its free-text payment_term."""
import uuid

from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase

BEFORE = [('receiving', '0004_seed_payment_terms')]
AFTER = [('receiving', '0005_payment_term_text')]


class PaymentTermToTextMigrationTests(TransactionTestCase):
    databases = {'default', 'archive'}

    def tearDown(self):
        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate(executor.loader.graph.leaf_nodes())

    def test_supplier_keeps_its_term_name(self):
        executor = MigrationExecutor(connection)
        executor.migrate(BEFORE)
        old = executor.loader.project_state(BEFORE).apps
        tenant = uuid.uuid4()
        term = old.get_model('receiving', 'PaymentTerm').objects.create(tenant_id=tenant, name='PDC 30 days')
        Supplier = old.get_model('receiving', 'Supplier')
        Supplier.objects.create(tenant_id=tenant, name='Acme', payment_term=term)
        Supplier.objects.create(tenant_id=tenant, name='Bolt')

        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate(AFTER)
        new = executor.loader.project_state(AFTER).apps.get_model('receiving', 'Supplier')
        self.assertEqual(dict(new.objects.values_list('name', 'payment_term')), {'Acme': 'PDC 30 days', 'Bolt': ''})

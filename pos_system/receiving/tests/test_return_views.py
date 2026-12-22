from datetime import date
from decimal import Decimal

from django.test import TestCase
from django.utils import timezone

from receiving.forms import parse_replacements, parse_return_lines
from receiving.models import DeliveryLine, PurchaseEvent, ReturnLine, SupplierReturn
from receiving.returns import mark_deducted
from receiving.services import create_order, receive_order
from receiving.tests.helpers import make_supplier
from receiving.tests.test_returns import ReturnSetup
from tenants.middleware import tenant_context
from tenants.test_utils import make_product, make_tenant, make_user, pos_login

D = Decimal


class ReturnViewSetup(ReturnSetup):
    def setUp(self):
        super().setUp()
        self.clerk = make_user(self.tenant, 'clerk', can_access_receiving=True)
        self.cashier = make_user(self.tenant, 'till')
        pos_login(self.client, self.clerk)

    def login(self, user):
        self.client.post('/accounts/logout/')
        pos_login(self.client, user)

    def other_store_return(self):
        other = make_tenant('store-b')
        sup = make_supplier(other)
        boss = make_user(other, 'bossb', can_access_receiving=True, role='manager')
        prod = make_product(other, 'Tea', stock=0)
        with tenant_context(other.id):
            order = create_order(supplier=sup, lines=[(prod, None, 10, D('5.00'))], notes='', user=boss)
            line = order.lines.get()
            receive_order(order, received={line.pk: (10, D('5.00'))}, delivered_on=date(2026, 12, 2),
                          receipt_number='X', notes='', user=boss, batch_details={}, discounts=[])
            from receiving.returns import create_return
            ret = create_return(order, method='deduct', reason='damaged', note='',
                                quantities={line.pk: 2}, user=boss)
        return order, ret


class ParseTests(TestCase):
    databases = {'default', 'archive'}

    def test_parse_return_lines(self):
        class L:  # minimal stand-ins
            def __init__(self, pk):
                self.pk = pk
        qty, errors = parse_return_lines({'line-1-quantity': '5', 'line-2-quantity': '', 'line-3-quantity': 'x',
                                          'line-4-quantity': '-1'}, [L(1), L(2), L(3), L(4)])
        self.assertEqual(qty, {1: 5, 2: 0, 3: 0, 4: 0})
        self.assertEqual(errors, {'line-3-quantity': ['Enter a whole number.'],
                                  'line-4-quantity': ['Enter a whole number.']})


class NewReturnTests(ReturnViewSetup, TestCase):
    def test_new_return_form_lists_returnable_lines(self):
        resp = self.client.get(f'/receiving/{self.po.pk}/return/')
        self.assertContains(resp, 'Can return')
        self.assertContains(resp, '240')
        self.assertContains(resp, '10 Case')
        self.ret(qty=240)    # nothing left on the cola line
        resp = self.client.get(f'/receiving/{self.po.pk}/return/')
        self.assertNotContains(resp, f'name="line-{self.line.pk}-quantity"')

    def test_not_received_po_redirects(self):
        with tenant_context(self.tenant.id):
            order = create_order(supplier=self.supplier, lines=[(self.soap, None, 3, D('1.00'))],
                                 notes='', user=self.user)
        resp = self.client.get(f'/receiving/{order.pk}/return/')
        self.assertRedirects(resp, f'/receiving/{order.pk}/')

    def test_create_return_post(self):
        data = {'method': 'deduct', 'reason': 'damaged', 'note': '', f'line-{self.line.pk}-quantity': '12'}
        resp = self.client.post(f'/receiving/{self.po.pk}/return/', data, follow=True)
        ret = SupplierReturn.all_objects.get()
        self.assertRedirects(resp, f'/receiving/returns/{ret.pk}/')
        self.assertEqual(self.cola_now().stock, 233)
        self.assertContains(resp, 'Return RET-0001 recorded. Its items were taken off stock.')

    def test_create_return_error_keeps_input(self):
        resp = self.client.post(f'/receiving/{self.po.pk}/return/', {
            'method': 'replacement', 'reason': 'defective', 'note': 'leaky',
            f'line-{self.line.pk}-quantity': '999'})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'can still be returned')
        self.assertContains(resp, 'value="999"')
        self.assertContains(resp, 'leaky')
        self.assertFalse(SupplierReturn.all_objects.exists())

    def test_bad_number_error(self):
        resp = self.client.post(f'/receiving/{self.po.pk}/return/', {
            'method': 'deduct', 'reason': 'damaged', f'line-{self.line.pk}-quantity': 'abc'})
        self.assertContains(resp, 'Enter a whole number.')

    def test_other_store_404(self):
        order, ret = self.other_store_return()
        self.assertEqual(self.client.get(f'/receiving/{order.pk}/return/').status_code, 404)
        self.assertEqual(self.client.get(f'/receiving/returns/{ret.pk}/').status_code, 404)
        self.assertEqual(self.client.post(f'/receiving/returns/{ret.pk}/replacement/', {}).status_code, 404)
        self.login(self.user)
        self.assertEqual(self.client.post(f'/receiving/returns/{ret.pk}/cancel/', {'reason': 'x'}).status_code, 404)
        self.assertEqual(self.client.post(f'/receiving/returns/{ret.pk}/deducted/', {}).status_code, 404)

    def test_post_for_line_returned_since_the_form_opened(self):
        self.client.get(f'/receiving/{self.po.pk}/return/')
        self.ret(qty=240)    # someone else returned the whole line meanwhile
        resp = self.client.post(f'/receiving/{self.po.pk}/return/', {
            'method': 'deduct', 'reason': 'damaged', f'line-{self.line.pk}-quantity': '5'})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Only 0 bottle of this line can still be returned.')
        self.assertNotContains(resp, 'Enter a quantity to return.')
        self.assertEqual(SupplierReturn.all_objects.count(), 1)

    def test_cashier_without_receiving_refused(self):
        self.login(self.cashier)
        for url in (f'/receiving/{self.po.pk}/return/', '/receiving/returns/'):
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 302)
            self.assertNotEqual(resp['Location'], url)
        self.client.post(f'/receiving/{self.po.pk}/return/', {
            'method': 'deduct', 'reason': 'damaged', f'line-{self.line.pk}-quantity': '12'})
        self.assertFalse(SupplierReturn.all_objects.exists())


class ReturnPageTests(ReturnViewSetup, TestCase):
    def test_detail_shows_header_lines_and_events(self):
        ret = self.ret()
        resp = self.client.get(f'/receiving/returns/{ret.pk}/')
        self.assertContains(resp, 'RET-0001')
        self.assertContains(resp, 'PO-0001')
        self.assertContains(resp, '607.50')
        self.assertContains(resp, 'Returned to supplier')
        self.assertNotContains(resp, 'Mark deducted')   # receiving user is not a manager

    def test_amount_to_pay_only_on_deducting_return(self):
        ret = self.ret(method='replacement')
        self.assertNotContains(self.client.get(f'/receiving/returns/{ret.pk}/'), 'Amount to pay')
        ret = self.ret(qty=3)
        resp = self.client.get(f'/receiving/returns/{ret.pk}/')
        self.assertContains(resp, 'Amount to pay')
        # The PO now has a deduct return, so the replacement return's page shows it too.
        self.assertContains(self.client.get(f'/receiving/returns/{ret.pk - 1}/'), 'Amount to pay')

    def test_mark_deducted_manager_only(self):
        ret = self.ret()
        url = f'/receiving/returns/{ret.pk}/deducted/'
        data = {'deducted_on': timezone.localdate().isoformat(), 'reference': 'CM-7'}
        resp = self.client.post(url, data)
        self.assertEqual(resp.status_code, 302)
        self.assertNotEqual(resp['Location'], f'/receiving/returns/{ret.pk}/')
        self.assertEqual(SupplierReturn.all_objects.get(pk=ret.pk).status, 'deducting')
        self.login(self.user)
        resp = self.client.post(url, data)
        self.assertRedirects(resp, f'/receiving/returns/{ret.pk}/')
        ret = SupplierReturn.all_objects.get(pk=ret.pk)
        self.assertEqual((ret.status, ret.deduct_reference), ('deducted', 'CM-7'))
        self.assertContains(self.client.get(f'/receiving/returns/{ret.pk}/'), 'CM-7')

    def test_mark_deducted_bad_date_is_message(self):
        ret = self.ret()
        self.login(self.user)
        resp = self.client.post(f'/receiving/returns/{ret.pk}/deducted/',
                                {'deducted_on': 'nope', 'reference': ''}, follow=True)
        self.assertContains(resp, 'Enter a valid date.')
        self.assertEqual(SupplierReturn.all_objects.get(pk=ret.pk).status, 'deducting')

    def test_cancel_return_manager_only_and_reason(self):
        ret = self.ret()
        url = f'/receiving/returns/{ret.pk}/cancel/'
        self.client.post(url, {'reason': 'oops'})
        self.assertEqual(SupplierReturn.all_objects.get(pk=ret.pk).status, 'deducting')
        self.login(self.user)
        resp = self.client.post(url, {'reason': ' '}, follow=True)
        self.assertContains(resp, 'Give a reason.')
        self.assertEqual(SupplierReturn.all_objects.get(pk=ret.pk).status, 'deducting')
        self.client.post(url, {'reason': 'Entered by mistake'})
        self.assertEqual(SupplierReturn.all_objects.get(pk=ret.pk).status, 'cancelled')
        self.assertEqual(self.cola_now().stock, 245)

    def test_record_replacement_post(self):
        ret = self.ret(method='replacement')
        rl = ReturnLine.all_objects.get(supplier_return=ret)
        page = self.client.get(f'/receiving/returns/{ret.pk}/')
        self.assertContains(page, f'name="rline-{rl.pk}-quantity"')
        self.assertContains(page, f'name="rline-{rl.pk}-expiry"')   # Cola tracks batches
        resp = self.client.post(f'/receiving/returns/{ret.pk}/replacement/', {
            f'rline-{rl.pk}-quantity': '5', f'rline-{rl.pk}-expiry': '2027-06-30',
            f'rline-{rl.pk}-batch_number': 'B9', 'received_on': timezone.localdate().isoformat()})
        self.assertRedirects(resp, f'/receiving/returns/{ret.pk}/')
        self.assertEqual(ReturnLine.all_objects.get(pk=rl.pk).replaced_quantity, 5)
        page = self.client.get(f'/receiving/returns/{ret.pk}/')
        self.assertContains(page, 'Still owed')
        self.assertContains(page, 'on its own')
        self.assertContains(page, 'B9')
        self.assertEqual(ReturnLine.all_objects.get(pk=rl.pk).remaining, 7)

    def test_record_replacement_error_is_message(self):
        ret = self.ret(method='replacement')
        rl = ReturnLine.all_objects.get(supplier_return=ret)
        resp = self.client.post(f'/receiving/returns/{ret.pk}/replacement/', {
            f'rline-{rl.pk}-quantity': '50', 'received_on': timezone.localdate().isoformat()}, follow=True)
        self.assertContains(resp, 'Only 12 still owed.')

    def test_replacement_form_hidden_on_deducting_return(self):
        ret = self.ret()
        self.assertNotContains(self.client.get(f'/receiving/returns/{ret.pk}/'), 'Record replacement')


class ReturnListTests(ReturnViewSetup, TestCase):
    def test_return_list_filter(self):
        a = self.ret()                                           # deducting RET-0001
        b = self.ret(qty=3, method='replacement')                # for_replacement RET-0002
        c = self.ret(qty=4)                                      # RET-0003, deducted below
        mark_deducted(c, deducted_on=timezone.localdate(), reference='', user=self.user)
        resp = self.client.get('/receiving/returns/?status=open')
        self.assertContains(resp, 'RET-0001')
        self.assertContains(resp, 'RET-0002')
        self.assertNotContains(resp, 'RET-0003')
        self.assertContains(resp, 'PO-0001')
        self.assertContains(resp, '607.50')
        self.assertContains(self.client.get('/receiving/returns/?status=deducted'), 'RET-0003')
        self.assertContains(self.client.get('/receiving/returns/'), 'RET-0003')
        self.assertContains(self.client.get('/receiving/returns/?status=bogus'), 'RET-0003')

    def test_tab_present(self):
        resp = self.client.get('/receiving/returns/')
        self.assertRegex(resp.content.decode(),
                         r'href="/receiving/returns/"[^>]*aria-current="page"')
        self.assertContains(self.client.get('/receiving/'), 'href="/receiving/returns/"')

    def test_empty_list(self):
        self.assertContains(self.client.get('/receiving/returns/'), 'No returns')

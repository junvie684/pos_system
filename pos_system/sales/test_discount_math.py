from decimal import Decimal as D

from django.test import SimpleTestCase

from sales.discounts import DiscountError, DiscountInput, compute, needs_approval, parse_discount
from tenants.models import Tenant


def di(kind, value, reason='promo', note=''):
    return DiscountInput(kind, D(str(value)), reason, note)


class ComputeTests(SimpleTestCase):
    def test_line_percent_rounds_half_up(self):
        c = compute([D('33.35')], [di('percent', 10)], None)
        self.assertEqual(c.line_own, [D('3.34')])

    def test_line_amount_more_than_line_refused(self):
        with self.assertRaisesMessage(DiscountError, 'The discount on line 1 is more than the line.'):
            compute([D('20.00')], [di('amount', 25)], None)

    def test_sale_percent_applies_after_line_discounts(self):
        c = compute([D('100.00'), D('50.00')], [di('amount', 10), None], di('percent', 10))
        self.assertEqual(c.sale_amount, D('14.00'))
        self.assertEqual(c.total, D('24.00'))

    def test_sale_amount_more_than_remaining_refused(self):
        with self.assertRaisesMessage(DiscountError, 'The discount is more than the sale total.'):
            compute([D('10.00')], [None], di('amount', 11))

    def test_spread_sums_exactly(self):
        g = [D('10.00')] * 3
        c = compute(g, [None] * 3, di('amount', 10))
        spread = [t - o for t, o in zip(c.line_total, c.line_own)]
        self.assertEqual(spread, [D('3.34'), D('3.33'), D('3.33')])
        self.assertEqual(sum(c.line_total), D('10.00'))
        self.assertEqual(c.total, D('10.00'))

    def spread(self, grosses, amount):
        c = compute([D(g) for g in grosses], [None] * len(grosses), di('amount', amount))
        return [t - o for t, o in zip(c.line_total, c.line_own)]

    def test_spread_never_negative_on_tiny_amount(self):
        shares = self.spread(['1.00'] * 4, '0.02')
        self.assertEqual(shares, [D('0.01'), D('0.01'), D('0.00'), D('0.00')])

    def test_spread_never_negative_with_many_lines(self):
        shares = self.spread(['10.00'] * 10, '0.15')
        self.assertEqual(shares, [D('0.02')] * 5 + [D('0.01')] * 5)
        self.assertEqual(sum(shares), D('0.15'))

    def test_spread_stays_within_each_line(self):
        for grosses, amount in ((['0.01', '0.01', '99.98'], '50.00'), (['0.03', '7.00', '0.05'], '7.08'),
                                (['1.00', '2.00', '3.00'], '0.05')):
            with self.subTest(grosses=grosses, amount=amount):
                shares = self.spread(grosses, amount)
                self.assertEqual(sum(shares), D(amount))
                for share, gross in zip(shares, grosses):
                    self.assertTrue(D('0') <= share <= D(gross), (share, gross))

    def test_spread_skips_free_lines(self):
        c = compute([D('10.00'), D('20.00')], [di('percent', 100), None], di('amount', 5))
        self.assertEqual(c.line_total[0], D('10.00'))
        self.assertEqual(c.line_total[1], D('5.00'))

    def test_free_line_allowed(self):
        c = compute([D('12.00')], [di('percent', 100)], None)
        self.assertEqual(c.line_own, [D('12.00')])

    def test_empty_and_none_are_zero(self):
        c = compute([], [], None)
        self.assertEqual((c.line_own, c.sale_amount, c.line_total, c.total), ([], D('0.00'), [], D('0.00')))
        c = compute([D('5.00')], [None], None)
        self.assertEqual(c.line_own, [D('0.00')])
        self.assertEqual(c.sale_amount, D('0.00'))


class ParseTests(SimpleTestCase):
    def post(self, **kw):
        base = {'disc_kind': 'amount', 'disc_value': '5', 'disc_reason': 'promo', 'disc_note': ''}
        base.update({'disc_' + k: v for k, v in kw.items()})
        return base

    def test_blank_is_none(self):
        self.assertIsNone(parse_discount({}, ''))
        self.assertIsNone(parse_discount(self.post(kind=''), ''))
        self.assertIsNone(parse_discount(self.post(value=' '), ''))

    def test_ok_and_prefix(self):
        r = parse_discount({'x_disc_kind': 'percent', 'x_disc_value': '12.345',
                            'x_disc_reason': 'other', 'x_disc_note': '  hi  '}, 'x_')
        self.assertEqual(r, DiscountInput('percent', D('12.35'), 'other', 'hi'))

    def test_note_cut_to_200(self):
        r = parse_discount(self.post(note='a' * 300), '')
        self.assertEqual(len(r.note), 200)

    def test_parse_errors(self):
        zero = 'Enter a discount above zero.'
        cases = [
            (self.post(kind='bogus'), zero),
            (self.post(value='abc'), zero),
            (self.post(value='NaN'), zero),
            (self.post(value='Infinity'), zero),
            (self.post(value='0'), zero),
            (self.post(value='-3'), zero),
            (self.post(kind='percent', value='100.01'), "A discount can't be more than 100%."),
            (self.post(reason='nope'), 'Pick a reason for the discount.'),
            (self.post(reason=''), 'Pick a reason for the discount.'),
            (self.post(reason='other', note='  '), 'Add a note for Other.'),
        ]
        for post, msg in cases:
            with self.subTest(post=post):
                with self.assertRaisesMessage(DiscountError, msg):
                    parse_discount(post, '')


class NeedsApprovalTests(SimpleTestCase):
    def test_needs_approval_edges(self):
        t = Tenant()  # defaults: 10.00 percent, 100.00 amount
        self.assertFalse(needs_approval(D('100.00'), D('2000.00'), t))
        self.assertTrue(needs_approval(D('100.01'), D('2000.00'), t))
        self.assertFalse(needs_approval(D('10.00'), D('100.00'), t))
        self.assertTrue(needs_approval(D('10.01'), D('100.00'), t))
        self.assertFalse(needs_approval(D('0'), D('0'), t))

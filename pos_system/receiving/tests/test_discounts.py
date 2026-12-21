from decimal import Decimal

from django.test import SimpleTestCase

from receiving.discounts import (
    AMOUNT,
    PERCENT,
    DiscountError,
    DiscountStep,
    apply_discounts,
    spread,
    step_label,
)

D = Decimal


class DiscountMathTests(SimpleTestCase):
    def test_spec_percent_then_percent(self):
        self.assertEqual(
            apply_discounts(D('35400.00'), [DiscountStep(PERCENT, D('10')), DiscountStep(PERCENT, D('5'))]),
            [D('3540.00'), D('1593.00')],
        )

    def test_spec_percent_then_amount(self):
        self.assertEqual(
            apply_discounts(D('35400.00'), [DiscountStep(PERCENT, D('10')), DiscountStep(AMOUNT, D('500'))]),
            [D('3540.00'), D('500.00')],
        )

    def test_percent_rounds_half_up(self):
        self.assertEqual(apply_discounts(D('33.35'), [DiscountStep(PERCENT, D('10'))]), [D('3.34')])  # 3.335

    def test_amount_more_than_left_is_an_error(self):
        with self.assertRaisesMessage(DiscountError, 'The discounts are more than the total.'):
            apply_discounts(D('100.00'), [DiscountStep(PERCENT, D('50')), DiscountStep(AMOUNT, D('50.01'))])

    def test_percent_over_100_is_an_error(self):
        with self.assertRaisesMessage(DiscountError, 'The discounts are more than the total.'):
            apply_discounts(D('100.00'), [DiscountStep(PERCENT, D('150'))])

    def test_negative_amount_is_an_error(self):
        with self.assertRaisesMessage(DiscountError, 'Enter a discount above zero.'):
            apply_discounts(D('100.00'), [DiscountStep(AMOUNT, D('-5'))])

    def test_zero_percent_is_an_error(self):
        with self.assertRaisesMessage(DiscountError, 'Enter a discount above zero.'):
            apply_discounts(D('100.00'), [DiscountStep(PERCENT, D('0'))])

    def test_multi_step_percent_rounding(self):
        self.assertEqual(
            apply_discounts(D('33.35'), [DiscountStep(PERCENT, D('10')), DiscountStep(PERCENT, D('10'))]),
            [D('3.34'), D('3.00')],  # 3.335 -> 3.34; 30.01 * 10% = 3.001 -> 3.00
        )

    def test_amount_equal_to_left_is_fine(self):
        self.assertEqual(apply_discounts(D('100.00'), [DiscountStep(AMOUNT, D('100'))]), [D('100.00')])

    def test_no_steps(self):
        self.assertEqual(apply_discounts(D('100.00'), []), [])

    def test_spread_adds_up_to_the_centavo(self):
        self.assertEqual(spread(D('100.00'), [D('100.00')] * 3), [D('33.34'), D('33.33'), D('33.33')])

    def test_spread_proportional(self):
        self.assertEqual(spread(D('300.00'), [D('2700.00'), D('300.00')]), [D('270.00'), D('30.00')])

    def test_spread_zero_line_gets_nothing(self):
        self.assertEqual(spread(D('10.00'), [D('0.00'), D('100.00')]), [D('0.00'), D('10.00')])

    def test_spread_nothing_to_spread(self):
        self.assertEqual(spread(D('0.00'), [D('0.00'), D('0.00')]), [D('0.00'), D('0.00')])

    def test_labels(self):
        self.assertEqual(step_label(PERCENT, D('10.00')), 'Less 10%')
        self.assertEqual(step_label(PERCENT, D('2.50')), 'Less 2.5%')
        self.assertEqual(step_label(AMOUNT, D('1500.00')), 'Less ₱1,500.00')

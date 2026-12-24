from django.test import SimpleTestCase
from products.barcodes import (MAX_MODULES, bars_svg, code128_values, ean_check_digit, encode,
                               is_factory_code, is_valid_ean8, is_valid_ean13, is_valid_upca)

TUNA_EAN = ('101' '0110111' '0100111' '0001101' '0001101' '0110011' '0000101'
            '01010' '1010000' '1011100' '1011100' '1100110' '1100110' '1001110' '101')

class CheckDigitTests(SimpleTestCase):
    def test_known_check_digits(self):
        self.assertEqual(ean_check_digit('480001664411'), '5')
        self.assertEqual(ean_check_digit('200000000001'), '5')
        self.assertEqual(ean_check_digit('03600029145'), '2')   # UPC-A 036000291452
        self.assertEqual(ean_check_digit('9638507'), '4')       # EAN-8 96385074

    def test_validity(self):
        self.assertTrue(is_valid_ean13('4800016644115'))
        self.assertFalse(is_valid_ean13('4800016644110'))
        self.assertTrue(is_valid_upca('036000291452'))
        self.assertTrue(is_valid_ean8('96385074'))
        self.assertFalse(is_valid_ean13('48000166441a5'))

class FactoryCodeTests(SimpleTestCase):
    def test_factory_and_store_codes(self):
        self.assertTrue(is_factory_code('4800016644115'))
        self.assertTrue(is_factory_code('036000291452'))
        self.assertTrue(is_factory_code('96385074'))
        # Valid codes in in-store ranges (2…, 02…, UPC 2… and 4…) are store codes too.
        for code in (None, '', '2000000000015', '0200000000004', '10', 'SKU-1', '4800016644110',
                     '212345678909', '412345678903'):
            self.assertFalse(is_factory_code(code), code)

class EncodeTests(SimpleTestCase):
    def test_ean13_modules(self):
        bars = encode('4800016644115')
        self.assertEqual(bars.symbology, 'ean13')
        self.assertEqual(bars.modules, '0' * 11 + TUNA_EAN + '0' * 7)
        self.assertEqual(len(bars.modules), 113)

    def test_ean13_store_code_modules(self):
        # First digit 2: parity LLGGLG over 000000, then R codes of 000015.
        self.assertEqual(encode('2000000000015').modules,
                         '00000000000' '101'
                         '0001101' '0001101' '0100111' '0100111' '0001101' '0100111'
                         '01010'
                         '1110010' '1110010' '1110010' '1110010' '1100110' '1001110'
                         '101' '0000000')
        self.assertEqual(len(encode('2000000000015').modules), 113)

    def test_code128_modules(self):
        # Start C (105), 10, check 12, stop.
        self.assertEqual(encode('10').modules,
                         '0000000000' '11010011100' '11001000100' '10110011100'
                         '1100011101011' '0000000000')

    def test_upca(self):
        bars = encode('036000291452')
        self.assertEqual(bars.symbology, 'upca')
        self.assertEqual(len(bars.modules), 113)
        self.assertEqual(bars.modules[9:-9], encode('0036000291452').modules[11:-7])

    def test_code128_values(self):
        self.assertEqual(code128_values('PJJ123C'), [104, 48, 42, 42, 17, 18, 19, 35, 55])
        self.assertEqual(code128_values('1234'), [105, 12, 34, 82])
        self.assertEqual(code128_values('12345'), [104, 17, 99, 23, 45, 53])
        self.assertEqual(code128_values('1'), [104, 17, 18])
        self.assertEqual(code128_values('10'), [105, 10, 12])

    def test_code128_width_and_limits(self):
        self.assertEqual(len(encode('PJJ123C').modules), 11 * 9 + 13 + 20)
        self.assertEqual(encode('4800016644110').symbology, 'code128')   # bad check digit
        self.assertLessEqual(len(encode('4800016644110').modules), MAX_MODULES)
        self.assertIsNotNone(encode('SKU-0012'))
        self.assertIsNone(encode('SKU-00123'))                 # 154 modules
        self.assertIsNone(encode('12345678901234567890'))      # 165 modules
        self.assertIsNone(encode('café'))
        self.assertIsNone(encode(''))
        self.assertIsNone(encode(None))

    def test_svg(self):
        svg = bars_svg(encode('4800016644115'))
        self.assertIn('width="28.25mm"', svg)
        self.assertIn('crispEdges', svg)
        self.assertEqual(svg.count('<path'), 1)

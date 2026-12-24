"""Barcode encoding for printed labels: EAN-13, UPC-A and Code 128. Pure Python."""
import re
from collections import namedtuple
from decimal import Decimal

from django.utils.safestring import mark_safe

MODULE_MM = Decimal('0.25')
MAX_MODULES = 152

Bars = namedtuple('Bars', 'symbology modules')

# EAN digit patterns. R is the inverse of L; G is R reversed.
_L = ('0001101', '0011001', '0010011', '0111101', '0100011',
      '0110001', '0101111', '0111011', '0110111', '0001011')
_R = tuple(p.translate(str.maketrans('01', '10')) for p in _L)
_G = tuple(p[::-1] for p in _R)
# Which of L/G the six left digits use, chosen by the first digit.
_PARITY = ('LLLLLL', 'LLGLGG', 'LLGGLG', 'LLGGGL', 'LGLLGG',
           'LGGLLG', 'LGGGLL', 'LGLGLG', 'LGLGGL', 'LGGLGL')

# Code 128 symbols 0-105 and stop (106), as alternating bar/space widths.
_C128 = (
    '212222 222122 222221 121223 121322 131222 122213 122312 132212 221213 '
    '221312 231212 112232 122132 122231 113222 123122 123221 223211 221132 '
    '221231 213212 223112 312131 311222 321122 321221 312212 322112 322211 '
    '212123 212321 232121 111323 131123 131321 112313 132113 132311 211313 '
    '231113 231311 112133 112331 132131 113123 113321 133121 313121 211331 '
    '231131 213113 213311 213131 311123 311321 331121 312113 312311 332111 '
    '314111 221411 431111 111224 111422 121124 121421 141122 141221 112214 '
    '112412 122114 122411 142112 142211 241211 221114 413111 241112 134111 '
    '111242 121142 121241 114212 124112 124211 411212 421112 421211 212141 '
    '214121 412121 111143 111341 131141 114113 114311 411113 411311 113141 '
    '114131 311141 411131 211412 211214 211232 2331112'
).split()
_CODE_C, _START_B, _START_C, _STOP = 99, 104, 105, 106


def ean_check_digit(body):
    """GS1 mod-10 check digit for a 7, 11 or 12 digit body."""
    total = sum(int(d) * (3 if i % 2 == 0 else 1) for i, d in enumerate(reversed(body)))
    return str(-total % 10)


def _is_gs1(code, length):
    return (len(code) == length and code.isascii() and code.isdigit()
            and code[-1] == ean_check_digit(code[:-1]))


def is_valid_ean13(code):
    return _is_gs1(code, 13)


def is_valid_upca(code):
    return _is_gs1(code, 12)


def is_valid_ean8(code):
    return _is_gs1(code, 8)


def is_factory_code(code):
    """True for a manufacturer's barcode; False for in-store ranges and anything else."""
    if not code:
        return False
    if is_valid_ean13(code):
        return not code.startswith(('2', '02', '04'))
    if is_valid_upca(code):
        return not code.startswith(('2', '4'))
    return is_valid_ean8(code) and not code.startswith('2')


def code128_values(code):
    """Symbol values for printable ASCII text: start, data, code switch and check (no stop)."""
    if code.isdigit() and len(code) % 2 == 0:
        values = [_START_C]
        pairs = code
    elif code.isdigit() and len(code) >= 3:
        values = [_START_B, ord(code[0]) - 32, _CODE_C]
        pairs = code[1:]
    else:
        values = [_START_B] + [ord(ch) - 32 for ch in code]
        pairs = ''
    values += [int(pairs[i:i + 2]) for i in range(0, len(pairs), 2)]
    check = (values[0] + sum(i * v for i, v in enumerate(values[1:], 1))) % 103
    return values + [check]


def _ean13_modules(code):
    left = ''.join((_L if side == 'L' else _G)[int(d)]
                   for side, d in zip(_PARITY[int(code[0])], code[1:7]))
    right = ''.join(_R[int(d)] for d in code[7:])
    return '101' + left + '01010' + right + '101'


def _code128_modules(code):
    return ''.join(('1' if i % 2 == 0 else '0') * int(width)
                   for value in code128_values(code) + [_STOP]
                   for i, width in enumerate(_C128[value]))


def _with_quiet_zones(symbology, modules, left, right):
    return Bars(symbology, '0' * left + modules + '0' * right)


def encode(code):
    """Bars for a label, or None if blank, not printable ASCII, or too wide."""
    code = (code or '').strip()
    if not code or not all(32 <= ord(ch) <= 126 for ch in code):
        return None
    if is_valid_ean13(code):
        bars = _with_quiet_zones('ean13', _ean13_modules(code), 11, 7)
    elif is_valid_upca(code):
        bars = _with_quiet_zones('upca', _ean13_modules('0' + code), 9, 9)
    else:
        bars = _with_quiet_zones('code128', _code128_modules(code), 10, 10)
    return bars if len(bars.modules) <= MAX_MODULES else None


def bars_svg(bars, height_mm=12):
    """Inline SVG at exactly MODULE_MM per module."""
    count = len(bars.modules)
    path = ''.join(f'M{run.start()} 0h{len(run.group())}v1h-{len(run.group())}z'
                   for run in re.finditer('1+', bars.modules))
    return mark_safe(
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{float(count * MODULE_MM):g}mm" '
        f'height="{height_mm}mm" viewBox="0 0 {count} 1" preserveAspectRatio="none" '
        f'shape-rendering="crispEdges"><path d="{path}"/></svg>')

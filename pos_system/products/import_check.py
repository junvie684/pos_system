"""The product import's row checks: which rows are ready, already in the store,
or need fixing. Saves nothing. Field rules are Add Product's own forms."""
import re
from collections import defaultdict
from dataclasses import dataclass

from django.core.exceptions import ValidationError

from .forms import ProductForm, ProductUnitForm
from .images import images_on
from .import_file import COLUMNS
from .models import Category, Product, ProductUnit

_HEADINGS = dict(COLUMNS)
# Form field -> sheet column, where the two names differ.
_PRODUCT_COLUMNS = {'base_unit': 'unit', 'track_batches': 'track_expiry',
                    'opening_expiry': 'expiry_date', 'opening_batch_number': 'batch_number'}
_PACK_COLUMNS = {'name': 'pack_name', 'factor': 'pack_size', 'price': 'pack_price',
                 'barcode': 'pack_barcode'}
_YES_NO = {'yes': True, 'y': True, 'true': True, '1': True,
           'no': False, 'n': False, 'false': False, '0': False, '': False}
_EXCEL_ERRORS = {'#N/A', '#REF!', '#VALUE!', '#DIV/0!', '#NAME?', '#NUM!', '#NULL!',
                 '#SPILL!', '#CALC!', '#GETTING_DATA'}
# A long barcode in a number cell, as Excel writes it to CSV: 4.80777E+12.
_SHORTENED = re.compile(r'\d+(\.\d+)?[eE]\+?\d+')


@dataclass
class CheckedRow:
    number: int
    values: dict[str, str]
    status: str                 # 'ready' | 'skipped' | 'fix'
    reasons: list[str]
    category_name: str          # '' or the stripped Category text
    product_data: dict          # ProductForm data; valid when the row is ready
    pack_data: dict | None      # ProductUnitForm data, or None for no pack

    @property
    def problem(self):
        return '; '.join(self.reasons)


@dataclass
class CheckResult:
    rows: list[CheckedRow]
    new_categories: list[str]

    @property
    def ready(self):
        return self._with_status('ready')

    @property
    def skipped(self):
        return self._with_status('skipped')

    @property
    def fix(self):
        return self._with_status('fix')

    def _with_status(self, status):
        return [row for row in self.rows if row.status == status]


def check_rows(rows, tenant_id):
    """Call inside the store's tenant context: the forms are scoped by it."""
    names = {name.strip().lower() for name in Product.objects.values_list('name', flat=True)}
    owners = _barcode_owners(tenant_id)
    photos = images_on(tenant_id)
    checked = [_check_row(row, names, owners, photos) for row in rows]
    candidates = [row for row in checked if row.status != 'skipped']
    _check_in_file(candidates)
    _check_other_stores(candidates, tenant_id)
    for row in candidates:
        if row.reasons:
            row.status = 'fix'
    return CheckResult(checked, _new_categories(checked))


def _barcode_owners(tenant_id):
    """barcode -> product name, for all of this store at once. Same answer as
    barcode_in_use: a product's own barcode wins over a unit's."""
    units = ProductUnit.all_objects.filter(tenant_id=tenant_id, barcode__gt='')
    products = Product.all_objects.filter(tenant_id=tenant_id, barcode__gt='')
    owners = dict(units.values_list('barcode', 'product__name'))
    owners.update(products.values_list('barcode', 'name'))
    return owners


def _check_row(row, names, owners, photos):
    cells = {key: row.values.get(key, '').strip() for key, _ in COLUMNS}
    checked = CheckedRow(row.number, row.values, 'ready', [], cells['category'],
                         _product_data(cells), None)

    bad = {key: reason for key, value in cells.items() if (reason := _unreadable(key, value))}
    # A name that is an Excel error is not a name, so it can't match a product.
    if 'name' not in bad and cells['name'].lower() in names:
        checked.status = 'skipped'
        checked.reasons = [f'"{cells["name"]}" is already a product']
    elif 'name' not in bad and cells['barcode'] in owners:
        checked.status = 'skipped'
        checked.reasons = [f'That barcode is already used by {owners[cells["barcode"]]}.']
    else:
        reasons = _product_reasons(checked, cells, photos) + _pack_reasons(checked, cells)
        # An unreadable cell is reported once, not also by the form's own rules.
        repeats = tuple(f'{_HEADINGS[key]}{end}' for key in bad for end in (':', ' is empty'))
        checked.reasons = list(bad.values()) + [r for r in reasons if not r.startswith(repeats)]
    return checked


def _unreadable(key, value):
    """Why the cell's text can't be what the owner typed, or None."""
    if value in _EXCEL_ERRORS:
        return f'{_HEADINGS[key]} has an Excel error ({value})'
    if key in ('barcode', 'pack_barcode') and _SHORTENED.fullmatch(value):
        return (f'{_HEADINGS[key]} was shortened by Excel ({value}); '
                'format the column as Text and type it again')
    return None


def _product_data(cells):
    return {
        'name': cells['name'],
        'category': '',         # found or made by name when the row is saved
        'price': cells['price'],
        'cost': cells['cost'],
        'stock': cells['stock'] or '0',
        'base_unit': cells['unit'],
        'barcode': cells['barcode'],
        'reorder_level': cells['reorder_level'],
        'reorder_quantity': cells['reorder_quantity'],
        'track_batches': 'on' if _YES_NO.get(cells['track_expiry'].lower()) else '',
        'opening_expiry': cells['expiry_date'],
        'opening_batch_number': cells['batch_number'],
    }


def _product_reasons(checked, cells, photos):
    form = ProductForm(data=checked.product_data, images_on=photos)
    reasons = _form_reasons(form, _PRODUCT_COLUMNS)
    # The category never goes through the form, so its length is checked here.
    try:
        Category._meta.get_field('name').run_validators(cells['category'])
    except ValidationError as error:
        reasons.append(f'Category: {" ".join(error.messages)}')
    if cells['track_expiry'].lower() not in _YES_NO:
        reasons.append('Track expiry: use yes or no')
    # Add Product's form ignores these for an untracked product; the sheet must not.
    if not _YES_NO.get(cells['track_expiry'].lower()):
        reasons += [f'{_HEADINGS[key]} needs Track expiry set to yes'
                    for key in ('expiry_date', 'batch_number') if cells[key]]
    return reasons


def _pack_reasons(checked, cells):
    if not cells['pack_name']:
        others = ('pack_size', 'pack_price', 'pack_barcode')
        return ['Pack name is empty'] if any(cells[key] for key in others) else []
    checked.pack_data = {
        'name': cells['pack_name'], 'factor': cells['pack_size'],
        'price': cells['pack_price'], 'barcode': cells['pack_barcode'],
        'for_receiving': '',
    }
    product = Product(base_unit=cells['unit'] or 'piece')
    reasons = _form_reasons(ProductUnitForm(data=checked.pack_data, product=product),
                            _PACK_COLUMNS)
    # Once the product is saved, the Units page would refuse its barcode for the pack.
    if cells['pack_barcode'] and cells['pack_barcode'] == cells['barcode']:
        reasons.append(f'Pack barcode: That barcode is already used by {cells["name"]}.')
    return reasons


def _form_reasons(form, columns):
    reasons = []
    for field, errors in form.errors.as_data().items():
        heading = _HEADINGS.get(columns.get(field, field))
        for error in errors:
            message = ' '.join(error.messages)
            if heading is None:
                reasons.append(message)
            elif error.code == 'required':
                reasons.append(f'{heading} is empty')
            else:
                reasons.append(f'{heading}: {message}')
    return reasons


def _codes(row):
    """The row's barcodes; product and pack barcodes share one namespace."""
    codes = ((key, row.values.get(key, '').strip()) for key in ('barcode', 'pack_barcode'))
    return list(dict.fromkeys(code for key, code in codes
                              if code and not _unreadable(key, code)))


def _name(row):
    name = row.values.get('name', '').strip()
    return '' if _unreadable('name', name) else name.lower()


def _check_in_file(rows):
    by_code, by_name = defaultdict(list), defaultdict(list)
    for row in rows:
        for code in _codes(row):
            by_code[code].append(row.number)
        if _name(row):
            by_name[_name(row)].append(row.number)

    def other(numbers, number):
        return next((n for n in numbers if n != number), None)

    for row in rows:
        for code in _codes(row):
            twin = other(by_code[code], row.number)
            if twin is not None:
                row.reasons.append(f'barcode {code} is on row {twin} too')
        twin = other(by_name.get(_name(row), []), row.number)
        if twin is not None:
            row.reasons.append(f'the same name is on row {twin} too')


def _check_other_stores(rows, tenant_id):
    """Product.barcode is unique across all stores; the forms only see this one."""
    codes = {code for row in rows for code in _codes(row)}
    # Only products: unit barcodes carry no database-wide unique constraint.
    taken = set(Product.all_objects.filter(barcode__in=codes).exclude(tenant_id=tenant_id)
                .values_list('barcode', flat=True))
    for row in rows:
        row.reasons += [f'barcode {code} is already in use; leave it blank or use another'
                        for code in _codes(row) if code in taken]


def _new_categories(rows):
    existing = {name.strip().lower() for name in Category.objects.values_list('name', flat=True)}
    new = {}
    for row in rows:
        key = row.category_name.lower()
        if row.status == 'ready' and key and key not in existing:
            new.setdefault(key, row.category_name)
    return list(new.values())

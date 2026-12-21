from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import NamedTuple

from django import forms
from django.db.models import Q
from django.utils import timezone

from products.models import Product, ProductUnit
from .discounts import AMOUNT, MAX_DISCOUNT_LINES, PERCENT, DiscountStep
from .models import DEFAULT_PAYMENT_TERMS, Supplier


class SupplierForm(forms.ModelForm):
    class Meta:
        model = Supplier
        fields = ['name', 'contact_person', 'payment_term', 'phone', 'note']

    def payment_term_suggestions(self):
        """The defaults plus terms this store's suppliers already use, one per spelling (any case)."""
        used = Supplier.objects.exclude(payment_term='').values_list('payment_term', flat=True).distinct()
        seen = {}
        for term in [*DEFAULT_PAYMENT_TERMS, *used]:
            seen.setdefault(term.lower(), term)
        return sorted(seen.values(), key=str.lower)

    def clean_payment_term(self):
        return ' '.join(self.cleaned_data['payment_term'].split())

    def clean_name(self):
        name = self.cleaned_data['name'].strip()
        clash = Supplier.objects.filter(name__iexact=name)
        if self.instance.pk:
            clash = clash.exclude(pk=self.instance.pk)
        if clash.exists():
            raise forms.ValidationError('A supplier with this name already exists.')
        return name


class OrderForm(forms.Form):
    """A purchase order's header (Save as ordered, Edit). Its lines are read by parse_lines.
    keep_supplier: a PO's current supplier stays choosable while editing, even if inactive."""
    supplier = forms.ModelChoiceField(queryset=Supplier.objects.none(),
                                      error_messages={'invalid_choice': 'Choose a supplier from the list.',
                                                      'required': 'Choose a supplier.'})
    notes    = forms.CharField(required=False)

    def __init__(self, *args, keep_supplier=None, **kwargs):
        super().__init__(*args, **kwargs)
        # Built per form so it is scoped to the current store, active suppliers only.
        suppliers = Q(is_active=True)
        if keep_supplier is not None:
            suppliers |= Q(pk=keep_supplier.pk)
        self.fields['supplier'].queryset = Supplier.objects.filter(suppliers)


def _not_future(day):
    if day > timezone.localdate():
        raise forms.ValidationError("The received-on date can't be in the future.")
    return day


class DeliveryForm(OrderForm):
    """Receive now: the order header plus the received-on date and invoice / DR #."""
    delivered_on   = forms.DateField(error_messages={'required': 'Enter the received-on date.'})
    receipt_number = forms.CharField(max_length=60, required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['delivered_on'].initial = timezone.localdate

    def clean_delivered_on(self):
        return _not_future(self.cleaned_data['delivered_on'])


class ReceiveForm(forms.Form):
    """The receive page's header. Its lines are read by parse_received_lines."""
    delivered_on   = forms.DateField(error_messages={'required': 'Enter the received-on date.'})
    receipt_number = forms.CharField(max_length=60, required=False)
    notes          = forms.CharField(required=False)

    def clean_delivered_on(self):
        return _not_future(self.cleaned_data['delivered_on'])


MAX_LINES = 500
QTY_ERROR = 'Enter a whole number of 1 or more.'
UNIT_ERROR = 'Choose a unit from the list.'
BASE_CHANGED = "This product's base unit changed; re-add it."
COST_ERROR = 'Enter a cost of 0 or more, with at most 2 decimals.'


def _quantity(raw):
    try:
        value = int((raw or '').strip())
    except ValueError:
        return None
    return value if 1 <= value <= 2_147_483_647 else None


def _unit_cost(raw):
    try:
        value = Decimal((raw or '').strip())
    except InvalidOperation:
        return None
    if not value.is_finite() or value < 0 or value.as_tuple().exponent < -2 or value >= Decimal('100000000'):
        return None
    return value.quantize(Decimal('0.01'))


MAX_INT = 2_147_483_647   # largest value an integer column holds on Postgres


def parse_pk(raw):
    """A whole number 0..MAX_INT from ASCII digits, else None. ('²'.isdigit() is
    True, and int() refuses strings past 4300 digits, so both are checked first.)"""
    raw = (raw or '').strip()
    if not (raw.isascii() and raw.isdigit()) or len(raw) > 10:
        return None
    value = int(raw)
    return value if value <= MAX_INT else None


def parse_lines(data):
    """Read lines-<i>-product/unit/quantity/unit_cost from the POST data. unit is a
    ProductUnit id of the product, or blank for its base unit (then None). lines-<i>-base
    is the base unit the screen showed; a base line whose base changed since (a split,
    kilo -> ½ kilo) is refused, so 2 kilos aren't received as 2 half kilos.
    Returns ([(product, unit, quantity, unit_cost)], {field: [message]})."""
    try:
        total = int(data.get('lines-TOTAL_FORMS', '0'))
    except ValueError:
        total = 0
    total = max(0, min(total, MAX_LINES))

    raw = [(data.get(f'lines-{i}-product', ''), data.get(f'lines-{i}-unit', ''),
            data.get(f'lines-{i}-quantity', ''), data.get(f'lines-{i}-unit_cost', ''),
            (data.get(f'lines-{i}-base') or '').strip())
           for i in range(total)]
    ids = {parse_pk(line[0]) for line in raw} - {None}
    products = {p.pk: p for p in Product.objects.filter(is_active=True, pk__in=ids)}
    units = {u.pk: u for u in ProductUnit.objects.filter(product__in=products.values(), is_active=True)}

    lines, errors, seen = [], {}, set()
    for i, (pid, unit_raw, qty_raw, cost_raw, base) in enumerate(raw):
        product = products.get(parse_pk(pid))
        unit = None
        if (unit_raw or '').strip():
            unit = units.get(parse_pk(unit_raw))
            if unit is not None and unit.product_id != getattr(product, 'pk', None):
                unit = None
            if unit is None and product is not None:
                errors[f'lines-{i}-unit'] = [UNIT_ERROR]
        elif product is not None and base and base != product.base_unit:
            errors[f'lines-{i}-unit'] = [BASE_CHANGED]
        quantity, unit_cost = _quantity(qty_raw), _unit_cost(cost_raw)
        if product is None:
            errors[f'lines-{i}-product'] = ['Unknown product.']
        elif product.pk in seen:
            errors[f'lines-{i}-product'] = ['This product is already on the purchase order.']
        if quantity is None:
            errors[f'lines-{i}-quantity'] = [QTY_ERROR]
        if unit_cost is None:
            errors[f'lines-{i}-unit_cost'] = [COST_ERROR]
        if product is not None:
            seen.add(product.pk)
        lines.append((product, unit, quantity, unit_cost))

    if not raw:
        errors['__all__'] = ['Add at least one item.']
    return (lines if not errors else []), errors


class BatchDetails(NamedTuple):
    expiry_date: date | None
    batch_number: str


DATE_ERROR = 'Enter a valid date.'
BATCH_NUMBER_MAX = 60


def parse_batch_details(data, lines):
    """Read lines-<i>-expiry (YYYY-MM-DD, blank ok) and lines-<i>-batch_number (max 60)
    for the lines whose product tracks batches. lines is parse_lines' result; i is the
    line's position. Returns ({product pk: BatchDetails}, {field: [message]})."""
    details, errors = {}, {}
    for i, (product, _unit, _qty, _cost) in enumerate(lines):
        if product is None or not product.track_batches:
            continue
        raw_expiry = (data.get(f'lines-{i}-expiry') or '').strip()
        number = (data.get(f'lines-{i}-batch_number') or '').strip()
        expiry = None
        if raw_expiry:
            try:
                expiry = datetime.strptime(raw_expiry, '%Y-%m-%d').date()
            except ValueError:
                errors[f'lines-{i}-expiry'] = [DATE_ERROR]
        if len(number) > BATCH_NUMBER_MAX:
            errors[f'lines-{i}-batch_number'] = [f'Use at most {BATCH_NUMBER_MAX} characters.']
        details[product.pk] = BatchDetails(expiry, number)
    return details, errors


RECEIVED_QTY_ERROR = 'Enter a whole number of 0 or more.'


def parse_received_lines(data, order):
    """Read line-<pk>-quantity (whole, 0..MAX_INT) and line-<pk>-unit_cost for every line
    of order. Returns ({line pk: (quantity, unit_cost)}, {field: [message]}); a line
    missing from the data is an error, so the dict always covers every line when valid."""
    received, errors = {}, {}
    for line in order.lines.all():
        qty_key, cost_key = f'line-{line.pk}-quantity', f'line-{line.pk}-unit_cost'
        quantity, unit_cost = parse_pk(data.get(qty_key, '')), _unit_cost(data.get(cost_key, ''))
        if quantity is None:
            errors[qty_key] = [RECEIVED_QTY_ERROR]
        elif quantity > line.ordered_quantity:
            errors[qty_key] = ['Received more than ordered. Put extra items on a new purchase order.']
        if unit_cost is None:
            errors[cost_key] = [COST_ERROR]
        received[line.pk] = (quantity, unit_cost)
    return (received if not errors else {}), errors


def parse_prices(data, lines):
    """Read line-<pk>-unit_cost for each of lines (the correct page's received lines).
    Returns ({line pk: unit_cost}, {field: [message]})."""
    prices, errors = {}, {}
    for line in lines:
        key = f'line-{line.pk}-unit_cost'
        prices[line.pk] = _unit_cost(data.get(key, ''))
        if prices[line.pk] is None:
            errors[key] = [COST_ERROR]
    return (prices if not errors else {}), errors


def parse_discounts(data):
    """Read discount-<i>-kind/value (i in 0..9, in order) from the POST data. A blank value
    skips the row. Returns (steps, errors) with errors keyed by discount-<i>-value."""
    steps, errors = [], {}
    for i in range(MAX_DISCOUNT_LINES):
        raw = (data.get(f'discount-{i}-value') or '').strip()
        if not raw:
            continue
        key, kind = f'discount-{i}-value', (data.get(f'discount-{i}-kind') or '').strip()
        if kind not in (PERCENT, AMOUNT):
            errors[key] = ['Choose % or \u20b1.']
            continue
        try:
            value = Decimal(raw)
            value = value.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP) if value.is_finite() and abs(value) < Decimal('1e9') else None
        except InvalidOperation:
            value = None
        if value is None:
            errors[key] = ['Enter a number.']
        elif kind == PERCENT and not Decimal('0') < value <= Decimal('100'):
            errors[key] = ['Enter a percentage above 0, up to 100.']
        elif kind == AMOUNT and value <= 0:
            errors[key] = ['Enter an amount above zero.']
        else:
            steps.append(DiscountStep(kind, value))
    return steps, errors


WHOLE_ERROR = 'Enter a whole number.'


def parse_date(raw):
    """A YYYY-MM-DD date, or None when blank or not a date."""
    try:
        return datetime.strptime((raw or '').strip(), '%Y-%m-%d').date()
    except ValueError:
        return None


def parse_return_lines(data, lines):
    """Read line-<pk>-quantity (base units) for each PO line on the new-return page. A blank
    field means 0. Returns ({line pk: quantity}, {field: [message]}); a bad field reads as 0."""
    quantities, errors = {}, {}
    for line in lines:
        key = f'line-{line.pk}-quantity'
        raw = (data.get(key) or '').strip()
        value = parse_pk(raw) if raw else 0
        if value is None:
            errors[key] = [WHOLE_ERROR]
            value = 0
        quantities[line.pk] = value
    return quantities, errors


def parse_replacements(data, lines, prefix):
    """Read <prefix>-<pk>-quantity / -expiry / -batch_number for each return line (prefix is
    'rline' on the return page, 'owed' on the receive page). A blank quantity means 0; expiry
    and batch number are read only for products that track batches. Returns
    ({return line pk: (quantity, BatchDetails | None)}, {field: [message]})."""
    entries, errors = {}, {}
    for line in lines:
        base = f'{prefix}-{line.pk}'
        raw = (data.get(f'{base}-quantity') or '').strip()
        quantity = parse_pk(raw) if raw else 0
        if quantity is None:
            errors[f'{base}-quantity'] = [WHOLE_ERROR]
            quantity = 0
        details = None
        if line.product.track_batches:
            raw_expiry = (data.get(f'{base}-expiry') or '').strip()
            number = (data.get(f'{base}-batch_number') or '').strip()
            expiry = None
            if raw_expiry:
                expiry = parse_date(raw_expiry)
                if expiry is None:
                    errors[f'{base}-expiry'] = [DATE_ERROR]
            if len(number) > BATCH_NUMBER_MAX:
                errors[f'{base}-batch_number'] = [f'Use at most {BATCH_NUMBER_MAX} characters.']
            details = BatchDetails(expiry, number)
        entries[line.pk] = (quantity, details)
    return entries, errors

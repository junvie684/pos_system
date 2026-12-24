"""The Print labels page and the 40 x 30 mm print page."""
import re
from functools import wraps

from django.contrib import messages
from django.db import transaction
from django.shortcuts import redirect, render
from django.utils.safestring import mark_safe

from accounts.decorators import _is_pos_session, feature_required
from receiving.models import Delivery

from .barcodes import MODULE_MM, bars_svg, encode, is_factory_code
from .models import Product
from .store_codes import assign_store_codes

MAX_LABELS = 1000


def labels_access_required(view_func):
    """Products or Receiving access; anyone else is refused as for a Products page."""
    products_only = feature_required('can_access_products')(view_func)

    @wraps(view_func)
    def _wrapped(request, *args, **kwargs):
        if (_is_pos_session(request)
                and getattr(getattr(request.user, 'profile', None), 'can_access_receiving', False)):
            return view_func(request, *args, **kwargs)
        return products_only(request, *args, **kwargs)
    return _wrapped


def _as_pk(text):
    text = text.strip()
    return int(text) if text.isascii() and text.isdigit() and len(text) <= 18 else None


def _as_count(text):
    """A typed count from 0 to MAX_LABELS, or None."""
    if text.isascii() and text.isdigit() and len(text) <= 4 and int(text) <= MAX_LABELS:
        return int(text)
    return None


def _shown_total(rows):
    """What the page totals: every whole number in a box, over the limit too, as its script does.
    The length bound keeps int() away from absurdly long input."""
    return sum(int(c) for c in (row['count'] for row in rows) if c.isascii() and c.isdigit() and len(c) <= 18)


def _row(product, count):
    code = (product.barcode or '').strip()
    bars = encode(code)
    printable = bars is not None or not code
    return {'product': product, 'code': code, 'bars': bars, 'printable': printable,
            'count': str(count) if printable else '0'}


def _picked_rows(ids_text):
    """A row per product of this store in `ids_text` (comma list), in that order, one label each."""
    ids = list(dict.fromkeys(pk for pk in map(_as_pk, ids_text.split(',')) if pk is not None))
    products = Product.objects.in_bulk(ids)
    return [_row(products[pk], 1) for pk in ids if pk in products]


def _delivery_rows(delivery):
    """Pieces received of each product; none for those that carry a factory barcode."""
    pieces = {}
    for line in delivery.lines.filter(quantity__gt=0).select_related('product'):
        pieces[line.product] = pieces.get(line.product, 0) + line.base_quantity
    return [_row(product, 0 if is_factory_code((product.barcode or '').strip()) else count)
            for product, count in pieces.items()]


def _read_counts(rows, data):
    """Put the typed counts on the rows; returns the error to show, or None."""
    total, invalid = 0, False
    for row in rows:
        if not row['printable']:
            continue
        typed = row['count'] = data.get(f"count-{row['product'].pk}", '').strip()
        count = _as_count(typed)
        if count is None:
            invalid = True
        else:
            total += count
    if invalid:
        return 'Labels: enter a whole number from 0 to 1000.'
    if total == 0:
        return 'Set at least one label to print.'
    if total > MAX_LABELS:
        return 'Print at most 1000 labels at a time.'
    return None


@labels_access_required
def labels(request):
    error = None
    if request.method == 'POST':
        rows = _picked_rows(request.POST.get('ids', ''))
        # step=pick is Inventory's Print labels bar (POSTed: hundreds of ids outgrow a URL on IIS).
        if rows and request.POST.get('step') != 'pick':
            error = _read_counts(rows, request.POST)
            if not error:
                wanted = [row for row in rows if row['printable'] and int(row['count'])]
                with transaction.atomic():
                    assign_store_codes([row['product'] for row in wanted])
                    request.session['label_job'] = [[row['product'].pk, int(row['count'])] for row in wanted]
                return redirect('products:labels_print')
    elif 'delivery' in request.GET:
        delivery = Delivery.objects.filter(pk=_as_pk(request.GET['delivery']), status=Delivery.RECEIVED,
                                           voided_at__isnull=True).first()
        if delivery is None:
            messages.error(request, 'That purchase order has no received stock to label.')
            return redirect('receiving:delivery_list')
        rows = _delivery_rows(delivery)
    else:
        rows = _picked_rows(request.GET.get('ids', ''))

    preview = next((row for row in rows if row['printable']), None)
    return render(request, 'products/labels.html', {
        'rows': rows,
        'ids': ','.join(str(row['product'].pk) for row in rows),
        'total': _shown_total(rows),
        'preview': preview,
        'preview_svg': bars_svg(preview['bars']) if preview and preview['bars'] else '',
        'error': error,
    })


def _symbol_and_use(pk, bars):
    """The product's bars drawn once as a <symbol>, and the small <svg> each label reuses it with."""
    svg = bars_svg(bars)
    view_box = re.search(r'viewBox="[^"]+"', svg)[0]
    path = re.search(r'<path [^>]+/>', svg)[0]
    width = f'{float(len(bars.modules) * MODULE_MM):g}'
    return (mark_safe(f'<symbol id="b{pk}" {view_box} preserveAspectRatio="none">{path}</symbol>'),
            mark_safe(f'<svg width="{width}mm" height="12mm" shape-rendering="crispEdges">'
                      f'<use href="#b{pk}"/></svg>'))


@labels_access_required
def labels_print(request):
    job = request.session.get('label_job') or []
    products = Product.objects.in_bulk([pk for pk, _ in job])
    symbols, printed = [], []
    for pk, count in job:
        product = products.get(pk)
        bars = encode(product.barcode) if product else None
        if bars:
            symbol, svg = _symbol_and_use(pk, bars)
            symbols.append(symbol)
            printed.append({'product': product, 'code': product.barcode.strip(), 'svg': svg,
                            'copies': range(count)})
    if not printed:
        if job:
            messages.info(request, 'Nothing left to print.')
        profile = getattr(request.user, 'profile', None)
        return redirect('products:product_list' if getattr(profile, 'can_access_products', False)
                        else 'receiving:delivery_list')
    return render(request, 'products/labels_print.html', {'symbols': symbols, 'printed': printed})

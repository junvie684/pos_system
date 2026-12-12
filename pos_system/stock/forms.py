from batches.models import Batch
from receiving.forms import parse_pk
from .models import LOSS_REASONS
from .services import countable_products

MAX_LINES = 500
QTY_ERROR = 'Enter a whole number of 1 or more.'


def parse_loss_batches(data, lines):
    """Read lines-<i>-batch for the parsed `lines`. Returns ({product pk: Batch}, {field: [message]}).
    Blank means "the soonest-expiring batch"; a batch is only accepted for a tracked product
    and only if it is that product's and still holds stock."""
    chosen, errors = {}, {}
    for i, (product, *_rest) in enumerate(lines):
        pk = parse_pk(data.get(f'lines-{i}-batch', ''))
        if pk is None:
            continue
        batch = Batch.all_objects.filter(
            tenant_id=product.tenant_id, pk=pk, product=product, quantity_remaining__gt=0).first()
        if batch is None or not product.track_batches:
            errors[f'lines-{i}-batch'] = ['Choose a batch of this product.']
        else:
            chosen[product.pk] = batch
    return chosen, errors


def parse_loss_lines(data):
    """Read lines-<i>-product/quantity/reason/note from the Log loss screen's POST.
    Returns ([(product, quantity, reason, note)], {field: [message]}); lines is
    empty whenever there are errors."""
    total = parse_pk(data.get('lines-TOTAL_FORMS', '')) or 0
    if total > MAX_LINES:
        return [], {'__all__': [f'Log at most {MAX_LINES} items at a time.']}

    raw = [{key: data.get(f'lines-{i}-{key}', '') for key in ('product', 'quantity', 'reason', 'note')}
           for i in range(total)]
    ids = {parse_pk(r['product']) for r in raw} - {None}
    products = {p.pk: p for p in countable_products().filter(pk__in=ids)}

    lines, errors, seen = [], {}, set()
    for i, r in enumerate(raw):
        product = products.get(parse_pk(r['product']))
        quantity = parse_pk(r['quantity'])
        reason, note = r['reason'].strip(), r['note'].strip()
        if product is None:
            errors[f'lines-{i}-product'] = ['Unknown product.']
        elif product.pk in seen:
            errors[f'lines-{i}-product'] = ['This product is already on the list.']
        else:
            seen.add(product.pk)
        if not quantity:
            errors[f'lines-{i}-quantity'] = [QTY_ERROR]
        if reason not in LOSS_REASONS:
            errors[f'lines-{i}-reason'] = ['Choose a reason.']
        elif reason == 'other' and not note:
            errors[f'lines-{i}-note'] = ['Add a note when the reason is Other.']
        if len(note) > 200:
            errors[f'lines-{i}-note'] = ['Keep the note under 200 characters.']
        lines.append((product, quantity, reason, note))

    if not raw:
        errors['__all__'] = ['Add at least one item.']
    return (lines if not errors else []), errors

"""Which payment methods a store's till offers. The platform admin switches them; cash is always on."""
from sales.models import Sale

ALWAYS_ON = 'cash'
METHOD_LABELS = dict(Sale.PAYMENT_METHODS)
# Shorter names for the till's buttons.
BUTTON_LABELS = {'bank_transfer': 'Bank', 'credit_card': 'Credit card', 'debit_card': 'Debit'}
SWITCHABLE = [(code, label) for code, label in Sale.PAYMENT_METHODS if code != ALWAYS_ON]


def enabled_methods(tenant):
    """[(code, label)] the store accepts, in the till's order, cash first."""
    off = set(tenant.disabled_payment_methods or ())
    return [(code, label) for code, label in Sale.PAYMENT_METHODS if code == ALWAYS_ON or code not in off]


def till_buttons(tenant):
    return [{'code': code, 'label': BUTTON_LABELS.get(code, label)} for code, label in enabled_methods(tenant)]


def split_options(tenant):
    """The e-payments a split can use with cash: button text, and the name messages use."""
    return [{'code': code, 'label': BUTTON_LABELS.get(code, label), 'name': label}
            for code, label in enabled_methods(tenant) if code != ALWAYS_ON]


def disabled_from_ticked(ticked):
    """The disabled list to store, given the method codes the admin left ticked."""
    ticked = set(ticked)
    return [code for code, _ in SWITCHABLE if code not in ticked]

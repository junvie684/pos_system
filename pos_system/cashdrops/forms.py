from decimal import Decimal

from django import forms
from django.contrib.auth.models import User

from sales.pins import approvers
from tenants.store_users import store_profiles


class VoidForm(forms.Form):
    # void_drop does not cap the length, so it is refused here rather than cut off.
    reason = forms.CharField(max_length=200, error_messages={
        'required': 'Give a reason.',
        'max_length': 'Keep the reason to 200 characters or fewer.'})


class DropForm(forms.Form):
    """One cash drop. A manager picks the cashier; anyone else records their own."""
    cashier = forms.ModelChoiceField(
        queryset=User.objects.none(), empty_label='Choose a cashier',
        error_messages={'invalid_choice': 'Pick a cashier.', 'required': 'Pick a cashier.'},
        widget=forms.Select(attrs={'class': 'form-control'}))
    counter_no = forms.IntegerField(
        label='Counter No.', min_value=1, max_value=99,
        widget=forms.NumberInput(attrs={'class': 'form-control fig', 'inputmode': 'numeric'}))
    amount = forms.DecimalField(
        max_digits=12, decimal_places=2,
        min_value=Decimal('0.01'), max_value=Decimal('9999999.99'),
        widget=forms.NumberInput(attrs={'class': 'form-control fig', 'inputmode': 'decimal', 'step': '0.01'}))
    collected_by = forms.ModelChoiceField(
        label='Collected by', queryset=User.objects.none(), empty_label='Choose a manager',
        error_messages={'invalid_choice': 'Pick a manager.', 'required': 'Pick a manager.'},
        widget=forms.Select(attrs={'class': 'form-control'}))
    pin = forms.CharField(
        label="Collector's PIN", max_length=6,
        widget=forms.PasswordInput(render_value=False, attrs={
            'class': 'form-control fig', 'inputmode': 'numeric', 'autocomplete': 'off'}))

    def __init__(self, data=None, *, tenant, user):
        super().__init__(data)
        self.user = user
        self.fields['collected_by'].queryset = User.objects.filter(
            pk__in=[u.pk for u in approvers(tenant.id)]).order_by('username')
        if user.is_staff or user.is_superuser:
            self.fields['cashier'].queryset = User.objects.filter(
                pk__in=store_profiles(tenant).filter(user__is_active=True).values_list('user_id', flat=True),
            ).order_by('username')
        else:
            del self.fields['cashier']

    def clean(self):
        data = super().clean()
        if 'cashier' not in self.fields:
            data['cashier'] = self.user
        if data.get('cashier') and data.get('cashier') == data.get('collected_by'):
            self.add_error('collected_by', 'The collector must be someone other than the cashier.')
        return data

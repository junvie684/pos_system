from decimal import Decimal

from django import forms
from django.utils import timezone

from .models import Expense

MAX_AMOUNT = Decimal('99999999.99')


class ExpenseForm(forms.ModelForm):
    class Meta:
        model = Expense
        fields = ['date', 'category', 'name', 'amount', 'note']

    def clean_amount(self):
        amount = self.cleaned_data['amount']
        if amount <= 0:
            raise forms.ValidationError('Enter an amount more than ₱0.')
        if amount > MAX_AMOUNT:
            raise forms.ValidationError('Enter an amount up to ₱99,999,999.99.')
        return amount

    def clean_date(self):
        date = self.cleaned_data['date']
        if date > timezone.localdate():
            raise forms.ValidationError("The date can't be in the future.")
        return date

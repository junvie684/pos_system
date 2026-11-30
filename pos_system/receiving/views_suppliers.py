"""Supplier list: managers and admins add, edit and deactivate suppliers."""
from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from accounts.decorators import manager_or_admin_required
from .forms import SupplierForm
from .models import Supplier


@manager_or_admin_required
def supplier_list(request):
    return render(request, 'receiving/supplier_list.html', {'suppliers': Supplier.objects.all()})


@manager_or_admin_required
def add_supplier(request):
    return _supplier_form(request, Supplier(), 'Add supplier', 'Supplier added.')


@manager_or_admin_required
def edit_supplier(request, pk):
    supplier = get_object_or_404(Supplier, pk=pk)
    return _supplier_form(request, supplier, f'Edit {supplier.name}', 'Supplier updated.')


def _supplier_form(request, supplier, title, done):
    form = SupplierForm(request.POST or None, instance=supplier)
    if request.method == 'POST' and form.is_valid():
        form.save()
        messages.success(request, done)
        return redirect('receiving:supplier_list')
    return render(request, 'receiving/supplier_form.html', {'form': form, 'title': title})


@manager_or_admin_required
@require_POST
def toggle_supplier(request, pk):
    supplier = get_object_or_404(Supplier, pk=pk)
    supplier.is_active = not supplier.is_active
    supplier.save(update_fields=['is_active'])
    state = 'reactivated' if supplier.is_active else 'deactivated'
    messages.success(request, f'{supplier.name} {state}.')
    return redirect('receiving:supplier_list')

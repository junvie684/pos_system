from django.contrib import admin

from tenants.admin_mixins import AllStoresAdminMixin
from .models import (Delivery, DeliveryLine, InvoiceDiscount, Replacement, ReturnLine, Supplier,
                     SupplierReturn)


@admin.register(Supplier)
class SupplierAdmin(AllStoresAdminMixin, admin.ModelAdmin):
    list_display    = ('name', 'phone', 'is_active')
    search_fields   = ('name',)
    readonly_fields = ('tenant_id',)

    def get_queryset(self, request):
        return Supplier.all_objects.all()


class DeliveryLineInline(admin.TabularInline):
    model = DeliveryLine
    extra = 0
    readonly_fields = ('tenant_id', 'product', 'quantity', 'unit_cost', 'previous_cost', 'discount_amount')
    can_delete = False

    def get_queryset(self, request):
        return DeliveryLine.all_objects.all()


class InvoiceDiscountInline(admin.TabularInline):
    model = InvoiceDiscount
    extra = 0
    fields = readonly_fields = ('position', 'kind', 'value', 'amount')
    can_delete = False

    def has_add_permission(self, request, obj=None):
        return False

    def get_queryset(self, request):
        return InvoiceDiscount.all_objects.all()


@admin.register(Delivery)
class DeliveryAdmin(AllStoresAdminMixin, admin.ModelAdmin):
    list_display    = ('po_number', 'status', 'delivered_on', 'supplier', 'receipt_number', 'recorded_by', 'voided_at')
    readonly_fields = ('tenant_id', 'discount_total')
    inlines         = [DeliveryLineInline, InvoiceDiscountInline]

    def get_queryset(self, request):
        return Delivery.all_objects.all()


class ReadOnlyInline(admin.TabularInline):
    extra = 0
    can_delete = False

    def has_add_permission(self, request, obj=None):
        return False

    def get_readonly_fields(self, request, obj=None):
        return [f.name for f in self.model._meta.fields]

    def get_queryset(self, request):
        return self.model.all_objects.all()


class ReturnLineInline(ReadOnlyInline):
    model = ReturnLine


class ReplacementInline(ReadOnlyInline):
    model = Replacement


@admin.register(SupplierReturn)
class SupplierReturnAdmin(AllStoresAdminMixin, admin.ModelAdmin):
    list_display = ('number', 'order', 'method', 'status', 'reason', 'created_at')
    inlines      = [ReturnLineInline]

    def get_readonly_fields(self, request, obj=None):
        return [f.name for f in self.model._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def get_queryset(self, request):
        return SupplierReturn.all_objects.all()


@admin.register(ReturnLine)
class ReturnLineAdmin(AllStoresAdminMixin, admin.ModelAdmin):
    # Replacements hang off a return line, so they are shown here (inlines can't nest).
    list_display = ('supplier_return', 'product', 'quantity', 'replaced_quantity', 'value')
    inlines      = [ReplacementInline]

    def get_readonly_fields(self, request, obj=None):
        return [f.name for f in self.model._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def get_queryset(self, request):
        return ReturnLine.all_objects.all()

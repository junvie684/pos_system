from django.contrib import admin

from tenants.admin_mixins import AllStoresAdminMixin
from .models import Delivery, DeliveryLine, InvoiceDiscount, Supplier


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

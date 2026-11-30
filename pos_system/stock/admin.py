from django.contrib import admin

from tenants.admin_mixins import AllStoresAdminMixin
from .models import StockAdjustment, StockCount


class ReadOnlyAdmin(AllStoresAdminMixin, admin.ModelAdmin):
    """Stock changes go through the POS so they stay traceable; admin only looks."""
    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(StockAdjustment)
class StockAdjustmentAdmin(ReadOnlyAdmin):
    list_display = ('recorded_at', 'product', 'quantity_change', 'reason', 'voided_at')

    def get_queryset(self, request):
        return StockAdjustment.all_objects.all()


@admin.register(StockCount)
class StockCountAdmin(ReadOnlyAdmin):
    list_display = ('name', 'status', 'created_at')

    def get_queryset(self, request):
        return StockCount.all_objects.all()

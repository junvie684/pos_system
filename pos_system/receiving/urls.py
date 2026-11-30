from django.urls import path

from . import views_suppliers

app_name = 'receiving'
urlpatterns = [
    path('suppliers/',                  views_suppliers.supplier_list,   name='supplier_list'),
    path('suppliers/add/',              views_suppliers.add_supplier,    name='add_supplier'),
    path('suppliers/<int:pk>/edit/',    views_suppliers.edit_supplier,   name='edit_supplier'),
    path('suppliers/<int:pk>/toggle/',  views_suppliers.toggle_supplier, name='toggle_supplier'),
]

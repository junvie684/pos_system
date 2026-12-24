from django.urls import path
from . import views, views_import, views_labels, views_units
app_name = 'products'
urlpatterns = [
    path('',                        views.product_list,      name='product_list'),
    path('add/',                    views.add_product,       name='add_product'),
    path('edit/<int:pk>/',          views.edit_product,      name='edit_product'),
    path('delete/<int:pk>/',        views.delete_product,    name='delete_product'),
    path('reactivate/<int:pk>/',    views.reactivate_product, name='reactivate_product'),
    path('batches/<int:pk>/edit/',  views.edit_batch,        name='edit_batch'),
    path('<int:product_id>/history/', views.product_sales_history, name='product_history'),
    # Bulk import
    path('import/',                 views_import.import_products, name='import_products'),
    path('import/template.xlsx',    views_import.import_template, name='import_template'),
    path('import/check/',           views_import.import_check,    name='import_check'),
    path('import/confirm/',         views_import.import_confirm,  name='import_confirm'),
    path('import/fix-rows.xlsx',    views_import.import_fix_rows, name='import_fix_rows'),
    # Printed barcode labels
    path('labels/',                 views_labels.labels,       name='labels'),
    path('labels/print/',           views_labels.labels_print, name='labels_print'),
    # Units
    path('<int:pk>/units/',          views_units.units,       name='units'),
    path('units/<int:unit_pk>/edit/', views_units.edit_unit,  name='edit_unit'),
    path('units/<int:unit_pk>/toggle/', views_units.toggle_unit, name='toggle_unit'),
    path('<int:pk>/units/split/',    views_units.split_base_unit_view, name='split_base_unit'),
    # Categories
    path('categories/',             views.category_list,     name='category_list'),
    path('categories/add/',         views.add_category,      name='add_category'),
    path('categories/edit/<int:pk>/', views.edit_category,   name='edit_category'),
    path('categories/delete/<int:pk>/', views.delete_category, name='delete_category'),
]
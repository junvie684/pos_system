from django.urls import path

from . import views, views_restock, views_returns, views_suppliers

app_name = 'receiving'
urlpatterns = [
    path('',                            views.delivery_list,             name='delivery_list'),
    path('new/',                        views.new_delivery,              name='new_delivery'),
    path('new/product/',                views.quick_add_product,         name='quick_add_product'),
    path('<int:pk>/',                   views.delivery_detail,           name='delivery_detail'),
    path('<int:pk>/edit/',              views.edit_po,                   name='edit_order'),
    path('<int:pk>/receive/',           views.receive_po,                name='receive_order'),
    path('<int:pk>/cancel/',            views.cancel_po,                 name='cancel_order'),
    path('<int:pk>/correct/',           views.correct_po,                name='correct_order'),
    path('<int:pk>/void/',              views.void,                      name='void_delivery'),
    path('<int:pk>/return/',            views_returns.new_return,        name='new_return'),
    path('returns/',                    views_returns.return_list,       name='return_list'),
    path('returns/<int:pk>/',           views_returns.return_detail,     name='return_detail'),
    path('returns/<int:pk>/deducted/',  views_returns.deducted,          name='mark_deducted'),
    path('returns/<int:pk>/replacement/', views_returns.replacement,     name='record_replacement'),
    path('returns/<int:pk>/cancel/',    views_returns.cancel,            name='cancel_return'),
    path('restock/',                    views_restock.restock_list,      name='restock_list'),
    path('api/products/',               views.product_lookup,            name='product_lookup'),
    path('suppliers/',                  views_suppliers.supplier_list,   name='supplier_list'),
    path('suppliers/add/',              views_suppliers.add_supplier,    name='add_supplier'),
    path('suppliers/<int:pk>/edit/',    views_suppliers.edit_supplier,   name='edit_supplier'),
    path('suppliers/<int:pk>/toggle/',  views_suppliers.toggle_supplier, name='toggle_supplier'),
]

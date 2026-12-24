from django.urls import path
from . import views, views_discounts

app_name = 'sales'
urlpatterns = [
    path('',                    views.dashboard,       name='dashboard'),
    path('charts/',             views.charts,          name='charts'),
    path('pnl/',                views.pnl,             name='pnl'),
    path('new/',                views.create_sale,     name='create_sale'),
    path('new/order/',          views.set_product_order, name='product_order'),
    path('history/',            views.sale_history,    name='sale_history'),
    path('pending/',             views.pending_sales,   name='pending_sales'),
    path('pending/<int:pk>/resume/', views.resume_sale, name='resume_sale'),
    path('pending/<int:pk>/delete/', views.delete_pending, name='delete_pending'),
    path('refund/<int:pk>/',    views.refund_sale,     name='refund_sale'),
    path('receipt/<int:sale_id>/', views.receipt, name='receipt'),
    path('api/products/',       views.product_lookup,  name='product_lookup'),
    path('discounts/settings/', views_discounts.discount_settings, name='discount_settings'),
    path('discounts/pin/',      views_discounts.my_pin, name='my_pin'),
]
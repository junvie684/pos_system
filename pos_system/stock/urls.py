from django.urls import path

from . import views_losses

app_name = 'stock'
urlpatterns = [
    path('',                              views_losses.loss_list,      name='loss_list'),
    path('log/',                          views_losses.log_loss,       name='log_loss'),
    path('adjustments/<int:pk>/void/',    views_losses.void,           name='void_adjustment'),
    path('api/products/',                 views_losses.product_lookup, name='product_lookup'),
]

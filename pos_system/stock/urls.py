from django.urls import path

from batches import views as batch_views
from . import views_counts, views_losses

app_name = 'stock'
urlpatterns = [
    path('',                              views_losses.loss_list,      name='loss_list'),
    path('log/',                          views_losses.log_loss,       name='log_loss'),
    path('expiring/',                     batch_views.expiring,        name='expiring'),
    path('adjustments/<int:pk>/void/',    views_losses.void,           name='void_adjustment'),
    path('counts/',                       views_counts.count_list,     name='count_list'),
    path('counts/new/',                   views_counts.start,          name='start_count'),
    path('counts/<int:pk>/',              views_counts.count_detail,   name='count_detail'),
    path('counts/<int:pk>/lines/<int:line_pk>/', views_counts.record_line, name='record_count_line'),
    path('counts/<int:pk>/review/',       views_counts.review,         name='review_count'),
    path('counts/<int:pk>/cancel/',       views_counts.cancel,         name='cancel_count'),
    path('api/products/',                 views_losses.product_lookup, name='product_lookup'),
]

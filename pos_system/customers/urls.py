from django.urls import path
from . import views, views_points
app_name = 'customers'
urlpatterns = [
    path('', views.customer_list, name='customer_list'),
    path('add/', views.add_customer, name='add_customer'),
    path('edit/<int:pk>/', views.edit_customer, name='edit_customer'),
    path('<int:pk>/delete/', views.delete_customer, name='delete_customer'),
    path('points/settings/', views_points.points_settings, name='points_settings'),
    path('<int:pk>/points/', views_points.customer_points, name='customer_points'),
    path('<int:pk>/points/adjust/', views_points.adjust_points, name='adjust_points'),
]
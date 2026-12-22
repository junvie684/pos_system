from django.urls import path

from cashdrops import views

app_name = 'cashdrops'

urlpatterns = [
    path('', views.cash_drop_list, name='list'),
    path('add/', views.cash_drop_add, name='add'),
]

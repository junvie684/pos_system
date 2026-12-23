from django.urls import path

from cashdrops import views

app_name = 'cashdrops'

urlpatterns = [
    path('', views.cash_drop_list, name='list'),
    path('add/', views.cash_drop_add, name='add'),
    path('<int:pk>/void/', views.cash_drop_void, name='void'),
    path('<int:pk>/slip/', views.cash_drop_slip, name='slip'),
]

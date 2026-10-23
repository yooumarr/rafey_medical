from django.urls import path

from . import views

app_name = "inventory"

urlpatterns = [
    path("", views.stock_list, name="stock_list"),
    path("entry/", views.stock_entry, name="stock_entry"),
]

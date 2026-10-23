from django.urls import path

from . import views

app_name = "billing"

urlpatterns = [
    path("", views.new_bill, name="new"),
    path("search/", views.search, name="search"),
    path("create/", views.create_bill, name="create"),
    path("history/", views.invoice_list, name="invoice_list"),
    path("<int:pk>/", views.invoice_detail, name="invoice_detail"),
    path("<int:pk>/reprint/", views.reprint, name="reprint"),
    path("<int:pk>/void/", views.void, name="void"),
]

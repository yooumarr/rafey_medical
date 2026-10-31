from django.urls import path

from . import views

app_name = "inventory"

urlpatterns = [
    path("", views.stock_list, name="stock_list"),
    path("distributors/", views.distributor_list, name="distributor_list"),
    path("distributors/new/", views.distributor_create, name="distributor_create"),
    path(
        "distributors/<int:pk>/",
        views.distributor_detail,
        name="distributor_detail",
    ),
    path(
        "distributors/<int:pk>/edit/",
        views.distributor_edit,
        name="distributor_edit",
    ),
    path("orders/", views.purchase_order_list, name="purchase_order_list"),
    path("orders/new/", views.purchase_order_create, name="purchase_order_create"),
    path(
        "orders/<int:pk>/",
        views.purchase_order_detail,
        name="purchase_order_detail",
    ),
    path("bills/", views.purchase_bill_list, name="purchase_bill_list"),
    path("bills/new/", views.purchase_bill_create, name="purchase_bill_create"),
    path("bills/<int:pk>/", views.purchase_bill_detail, name="purchase_bill_detail"),
    path(
        "bills/<int:pk>/pdf/",
        views.purchase_bill_pdf,
        name="purchase_bill_pdf",
    ),
    path(
        "bills/<int:pk>/labels/",
        views.purchase_bill_labels,
        name="purchase_bill_labels",
    ),
    path("entry/", views.stock_entry, name="stock_entry"),
]

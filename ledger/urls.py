from django.urls import path

from . import views

app_name = "ledger"

urlpatterns = [
    path("", views.ledger_list, name="list"),
    path("customers/new/", views.customer_create, name="customer_create"),
    path("<int:pk>/customer/edit/", views.customer_edit, name="customer_edit"),
    path("<int:pk>/entries/new/", views.entry_create, name="entry_create"),
    path("<int:pk>/receive/", views.receive_payment, name="receive_payment"),
    path("<int:pk>/receipt/", views.payment_receipt, name="payment_receipt"),
    path("<int:pk>/", views.ledger_detail, name="detail"),
    path("<int:pk>/advance/", views.advance_edit, name="advance_edit"),
    path(
        "<int:pk>/entries/<int:entry_pk>/edit/",
        views.entry_edit,
        name="entry_edit",
    ),
    path(
        "<int:pk>/entries/<int:entry_pk>/delete/",
        views.entry_delete,
        name="entry_delete",
    ),
    path("<int:pk>/statement/", views.ledger_statement, name="statement"),
]

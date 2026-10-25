from django.urls import path

from . import views

app_name = "ledger"

urlpatterns = [
    path("", views.ledger_list, name="list"),
    path("customers/new/", views.customer_create, name="customer_create"),
    path("<int:pk>/", views.ledger_detail, name="detail"),
    path("<int:pk>/statement/", views.ledger_statement, name="statement"),
]

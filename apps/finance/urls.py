from django.urls import path

from . import views

app_name = "finance"

urlpatterns = [
    path("", views.fee_list, name="fees"),
    path("pay/", views.payment_create, name="pay"),
    path("payments/", views.payment_list, name="payments"),
    path("receipts/", views.receipt_list, name="receipts"),
    path("receipts/<int:pk>/", views.receipt_detail, name="receipt"),
    path("report/", views.finance_report, name="report"),
]

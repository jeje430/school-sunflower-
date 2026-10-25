from django.urls import path

from . import billing_views, payment_views, reminder_views

app_name = "finance"

urlpatterns = [
    path("", billing_views.invoices, name="fees"),
    path("types/", billing_views.fee_types, name="fee_types"),
    path("items/", billing_views.fee_items, name="fee_items"),
    path("plans/", billing_views.plans, name="plans"),
    path("optional/", billing_views.optional_fee, name="optional"),
    path("invoices/", billing_views.invoices, name="invoices"),
    path("invoices/<int:pk>/", billing_views.invoice_detail, name="invoice"),
    path("balances/", billing_views.balances, name="balances"),
    path("payments/", payment_views.payments_list, name="payments"),
    path("payments/new/", payment_views.payment_create, name="payment_create"),
    path("payments/preview/", payment_views.payment_preview, name="payment_preview"),
    path("payments/<int:pk>/", payment_views.payment_receipt, name="receipt"),
    path("payments/<int:pk>/cancel/", payment_views.payment_cancel, name="payment_cancel"),
    path("payments/<int:pk>/cheque/", payment_views.cheque_action, name="cheque_action"),
    path("families/<int:pk>/", payment_views.family_page, name="family"),
    path("reminders/", reminder_views.reminders_page, name="reminders"),
    path("reminders/queue/", reminder_views.reminder_queue, name="reminder_queue"),
    path("reminders/template/", reminder_views.reminder_template, name="reminder_template"),
]

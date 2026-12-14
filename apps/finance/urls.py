from django.urls import path

from . import billing_views, expense_views, payment_views, reminder_views, treasury_views

app_name = "finance"

urlpatterns = [
    path("", billing_views.invoices, name="fees"),
    path("management/", billing_views.financial_management, name="management"),
    path("types/", billing_views.fee_types, name="fee_types"),
    path("items/", billing_views.fee_items, name="fee_items"),
    path("settings/", billing_views.fee_settings, name="fee_settings"),
    path("plans/", billing_views.plans, name="plans"),
    path("optional/", billing_views.optional_fee, name="optional"),
    path("dues/", billing_views.invoices, name="invoices"),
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
    path("reminders/open/<int:pk>/", reminder_views.reminder_open, name="reminder_open"),
    path("reminders/template/", reminder_views.reminder_template, name="reminder_template"),
    path("expenses/", expense_views.expenses_page, name="expenses"),
    path("expenses/export.csv", expense_views.expenses_csv, name="expenses_csv"),
    path("expenses/export.pdf", expense_views.expenses_pdf, name="expenses_pdf"),
    path("expenses/categories/", expense_views.categories_page, name="expense_categories"),
    path("expenses/<int:pk>/approve/", expense_views.expense_approve, name="expense_approve"),
    path("expenses/<int:pk>/cancel/", expense_views.expense_cancel, name="expense_cancel"),
    path("expenses/<int:pk>/file/", expense_views.expense_file, name="expense_file"),
    path("treasury/", treasury_views.treasury_page, name="treasury"),
    path("treasury/transfer/", treasury_views.treasury_transfer, name="treasury_transfer"),
    path("treasury/opening/", treasury_views.treasury_opening, name="treasury_opening"),
    path("treasury/adjustment/", treasury_views.treasury_adjustment, name="treasury_adjustment"),
    path("treasury/close/", treasury_views.treasury_close, name="treasury_close"),
    path("treasury/reopen/", treasury_views.treasury_reopen, name="treasury_reopen"),
    path("treasury/export.csv", treasury_views.treasury_csv, name="treasury_csv"),
    path("treasury/export.pdf", treasury_views.treasury_pdf, name="treasury_pdf"),
]

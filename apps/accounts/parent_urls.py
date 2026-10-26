from django.urls import path

from . import parent_views

app_name = "parents"

urlpatterns = [
    path("login/", parent_views.ParentLoginView.as_view(), name="login"),
    path("", parent_views.parent_home, name="home"),
    path("fees/", parent_views.parent_fees, name="fees"),
    path("receipts/<int:pk>/", parent_views.parent_receipt, name="receipt"),
    path("reports/", parent_views.parent_reports, name="reports"),
    path("reports/<int:pk>/", parent_views.parent_report, name="report"),
    path("sheets/", parent_views.parent_sheets, name="sheets"),
    path("sheets/<int:pk>/", parent_views.parent_sheet, name="sheet"),
    path("sheets/<int:pk>/ack/", parent_views.parent_sheet_ack, name="sheet_ack"),
    path("sheets/<int:pk>/pdf/", parent_views.parent_sheet_pdf, name="sheet_pdf"),
    path("sheets/<int:pk>/png/", parent_views.parent_sheet_png, name="sheet_png"),
    path("password/", parent_views.parent_password, name="password_change"),
    path("attendance/", parent_views.parent_attendance, name="attendance"),
    path("attendance/<int:pk>/", parent_views.parent_attendance_student, name="attendance_student"),
    path("former/<int:pk>/", parent_views.parent_former, name="former"),
    path("refunds/<int:pk>/", parent_views.parent_refund_voucher, name="refund_voucher"),
    path("logout/", parent_views.parent_logout, name="logout"),
]

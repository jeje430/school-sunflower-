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
    path("password/", parent_views.parent_password, name="password_change"),
    path("attendance/", parent_views.parent_attendance, name="attendance"),
    path("attendance/<int:pk>/", parent_views.parent_attendance_student, name="attendance_student"),
    path("former/<int:pk>/", parent_views.parent_former, name="former"),
    path("refunds/<int:pk>/", parent_views.parent_refund_voucher, name="refund_voucher"),
    path("logout/", parent_views.parent_logout, name="logout"),
]

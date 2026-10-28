from django.urls import path

from . import official_views, profile_views, report_center, settings_views, views

app_name = "academics"

urlpatterns = [
    path("", views.monthly_report, name="report"),
    path("center/", report_center.home, name="reports_center"),
    path("students/", report_center.students_report, name="report_students"),
    path("collections/", report_center.collections_report, name="report_collections"),
    path("aging/", report_center.aging_report, name="report_aging"),
    path("payments/", report_center.payments_report, name="report_payments"),
    path("expenses/", report_center.expenses_report, name="report_expenses"),
    path("attendance/", report_center.attendance_report, name="report_attendance"),
    path("withdrawals/", report_center.withdrawals_report, name="report_withdrawals"),
    path("coverage/", report_center.coverage_report, name="report_coverage"),
    path("years/", views.school_years, name="years"),
    path("settings/", settings_views.school_settings, name="settings"),
    path("profile/", profile_views.school_profile, name="profile"),
    path("monthly/", official_views.monthly_sheet, name="monthly_sheet"),
]

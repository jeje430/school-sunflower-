from django.urls import path

from . import activity_views, attendance_views, guardian_views, staff_views, views

app_name = "accounts"

urlpatterns = [
    path("", views.SchoolLoginView.as_view(), name="login"),
    path("welcome/", views.welcome, name="welcome"),
    path("users/", staff_views.users_page, name="users"),
    path("users/reveal/", staff_views.user_reveal, name="user_reveal"),
    path("users/<int:pk>/toggle/", staff_views.staff_toggle, name="staff_toggle"),
    path("users/<int:pk>/reset/", staff_views.user_reset, name="user_reset"),
    path("users/<int:pk>/unlock/", staff_views.user_unlock, name="user_unlock"),
    path("guardians/", guardian_views.guardians_page, name="guardians"),
    path("guardians/reveal/", guardian_views.guardian_reveal, name="guardian_reveal"),
    path("guardians/<int:pk>/reset/", guardian_views.guardian_reset, name="guardian_reset"),
    path("guardians/<int:pk>/toggle/", guardian_views.guardian_toggle, name="guardian_toggle"),
    path("guardians/<int:pk>/edit/", guardian_views.guardian_edit, name="guardian_edit"),
    path("guardians/family/<int:family_id>/save/", guardian_views.family_guardian_save, name="family_guardian_save"),
    path("password/", staff_views.password_change, name="password_change"),
    path("attendance/", attendance_views.register, name="attendance"),
    path("attendance/absences/", attendance_views.absences, name="attendance_absences"),
    path("attendance/reports/", attendance_views.reports, name="attendance_reports"),
    path("attendance/settings/", attendance_views.settings_page, name="attendance_settings"),
    path("activity/<int:pk>/", activity_views.activity_user, name="activity_user"),
    path("activity/<int:pk>/end/", activity_views.end_session, name="end_session"),
    path("activity/<int:pk>/disable/", activity_views.activity_disable, name="activity_disable"),
    path("section/<slug:key>/", views.section, name="section"),
    path("logout/", views.logout_view, name="logout"),
]

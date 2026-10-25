from django.urls import path

from . import profile_views, settings_views, views

app_name = "academics"

urlpatterns = [
    path("", views.monthly_report, name="report"),
    path("years/", views.school_years, name="years"),
    path("settings/", settings_views.school_settings, name="settings"),
    path("profile/", profile_views.school_profile, name="profile"),
]

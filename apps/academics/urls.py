from django.urls import path

from . import settings_views, views

app_name = "academics"

urlpatterns = [
    path("", views.monthly_report, name="report"),
    path("years/", views.school_years, name="years"),
    path("settings/", settings_views.school_settings, name="settings"),
]

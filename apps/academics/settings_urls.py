from django.urls import path

from . import settings_center

app_name = "settings"

urlpatterns = [
    path("", settings_center.settings_center, name="home"),
]

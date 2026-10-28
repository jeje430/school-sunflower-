from django.urls import path

from . import official_views

app_name = "grades"

urlpatterns = [
    path("entry/", official_views.grade_entry, name="grade_entry"),
]

from django.urls import path

from . import official_views

app_name = "grades"

urlpatterns = [
    path("entry/", official_views.grade_entry, name="grade_entry"),
    path("entry/subjects.json", official_views.class_subjects_json, name="grade_entry_subjects_json"),
]

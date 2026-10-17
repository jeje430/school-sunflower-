from django.urls import path

from . import views

app_name = "students"

urlpatterns = [
    path("", views.student_list, name="list"),
    path("new/", views.student_create, name="create"),
    path("<int:pk>/edit/", views.student_update, name="update"),
    path("<int:pk>/delete/", views.student_delete, name="delete"),
]

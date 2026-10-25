from django.urls import path

from . import views

app_name = "students"

urlpatterns = [
    path("", views.student_list, name="list"),
    path("new/", views.student_create, name="create"),
    path("sibling-prices/", views.sibling_prices, name="sibling_prices"),
    path("<int:pk>/photo/", views.student_photo, name="photo"),
    path("<int:pk>/", views.student_detail, name="detail"),
    path("<int:pk>/edit/", views.student_update, name="update"),
    path("<int:pk>/archive/", views.student_archive, name="archive"),
    path("<int:pk>/restore/", views.student_restore, name="restore"),
    path("<int:pk>/delete/", views.student_delete, name="delete"),
]

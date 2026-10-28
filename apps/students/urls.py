from django.urls import path

from . import rollover_views, views

app_name = "students"

urlpatterns = [
    path("", views.student_list, name="list"),
    path("rollover/", rollover_views.year_rollover, name="year_rollover"),
    path("rollover/open/", rollover_views.year_rollover_open, name="year_rollover_open"),
    path("rollover/copy/", rollover_views.year_rollover_copy, name="year_rollover_copy"),
    path("rollover/sequence/", rollover_views.year_rollover_sequence, name="year_rollover_sequence"),
    path("rollover/run/", rollover_views.year_rollover_run, name="year_rollover_run"),
    path("<int:pk>/re-enroll/", views.student_reenroll, name="re_enroll"),
    path("<int:pk>/leave/", views.student_leave, name="leave"),
    path("<int:pk>/leave-letter/", views.student_leave_letter, name="leave_letter"),
    path("rollover/promote/", rollover_views.year_rollover_promote, name="year_rollover_promote"),
    path("rollover/preview/", rollover_views.year_rollover_preview, name="year_rollover_preview"),
    path("rollover/confirm/", rollover_views.year_rollover_confirm, name="year_rollover_confirm"),
    path("rollover/undo/", rollover_views.year_rollover_undo, name="year_rollover_undo"),
    path("rollover/invoices/", rollover_views.year_rollover_invoices, name="year_rollover_invoices"),
    path("rollover/correct/<int:pk>/", rollover_views.year_rollover_correct, name="year_rollover_correct"),
    path("new/", views.student_create, name="create"),
    path("sibling-prices/", views.sibling_prices, name="sibling_prices"),
    path("<int:pk>/photo/", views.student_photo, name="photo"),
    path("<int:pk>/", views.student_detail, name="detail"),
    path("<int:pk>/edit/", views.student_update, name="update"),
    path("<int:pk>/archive/", views.student_archive, name="archive"),
    path("<int:pk>/restore/", views.student_restore, name="restore"),
    path("<int:pk>/delete/", views.student_delete, name="delete"),
]

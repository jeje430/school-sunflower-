from django.urls import path

from . import grading_views

app_name = "grading"

urlpatterns = [
    path("", grading_views.home, name="grading_home"),
    path("programs/", grading_views.programs, name="grading_programs"),
    path("subjects/", grading_views.subjects, name="grading_subjects"),
    path("scales/", grading_views.scales, name="grading_scales"),
    path("structure/", grading_views.structure, name="grading_structure"),
    path("structure/save/", grading_views.structure_save, name="grading_structure_save"),
    path("structure/copy/", grading_views.structure_copy, name="grading_structure_copy"),
    path("evaluations/", grading_views.evaluations, name="grading_evaluations"),
    path("terms/", grading_views.terms, name="grading_terms"),
    path("terms/save/", grading_views.terms_save, name="grading_terms_save"),
    path("months/<int:pk>/close/", grading_views.month_close, name="grading_month_close"),
    path("months/<int:pk>/reopen/", grading_views.month_reopen, name="grading_month_reopen"),
    path("assignments/", grading_views.assignments, name="grading_assignments"),
    path("assignments/save/", grading_views.assignment_save, name="grading_assignment_save"),
    path("assignments/copy/", grading_views.assignment_copy, name="grading_assignment_copy"),
    path("assignments/<int:pk>/confirm/", grading_views.assignment_confirm, name="grading_assignment_confirm"),
    path("assignments/confirm-all/", grading_views.assignment_confirm_all, name="grading_assignment_confirm_all"),
    path("reassign/", grading_views.reassign, name="grading_reassign"),
    path("homeroom/", grading_views.homeroom, name="grading_homeroom"),
    path("mine/", grading_views.my_classes, name="grading_my_classes"),
    path("mine/sections/<int:pk>/", grading_views.my_section, name="grading_my_section"),
    path("mine/students/<int:pk>/", grading_views.my_student, name="grading_my_student"),
]

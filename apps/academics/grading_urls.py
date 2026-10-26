from django.urls import path

from . import grading_views, marks_views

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
    path("settings/", marks_views.mark_settings, name="grading_mark_settings"),
    path("entry/<int:month_id>/<int:section_id>/<int:program_id>/<int:subject_id>/", marks_views.entry, name="grading_entry"),
    path("entry/<int:month_id>/<int:section_id>/<int:program_id>/<int:subject_id>/choose/", marks_views.entry_choose, name="grading_entry_choose"),
    path("evaluation/<int:month_id>/<int:section_id>/", marks_views.evaluation, name="grading_evaluation_entry"),
    path("review/", marks_views.review, name="grading_review"),
    path("review/marks/<int:pk>/", marks_views.review_marks, name="grading_review_marks"),
    path("review/marks/<int:pk>/return/", marks_views.review_return, name="grading_review_return"),
    path("review/marks/<int:pk>/approve/", marks_views.review_approve, name="grading_review_approve"),
    path("review/marks/<int:pk>/unlock/", marks_views.review_unlock, name="grading_review_unlock"),
    path("review/marks/<int:pk>/edit/", marks_views.review_edit, name="grading_review_edit"),
    path("review/evaluations/<int:pk>/", marks_views.review_evaluation, name="grading_review_evaluation"),
    path("review/evaluations/<int:pk>/return/", marks_views.review_evaluation_return, name="grading_review_evaluation_return"),
    path("review/evaluations/<int:pk>/approve/", marks_views.review_evaluation_approve, name="grading_review_evaluation_approve"),
    path("review/evaluations/<int:pk>/unlock/", marks_views.review_evaluation_unlock, name="grading_review_evaluation_unlock"),
]

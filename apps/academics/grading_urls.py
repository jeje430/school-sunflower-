from django.urls import path

from . import grading_views, marks_views, sheet_views

app_name = "grading"

urlpatterns = [
    path("", grading_views.home, name="grading_home"),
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
    path("sheets/", sheet_views.sheets_home, name="grading_sheets"),
    path("sheets/template/", sheet_views.sheet_template, name="grading_sheet_template"),
    path("sheets/publish/<int:section_id>/<int:month_id>/", sheet_views.publish, name="grading_sheet_publish"),
    path("sheets/student/<int:pk>/", sheet_views.staff_sheet, name="grading_sheet_student"),
    path("sheets/student/<int:pk>/pdf/", sheet_views.staff_pdf, name="grading_sheet_pdf"),
    path("sheets/student/<int:pk>/reissue/", sheet_views.reissue_student, name="grading_sheet_reissue"),
    path("sheets/section/<int:section_id>/<int:month_id>/reissue/", sheet_views.reissue_section, name="grading_sheet_reissue_section"),
    path("sheets/batch/<int:section_id>/<int:year_id>/", sheet_views.batch_pdf, name="grading_sheet_batch"),
    path("sheets/blank/<int:year_id>/<int:class_id>/", sheet_views.blank_pdf, name="grading_sheet_blank"),
    path("sheets/pending/", sheet_views.pending, name="grading_sheet_pending"),
    path("sheets/notify/", sheet_views.notify, name="grading_sheet_notify"),
]

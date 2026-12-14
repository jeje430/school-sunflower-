"""شاشات إدخال الدرجات ومراجعتها. لا نشر لولي الأمر هنا."""

import re

from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render

from apps.academics.marks import (
    _mark_text,
    SETTING_SPECS,
    MarkConflict,
    MarkError,
    approve_set,
    can_enter_evaluation,
    cells_from_paste,
    class_subject_for,
    load_evaluation,
    load_mark_entry,
    missing_settings,
    month_roster,
    parse_paste,
    published_warning,
    return_set,
    review_rows,
    save_evaluations,
    save_mark_settings,
    save_marks,
    section_ready,
    subject_stats,
    submit_evaluations,
    submit_marks,
    unlock_set,
)
from apps.academics.models import (
    ClassSection,
    EvaluationSet,
    GradingMonth,
    MarkReminderTemplate,
    MarkSet,
    SchoolSetting,
)
from apps.accounts.models import User


_STUDENT_FIELD = re.compile(r"^(?:value|state|label)-(\d+)$")
_EVAL_FIELD = re.compile(r"^label-(\d+)-(\d+)$")


def _cells(request, roster):
    """يبني خلايا الشعبة، ويبقي أي طالب أُرسل من خارجها حتى يرفض الحفظ."""
    cells = {}
    for student in roster:
        cells[student.pk] = {
            "state": (request.POST.get(f"state-{student.pk}") or "").strip(),
            "value": (request.POST.get(f"value-{student.pk}") or "").strip(),
            "label": (request.POST.get(f"label-{student.pk}") or "").strip(),
        }
    for key in request.POST:
        match = _STUDENT_FIELD.match(key)
        if match is None:
            continue
        student_id = int(match.group(1))
        if student_id in cells:
            continue
        cells[student_id] = {
            "state": (request.POST.get(f"state-{student_id}") or "").strip(),
            "value": (request.POST.get(f"value-{student_id}") or "").strip(),
            "label": (request.POST.get(f"label-{student_id}") or "").strip(),
        }
    return cells


def _choice_cells(request, rows):
    cells = {}
    for row in rows:
        student = row["student"]
        picked = request.POST.get(f"choice-{student.pk}") or "current"
        source = row["current"] if picked == "current" else row["submitted"]
        cells[student.pk] = source
    return cells


def _entry_page(request, page, error="", conflict=None, preview=None, paste_ok=False, paste_text=""):
    mark_set = page["mark_set"]
    return render(
        request,
        "grading/entry.html",
        {
            "active": "classes",
            "page": page,
            "error": error,
            "conflict": conflict,
            "preview": preview,
            "paste_ok": paste_ok,
            "paste_text": paste_text,
            "locked": mark_set is not None and mark_set.status in (MarkSet.Status.SUBMITTED, MarkSet.Status.APPROVED),
            "entered": page["entered"],
            "missing": len(page["roster"]) - page["entered"],
        },
    )


def entry(request, month_id, section_id, program_id, subject_id):
    month = get_object_or_404(GradingMonth, pk=month_id)
    section = get_object_or_404(ClassSection, pk=section_id)
    page = load_mark_entry(request.user, month, section, program_id, subject_id)
    if page is None:
        raise Http404()
    if request.method != "POST":
        return _entry_page(request, page)
    action = request.POST.get("action") or "save"
    roster = page["roster"]
    subject_row = page["subject_row"]
    if action == "preview":
        preview, paste_ok = parse_paste(roster, request.POST.get("paste"), subject_row, page["settings"])
        return _entry_page(request, page, preview=preview, paste_ok=paste_ok, paste_text=request.POST.get("paste") or "")
    if action == "apply":
        _preview, paste_ok = parse_paste(roster, request.POST.get("paste"), subject_row, page["settings"])
        if not paste_ok:
            return _entry_page(request, page, error="اللصق فيه أخطاء. صححها ثم أعد المعاينة.", preview=_preview, paste_text=request.POST.get("paste") or "")
        cells = cells_from_paste(roster, request.POST.get("paste"), subject_row)
    elif action == "choose":
        cells = _choice_cells(request, [])
        return _entry_page(request, page, error="حدّث صفحة التعارض قبل الاختيار.")
    else:
        cells = _cells(request, roster)
    try:
       is_admin_override = request.user.has_role(User.Role.ADMIN) and (page.get("is_admin_override", False))
       override_reason = request.POST.get("override_reason") or "رصد استثنائي بواسطة إدارة المدرسة لغياب المعلمة"

       mark_set = save_marks(
            request.user,
            month,
            section,
            subject_row,
            request.POST.get("version"),
            cells,
            request,
            as_admin=is_admin_override,
            reason=override_reason if is_admin_override else "",
        )
       if action == "submit":
            submit_marks(request.user, mark_set, request.POST.get("missing_reason"), request)
    except MarkConflict as conflict:
        return _entry_page(request, page, conflict=conflict)
    except MarkError as exc:
        fresh = load_mark_entry(request.user, month, section, program_id, subject_id)
        return _entry_page(request, fresh or page, error=exc.message)
    return redirect(request.path)


def entry_choose(request, month_id, section_id, program_id, subject_id):
    """تطبيق اختيار التعارض. القيمتان تصلان مع رقم النسخة الحالية."""
    if request.method != "POST":
        return redirect("grading:grading_entry", month_id=month_id, section_id=section_id, program_id=program_id, subject_id=subject_id)
    month = get_object_or_404(GradingMonth, pk=month_id)
    section = get_object_or_404(ClassSection, pk=section_id)
    page = load_mark_entry(request.user, month, section, program_id, subject_id)
    if page is None:
        raise Http404()
    cells = {}
    for student in page["roster"]:
        picked = request.POST.get(f"choice-{student.pk}") or "current"
        prefix = "current" if picked == "current" else "submitted"
        cells[student.pk] = {
            "state": (request.POST.get(f"{prefix}-state-{student.pk}") or "").strip(),
            "value": (request.POST.get(f"{prefix}-value-{student.pk}") or "").strip(),
            "label": (request.POST.get(f"{prefix}-label-{student.pk}") or "").strip(),
        }
    try:
        save_marks(request.user, month, section, page["subject_row"], request.POST.get("version"), cells, request)
    except MarkConflict as conflict:
        return _entry_page(request, page, conflict=conflict)
    except MarkError as exc:
        return _entry_page(request, page, error=exc.message)
    return redirect("grading:grading_entry", month_id=month_id, section_id=section_id, program_id=program_id, subject_id=subject_id)


def evaluation(request, month_id, section_id):
    month = get_object_or_404(GradingMonth, pk=month_id)
    section = get_object_or_404(ClassSection, pk=section_id)
    page = load_evaluation(request.user, month, section)
    if page is None:
        raise Http404()
    error = ""
    if request.method == "POST":
        cells = {}
        roster_ids = {student.pk for student in page["roster"]}
        item_ids = {item.pk for item in page["items"]}
        for student in page["roster"]:
            for item in page["items"]:
                cells[(student.pk, item.pk)] = (request.POST.get(f"label-{student.pk}-{item.pk}") or "").strip()
        for key in request.POST:
            match = _EVAL_FIELD.match(key)
            if match is None:
                continue
            student_id = int(match.group(1))
            item_id = int(match.group(2))
            if student_id not in roster_ids or item_id not in item_ids:
                cells[(student_id, item_id)] = (request.POST.get(key) or "").strip()
        try:
            evaluation_set = save_evaluations(request.user, month, section, request.POST.get("version"), cells, request)
            if request.POST.get("action") == "submit":
                submit_evaluations(request.user, evaluation_set, request.POST.get("missing_reason"), request)
        except MarkConflict:
            error = "حفظ آخر سبقك. حدّث الصفحة ثم أعد الإدخال."
        except MarkError as exc:
            error = exc.message
        else:
            return redirect(request.path)
        page = load_evaluation(request.user, month, section) or page
    evaluation_set = page["evaluation_set"]
    return render(
        request,
        "grading/evaluation_entry.html",
        {
            "active": "classes",
            "page": page,
            "error": error,
            "locked": evaluation_set is not None and evaluation_set.status in (EvaluationSet.Status.SUBMITTED, EvaluationSet.Status.APPROVED),
        },
    )


def review(request):
    month = None
    if str(request.GET.get("month") or "").isdigit():
        month = GradingMonth.objects.filter(pk=int(request.GET["month"])).first()
    if month is None:
        month = GradingMonth.objects.filter(status=GradingMonth.Status.OPEN).order_by("start_date", "id").first()
    rows = [] if month is None else review_rows(month)
    return render(
        request,
        "grading/review.html",
        {
            "active": "grading",
            "months": GradingMonth.objects.order_by("start_date", "id"),
            "month": month,
            "rows": rows,
        },
    )


def review_marks(request, pk):
    mark_set = get_object_or_404(MarkSet.objects.select_related("section", "section__school_class", "class_subject", "class_subject__subject", "class_subject__program", "month"), pk=pk)
    roster = month_roster(mark_set.section, mark_set.month)
    from apps.academics.models import Mark

    marks = {row.student_id: row for row in Mark.objects.filter(month=mark_set.month, class_subject=mark_set.class_subject, student__in=roster).select_related("rating_label")}
    lines = [{"student": student, "text": _mark_text(marks.get(student.pk))} for student in roster]
    return render(
        request,
        "grading/review_set.html",
        {
            "active": "grading",
            "mark_set": mark_set,
            "roster": roster,
            "lines": lines,
            "stats": subject_stats(mark_set.class_subject, mark_set.month, mark_set.section),
            "ready": section_ready(mark_set.section, mark_set.month),
            "warning": published_warning(mark_set.section, mark_set.month),
            "error": request.GET.get("error", ""),
            "can_edit": request.user.role == User.Role.ADMIN,
        },
    )


def _go(mark_set, error=""):
    target = f"/grading/review/marks/{mark_set.pk}/"
    if error:
        target += f"?error={error}"
    return redirect(target)


def review_return(request, pk):
    mark_set = get_object_or_404(MarkSet, pk=pk)
    if request.method != "POST":
        return _go(mark_set)
    try:
        return_set(request.user, mark_set, request.POST.get("note"), request)
    except MarkError as exc:
        return _go(mark_set, exc.message)
    return _go(mark_set)


def review_approve(request, pk):
    mark_set = get_object_or_404(MarkSet, pk=pk)
    if request.method != "POST":
        return _go(mark_set)
    try:
        approve_set(request.user, mark_set, request)
    except MarkError as exc:
        return _go(mark_set, exc.message)
    return _go(mark_set)


def review_unlock(request, pk):
    mark_set = get_object_or_404(MarkSet, pk=pk)
    if request.method != "POST":
        return _go(mark_set)
    try:
        unlock_set(request.user, mark_set, request.POST.get("reason"), request)
    except MarkError as exc:
        return _go(mark_set, exc.message)
    return _go(mark_set)


def review_edit(request, pk):
    mark_set = get_object_or_404(MarkSet.objects.select_related("section", "class_subject", "month"), pk=pk)
    if request.method != "POST":
        return _go(mark_set)
    roster = month_roster(mark_set.section, mark_set.month)
    try:
        save_marks(
            request.user,
            mark_set.month,
            mark_set.section,
            mark_set.class_subject,
            request.POST.get("version"),
            _cells(request, roster),
            request,
            as_admin=True,
            reason=request.POST.get("reason"),
        )
    except MarkConflict:
        return _go(mark_set, "حفظ آخر سبقك. حدّث الصفحة ثم أعد التعديل.")
    except MarkError as exc:
        return _go(mark_set, exc.message)
    return _go(mark_set)


def review_evaluation(request, pk):
    evaluation_set = get_object_or_404(EvaluationSet.objects.select_related("section", "section__school_class", "month"), pk=pk)
    page = {
        "month": evaluation_set.month,
        "section": evaluation_set.section,
    }
    from apps.academics.marks import absence_counts, editable_items

    roster = month_roster(evaluation_set.section, evaluation_set.month)
    items = editable_items(evaluation_set.section, evaluation_set.month)
    from apps.academics.models import EvaluationMark

    grid = {
        (row.student_id, row.item_id): row
        for row in EvaluationMark.objects.filter(month=evaluation_set.month, item__in=items, student__in=roster).select_related("rating_label")
    }
    absences = absence_counts(roster, evaluation_set.month)
    lines = []
    for student in roster:
        cells = []
        for item in items:
            mark = grid.get((student.pk, item.pk))
            cells.append("" if mark is None or mark.rating_label_id is None else mark.rating_label.text)
        lines.append({"student": student, "absence": absences.get(student.pk, 0), "cells": cells})
    return render(
        request,
        "grading/review_evaluation.html",
        {
            "active": "grading",
            "evaluation_set": evaluation_set,
            "roster": roster,
            "items": items,
            "lines": lines,
            "ready": section_ready(evaluation_set.section, evaluation_set.month),
            "warning": published_warning(evaluation_set.section, evaluation_set.month),
            "error": request.GET.get("error", ""),
            "page": page,
        },
    )


def _ego(evaluation_set, error=""):
    target = f"/grading/review/evaluations/{evaluation_set.pk}/"
    if error:
        target += f"?error={error}"
    return redirect(target)


def review_evaluation_return(request, pk):
    evaluation_set = get_object_or_404(EvaluationSet, pk=pk)
    if request.method != "POST":
        return _ego(evaluation_set)
    try:
        return_set(request.user, evaluation_set, request.POST.get("note"), request)
    except MarkError as exc:
        return _ego(evaluation_set, exc.message)
    return _ego(evaluation_set)


def review_evaluation_approve(request, pk):
    evaluation_set = get_object_or_404(EvaluationSet, pk=pk)
    if request.method != "POST":
        return _ego(evaluation_set)
    try:
        approve_set(request.user, evaluation_set, request)
    except MarkError as exc:
        return _ego(evaluation_set, exc.message)
    return _ego(evaluation_set)


def review_evaluation_unlock(request, pk):
    evaluation_set = get_object_or_404(EvaluationSet, pk=pk)
    if request.method != "POST":
        return _ego(evaluation_set)
    try:
        unlock_set(request.user, evaluation_set, request.POST.get("reason"), request)
    except MarkError as exc:
        return _ego(evaluation_set, exc.message)
    return _ego(evaluation_set)


def mark_settings(request):
    error = ""
    if request.method == "POST":
        try:
            save_mark_settings(request.user, request.POST, request)
        except MarkError as exc:
            error = exc.message
        else:
            return redirect("grading:grading_mark_settings")
    values = {row.key: row.value for row in SchoolSetting.objects.filter(key__in=[key for key, _label in SETTING_SPECS])}
    template = MarkReminderTemplate.objects.order_by("id").first()
    fields = [{"key": key, "label": label, "value": values.get(key, "")} for key, label in SETTING_SPECS]
    return render(
        request,
        "grading/mark_settings.html",
        {
            "active": "grading",
            "fields": fields,
            "template": "" if template is None else template.body,
            "missing": missing_settings(),
            "error": error,
            "can_enter": request.user.role == User.Role.ADMIN,
        },
    )

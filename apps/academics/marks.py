"""إدخال الدرجات والتقويم. المجاميع تمر من student_month_summary، والحد من program_total_max."""

from collections import defaultdict
from decimal import ROUND_CEILING, ROUND_DOWN, ROUND_FLOOR, ROUND_HALF_DOWN, ROUND_HALF_EVEN, ROUND_HALF_UP, ROUND_UP
from decimal import Decimal, InvalidOperation
from urllib.parse import quote

from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.academics.audit import write_audit
from apps.academics.models import (
    ClassSubject,
    EvaluationItem,
    EvaluationMark,
    EvaluationSet,
    GradingMonth,
    HomeroomTeacher,
    IssuedReport,
    Mark,
    MarkReminderTemplate,
    MarkSet,
    SchoolSetting,
    Subject,
    TeacherAssignment,
)
from apps.accounts.models import User
from apps.students.models import Enrollment
from apps.students.phones import normalize_phone

STEP_KEY = "grading_mark_step"
ABSENT_KEY = "grading_absent_counts_as_zero"
LATE_KEY = "grading_late_window_days"
MISSING_KEY = "grading_allow_missing_marks"
PLACES_KEY = "grading_decimal_places"
ROUND_KEY = "grading_rounding_mode"
SETTING_SPECS = (
    (STEP_KEY, "خطوة الدرجة"),
    (ABSENT_KEY, "الغائب يُحسب صفرًا"),
    (LATE_KEY, "أيام التنبيه قبل نهاية الشهر"),
    (MISSING_KEY, "السماح بتسليم ناقص"),
    (PLACES_KEY, "خانات عرض المجموع"),
    (ROUND_KEY, "طريقة التقريب"),
)
ROUNDING = {
    "half_up": ROUND_HALF_UP,
    "half_even": ROUND_HALF_EVEN,
    "half_down": ROUND_HALF_DOWN,
    "down": ROUND_DOWN,
    "up": ROUND_UP,
    "floor": ROUND_FLOOR,
    "ceiling": ROUND_CEILING,
}
RAW = Decimal("0.001")
LOCKED = {MarkSet.Status.SUBMITTED, MarkSet.Status.APPROVED}
ABSENCE = "absence"


class MarkError(Exception):
    def __init__(self, message):
        super().__init__(message)
        self.message = message


class MarkConflict(Exception):
    def __init__(self, version, rows):
        super().__init__("conflict")
        self.version = version
        self.rows = rows


def _raw_map():
    keys = [key for key, _label in SETTING_SPECS]
    found = {row.key: (row.value or "").strip() for row in SchoolSetting.objects.filter(key__in=keys)}
    return found


def _decimal(raw):
    try:
        return Decimal(str(raw).strip().replace(",", "."))
    except (InvalidOperation, AttributeError):
        return None


def mark_step(values=None):
    raw = (values if values is not None else _raw_map()).get(STEP_KEY, "")
    step = _decimal(raw)
    if step is None or step <= 0:
        return None
    return step


def absent_counts_as_zero(values=None):
    raw = (values if values is not None else _raw_map()).get(ABSENT_KEY, "")
    if raw == "1":
        return True
    if raw == "0":
        return False
    return None


def late_window_days(values=None):
    raw = (values if values is not None else _raw_map()).get(LATE_KEY, "")
    if not raw.isdigit() or int(raw) <= 0:
        return None
    return int(raw)


def allow_missing(values=None):
    raw = (values if values is not None else _raw_map()).get(MISSING_KEY, "")
    if raw == "1":
        return True
    if raw == "0":
        return False
    return None


def decimal_places(values=None):
    raw = (values if values is not None else _raw_map()).get(PLACES_KEY, "")
    if not raw.isdigit():
        return None
    places = int(raw)
    if places > 6:
        return None
    return places


def rounding_mode(values=None):
    raw = (values if values is not None else _raw_map()).get(ROUND_KEY, "")
    return ROUNDING.get(raw)


def missing_settings():
    values = _raw_map()
    missing = [label for key, label in SETTING_SPECS if _setting_ok(key, values) is None]
    if not MarkReminderTemplate.objects.exists():
        missing.append("قالب تذكير الدرجات")
    return missing


def _setting_ok(key, values):
    if key == STEP_KEY:
        return mark_step(values)
    if key == ABSENT_KEY:
        return absent_counts_as_zero(values)
    if key == LATE_KEY:
        return late_window_days(values)
    if key == MISSING_KEY:
        return allow_missing(values)
    if key == PLACES_KEY:
        return decimal_places(values)
    if key == ROUND_KEY:
        return rounding_mode(values)
    return None


def round_for_display(value, values=None):
    """تقريب العرض فقط. القيمة المخزونة تبقى خام."""
    if value is None:
        return None
    loaded = values if values is not None else _raw_map()
    places = decimal_places(loaded)
    mode = rounding_mode(loaded)
    if places is None or mode is None:
        return None
    quantum = Decimal(1).scaleb(-places)
    return Decimal(value).quantize(quantum, rounding=mode)


def enrollment_start(enrollment):
    if enrollment.started_on:
        return enrollment.started_on
    return timezone.localdate(enrollment.created_at)


def covers_month(enrollment, month):
    if enrollment.status == Enrollment.Status.REVERTED:
        return False
    if enrollment_start(enrollment) > month.end_date:
        return False
    if enrollment.ended_on and enrollment.ended_on < month.start_date:
        return False
    return True


def month_roster(section, month):
    rows = (
        Enrollment.objects.filter(section=section)
        .exclude(status=Enrollment.Status.REVERTED)
        .select_related("student")
    )
    students = []
    seen = set()
    for row in rows:
        if not covers_month(row, month):
            continue
        if row.student_id in seen:
            continue
        seen.add(row.student_id)
        students.append(row.student)
    students.sort(key=lambda student: (student.given_name, student.pk))
    return students


def _assignment(user, section, program_id, subject_id):
    return (
        TeacherAssignment.objects.filter(
            teacher=user,
            section=section,
            program_id=program_id,
            subject_id=subject_id,
            status=TeacherAssignment.Status.ACTIVE,
        )
        .select_related("subject", "program", "section", "school_class")
        .first()
    )


def other_teachers(section, program_id, subject_id, user):
    return TeacherAssignment.objects.filter(
        section=section,
        program_id=program_id,
        subject_id=subject_id,
        status=TeacherAssignment.Status.ACTIVE,
    ).exclude(teacher=user).select_related("teacher")


def class_subject_for(section, program_id, subject_id):
    if section.school_class_id is None:
        return None
    return ClassSubject.objects.filter(
        academic_year_id=section.year_id,
        school_class_id=section.school_class_id,
        program_id=program_id,
        subject_id=subject_id,
    ).select_related("subject", "program", "rating_scale").first()


def load_mark_entry(user, month, section, program_id, subject_id):
    is_admin = user.has_role(User.Role.ADMIN)
    # السماح للمعلم أو المدير بالدخول لرصد الدرجات
    if not (user.has_role(User.Role.TEACHER) or is_admin):
        return None
    if month.status != GradingMonth.Status.OPEN or month.academic_year_id != section.year_id:
        return None

    assignment = _assignment(user, section, program_id, subject_id)
    subject_row = class_subject_for(section, program_id, subject_id)
    if subject_row is None:
        return None

    # إذا لم يكن مخصصاً كمعلم للمادة، يُسمح فقط للمدير كـ (رصد طارئ/بديل)
    if assignment is None and not is_admin:
        return None

    roster = month_roster(section, month)
    marks = {
        row.student_id: row
        for row in Mark.objects.filter(month=month, class_subject=subject_row, student__in=roster).select_related("rating_label")
    }
    mark_set = MarkSet.objects.filter(section=section, class_subject=subject_row, month=month).first()
    labels = list(subject_row.rating_scale.labels.order_by("position", "id")) if subject_row.rating_scale_id else []
    lines = []
    for student in roster:
        mark = marks.get(student.pk)
        lines.append(
            {
                "student": student,
                "value": "" if mark is None or mark.value is None else format(mark.value, "f"),
                "state": "" if mark is None else mark.state,
                "label_id": None if mark is None else mark.rating_label_id,
            }
        )
    return {
        "month": month,
        "section": section,
        "subject_row": subject_row,
        "roster": roster,
        "marks": marks,
        "mark_set": mark_set,
        "version": 0 if mark_set is None else mark_set.version,
        "others": list(other_teachers(section, program_id, subject_id, user)),
        "labels": labels,
        "lines": lines,
        "entered": len(marks),
        "settings": _raw_map(),
        "is_admin_override": is_admin and (assignment is None),
    }


def _locked(mark_set, user, as_admin):
    if mark_set is None:
        return False
    if as_admin and user.role == User.Role.ADMIN:
        return False
    return mark_set.status in LOCKED


def _posted_from_mark(mark):
    if mark is None:
        return {"state": "", "value": "", "label": ""}
    if mark.state in (Mark.State.ABSENT, Mark.State.EXEMPT):
        return {"state": mark.state, "value": "", "label": ""}
    if mark.rating_label_id:
        return {"state": "", "value": "", "label": str(mark.rating_label_id)}
    return {"state": "", "value": "" if mark.value is None else format(mark.value, "f"), "label": ""}


def _cells_conflict(roster, marks, cells):
    rows = []
    for student in roster:
        current = marks.get(student.pk)
        posted = cells.get(student.pk, {"state": "", "value": "", "label": ""})
        rows.append(
            {
                "student": student,
                "current_text": _mark_text(current),
                "submitted_text": _posted_text(posted),
                "current": _posted_from_mark(current),
                "submitted": posted,
            }
        )
    return rows


def _mark_text(mark):
    if mark is None:
        return ""
    if mark.state == Mark.State.ABSENT:
        return "غائب"
    if mark.state == Mark.State.EXEMPT:
        return "معفى"
    if mark.rating_label_id:
        return mark.rating_label.text
    if mark.value is None:
        return ""
    return format(mark.value, "f")


def _posted_text(posted):
    state = posted.get("state") or ""
    if state == Mark.State.ABSENT:
        return "غائب"
    if state == Mark.State.EXEMPT:
        return "معفى"
    return (posted.get("value") or posted.get("label") or "").strip()


def _parse_numeric(raw, step, final_grade):
    text = (raw or "").strip()
    if not text:
        return None, ""
    amount = _decimal(text)
    if amount is None:
        return None, "الدرجة رقم غير مفهوم."
    if amount < 0:
        return None, "الدرجة لا تكون أقل من صفر."
    if final_grade is not None and amount > final_grade:
        return None, "الدرجة أكبر من الدرجة النهائية."
    if step is None:
        return None, "خطوة الدرجات غير محفوظة في إعدادات الدرجات."
    remainder = amount % step
    if remainder != 0:
        return None, "الدرجة لا تطابق خطوة الدرجات."
    return amount.quantize(RAW), ""


def _apply_numeric(student, subject_row, month, posted, step, user, request):
    state = posted.get("state") or ""
    if state not in (Mark.State.ABSENT, Mark.State.EXEMPT) and (posted.get("value") or "").strip() and subject_row.final_grade is None:
        raise MarkError(f"{student.full_name}: الدرجة النهائية لهذه المادة غير محفوظة.")
    existing = Mark.objects.filter(student=student, class_subject=subject_row, month=month).first()
    old = None if existing is None else {"state": existing.state, "value": None if existing.value is None else str(existing.value)}
    if state in (Mark.State.ABSENT, Mark.State.EXEMPT):
        mark, _created = Mark.objects.update_or_create(
            student=student,
            class_subject=subject_row,
            month=month,
            defaults={"state": state, "value": None, "rating_label": None},
        )
        write_audit(user, "save_mark", "marks", mark.pk, old_value=old, new_value={"state": state, "value": None}, request=request)
        return
    amount, problem = _parse_numeric(posted.get("value"), step, subject_row.final_grade)
    if problem:
        raise MarkError(f"{student.full_name}: {problem}")
    if amount is None:
        if existing is not None:
            write_audit(user, "save_mark", "marks", existing.pk, old_value=old, new_value=None, request=request)
            existing.delete()
        return
    mark, _created = Mark.objects.update_or_create(
        student=student,
        class_subject=subject_row,
        month=month,
        defaults={"state": Mark.State.ENTERED, "value": amount, "rating_label": None},
    )
    write_audit(
        user,
        "save_mark",
        "marks",
        mark.pk,
        old_value=old,
        new_value={"state": mark.state, "value": str(mark.value)},
        request=request,
    )


def _apply_rating(student, subject_row, month, posted, user, request):
    state = posted.get("state") or ""
    existing = Mark.objects.filter(student=student, class_subject=subject_row, month=month).select_related("rating_label").first()
    old = None if existing is None else {"state": existing.state, "label": _mark_text(existing)}
    if state in (Mark.State.ABSENT, Mark.State.EXEMPT):
        mark, _created = Mark.objects.update_or_create(
            student=student,
            class_subject=subject_row,
            month=month,
            defaults={"state": state, "value": None, "rating_label": None},
        )
        write_audit(user, "save_mark", "marks", mark.pk, old_value=old, new_value={"state": state}, request=request)
        return
    label_id = (posted.get("label") or "").strip()
    if not label_id:
        if existing is not None:
            write_audit(user, "save_mark", "marks", existing.pk, old_value=old, new_value=None, request=request)
            existing.delete()
        return
    label = subject_row.rating_scale.labels.filter(pk=label_id).first() if subject_row.rating_scale_id else None
    if label is None:
        raise MarkError(f"{student.full_name}: التقدير ليس في سلم هذه المادة.")
    mark, _created = Mark.objects.update_or_create(
        student=student,
        class_subject=subject_row,
        month=month,
        defaults={"state": Mark.State.ENTERED, "value": None, "rating_label": label},
    )
    write_audit(user, "save_mark", "marks", mark.pk, old_value=old, new_value={"state": mark.state, "label": label.text}, request=request)


def _take_set(model, lookups, posted_version):
    try:
        posted = int(posted_version)
    except (TypeError, ValueError):
        posted = -1
    row = model.objects.select_for_update().filter(**lookups).first()
    if row is None:
        if posted not in (0,):
            current = model.objects.filter(**lookups).first()
            raise MarkConflict(0 if current is None else current.version, [])
        try:
            row = model.objects.create(**lookups, version=0, status=model.Status.DRAFT)
        except IntegrityError:
            row = model.objects.select_for_update().get(**lookups)
            raise MarkConflict(row.version, []) from None
    if row.version != posted:
        raise MarkConflict(row.version, [])
    return row


@transaction.atomic
def save_marks(user, month, section, subject_row, posted_version, cells, request, as_admin=False, reason=""):
    if month.status != GradingMonth.Status.OPEN:
        raise MarkError("الشهر مغلق.")
    if as_admin:
        if user.role != User.Role.ADMIN:
            raise MarkError("تعديل الدرجات للمدير.")
        if not (reason or "").strip():
            raise MarkError("تعديل المدير يحتاج سببًا.")
    roster = month_roster(section, month)
    roster_ids = {student.pk for student in roster}
    if any(int(key) not in roster_ids for key in cells):
        raise MarkError("طالب خارج هذه الشعبة في هذا الشهر.")
    lookups = {"section": section, "class_subject": subject_row, "month": month}
    try:
        mark_set = _take_set(MarkSet, lookups, posted_version)
    except MarkConflict as conflict:
        marks = {row.student_id: row for row in Mark.objects.filter(month=month, class_subject=subject_row, student__in=roster)}
        conflict.rows = _cells_conflict(roster, marks, cells)
        raise
    if _locked(mark_set, user, as_admin):
        raise MarkError("هذه المجموعة مقفلة. تنتظر المراجعة أو الاعتماد.")
    step = mark_step()
    numeric = subject_row.subject.grading_type == Subject.GradingType.NUMERIC
    if numeric and step is None and any((cells[key].get("value") or "").strip() and not cells[key].get("state") for key in cells):
        raise MarkError("خطوة الدرجات غير محفوظة في إعدادات الدرجات.")
    by_id = {student.pk: student for student in roster}
    for key, posted in cells.items():
        student = by_id[int(key)]
        if numeric:
            _apply_numeric(student, subject_row, month, posted, step, user, request)
        else:
            _apply_rating(student, subject_row, month, posted, user, request)
    mark_set.version += 1
    mark_set.save()
    if as_admin:
        write_audit(
            user,
            "edit_marks",
            "mark_sets",
            mark_set.pk,
            old_value={"version": mark_set.version - 1},
            new_value={"version": mark_set.version, "reason": (reason or "").strip()},
            request=request,
        )
    return mark_set


def missing_students(roster, done_ids):
    return [student for student in roster if student.pk not in done_ids]


def _done_mark_ids(subject_row, month, roster):
    return set(
        Mark.objects.filter(month=month, class_subject=subject_row, student__in=roster).values_list("student_id", flat=True)
    )


@transaction.atomic
def submit_marks(user, mark_set, missing_reason, request):
    mark_set = MarkSet.objects.select_for_update().get(pk=mark_set.pk)
    if mark_set.status not in (MarkSet.Status.DRAFT, MarkSet.Status.RETURNED):
        raise MarkError("التسليم من المسودة أو بعد الإرجاع.")
    month = mark_set.month
    section = mark_set.section
    subject_row = mark_set.class_subject
    roster = month_roster(section, month)
    missing = missing_students(roster, _done_mark_ids(subject_row, month, roster))
    allowed = allow_missing()
    if missing and allowed is None:
        raise MarkError("إعداد السماح بالنقص غير محفوظ.")
    if missing and not allowed:
        names = "، ".join(student.full_name for student in missing)
        raise MarkError(f"التسليم يحتاج كل الطلاب. الناقص: {names}")
    if missing and allowed and not (missing_reason or "").strip():
        names = "، ".join(student.full_name for student in missing)
        raise MarkError(f"التسليم الناقص يحتاج سببًا. الناقص: {names}")
    old = mark_set.status
    mark_set.status = MarkSet.Status.SUBMITTED
    mark_set.missing_reason = (missing_reason or "").strip()
    mark_set.version += 1
    mark_set.save()
    write_audit(
        user,
        "submit_marks",
        "mark_sets",
        mark_set.pk,
        old_value={"status": old},
        new_value={"status": mark_set.status, "reason": mark_set.missing_reason},
        request=request,
    )
    return mark_set


def parse_paste(roster, text, subject_row, values=None):
    loaded = values if values is not None else _raw_map()
    lines = (text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    preview = []
    problems = 0
    if len(lines) != len(roster):
        problems += 1
        preview.append({"name": "", "value": "", "problem": f"عدد الأسطر {len(lines)} وعدد الطلاب {len(roster)}."})
    step = mark_step(loaded)
    labels = {}
    if subject_row.rating_scale_id:
        labels = {row.text: row for row in subject_row.rating_scale.labels.all()}
    numeric = subject_row.subject.grading_type == Subject.GradingType.NUMERIC
    pairs = list(zip(roster, lines)) if len(lines) == len(roster) else []
    for student, raw in pairs:
        problem = ""
        token = raw.strip()
        if token in ("غائب", "معفى", ""):
            problem = ""
        elif numeric:
            _amount, problem = _parse_numeric(token, step, subject_row.final_grade)
        elif token not in labels:
            problem = "التقدير ليس في سلم هذه المادة."
        if problem:
            problems += 1
        preview.append({"name": student.full_name, "value": token, "problem": problem})
    return preview, problems == 0


def cells_from_paste(roster, text, subject_row):
    lines = (text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    labels = {}
    if subject_row.rating_scale_id:
        labels = {row.text: str(row.pk) for row in subject_row.rating_scale.labels.all()}
    cells = {}
    for student, raw in zip(roster, lines):
        token = raw.strip()
        if token == "غائب":
            cells[student.pk] = {"state": Mark.State.ABSENT, "value": "", "label": ""}
        elif token == "معفى":
            cells[student.pk] = {"state": Mark.State.EXEMPT, "value": "", "label": ""}
        elif subject_row.subject.grading_type == Subject.GradingType.RATING:
            cells[student.pk] = {"state": "", "value": "", "label": labels.get(token, "")}
        else:
            cells[student.pk] = {"state": "", "value": token, "label": ""}
    return cells


def editable_items(section, month):
    if section.school_class_id is None:
        return []
    return list(
        EvaluationItem.objects.filter(academic_year_id=section.year_id, school_class_id=section.school_class_id)
        .exclude(source=ABSENCE)
        .select_related("rating_scale")
        .prefetch_related("rating_scale__labels")
        .order_by("position", "id")
    )


def can_enter_evaluation(user, section):
    home = HomeroomTeacher.objects.filter(section=section).select_related("teacher").first()
    if home is not None:
        return user.has_role(User.Role.TEACHER) and user.pk == home.teacher_id
    return user.has_role(User.Role.ADMIN, User.Role.EXAMS)


def absence_counts(students, month):
    from apps.students.attendance import attendance_summary

    period = (month.start_date, month.end_date)
    return {student.pk: attendance_summary(student, period)["absent"] for student in students}


def load_evaluation(user, month, section):
    if month.status != GradingMonth.Status.OPEN or month.academic_year_id != section.year_id:
        return None
    if not can_enter_evaluation(user, section):
        return None
    roster = month_roster(section, month)
    items = editable_items(section, month)
    marks = EvaluationMark.objects.filter(month=month, item__in=items, student__in=roster).select_related("rating_label")
    grid = {(row.student_id, row.item_id): row for row in marks}
    evaluation_set = EvaluationSet.objects.filter(section=section, month=month).first()
    absences = absence_counts(roster, month)
    lines = []
    for student in roster:
        cells = []
        for item in items:
            mark = grid.get((student.pk, item.pk))
            cells.append({"item": item, "label_id": None if mark is None else mark.rating_label_id})
        lines.append({"student": student, "absence": absences.get(student.pk, 0), "cells": cells})
    return {
        "month": month,
        "section": section,
        "roster": roster,
        "items": items,
        "grid": grid,
        "lines": lines,
        "evaluation_set": evaluation_set,
        "version": 0 if evaluation_set is None else evaluation_set.version,
    }


@transaction.atomic
def save_evaluations(user, month, section, posted_version, cells, request):
    if not can_enter_evaluation(user, section):
        raise MarkError("بنود التقويم لمعلم الفصل.")
    if month.status != GradingMonth.Status.OPEN:
        raise MarkError("الشهر مغلق.")
    roster = month_roster(section, month)
    roster_ids = {student.pk for student in roster}
    items = {item.pk: item for item in editable_items(section, month)}
    for student_id, item_id in cells:
        if student_id not in roster_ids or item_id not in items:
            raise MarkError("بند أو طالب خارج هذه الشعبة.")
    try:
        evaluation_set = _take_set(EvaluationSet, {"section": section, "month": month}, posted_version)
    except MarkConflict as conflict:
        conflict.rows = []
        raise
    if evaluation_set.status in LOCKED:
        raise MarkError("تقويم هذه الشعبة مقفل.")
    by_id = {student.pk: student for student in roster}
    for (student_id, item_id), label_id in cells.items():
        item = items[item_id]
        existing = EvaluationMark.objects.filter(student_id=student_id, item=item, month=month).select_related("rating_label").first()
        old = None if existing is None else {"label": "" if existing.rating_label_id is None else existing.rating_label.text}
        if not label_id:
            if existing is not None:
                write_audit(user, "save_evaluation", "evaluation_marks", existing.pk, old_value=old, new_value=None, request=request)
                existing.delete()
            continue
        label = item.rating_scale.labels.filter(pk=label_id).first() if item.rating_scale_id else None
        if label is None:
            raise MarkError(f"{by_id[student_id].full_name}: التقدير ليس في سلم البند.")
        mark, _created = EvaluationMark.objects.update_or_create(
            student_id=student_id,
            item=item,
            month=month,
            defaults={"rating_label": label},
        )
        write_audit(
            user,
            "save_evaluation",
            "evaluation_marks",
            mark.pk,
            old_value=old,
            new_value={"label": label.text},
            request=request,
        )
    evaluation_set.version += 1
    evaluation_set.save()
    return evaluation_set


@transaction.atomic
def submit_evaluations(user, evaluation_set, missing_reason, request):
    evaluation_set = EvaluationSet.objects.select_for_update().get(pk=evaluation_set.pk)
    month = evaluation_set.month
    section = evaluation_set.section
    roster = month_roster(section, month)
    items = editable_items(section, month)
    missing = []
    for student in roster:
        for item in items:
            if not EvaluationMark.objects.filter(student=student, item=item, month=month, rating_label__isnull=False).exists():
                missing.append(f"{student.full_name} / {item.name}")
    allowed = allow_missing()
    if missing and not allowed:
        raise MarkError("التسليم يحتاج كل البنود. الناقص: " + "، ".join(missing))
    if missing and allowed and not (missing_reason or "").strip():
        raise MarkError("التسليم الناقص يحتاج سببًا. الناقص: " + "، ".join(missing))
    old = evaluation_set.status
    evaluation_set.status = EvaluationSet.Status.SUBMITTED
    evaluation_set.missing_reason = (missing_reason or "").strip()
    evaluation_set.version += 1
    evaluation_set.save()
    write_audit(
        user,
        "submit_evaluations",
        "evaluation_sets",
        evaluation_set.pk,
        old_value={"status": old},
        new_value={"status": evaluation_set.status},
        request=request,
    )
    return evaluation_set


def _transition(user, row, new_status, note, action, table, request, roles):
    if not user.has_role(*roles):
        raise MarkError("هذه المراجعة للمدير أو منسقة الامتحانات.")
    if row.month.status != GradingMonth.Status.OPEN:
        raise MarkError("الشهر مغلق. أعد فتحه قبل المراجعة.")
    note = (note or "").strip()
    if new_status == row.Status.RETURNED and not note:
        raise MarkError("الإرجاع يحتاج ملاحظة.")
    if new_status == row.Status.DRAFT and not note:
        raise MarkError("فك الاعتماد يحتاج سببًا.")
    old = row.status
    row.status = new_status
    if note:
        row.return_note = note
    row.version += 1
    row.save()
    write_audit(user, action, table, row.pk, old_value={"status": old}, new_value={"status": new_status, "note": note}, request=request)
    return row


@transaction.atomic
def return_set(user, row, note, request):
    action = "return_marks" if isinstance(row, MarkSet) else "return_evaluations"
    table = "mark_sets" if isinstance(row, MarkSet) else "evaluation_sets"
    return _transition(user, row, row.Status.RETURNED, note, action, table, request, (User.Role.ADMIN, User.Role.EXAMS))


@transaction.atomic
def approve_set(user, row, request):
    action = "approve_marks" if isinstance(row, MarkSet) else "approve_evaluations"
    table = "mark_sets" if isinstance(row, MarkSet) else "evaluation_sets"
    return _transition(user, row, row.Status.APPROVED, "", action, table, request, (User.Role.ADMIN, User.Role.EXAMS))


@transaction.atomic
def unlock_set(user, row, reason, request):
    action = "unlock_marks" if isinstance(row, MarkSet) else "unlock_evaluations"
    table = "mark_sets" if isinstance(row, MarkSet) else "evaluation_sets"
    return _transition(user, row, row.Status.RETURNED, reason, action, table, request, (User.Role.ADMIN, User.Role.EXAMS))


def published_warning(section, month):
    if IssuedReport.objects.filter(section=section, month=month, status="published").exists():
        return "الصحف المنشورة تبقى كما هي إلى أن تُعاد إصدارها."
    return ""


def section_ready(section, month):
    if section.school_class_id is None:
        return False
    subjects = ClassSubject.objects.filter(academic_year_id=section.year_id, school_class_id=section.school_class_id)
    if not subjects.exists():
        return False
    approved = set(
        MarkSet.objects.filter(section=section, month=month, status=MarkSet.Status.APPROVED).values_list("class_subject_id", flat=True)
    )
    if any(row.pk not in approved for row in subjects):
        return False
    if editable_items(section, month):
        evaluation_set = EvaluationSet.objects.filter(section=section, month=month).first()
        if evaluation_set is None or evaluation_set.status != EvaluationSet.Status.APPROVED:
            return False
    return True


def unapproved_labels(month):
    labels = []
    sections = month.academic_year.sections.filter(school_class__isnull=False).select_related("school_class")
    subjects = ClassSubject.objects.filter(academic_year=month.academic_year).select_related("subject", "school_class")
    by_class = defaultdict(list)
    for row in subjects:
        by_class[row.school_class_id].append(row)
    sets = {
        (row.section_id, row.class_subject_id): row.status
        for row in MarkSet.objects.filter(month=month)
    }
    evaluations = {row.section_id: row.status for row in EvaluationSet.objects.filter(month=month)}
    for section in sections:
        for row in by_class.get(section.school_class_id, []):
            if sets.get((section.pk, row.pk)) != MarkSet.Status.APPROVED:
                labels.append(f"{section.school_class.name} / {section.name} / {row.subject.name}")
        if editable_items(section, month) and evaluations.get(section.pk) != EvaluationSet.Status.APPROVED:
            labels.append(f"{section.school_class.name} / {section.name} / التقويم")
    return labels


def review_rows(month):
    sections = list(month.academic_year.sections.filter(school_class__isnull=False).select_related("school_class"))
    subjects = list(
        ClassSubject.objects.filter(academic_year=month.academic_year).select_related("subject", "program", "school_class")
    )
    by_class = defaultdict(list)
    for row in subjects:
        by_class[row.school_class_id].append(row)
    sets = {(row.section_id, row.class_subject_id): row for row in MarkSet.objects.filter(month=month)}
    evaluations = {row.section_id: row for row in EvaluationSet.objects.filter(month=month)}
    marks = Mark.objects.filter(month=month).values_list("class_subject_id", "student_id")
    done = defaultdict(set)
    for subject_id, student_id in marks:
        done[subject_id].add(student_id)
    enrollments = Enrollment.objects.filter(section__in=sections).exclude(status=Enrollment.Status.REVERTED).select_related("student")
    roster_ids = defaultdict(set)
    for row in enrollments:
        if covers_month(row, month):
            roster_ids[row.section_id].add(row.student_id)
    grid = []
    for section in sections:
        cells = []
        for row in by_class.get(section.school_class_id, []):
            mark_set = sets.get((section.pk, row.pk))
            missing = len(roster_ids[section.pk] - done[row.pk])
            cells.append(
                {
                    "kind": "mark",
                    "name": row.subject.name,
                    "program": row.program.title,
                    "status": "" if mark_set is None else mark_set.get_status_display(),
                    "code": "" if mark_set is None else mark_set.status,
                    "missing": missing,
                    "set": mark_set,
                }
            )
        if editable_items(section, month):
            evaluation_set = evaluations.get(section.pk)
            cells.append(
                {
                    "kind": "evaluation",
                    "name": "التقويم",
                    "program": "",
                    "status": "" if evaluation_set is None else evaluation_set.get_status_display(),
                    "code": "" if evaluation_set is None else evaluation_set.status,
                    "missing": 0,
                    "set": evaluation_set,
                }
            )
        grid.append({"section": section, "cells": cells, "ready": section_ready(section, month)})
    return grid


def subject_stats(subject_row, month, section):
    marks = Mark.objects.filter(
        class_subject=subject_row,
        month=month,
        student_id__in=[student.pk for student in month_roster(section, month)],
        state=Mark.State.ENTERED,
        value__isnull=False,
    )
    values = [row.value for row in marks]
    if not values:
        return None
    average = (sum(values, Decimal("0")) / len(values)).quantize(RAW)
    loaded = _raw_map()
    return {
        "average": average,
        "highest": max(values),
        "lowest": min(values),
        "display_average": round_for_display(average, loaded),
        "display_highest": round_for_display(max(values), loaded),
        "display_lowest": round_for_display(min(values), loaded),
    }


def student_month_summary(student, month, program):
    """مجموع طالب في برنامج وشهر.

    الحد يبدأ من program_total_max. المعفى يُطرح من الحد والمجموع.
    الغائب يتبع إعداد «يُحسب صفرًا». مواد التقدير لا تدخل.
    الشاشات والصحيفة لاحقًا تمر من هذه الدالة. القيم الخام بلا تقريب العرض.
    """
    enrollment = (
        Enrollment.objects.filter(student=student, academic_year=month.academic_year, section__isnull=False)
        .exclude(status=Enrollment.Status.REVERTED)
        .select_related("section", "school_class")
        .first()
    )
    empty = {
        "total": None,
        "maximum": None,
        "percentage": None,
        "display_total": None,
        "display_maximum": None,
        "display_percentage": None,
        "details": [],
        "message": "",
    }
    if enrollment is None or not covers_month(enrollment, month) or enrollment.school_class_id is None:
        empty["message"] = "لا قيد لهذا الطالب في هذا الشهر."
        return empty
    loaded = _raw_map()
    absent_zero = absent_counts_as_zero(loaded)
    if absent_zero is None:
        empty["message"] = "إعداد الغائب غير محفوظ."
        return empty
    from apps.academics.grading import program_total_max

    school_class = enrollment.school_class
    year = month.academic_year
    base = program_total_max(school_class, year, program)
    rows = ClassSubject.objects.filter(
        school_class=school_class,
        academic_year=year,
        program=program,
        subject__grading_type=Subject.GradingType.NUMERIC,
    ).select_related("subject")
    marks = {
        row.class_subject_id: row
        for row in Mark.objects.filter(student=student, month=month, class_subject__in=rows)
    }
    total = Decimal("0.000")
    maximum = base
    details = []
    for row in rows:
        mark = marks.get(row.pk)
        grade = row.final_grade or Decimal("0.000")
        state = "" if mark is None else mark.state
        included = True
        amount = Decimal("0.000")
        if state == Mark.State.EXEMPT or (state == Mark.State.ABSENT and not absent_zero):
            maximum -= grade
            included = False
        elif state == Mark.State.ENTERED and mark.value is not None:
            amount = mark.value
        elif state == Mark.State.ABSENT and absent_zero:
            amount = Decimal("0.000")
        elif state == "":
            amount = Decimal("0.000")
        if included:
            total += amount
        details.append(
            {
                "subject": row.subject.name,
                "state": state,
                "value": None if mark is None else mark.value,
                "final_grade": row.final_grade,
                "included": included,
            }
        )
    if maximum < 0:
        maximum = Decimal("0.000")
    total = total.quantize(RAW)
    maximum = maximum.quantize(RAW)
    percentage = None if maximum == 0 else (total * Decimal("100") / maximum)
    return {
        "total": total,
        "maximum": maximum,
        "percentage": percentage,
        "display_total": round_for_display(total, loaded),
        "display_maximum": round_for_display(maximum, loaded),
        "display_percentage": None if percentage is None else round_for_display(percentage, loaded),
        "details": details,
        "message": "",
    }


def teacher_tasks(user):
    assignments = list(
        TeacherAssignment.objects.filter(teacher=user, status=TeacherAssignment.Status.ACTIVE).select_related(
            "section", "section__school_class", "subject", "program", "academic_year"
        )
    )
    year_ids = {row.academic_year_id for row in assignments}
    months = list(GradingMonth.objects.filter(status=GradingMonth.Status.OPEN, academic_year_id__in=year_ids))
    enter = []
    returned = []
    for assignment in assignments:
        subject_row = class_subject_for(assignment.section, assignment.program_id, assignment.subject_id)
        if subject_row is None:
            continue
        for month in months:
            if month.academic_year_id != assignment.academic_year_id:
                continue
            mark_set = MarkSet.objects.filter(section=assignment.section, class_subject=subject_row, month=month).first()
            label = f"{assignment.section.name} — {assignment.subject.name} — {month.name}"
            url = f"/grading/entry/{month.pk}/{assignment.section_id}/{assignment.program_id}/{assignment.subject_id}/"
            if mark_set is not None and mark_set.status == MarkSet.Status.RETURNED:
                returned.append({"label": label, "url": url, "note": mark_set.return_note})
            elif mark_set is None or mark_set.status == MarkSet.Status.DRAFT:
                enter.append({"label": label, "url": url})
    homes = HomeroomTeacher.objects.filter(teacher=user).select_related("section")
    for home in homes:
        for month in months:
            if month.academic_year_id != home.section.year_id:
                continue
            evaluation_set = EvaluationSet.objects.filter(section=home.section, month=month).first()
            label = f"{home.section.name} — التقويم — {month.name}"
            url = f"/grading/evaluation/{month.pk}/{home.section_id}/"
            if evaluation_set is not None and evaluation_set.status == EvaluationSet.Status.RETURNED:
                returned.append({"label": label, "url": url, "note": evaluation_set.return_note})
            elif evaluation_set is None or evaluation_set.status == EvaluationSet.Status.DRAFT:
                enter.append({"label": label, "url": url})
    return {"enter_tasks": enter, "returned_tasks": returned}


def late_rows(today=None):
    from apps.academics.profile import school_today
    from datetime import timedelta

    window = late_window_days()
    if window is None:
        return []
    today = today or school_today()
    months = GradingMonth.objects.filter(status=GradingMonth.Status.OPEN).select_related("academic_year")
    rows = []
    for month in months:
        if today < month.end_date - timedelta(days=window):
            continue
        sections = month.academic_year.sections.filter(school_class__isnull=False).select_related("school_class")
        subjects = ClassSubject.objects.filter(academic_year=month.academic_year).select_related("subject", "program")
        by_class = defaultdict(list)
        for subject_row in subjects:
            by_class[subject_row.school_class_id].append(subject_row)
        sets = {
            (row.section_id, row.class_subject_id): row.status
            for row in MarkSet.objects.filter(month=month)
        }
        for section in sections:
            for subject_row in by_class.get(section.school_class_id, []):
                status = sets.get((section.pk, subject_row.pk), "")
                if status in (MarkSet.Status.SUBMITTED, MarkSet.Status.APPROVED):
                    continue
                teachers = TeacherAssignment.objects.filter(
                    section=section,
                    subject=subject_row.subject,
                    program=subject_row.program,
                    status=TeacherAssignment.Status.ACTIVE,
                ).select_related("teacher")
                if not teachers:
                    rows.append(_late_row(month, section, subject_row.subject.name, None))
                for assignment in teachers:
                    rows.append(_late_row(month, section, subject_row.subject.name, assignment.teacher))
    return rows


def _late_row(month, section, subject_name, teacher):
    return {
        "month": month.name,
        "section": f"{section.school_class.name} / {section.name}",
        "subject": subject_name,
        "teacher": "" if teacher is None else (teacher.get_full_name() or teacher.username),
        "link": "" if teacher is None else reminder_link(teacher, month.name, section.name, subject_name),
    }


def reminder_link(teacher, month_name, section_name, subject_name):
    template = MarkReminderTemplate.objects.order_by("id").first()
    if template is None or teacher is None:
        return ""
    number, valid = normalize_phone(teacher.phone)
    if not valid or not number:
        return ""
    text = template.body
    for key, value in (
        ("{teacher_name}", teacher.get_full_name() or teacher.username),
        ("{month_name}", month_name),
        ("{section_name}", section_name),
        ("{subject_name}", subject_name),
    ):
        text = text.replace(key, value)
    return "https://wa.me/" + number + "?text=" + quote(text)


def submitted_count():
    return MarkSet.objects.filter(status=MarkSet.Status.SUBMITTED).count() + EvaluationSet.objects.filter(
        status=EvaluationSet.Status.SUBMITTED
    ).count()


@transaction.atomic
def save_mark_settings(user, posted, request):
    if user.role != User.Role.ADMIN:
        raise MarkError("إعدادات الدرجات للمدير.")
    current = _raw_map()
    cleaned = {}
    for key, label in SETTING_SPECS:
        raw = (posted.get(key) or "").strip()
        if not raw:
            raise MarkError(f"{label} مطلوب.")
        trial = dict(current)
        trial[key] = raw
        if _setting_ok(key, trial) is None:
            raise MarkError(f"{label} غير مفهوم.")
        cleaned[key] = raw
    body = (posted.get("template") or "").strip()
    if not body:
        raise MarkError("قالب التذكير مطلوب.")
    for key, value in cleaned.items():
        old = SchoolSetting.objects.filter(key=key).first()
        row, _created = SchoolSetting.objects.update_or_create(key=key, defaults={"value": value})
        write_audit(
            user,
            "save_mark_settings",
            "school_settings",
            row.pk,
            old_value={"value": "" if old is None else old.value},
            new_value={"value": value},
            request=request,
        )
    template = MarkReminderTemplate.objects.order_by("id").first()
    old_body = "" if template is None else template.body
    if template is None:
        template = MarkReminderTemplate.objects.create(body=body)
    else:
        template.body = body
        template.save(update_fields=["body"])
    write_audit(
        user,
        "save_mark_settings",
        "mark_reminder_templates",
        template.pk,
        old_value={"body": old_body},
        new_value={"body": body},
        request=request,
    )

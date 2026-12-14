"""صحيفة الطالب الشهرية (مفصولة عن تعريف السنوات والصفوف)."""

from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.utils import timezone

from apps.accounts.views import _admin_or_login
from apps.academics.models import MonthlyReport, ReportLine, SchoolClass, TeacherAssignment
from apps.students.models import Student
from .profile import school_now

MONTHS = (
    "يناير", "فبراير", "مارس", "أبريل", "مايو", "يونيو",
    "يوليو", "أغسطس", "سبتمبر", "أكتوبر", "نوفمبر", "ديسمبر",
)
BLANK_ROWS = 4


def _month_choices(today):
    """شهور السنة الحالية والتي قبلها."""
    choices = []
    for year in (today.year, today.year - 1):
        for number, name in enumerate(MONTHS, start=1):
            choices.append((f"{year}-{number:02d}", f"{name} {year}"))
    return choices


def _parse_period(value):
    if not value or "-" not in value:
        return None
    year_text, month_text = value.split("-", 1)
    if not (year_text.isdigit() and month_text.isdigit()):
        return None
    year = int(year_text)
    month = int(month_text)
    if month < 1 or month > 12:
        return None
    return year, month


def _default_subjects_for_student(student):
    """جلب المواد المقررة لصف الطالب تلقائيًا إن وجدت."""
    if student is None or not student.school_class_id:
        return []
    qs = TeacherAssignment.objects.filter(
        school_class_id=student.school_class_id,
        status=TeacherAssignment.Status.ACTIVE,
    ).select_related("subject")
    if student.section_id:
        section_qs = qs.filter(section_id=student.section_id)
        if section_qs.exists():
            qs = section_qs
    names = []
    for row in qs:
        subject_name = getattr(row.subject, "name", "")
        if subject_name and subject_name not in names:
            names.append(subject_name)
    return names


def _lines_for(report, student=None):
    """يعرض الأسطر المحفوظة، أو مواد الصف تلقائيًا، أو أسطر فارغة للكتابة."""
    saved = list(report.lines.all()) if report is not None else []
    if saved:
        rows = [{"subject": line.subject, "score": line.score} for line in saved]
    else:
        default_subjects = _default_subjects_for_student(student)
        rows = [{"subject": name, "score": ""} for name in default_subjects]
    while len(rows) < BLANK_ROWS:
        rows.append({"subject": "", "score": ""})
    return rows


def _validate_scores(rows):
    """يتحقق أن الدرجة المكتوبة رقم صحيح وغير سالب، ويحسب المجموع."""
    total = Decimal("0")
    has_score = False
    for row in rows:
        raw_score = (row.get("score") or "").strip().replace(",", ".")
        if raw_score == "":
            continue
        try:
            val = Decimal(raw_score)
        except InvalidOperation:
            return False, None, f"الدرجة '{row.get('score')}' غير صالحة للمادة '{row.get('subject')}'."
        if val < 0:
            return False, None, "الدرجة لا يمكن أن تكون سالبة."
        total += val
        has_score = True
    return True, (total if has_score else None), ""


@login_required
def monthly_report(request):
    blocked = _admin_or_login(request)
    if blocked:
        return blocked

    today = school_now()
    classes = SchoolClass.objects.filter(is_active=True).order_by("name")
    class_id = (request.POST.get("class_id") or request.GET.get("class_id") or "").strip()

    students_qs = Student.objects.filter(status=Student.Status.ACTIVE).select_related("school_class", "section")
    if class_id.isdigit():
        students_qs = students_qs.filter(school_class_id=int(class_id))
    students = students_qs.order_by("given_name", "father_name", "family_name")

    period = _parse_period(request.POST.get("period") or request.GET.get("period", ""))
    student_id = (request.POST.get("student") or request.GET.get("student") or "").strip()
    student = students.filter(pk=int(student_id)).first() if student_id.isdigit() else None

    if student is not None and not class_id:
        class_id = str(student.school_class_id or "")

    report = None
    if student is not None and period is not None:
        report = MonthlyReport.objects.filter(
            student=student, year=period[0], month=period[1]
        ).first()

    counted = _recorded_absence(student, period)
    error = ""
    notes = report.notes if report else ""

    if request.method == "POST":
        notes = request.POST.get("notes", "").strip()
        if student is None or period is None:
            error = "اختر الطالب والشهر قبل الحفظ."
            rows = _lines_for(None, student)
        else:
            rows = _posted_rows(request)
            valid, _total, score_error = _validate_scores(rows)
            if not valid:
                error = score_error
            else:
                report = _save_report(
                    student=student,
                    period=period,
                    rows=rows,
                    absence=counted,
                    notes=notes,
                    publish=request.POST.get("action") == "publish",
                )
                if report.status == MonthlyReport.Status.PUBLISHED:
                    messages.success(request, "نُشرت الصحيفة. إشعار البريد لولي الأمر يُرسل لاحقًا.")
                else:
                    messages.success(request, "حُفظت الصحيفة كمسودة.")
                return redirect(
                    f"{request.path}?class_id={class_id}&student={student.pk}&period={period[0]}-{period[1]:02d}"
                )
    else:
        rows = _lines_for(report, student)

    _ok, score_total, _err = _validate_scores(rows)

    return render(
        request,
        "academics/report.html",
        {
            "active": "reports",
            "classes": classes,
            "class_id": class_id,
            "students": students,
            "months": _month_choices(today),
            "student_id": str(student.pk) if student else "",
            "selected_student": student,
            "period": f"{period[0]}-{period[1]:02d}" if period else "",
            "rows": rows,
            "score_total": score_total,
            "absence_days": counted if student is not None and period is not None else "",
            "notes": notes,
            "report": report,
            "error": error,
        },
    )


def _posted_rows(request):
    subjects = request.POST.getlist("subject")
    scores = request.POST.getlist("score")
    count = max(len(subjects), len(scores), BLANK_ROWS)
    rows = []
    for index in range(count):
        subject = subjects[index].strip() if index < len(subjects) else ""
        score = scores[index].strip() if index < len(scores) else ""
        if subject or score:
            rows.append({"subject": subject, "score": score})
    while len(rows) < BLANK_ROWS:
        rows.append({"subject": "", "score": ""})
    return rows


def _recorded_absence(student, period):
    if student is None or period is None:
        return 0
    from datetime import date
    from apps.students.attendance import attendance_summary

    return attendance_summary(student, date(period[0], period[1], 1))["absent"]


def _save_report(student, period, rows, absence, notes, publish):
    report, _created = MonthlyReport.objects.get_or_create(
        student=student,
        year=period[0],
        month=period[1],
    )
    report.absence_days = absence
    report.notes = notes
    if publish:
        report.status = MonthlyReport.Status.PUBLISHED
        report.published_at = timezone.now()
    else:
        report.status = MonthlyReport.Status.DRAFT
        report.published_at = None
    report.save()
    report.lines.all().delete()
    position = 1
    for row in rows:
        subject = (row.get("subject") or "").strip()
        score = (row.get("score") or "").strip()
        if not subject and not score:
            continue
        ReportLine.objects.create(
            report=report,
            position=position,
            subject=subject,
            score=score,
        )
        position += 1
    return report
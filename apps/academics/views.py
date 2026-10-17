"""صحيفة الطالب الشهرية: حفظ مسودة أو نشر. الإيميل لولي الأمر لاحقًا."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.utils import timezone

from apps.accounts.views import _admin_or_login
from apps.students.models import Student

from .models import MonthlyReport, ReportLine

MONTHS = (
    "يناير", "فبراير", "مارس", "أبريل", "مايو", "يونيو",
    "يوليو", "أغسطس", "سبتمبر", "أكتوبر", "نوفمبر", "ديسمبر",
)
BLANK_ROWS = 4


def _month_choices(today):
    """شهور السنة الحالية والتي قبلها، بلا قائمة وهمية."""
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


def _lines_for(report):
    """أربعة أسطر على الأقل. الأسطر المحفوظة تُعرض، والباقي فارغ للكتابة."""
    saved = list(report.lines.all()) if report is not None else []
    rows = [{"subject": line.subject, "score": line.score} for line in saved]
    while len(rows) < BLANK_ROWS:
        rows.append({"subject": "", "score": ""})
    return rows


@login_required
def monthly_report(request):
    blocked = _admin_or_login(request)
    if blocked:
        return blocked

    today = timezone.localtime()
    students = Student.objects.order_by("given_name", "father_name", "family_name")
    period = _parse_period(request.POST.get("period") or request.GET.get("period", ""))
    student_id = request.POST.get("student") or request.GET.get("student", "")
    student = students.filter(pk=student_id).first() if str(student_id).isdigit() else None
    report = None
    if student is not None and period is not None:
        report = MonthlyReport.objects.filter(
            student=student, year=period[0], month=period[1]
        ).first()

    error = ""
    if request.method == "POST":
        if student is None or period is None:
            error = "اختر الطالب والشهر قبل الحفظ."
            rows = _lines_for(None)
        else:
            rows = _posted_rows(request)
            absence = _absence(request.POST.get("absence_days", ""))
            if absence is None:
                error = "أيام الغياب رقم صحيح، أو اتركها فارغة."
            else:
                report = _save_report(
                    student=student,
                    period=period,
                    rows=rows,
                    absence=absence,
                    notes=request.POST.get("notes", "").strip(),
                    publish=request.POST.get("action") == "publish",
                )
                if report.status == MonthlyReport.Status.PUBLISHED:
                    messages.success(request, "نُشرت الصحيفة. إشعار البريد لولي الأمر يُرسل لاحقًا.")
                else:
                    messages.success(request, "حُفظت الصحيفة كمسودة.")
                return redirect(
                    f"{request.path}?student={student.pk}&period={period[0]}-{period[1]:02d}"
                )
    else:
        rows = _lines_for(report)

    return render(
        request,
        "academics/report.html",
        {
            "active": "reports",
            "students": students,
            "months": _month_choices(today),
            "student_id": str(student.pk) if student else "",
            "period": f"{period[0]}-{period[1]:02d}" if period else "",
            "rows": rows,
            "absence_days": report.absence_days if report else "",
            "notes": report.notes if report else "",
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
        rows.append({"subject": subject, "score": score})
    return rows


def _absence(value):
    value = (value or "").strip()
    if value == "":
        return 0
    if not value.isdigit():
        return None
    return int(value)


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
        if not row["subject"] and not row["score"]:
            continue
        ReportLine.objects.create(
            report=report,
            position=position,
            subject=row["subject"],
            score=row["score"],
        )
        position += 1
    return report

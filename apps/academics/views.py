"""صحيفة الطالب الشهرية، وتعريف السنة والصفوف والشعب."""

from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.utils import timezone

from django.db.models import Q

from apps.accounts.views import _admin_or_login, forbid_unless_admin
from apps.students.models import Student

from .audit import write_audit
from .models import AcademicYear, ClassFee, ClassSection, MonthlyReport, ReportLine, SchoolClass
from .profile import school_now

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

from .views_monthly_report import monthly_report  # noqa: F401
@login_required
def monthly_report(request):
    blocked = _admin_or_login(request)
    if blocked:
        return blocked

    today = school_now()
    students = Student.objects.order_by("given_name", "father_name", "family_name")
    period = _parse_period(request.POST.get("period") or request.GET.get("period", ""))
    student_id = request.POST.get("student") or request.GET.get("student", "")
    student = students.filter(pk=student_id).first() if str(student_id).isdigit() else None
    report = None
    if student is not None and period is not None:
        report = MonthlyReport.objects.filter(
            student=student, year=period[0], month=period[1]
        ).first()

    counted = _recorded_absence(student, period)
    error = ""
    if request.method == "POST":
        if student is None or period is None:
            error = "اختر الطالب والشهر قبل الحفظ."
            rows = _lines_for(None)
        else:
            rows = _posted_rows(request)
            report = _save_report(
                student=student,
                period=period,
                rows=rows,
                absence=counted,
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
            "absence_days": counted if student is not None and period is not None else "",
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


def _classes():
    """الصفوف من الجدول. إذا كان الجدول فارغًا لا نعرض أسماء مكتوبة في الكود."""
    return list(SchoolClass.objects.filter(is_active=True))


def _money_or_blank(value):
    value = (value or "").strip().replace(",", ".")
    if value == "":
        return None, True
    try:
        amount = Decimal(value)
    except InvalidOperation:
        return None, False
    if amount < 0:
        return None, False
    return amount, True


def _capacity(value):
    value = (value or "").strip()
    if value == "":
        return None, True
    if not value.isdigit() or int(value) < 1:
        return None, False
    return int(value), True


@login_required
def school_years(request):
    """يختار المدير سنة، ثم يضع سعر كل صف ويضيف الشعب بالسعة التي يريدها."""
    blocked = forbid_unless_admin(request)
    if blocked:
        return blocked
    error = ""
    if request.method == "POST":
        error = _handle_year_post(request)
        if error == "":
            year_id = request.POST.get("year", "")
            return redirect(f"{request.path}?year={year_id}" if year_id else request.path)

    years = AcademicYear.objects.all()
    selected_id = request.GET.get("year", "")
    selected = years.filter(pk=selected_id).first() if str(selected_id).isdigit() else None
    if selected is None:
        selected = years.first()
    classes = _classes()
    rows = []
    if selected is not None:
        fees = {item.school_class_id: item for item in selected.class_fees.all()}
        sections = {}
        for section in selected.sections.select_related("school_class"):
            sections.setdefault(section.school_class_id, []).append(section)
        for item in classes:
            fee = fees.get(item.pk)
            enrolled = Student.objects.filter(registration_year=selected.start_year)
            if item.legacy_code:
                enrolled = enrolled.filter(
                    Q(school_class=item) | Q(school_class__isnull=True, grade=item.legacy_code)
                )
            else:
                enrolled = enrolled.filter(school_class=item)
            rows.append({
                "code": item.pk,
                "label": item.name,
                "amount": "" if fee is None else fee.tuition_amount,
                "sections": sections.get(item.pk, []),
                "student_count": enrolled.count(),
            })
    return render(
        request,
        "academics/years.html",
        {
            "active": "years",
            "years": years,
            "selected": selected,
            "rows": rows,
            "classes": classes,
            "error": error,
        },
    )


def _handle_year_post(request):
    action = request.POST.get("action", "")
    if action == "add_year":
        return _add_year(request)
    year = AcademicYear.objects.filter(pk=request.POST.get("year", "")).first()
    if year is None:
        return "اختر السنة أولًا."
    if action.startswith("add:"):
        section_error = _prepare_section(request, action.split(":", 1)[1])
        if section_error:
            return section_error
    price_error = _save_prices(request, year)
    if action.startswith("add:"):
        _add_section(request, year, action.split(":", 1)[1])
        return price_error
    if action.startswith("delete:"):
        section_id = action.split(":", 1)[1]
        ClassSection.objects.filter(pk=section_id, year=year).delete()
        if price_error == "":
            messages.success(request, "حُذفت الشعبة.")
        return price_error
    if price_error == "":
        messages.success(request, "حُفظت أسعار الصفوف.")
    return price_error


def _add_year(request):
    name = request.POST.get("name", "").strip()
    start = request.POST.get("start_year", "").strip()
    if not name:
        return "اكتب اسم السنة، مثل 2026-2027."
    if not start.isdigit():
        return "سنة البداية رقم، مثل 2026."
    if AcademicYear.objects.filter(name=name).exists():
        return "هذه السنة مسجّلة مسبقًا."
    year = AcademicYear.objects.create(name=name, start_year=int(start))
    write_audit(
        request.user,
        "add_year",
        "academic_years",
        year.pk,
        {"name": year.name, "start_year": year.start_year},
        request=request,
    )
    request.POST = request.POST.copy()
    request.POST["year"] = str(year.pk)
    messages.success(request, f"أُضيفت السنة {year.name}.")
    return ""


def _save_prices(request, year):
    for item in _classes():
        amount, ok = _money_or_blank(request.POST.get(f"price_{item.pk}", ""))
        if not ok:
            return "سعر الصف يجب أن يكون رقمًا، أو اتركه فارغًا."
        current = ClassFee.objects.filter(academic_year=year, school_class=item).first()
        before = None if current is None else str(current.tuition_amount)
        if amount is None:
            if current is not None:
                current.delete()
                from apps.finance.sync import retire_class_fee

                retire_class_fee(year, item)
                write_audit(
                    request.user,
                    "clear_class_fee",
                    "class_fees",
                    item.pk,
                    {"year": year.pk, "class": item.name, "before": before},
                    request=request,
                )
            continue
        fee, _created = ClassFee.objects.update_or_create(
            academic_year=year,
            school_class=item,
            defaults={"tuition_amount": amount},
        )
        from apps.finance.sync import mirror_class_fee

        mirror_class_fee(year, item, amount)
        if before != str(amount):
            write_audit(
                request.user,
                "set_class_fee",
                "class_fees",
                fee.pk,
                {"year": year.name, "class": item.name, "before": before, "after": str(amount)},
                request=request,
            )
    return ""


def _prepare_section(request, class_id):
    if not SchoolClass.objects.filter(pk=class_id, is_active=True).exists():
        return "الصف غير معروف."
    name = request.POST.get(f"new_name_{class_id}", "").strip()
    _capacity_value, ok = _capacity(request.POST.get(f"new_capacity_{class_id}", ""))
    if not name:
        return "اكتب اسم الشعبة، مثل أ أو مجموعة الصباح."
    if not ok:
        return "السعة رقم أكبر من صفر، أو اتركها فارغة إذا ما تبي حد."
    return ""


def _add_section(request, year, class_id):
    school_class = SchoolClass.objects.filter(pk=class_id, is_active=True).first()
    if school_class is None:
        return "الصف غير معروف."
    name = request.POST.get(f"new_name_{class_id}", "").strip()
    capacity, _ok = _capacity(request.POST.get(f"new_capacity_{class_id}", ""))
    if ClassSection.objects.filter(year=year, school_class=school_class, name=name).exists():
        return "هذه الشعبة موجودة في نفس الصف."
    ClassSection.objects.create(
        year=year,
        school_class=school_class,
        grade=school_class.legacy_code or "",
        name=name,
        capacity=capacity,
    )
    messages.success(request, f"أُضيفت الشعبة {name}.")
    return ""


def _recorded_absence(student, period):
    if student is None or period is None:
        return 0
    from datetime import date

    from apps.students.attendance import attendance_summary

    return attendance_summary(student, date(period[0], period[1], 1))["absent"]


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

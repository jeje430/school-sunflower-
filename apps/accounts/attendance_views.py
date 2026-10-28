"""سجل الحضور اليومي وغياب اليوم والتقارير."""

from io import BytesIO
import csv

from django.contrib import messages
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.dateparse import parse_date

from apps.academics.audit import write_audit
from apps.academics.models import ClassSection, ExcuseReason, Holiday, SchoolClass, SchoolSetting
from apps.accounts.models import User
from apps.finance.receipts import _ensure_font, draw_rtl
from apps.students.attendance import (
    DAY_LABELS,
    DAY_ORDER,
    DAYS_KEY,
    DEFAULT_DAYS,
    THRESHOLD_KEY,
    WINDOW_KEY,
    AttendanceError,
    absence_link,
    absence_template,
    absence_threshold,
    absence_streaks,
    attendance_summary,
    edit_window_days,
    mark_notified,
    month_bounds,
    roster,
    save_register,
    school_day_names,
    school_today,
)
from apps.students.models import AbsenceNotice, AttendanceMark, Student

from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas


def _classes():
    return SchoolClass.objects.filter(is_active=True).order_by("sort_order", "name")


def _selected_class(request):
    raw = request.POST.get("school_class") or request.GET.get("school_class") or ""
    if raw.isdigit():
        return SchoolClass.objects.filter(pk=int(raw), is_active=True).first()
    return None


def _selected_section(request, school_class):
    raw = request.POST.get("section") or request.GET.get("section") or ""
    if not raw.isdigit() or school_class is None:
        return None
    return ClassSection.objects.filter(pk=int(raw), school_class=school_class).first()


def _selected_day(request):
    raw = request.POST.get("day") or request.GET.get("day") or ""
    parsed = parse_date(raw) if raw else None
    return parsed or school_today()


def register(request):
    school_class = _selected_class(request)
    section = _selected_section(request, school_class)
    day = _selected_day(request)
    students = []
    sections = []
    marks = {}
    if school_class is not None:
        asked_section = (request.POST.get("section") or request.GET.get("section") or "").strip()
        students, sections = roster(school_class, section, whole_class=not asked_section)
        students = list(students)
        marks = {
            mark.student_id: mark
            for mark in AttendanceMark.objects.filter(student__in=students, day=day).select_related("reason")
        }
        streaks = absence_streaks(students, day)
        rows = [
            {
                "student": student,
                "mark": marks.get(student.pk),
                "streak": streaks.get(student.pk, 0),
            }
            for student in students
        ]
    else:
        rows = []
    if request.method == "POST" and request.POST.get("action") == "save":
        try:
            changed = save_register(
                request.user,
                day,
                students,
                request.POST,
                request,
                edit_reason=request.POST.get("edit_reason") or "",
            )
        except AttendanceError as exc:
            messages.error(request, exc.message)
        else:
            messages.success(request, f"حُفظ الحضور. السجلات المتغيرة: {changed}.")
            return redirect(_back(day, school_class, section))
    return render(
        request,
        "attendance/register.html",
        {
            "active": "attendance",
            "classes": _classes(),
            "school_class": school_class,
            "sections": sections,
            "section": section,
            "day": day,
            "students": students,
            "rows": rows,
            "reasons": ExcuseReason.objects.all(),
            "statuses": AttendanceMark.Status.choices,
            "day_label": DAY_LABELS[DAY_ORDER[day.weekday()]],
            "is_admin": request.user.role == User.Role.ADMIN,
        },
    )


def absences(request):
    day = school_today()
    if request.method == "POST" and request.POST.get("action") == "template":
        body = (request.POST.get("body") or "").strip()
        if body:
            row = absence_template()
            row.body = body
            row.save(update_fields=["body"])
            messages.success(request, "حُفظ نص الرسالة.")
        return redirect("accounts:attendance_absences")
    if request.method == "POST" and request.POST.get("action") == "notify":
        student = get_object_or_404(Student, pk=request.POST.get("student") or 0)
        try:
            notice, created = mark_notified(request.user, student, day)
        except AttendanceError as exc:
            messages.error(request, exc.message)
        else:
            if created:
                write_audit(
                    request.user,
                    "absence_notice",
                    "absence_notices",
                    notice.pk,
                    new_value={"student_id": student.pk, "day": day.isoformat()},
                    request=request,
                )
                messages.success(request, "عُلّم الغياب كمُبلَّغ.")
            else:
                messages.warning(request, "أُبلغ عن هذا الغياب اليوم مسبقًا.")
        return redirect("accounts:attendance_absences")
    template = absence_template()
    rows = []
    notices = {
        notice.student_id: notice
        for notice in AbsenceNotice.objects.filter(day=day).select_related("notified_by")
    }
    marks = AttendanceMark.objects.filter(day=day, status=AttendanceMark.Status.ABSENT).select_related(
        "student", "student__family", "student__school_class"
    )
    for mark in marks:
        student = mark.student
        family = student.family
        link, choice = ("", {"valid": False, "label": "لا رقم"})
        if family is not None:
            link, choice = absence_link(family, student, day, template.body)
        rows.append(
            {
                "student": student,
                "link": link,
                "choice": choice,
                "notice": notices.get(student.pk),
            }
        )
    return render(
        request,
        "attendance/absences.html",
        {"active": "attendance", "day": day, "rows": rows, "template": template},
    )


def reports(request):
    month_raw = request.GET.get("month") or school_today().strftime("%Y-%m")
    year, month = _month(month_raw)
    start, end = month_bounds(year, month)
    school_class = _selected_class(request)
    section = _selected_section(request, school_class)
    students = []
    if school_class is not None:
        students, _sections = roster(school_class, section)
        students = list(students)
    summaries = [(student, attendance_summary(student, (start, end))) for student in students]
    limit = absence_threshold()
    above = [row for row in summaries if row[1]["absent"] > limit]
    day = parse_date(request.GET.get("day") or "")
    daily = []
    if day is not None and students:
        found = {
            mark.student_id: mark
            for mark in AttendanceMark.objects.filter(student__in=students, day=day)
        }
        for student in students:
            mark = found.get(student.pk)
            daily.append({"student": student, "status": "" if mark is None else mark.get_status_display()})
    if request.GET.get("export") == "csv":
        return _csv(summaries, start)
    if request.GET.get("export") == "pdf":
        return _pdf(summaries, start)
    return render(
        request,
        "attendance/reports.html",
        {
            "active": "attendance",
            "classes": _classes(),
            "school_class": school_class,
            "section": section,
            "sections": ClassSection.objects.filter(school_class=school_class) if school_class else [],
            "month": f"{year:04d}-{month:02d}",
            "summaries": summaries,
            "above": above,
            "threshold": limit,
            "daily": daily,
            "day": "" if day is None else day.isoformat(),
        },
    )


def settings_page(request):
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "days":
            chosen = [name for name in DAY_LABELS if request.POST.get(f"day-{name}")]
            SchoolSetting.objects.update_or_create(
                key=DAYS_KEY,
                defaults={"value": ",".join(chosen) or DEFAULT_DAYS},
            )
            window = request.POST.get("window") or ""
            threshold = request.POST.get("threshold") or ""
            if window.isdigit() and 0 <= int(window) <= 90:
                SchoolSetting.objects.update_or_create(key=WINDOW_KEY, defaults={"value": str(int(window))})
            else:
                messages.error(request, "مهلة تعديل الحضور بين 0 و 90 يومًا.")
            if threshold.isdigit() and 0 <= int(threshold) <= 31:
                SchoolSetting.objects.update_or_create(key=THRESHOLD_KEY, defaults={"value": str(int(threshold))})
            else:
                messages.error(request, "حد الغياب بين 0 و 31.")
            write_audit(
                request.user,
                "attendance_settings",
                "school_settings",
                DAYS_KEY,
                new_value={"days": chosen, "window": window, "threshold": threshold},
                request=request,
            )
            messages.success(request, "حُفظت إعدادات الحضور.")
        elif action == "holiday":
            start = parse_date(request.POST.get("start") or "")
            end = parse_date(request.POST.get("end") or "")
            name = (request.POST.get("name") or "").strip()
            if not name or start is None or end is None or end < start:
                messages.error(request, "اسم العطلة وتاريخاها مطلوبان، والنهاية لا تسبق البداية.")
            else:
                holiday = Holiday.objects.create(name=name, start_date=start, end_date=end)
                write_audit(
                    request.user,
                    "add_holiday",
                    "school_holidays",
                    holiday.pk,
                    new_value={"name": name, "start": start.isoformat(), "end": end.isoformat()},
                    request=request,
                )
                messages.success(request, "أُضيفت العطلة.")
        elif action == "reason":
            name = (request.POST.get("name") or "").strip()
            if not name:
                messages.error(request, "اكتب سبب العذر.")
            elif ExcuseReason.objects.filter(name=name).exists():
                messages.error(request, "هذا السبب موجود.")
            else:
                reason = ExcuseReason.objects.create(name=name)
                write_audit(
                    request.user,
                    "add_excuse_reason",
                    "excuse_reasons",
                    reason.pk,
                    new_value={"name": name},
                    request=request,
                )
                messages.success(request, "أُضيف سبب العذر.")
        return redirect("accounts:attendance_settings")
    return render(
        request,
        "attendance/settings.html",
        {
            "active": "attendance",
            "day_labels": DAY_LABELS,
            "selected_days": set(school_day_names()),
            "window": edit_window_days(),
            "threshold": absence_threshold(),
            "holidays": Holiday.objects.all(),
            "reasons": ExcuseReason.objects.all(),
        },
    )


def _back(day, school_class, section):
    query = f"?day={day.isoformat()}"
    if school_class is not None:
        query += f"&school_class={school_class.pk}"
    if section is not None:
        query += f"&section={section.pk}"
    return "/attendance/" + query


def _month(raw):
    parts = (raw or "").split("-")
    today = school_today()
    if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
        month = int(parts[1])
        if 1 <= month <= 12:
            return int(parts[0]), month
    return today.year, today.month


def _csv(summaries, start):
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="attendance.csv"'
    response.write("\ufeff")
    writer = csv.writer(response)
    writer.writerow(["الطالب", "الشهر", "حاضر", "غائب", "متأخر", "بعذر"])
    for student, summary in summaries:
        writer.writerow([
            student.full_name,
            f"{start.year:04d}-{start.month:02d}",
            summary["present"],
            summary["absent"],
            summary["late"],
            summary["excused"],
        ])
    return response


def _pdf(summaries, start):
    _ensure_font()
    buffer = BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=A4)
    width, height = A4
    y = height - 16 * mm
    draw_rtl(pdf, f"حضور {start.month}/{start.year}", width - 12 * mm, y, 14)
    y -= 10 * mm
    for student, summary in summaries:
        if y < 20 * mm:
            pdf.showPage()
            y = height - 16 * mm
        line = (
            f"{student.full_name} — حاضر {summary['present']} — غائب {summary['absent']}"
            f" — متأخر {summary['late']} — بعذر {summary['excused']}"
        )
        draw_rtl(pdf, line, width - 12 * mm, y, 11)
        y -= 8 * mm
    pdf.save()
    response = HttpResponse(buffer.getvalue(), content_type="application/pdf")
    response["Content-Disposition"] = 'attachment; filename="attendance.pdf"'
    return response

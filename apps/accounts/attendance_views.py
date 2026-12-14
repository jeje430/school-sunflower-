"""سجل الحضور اليومي وغياب اليوم وتقارير الطلاب والمعلمات."""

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
    month_absence_register,
    month_bounds,
    roster,
    save_register,
    school_day_names,
    school_today,
)
from apps.students.models import AbsenceNotice, AttendanceMark, StaffAttendance, Student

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


MONTH_NAMES = (
    "",
    "يناير", "فبراير", "مارس", "أبريل", "مايو", "يونيو",
    "يوليو", "أغسطس", "سبتمبر", "أكتوبر", "نوفمبر", "ديسمبر",
)


def register(request):
    tab = request.GET.get("tab") or request.POST.get("tab") or "day"

    # 1. تبويب غياب الطلاب الشهري
    if tab == "month" and request.method != "POST":
        return _month_register(request)

    # 2. تبويب حضور وغياب المعلمات والكادر
    if tab == "staff":
        return _staff_register(request)

    # 3. تبويب رصد حضور الطلاب اليومي الافتراضي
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
            messages.success(request, f"حُفظ حضور الطلاب بنجاح.")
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
            "needs_reason": (school_today() - day).days > edit_window_days(),
            "tab": "day",
            "is_admin": request.user.role == User.Role.ADMIN,
        },
    )


def _staff_register(request):
    """رصد حضور وغياب المعلمات والكادر الإداري."""
    day = _selected_day(request)

    # جلب جميع أعضاء الكادر (معلمات، تسجيل، مالية، مدير)
    staff_members = User.objects.filter(is_active=True).exclude(
        role__in=["parent", "guardian"]
    ).order_by("id")

    if request.method == "POST" and request.POST.get("action") == "save_staff":
        changed = 0
        for member in staff_members:
            raw_status = (request.POST.get(f"status-{member.pk}") or "").strip()
            note = (request.POST.get(f"note-{member.pk}") or "").strip()
            if not raw_status:
                raw_status = StaffAttendance.Status.PRESENT

            existing = StaffAttendance.objects.filter(user=member, day=day).first()
            if existing is None:
                StaffAttendance.objects.create(
                    user=member,
                    day=day,
                    status=raw_status,
                    note=note,
                    recorded_by=request.user,
                )
                changed += 1
            else:
                if existing.status != raw_status or existing.note != note:
                    existing.status = raw_status
                    existing.note = note
                    existing.recorded_by = request.user
                    existing.save(update_fields=["status", "note", "recorded_by", "updated_at"])
                    changed += 1

        messages.success(request, f"حُفظ حضور المعلمات والكادر بنجاح. السجلات المحدثة: {changed}")
        return redirect(f"/attendance/?tab=staff&day={day.isoformat()}")

    # حسابات الحضور الحالية لهذا اليوم
    marks = {
        m.user_id: m
        for m in StaffAttendance.objects.filter(user__in=staff_members, day=day)
    }

    staff_rows = []
    present_count = 0
    absent_count = 0
    excused_count = 0

    for member in staff_members:
        mark = marks.get(member.pk)
        current_status = mark.status if mark else StaffAttendance.Status.PRESENT

        if current_status == StaffAttendance.Status.PRESENT:
            present_count += 1
        elif current_status == StaffAttendance.Status.ABSENT:
            absent_count += 1
        else:
            excused_count += 1

        name = member.get_full_name() if member.get_full_name() else member.username
        role_label = member.get_role_display() if hasattr(member, "get_role_display") else str(member.role)

        staff_rows.append({
            "member": member,
            "name": name,
            "role_label": role_label,
            "mark": mark,
            "status": current_status,
        })

    return render(
        request,
        "attendance/register.html",
        {
            "active": "attendance",
            "tab": "staff",
            "day": day,
            "day_label": DAY_LABELS[DAY_ORDER[day.weekday()]],
            "staff_rows": staff_rows,
            "total_staff": len(staff_members),
            "present_count": present_count,
            "absent_count": absent_count,
            "excused_count": excused_count,
            "is_admin": request.user.role == User.Role.ADMIN,
        },
    )


def _month_register(request):
    school_class = _selected_class(request)
    section = _selected_section(request, school_class)
    year, month = _month(request.GET.get("month") or "")
    students = []
    rows = []
    if school_class is not None:
        asked_section = (request.GET.get("section") or "").strip()
        students, _sections = roster(school_class, section, whole_class=not asked_section)
        students = list(students)
        rows = month_absence_register(students, year, month)
    if school_class is not None and request.GET.get("export") == "xlsx":
        return _absence_xlsx(rows, year, month)
    if school_class is not None and request.GET.get("export") == "pdf":
        return _absence_pdf(rows, year, month)
    today = school_today()
    return render(
        request,
        "attendance/register.html",
        {
            "active": "attendance",
            "classes": _classes(),
            "school_class": school_class,
            "section": section,
            "day": today,
            "day_label": DAY_LABELS[DAY_ORDER[today.weekday()]],
            "students": students,
            "rows": rows,
            "tab": "month",
            "month": f"{year:04d}-{month:02d}",
            "month_label": f"{MONTH_NAMES[month]} {year}",
            "month_choices": _month_choices(today),
            "needs_reason": False,
            "is_admin": request.user.role == User.Role.ADMIN,
        },
    )


def _month_choices(today):
    choices = []
    for year in (today.year, today.year - 1):
        for number in range(1, 13):
            choices.append((f"{year}-{number:02d}", f"{MONTH_NAMES[number]} {year}"))
    return choices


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


def _absence_lines(rows):
    lines = []
    for index, row in enumerate(rows, start=1):
        dates = "، ".join(item.isoformat() for item in row["dates"]) or "—"
        lines.append([
            str(index),
            row["student"].full_name,
            str(row["count"]),
            dates,
            row["notes"] or "—",
        ])
    return lines


def _absence_xlsx(rows, year, month):
    import zipfile
    from xml.sax.saxutils import escape

    headers = ["رقم", "اسم الطالب", "إجمالي أيام الغياب", "تواريخ أيام الغياب", "الملاحظات"]
    shared = []
    lookup = {}

    def ref(value):
        text = "" if value is None else str(value)
        if text not in lookup:
            lookup[text] = len(shared)
            shared.append(text)
        return lookup[text]

    sheet_rows = []
    for r_index, row in enumerate([headers] + _absence_lines(rows), start=1):
        cells = []
        for c_index, value in enumerate(row):
            column = chr(ord("A") + c_index)
            cells.append(f'<c r="{column}{r_index}" t="s"><v>{ref(value)}</v></c>')
        sheet_rows.append(f'<row r="{r_index}">{"".join(cells)}</row>')
    sheet = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f"<sheetData>{''.join(sheet_rows)}</sheetData></worksheet>"
    )
    strings = "".join(f'<si><t xml:space="preserve">{escape(item)}</t></si>' for item in shared)
    shared_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        f'count="{len(shared)}" uniqueCount="{len(shared)}">{strings}</sst>'
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '<Override PartName="/xl/sharedStrings.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>'
        "</Types>"
    )
    rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="xl/workbook.xml"/>'
        "</Relationships>"
    )
    workbook = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f'<sheets><sheet name="{MONTH_NAMES[month]} {year}" sheetId="1" r:id="rId1"/></sheets></workbook>'
    )
    workbook_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
        'Target="worksheets/sheet1.xml"/>'
        '<Relationship Id="rId2" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings" '
        'Target="sharedStrings.xml"/>'
        "</Relationships>"
    )
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_STORED) as book:
        book.writestr("[Content_Types].xml", content_types)
        book.writestr("_rels/.rels", rels)
        book.writestr("xl/workbook.xml", workbook)
        book.writestr("xl/_rels/workbook.xml.rels", workbook_rels)
        book.writestr("xl/worksheets/sheet1.xml", sheet)
        book.writestr("xl/sharedStrings.xml", shared_xml)
    response = HttpResponse(
        buffer.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = f'attachment; filename="absences-{year:04d}-{month:02d}.xlsx"'
    return response


def _absence_pdf(rows, year, month):
    _ensure_font()
    buffer = BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=A4)
    width, height = A4
    y = height - 16 * mm
    draw_rtl(pdf, f"كشف الغياب — {MONTH_NAMES[month]} {year}", width - 12 * mm, y, 14)
    y -= 10 * mm
    for line in _absence_lines(rows):
        if y < 20 * mm:
            pdf.showPage()
            y = height - 16 * mm
        draw_rtl(pdf, " — ".join(line), width - 12 * mm, y, 11)
        y -= 8 * mm
    pdf.save()
    response = HttpResponse(buffer.getvalue(), content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="absences-{year:04d}-{month:02d}.pdf"'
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
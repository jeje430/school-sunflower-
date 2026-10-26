"""مركز التقارير. الإجماليات من ملخص الصندوق وملخص الحضور ورصيد العائلة."""

import csv
from datetime import datetime
from io import BytesIO

from django.core.paginator import Paginator
from django.http import HttpResponse
from django.shortcuts import redirect, render
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

from apps.academics.audit import write_audit
from apps.academics.models import ClassSection, SchoolClass, SchoolSetting
from apps.academics.profile import school_today
from apps.accounts.dashboards import BUCKETS, BUCKET_LABELS, family_figures
from apps.accounts.models import User
from apps.finance.models import Payment
from apps.finance.receipts import _ensure_font, draw_rtl
from apps.finance.treasury import TreasuryError, treasury_summary
from apps.students.attendance import attendance_summary
from apps.students.models import Student

EXPORT_LIMIT_KEY = "report_export_limit"
EXPORT_LIMIT_DEFAULT = 5000
PAGE_SIZE = 25
EXPORT_MESSAGE = "عدد الصفوف أكبر من حد التصدير ({limit}). ضيّق التصفية ثم أعد المحاولة."


def export_limit():
    row = SchoolSetting.objects.filter(key=EXPORT_LIMIT_KEY).first()
    if row is None or not (row.value or "").strip():
        return EXPORT_LIMIT_DEFAULT
    try:
        value = int(row.value)
    except ValueError:
        return EXPORT_LIMIT_DEFAULT
    return value if value > 0 else EXPORT_LIMIT_DEFAULT


def save_export_limit(user, raw, request):
    if getattr(user, "role", None) != User.Role.ADMIN:
        raise TreasuryError("حد التصدير للمدير فقط.")
    try:
        value = int((raw or "").strip())
    except ValueError as exc:
        raise TreasuryError("حد التصدير رقم صحيح.") from exc
    if value <= 0:
        raise TreasuryError("حد التصدير أكبر من صفر.")
    old = SchoolSetting.objects.filter(key=EXPORT_LIMIT_KEY).first()
    old_value = old.value if old else ""
    row, _created = SchoolSetting.objects.update_or_create(
        key=EXPORT_LIMIT_KEY,
        defaults={"value": str(value)},
    )
    write_audit(
        user,
        "report_export_limit",
        "school_settings",
        row.pk,
        old_value={"value": old_value},
        new_value={"value": str(value)},
        request=request,
    )
    return value


def _date(raw):
    try:
        return datetime.strptime((raw or "").strip(), "%Y-%m-%d").date()
    except ValueError:
        return None


def _period(request):
    today = school_today()
    start = _date(request.GET.get("start")) or today.replace(day=1)
    end = _date(request.GET.get("end")) or today
    if start > end:
        start, end = end, start
    return start, end


def _kept(request):
    parts = []
    for key in ("start", "end", "class", "section", "status", "method", "bucket", "month", "reason"):
        value = (request.GET.get(key) or "").strip()
        if value:
            parts.append(f"{key}={value}")
    return "&".join(parts)


def home(request):
    error = ""
    if request.method == "POST" and request.user.role == User.Role.ADMIN:
        try:
            save_export_limit(request.user, request.POST.get("limit"), request)
        except TreasuryError as exc:
            error = exc.message
        else:
            return redirect("academics:reports_center")
    role = request.user.role
    links = []
    if request.user.has_role(User.Role.ADMIN, User.Role.REGISTRAR):
        links.append(("academics:report_students", "الطلاب"))
        links.append(("academics:report_attendance", "الحضور"))
    if request.user.has_role(User.Role.ADMIN, User.Role.FINANCE):
        links.append(("academics:report_collections", "التحصيل"))
        links.append(("academics:report_aging", "أعمار المتأخرات"))
        links.append(("academics:report_payments", "سجل الدفعات"))
        links.append(("academics:report_expenses", "المصروفات"))
    if request.user.has_role(User.Role.ADMIN, User.Role.FINANCE, User.Role.REGISTRAR):
        links.append(("academics:report_withdrawals", "الانسحاب والنقل"))
    if role == User.Role.ADMIN:
        links.append(("accounts:activity", "نشاط الموظفين"))
        links.append(("academics:report_coverage", "تغطية المعلمين"))
    return render(
        request,
        "reports/center.html",
        {
            "active": "center",
            "links": links,
            "error": error,
            "export_limit": export_limit(),
            "can_admin": role == User.Role.ADMIN,
        },
    )


def _students_rows(request):
    rows = Student.objects.select_related("school_class", "section")
    class_id = (request.GET.get("class") or "").strip()
    section_id = (request.GET.get("section") or "").strip()
    status = (request.GET.get("status") or "").strip()
    if class_id.isdigit():
        rows = rows.filter(school_class_id=int(class_id))
    if section_id.isdigit():
        rows = rows.filter(section_id=int(section_id))
    if status in Student.Status.values:
        rows = rows.filter(status=status)
    table = []
    for student in rows.order_by("school_class__name", "section__name", "given_name", "id"):
        table.append(
            [
                student.full_name,
                student.school_class.name if student.school_class_id else "—",
                student.section.name if student.section_id else "—",
                student.get_status_display(),
                student.seat_number or "—",
            ]
        )
    return table


def students_report(request):
    table = _students_rows(request)
    blocked = _export(request, "الطلاب", ["الاسم", "الصف", "الشعبة", "الحالة", "رقم الجلوس"], table)
    if blocked is not None:
        return blocked
    return _page(
        request,
        "reports/table.html",
        "الطلاب",
        ["الاسم", "الصف", "الشعبة", "الحالة", "رقم الجلوس"],
        table,
        {
            "classes": SchoolClass.objects.filter(is_active=True),
            "sections": ClassSection.objects.select_related("school_class").order_by("school_class__name", "name"),
            "statuses": Student.Status.choices,
            "show_student_filters": True,
        },
    )


def collections_report(request):
    start, end = _period(request)
    summary = treasury_summary((start, end))
    headers = ["البيان", "المبلغ"]
    table = [["المحصّل", str(summary["income_total"])]]
    for row in summary["income_by_class"]:
        table.append([f"صف: {row['name']}", str(row["total"])])
    for row in summary["income_by_fee_type"]:
        table.append([f"نوع: {row['name']}", str(row["total"])])
    blocked = _export(request, "التحصيل", headers, table)
    if blocked is not None:
        return blocked
    return _page(
        request,
        "reports/collections.html",
        "التحصيل",
        headers,
        table,
        {"summary": summary, "start": start, "end": end, "show_period": True},
    )


def aging_report(request):
    figures = family_figures()
    bucket = (request.GET.get("bucket") or "").strip()
    rows = figures["rows"]
    if bucket in BUCKETS:
        rows = [row for row in rows if row["bucket"] == bucket]
    headers = ["الأسرة", "المتأخر", "الشريحة", "أقدم استحقاق"]
    table = [
        [row["name"], str(row["overdue"]), row["bucket_label"], row["due"].isoformat() if row["due"] else "—"]
        for row in rows
    ]
    blocked = _export(request, "أعمار المتأخرات", headers, table)
    if blocked is not None:
        return blocked
    return _page(
        request,
        "reports/aging.html",
        "أعمار المتأخرات",
        headers,
        table,
        {
            "figures": figures,
            "bucket_labels": BUCKET_LABELS,
            "chosen_bucket": bucket,
            "show_bucket": True,
        },
    )


def payments_report(request):
    start, end = _period(request)
    summary = treasury_summary((start, end))
    method = (request.GET.get("method") or "").strip()
    status = (request.GET.get("status") or "").strip()
    rows = Payment.objects.filter(payment_date__gte=start, payment_date__lte=end).select_related(
        "family", "receipt"
    )
    if method in Payment.Method.values:
        rows = rows.filter(method=method)
    if status in Payment.Status.values:
        rows = rows.filter(status=status)
    headers = ["التاريخ", "الأسرة", "المبلغ", "الطريقة", "الحالة"]
    table = []
    for payment in rows.order_by("-payment_date", "-id"):
        family = payment.family
        name = f"{family.father_name} {family.family_name}" if family is not None else "—"
        table.append(
            [
                payment.payment_date.isoformat(),
                name,
                str(payment.amount),
                payment.get_method_display(),
                payment.display_status,
            ]
        )
    if method == Payment.Method.CASH:
        official = summary["income"]["cash"]
    elif method == Payment.Method.TRANSFER:
        official = summary["income"]["bank_transfer"]
    elif method == Payment.Method.CHEQUE:
        official = summary["income"]["cheque"]
    else:
        official = summary["income_total"]
    blocked = _export(request, "سجل الدفعات", headers, table)
    if blocked is not None:
        return blocked
    return _page(
        request,
        "reports/payments.html",
        "سجل الدفعات",
        headers,
        table,
        {
            "summary": summary,
            "official": official,
            "start": start,
            "end": end,
            "methods": Payment.Method.choices,
            "statuses": Payment.Status.choices,
            "show_period": True,
        },
    )


def expenses_report(request):
    start, end = _period(request)
    summary = treasury_summary((start, end))
    headers = ["التصنيف", "المبلغ"]
    table = [[row["name"], str(row["total"])] for row in summary["expenses_by_category"]]
    table.append(["الإجمالي", str(summary["expense_total"])])
    blocked = _export(request, "المصروفات", headers, table)
    if blocked is not None:
        return blocked
    return _page(
        request,
        "reports/expenses.html",
        "المصروفات",
        headers,
        table,
        {"summary": summary, "start": start, "end": end, "show_period": True},
    )


def attendance_report(request):
    raw = (request.GET.get("month") or "").strip()
    today = school_today()
    try:
        chosen = datetime.strptime(raw or today.strftime("%Y-%m"), "%Y-%m").date()
    except ValueError:
        chosen = today.replace(day=1)
    headers = ["الطالب", "الشعبة", "حاضر", "غائب", "متأخر", "بعذر"]
    table = []
    students = Student.objects.filter(status=Student.Status.ACTIVE).select_related("school_class", "section")
    class_id = (request.GET.get("class") or "").strip()
    if class_id.isdigit():
        students = students.filter(school_class_id=int(class_id))
    for student in students.order_by("school_class__name", "section__name", "given_name", "id"):
        summary = attendance_summary(student, chosen)
        from apps.students.enrollment import section_label

        section = section_label(student, chosen)
        table.append(
            [
                student.full_name,
                section,
                str(summary["present"]),
                str(summary["absent"]),
                str(summary["late"]),
                str(summary["excused"]),
            ]
        )
    blocked = _export(request, "الحضور", headers, table)
    if blocked is not None:
        return blocked
    return _page(
        request,
        "reports/attendance.html",
        "الحضور",
        headers,
        table,
        {
            "month": chosen.strftime("%Y-%m"),
            "classes": SchoolClass.objects.filter(is_active=True),
            "show_month": True,
        },
    )


def withdrawals_report(request):
    from apps.students.models import WithdrawalReason
    from apps.students.withdrawal import cases_for_report

    start, end = _period(request)
    class_id = (request.GET.get("class") or "").strip()
    reason_id = (request.GET.get("reason") or "").strip()
    rows = cases_for_report(
        start,
        end,
        int(class_id) if class_id.isdigit() else None,
        int(reason_id) if reason_id.isdigit() else None,
    )
    headers = ["الطالب", "النوع", "السبب", "الصف", "تاريخ الطلب", "تاريخ السريان", "وقت التسجيل", "الحالة"]
    table = []
    for case in rows:
        table.append(
            [
                case.student.full_name,
                case.get_case_type_display(),
                case.reason.name if case.reason_id else "—",
                case.school_class.name if case.school_class_id else "—",
                str(case.request_date),
                str(case.effective_date),
                case.recorded_at.isoformat(sep=" ", timespec="minutes"),
                case.get_status_display(),
            ]
        )
    blocked = _export(request, "الانسحاب", headers, table)
    if blocked is not None:
        return blocked
    return _page(
        request,
        "reports/table.html",
        "الانسحاب والنقل",
        headers,
        table,
        {
            "classes": SchoolClass.objects.filter(is_active=True),
            "reasons": WithdrawalReason.objects.filter(is_active=True),
            "show_withdrawal_filters": True,
            "start": start,
            "end": end,
        },
    )


def _export(request, title, headers, table):
    kind = (request.GET.get("format") or "").strip()
    if kind not in ("csv", "pdf"):
        return None
    limit = export_limit()
    if len(table) > limit:
        return _page(
            request,
            "reports/table.html",
            title,
            headers,
            table,
            {"export_message": EXPORT_MESSAGE.format(limit=limit)},
        )
    if kind == "csv":
        return _csv(title, headers, table)
    return _pdf(title, headers, table)


def _page(request, template, title, headers, table, extra):
    paginator = Paginator(table, PAGE_SIZE)
    page = paginator.get_page(request.GET.get("page") or 1)
    context = {
        "active": "center",
        "title": title,
        "headers": headers,
        "page": page,
        "total_rows": len(table),
        "kept": _kept(request),
        "export_limit": export_limit(),
    }
    context.update(extra)
    return render(request, template, context)


def _csv(title, headers, table):
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="{title}.csv"'
    response.write("\ufeff")
    writer = csv.writer(response)
    writer.writerow(headers)
    for row in table:
        writer.writerow(row)
    return response


def _pdf(title, headers, table):
    _ensure_font()
    buffer = BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=A4)
    width, height = A4
    y = height - 40
    draw_rtl(pdf, title, width - 30, y, 16)
    y -= 24
    draw_rtl(pdf, " | ".join(headers), width - 30, y, 10)
    y -= 18
    for row in table:
        draw_rtl(pdf, " | ".join(str(part) for part in row), width - 30, y, 10)
        y -= 16
        if y < 40:
            pdf.showPage()
            _ensure_font()
            y = height - 40
    pdf.save()
    response = HttpResponse(buffer.getvalue(), content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="{title}.pdf"'
    return response


def coverage_report(request):
    from apps.academics.grading import coverage_rows
    from apps.finance.billing import current_academic_year

    year = current_academic_year()
    headers = ["الصف", "الشعبة", "البرنامج", "المادة", "النقص"]
    table = coverage_rows(year)
    title = "تغطية المعلمين"
    blocked = _export(request, title, headers, table)
    if blocked is not None:
        return blocked
    return _page(request, "reports/table.html", title, headers, table, {})

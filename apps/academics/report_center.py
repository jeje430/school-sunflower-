"""مركز التقارير: ثلاثة كشوف فقط.""

تقارير معلومات الطلبة، المدفوعات، والكادر والمعلمين.
المصروفات وأعمار المتأخرات والحضور ليست هنا: المصروفات شاشة خاصة بالمدير.
"""

import csv
from datetime import datetime
from io import BytesIO

from django.core.paginator import Paginator
from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import render
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

from apps.academics.models import SchoolClass, TeacherAssignment
from apps.academics.profile import get_profile, school_today
from apps.accounts.models import User
from apps.finance.billing import current_academic_year
from apps.finance.models import Payment
from apps.finance.receipts import _ensure_font, draw_rtl
from apps.finance.treasury import treasury_summary
from apps.students.models import Student

PAGE_SIZE = 25

ADMIN = User.Role.ADMIN
GENERAL = User.Role.GENERAL_STAFF
FINANCE = User.Role.FINANCE
REGISTRAR = User.Role.REGISTRAR
TEACHER = User.Role.TEACHER

STAFF_ROLES = (TEACHER, REGISTRAR, FINANCE, GENERAL)
STAFF_ROLE_CHOICES = (
    (TEACHER, "معلم"),
    (REGISTRAR, "موظف تسجيل"),
    (FINANCE, "موظف مالية"),
    (GENERAL, "موظف عام"),
)
STUDENT_STATUS_CHOICES = (
    (Student.Status.ACTIVE, "نشط"),
    (Student.Status.TRANSFERRED, "منقول"),
    (Student.Status.WITHDRAWN, "منسحب"),
)
ORIGIN_CHOICES = (("libyan", "ليبي"), ("foreign", "أجنبي"))

# مفتاح التبويب، اسم المسار، العنوان، والأدوار التي ترى التبويب.
TABS = (
    ("students", "academics:report_students", "تقارير معلومات الطلبة 🎓", frozenset({ADMIN, REGISTRAR, GENERAL})),
    ("treasury", "academics:report_collections", "المدفوعات 💵", frozenset({ADMIN, FINANCE})),
    ("staff", "academics:report_staff", "كشف الكادر والمعلمين 👥", frozenset({ADMIN})),
)

STUDENT_HEADERS = ["رقم القيد", "رقم الجلوس", "اسم الطالب", "الصف", "الشعبة", "الجنسية", "هاتف الأب", "الحالة"]
TREASURY_HEADERS = ["رقم الإيصال", "التاريخ", "اسم العائلة / الطالب", "المبلغ", "طريقة الدفع", "المستلم"]
STAFF_HEADERS = ["الاسم", "الدور", "الهاتف", "البريد", "المواد المكلف بها", "الحالة"]

UNIFIED_PDF_LABEL = "🖨 طباعة كشف PDF"
UNIFIED_CSV_LABEL = "📊 تصدير Excel"


def _allowed_tabs(user):
    return tuple(tab for tab in TABS if user.has_role(*tab[3]))


def _tab_bar(user, active):
    return [
        {"key": key, "label": label, "url_name": url_name, "active": key == active}
        for key, url_name, label, roles in TABS
        if user.has_role(*roles)
    ]


def home(request):
    """مركز التقارير يفتح أول تبويب مسموح. لا يُعرض تبويب لا يملكه الدور."""
    allowed = [tab[0] for tab in _allowed_tabs(request.user)]
    wanted = (request.GET.get("tab") or "").strip()
    key = wanted if wanted in allowed else (allowed[0] if allowed else "students")
    return _VIEWS[key](request)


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
    for key in ("q", "role", "start", "end", "class", "section", "status", "origin", "method", "reason", "month"):
        value = (request.GET.get(key) or "").strip()
        if value:
            parts.append(f"{key}={value}")
    return "&".join(parts)


def _term(request):
    return (request.GET.get("q") or "").strip()


def _libyan():
    return Q(nationality__icontains="ليبي") | Q(nationality__icontains="libyan") | Q(nationality__iexact="libya")


def _students_table(request):
    rows = Student.objects.select_related("school_class", "section")
    class_id = (request.GET.get("class") or "").strip()
    status = (request.GET.get("status") or "").strip()
    origin = (request.GET.get("origin") or "").strip()
    if class_id.isdigit():
        rows = rows.filter(school_class_id=int(class_id))
    if status in Student.Status.values:
        rows = rows.filter(status=status)
    if origin == "libyan":
        rows = rows.filter(_libyan())
    elif origin == "foreign":
        rows = rows.exclude(_libyan())
    term = _term(request)
    if term:
        rows = rows.filter(
            Q(given_name__icontains=term)
            | Q(father_name__icontains=term)
            | Q(grandfather_name__icontains=term)
            | Q(family_name__icontains=term)
            | Q(seat_number__icontains=term)
            | Q(national_id__icontains=term)
            | Q(father_phone__icontains=term)
            | Q(mother_phone__icontains=term)
            | Q(second_phone__icontains=term)
        )
    table = []
    for student in rows.order_by("school_class__name", "section__name", "given_name", "id"):
        table.append(
            [
                student.number,
                student.seat_number or "—",
                student.full_name,
                student.school_class.name if student.school_class_id else "—",
                student.section.name if student.section_id else "—",
                student.nationality or "—",
                student.father_phone or "—",
                student.get_status_display(),
            ]
        )
    return table


def students_report(request):
    table = _students_table(request)
    blocked = _export(request, "تقارير معلومات الطلبة", STUDENT_HEADERS, table)
    if blocked is not None:
        return blocked
    return _page(
        request,
        "reports/students.html",
        "تقارير معلومات الطلبة",
        STUDENT_HEADERS,
        table,
        {
            "active_tab": "students",
            "tabs": _tab_bar(request.user, "students"),
            "classes": SchoolClass.objects.filter(is_active=True),
            "statuses": STUDENT_STATUS_CHOICES,
            "origins": ORIGIN_CHOICES,
            "filter_class": (request.GET.get("class") or "").strip(),
            "filter_status": (request.GET.get("status") or "").strip(),
            "filter_origin": (request.GET.get("origin") or "").strip(),
            "filter_q": _term(request),
            "export_pdf_label": UNIFIED_PDF_LABEL,
            "export_csv_label": UNIFIED_CSV_LABEL,
        },
    )


def _treasury_table(request, start, end):
    rows = Payment.objects.filter(
        status=Payment.Status.VALID,
        payment_date__gte=start,
        payment_date__lte=end,
    ).select_related("family", "receipt", "received_by")
    method = (request.GET.get("method") or "").strip()
    if method in Payment.Method.values:
        rows = rows.filter(method=method)
    term = _term(request)
    if term:
        rows = rows.filter(
            Q(receipt__number__icontains=term)
            | Q(family__father_name__icontains=term)
            | Q(family__family_name__icontains=term)
            | Q(family__children__given_name__icontains=term)
        ).distinct()
    table = []
    for payment in rows.order_by("payment_date", "id"):
        receipt = getattr(payment, "receipt", None)
        family = payment.family
        name = f"{family.father_name} {family.family_name}" if family is not None else "—"
        receiver = payment.received_by
        shown_receiver = (receiver.get_full_name() or receiver.username) if receiver is not None else "—"
        table.append(
            [
                receipt.number if receipt is not None else "—",
                payment.payment_date.isoformat(),
                name,
                str(payment.amount),
                payment.get_method_display(),
                shown_receiver,
            ]
        )
    return table, method


def collections_report(request):
    start, end = _period(request)
    table, method = _treasury_table(request, start, end)
    summary = treasury_summary((start, end))
    subtitle = f"من {start.isoformat()} إلى {end.isoformat()}"
    blocked = _export(request, "المدفوعات", TREASURY_HEADERS, table, subtitle)
    if blocked is not None:
        return blocked
    return _page(
        request,
        "reports/treasury.html",
        "المدفوعات",
        TREASURY_HEADERS,
        table,
        {
            "active_tab": "treasury",
            "tabs": _tab_bar(request.user, "treasury"),
            "start": start,
            "end": end,
            "total": summary["income_total"],
            "methods": Payment.Method.choices,
            "filter_method": method,
            "filter_q": _term(request),
            "export_pdf_label": UNIFIED_PDF_LABEL,
            "export_csv_label": UNIFIED_CSV_LABEL,
        },
    )


def _staff_table(request):
    role = (request.GET.get("role") or "").strip()
    accounts = User.objects.filter(role__in=STAFF_ROLES)
    if role in STAFF_ROLES:
        accounts = accounts.filter(role=role)
    term = _term(request)
    if term:
        matched_roles = [value for value, label in STAFF_ROLE_CHOICES if term in label]
        query = (
            Q(first_name__icontains=term)
            | Q(last_name__icontains=term)
            | Q(username__icontains=term)
            | Q(email__icontains=term)
            | Q(phone__icontains=term)
        )
        if matched_roles:
            query |= Q(role__in=matched_roles)
        accounts = accounts.filter(query)
    accounts = list(accounts.order_by("role", "first_name", "username"))
    year = current_academic_year()
    assignments = TeacherAssignment.objects.filter(
        status=TeacherAssignment.Status.ACTIVE,
        teacher_id__in=[account.pk for account in accounts],
    ).select_related("subject")
    if year is not None:
        assignments = assignments.filter(academic_year=year)
    subjects = {}
    for row in assignments:
        names = subjects.setdefault(row.teacher_id, [])
        if row.subject.name not in names:
            names.append(row.subject.name)
    table = []
    for account in accounts:
        table.append(
            [
                account.get_full_name() or account.username,
                account.get_role_display(),
                account.phone or "—",
                account.email or "—",
                "، ".join(subjects.get(account.pk, [])) or "—",
                "مفعّل" if account.is_active else "موقوف",
            ]
        )
    return table, role


def staff_report(request):
    table, role = _staff_table(request)
    blocked = _export(request, "كشف الكادر والمعلمين", STAFF_HEADERS, table)
    if blocked is not None:
        return blocked
    return _page(
        request,
        "reports/staff.html",
        "كشف الكادر والمعلمين",
        STAFF_HEADERS,
        table,
        {
            "active_tab": "staff",
            "tabs": _tab_bar(request.user, "staff"),
            "roles": STAFF_ROLE_CHOICES,
            "filter_role": role,
            "filter_q": _term(request),
            "export_pdf_label": UNIFIED_PDF_LABEL,
            "export_csv_label": UNIFIED_CSV_LABEL,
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
            "export_pdf_label": UNIFIED_PDF_LABEL,
            "export_csv_label": UNIFIED_CSV_LABEL,
        },
    )


def coverage_report(request):
    from apps.academics.grading import coverage_rows

    year = current_academic_year()
    headers = ["الصف", "الشعبة", "البرنامج", "المادة", "النقص"]
    table = coverage_rows(year)
    title = "تغطية المعلمين"
    blocked = _export(request, title, headers, table)
    if blocked is not None:
        return blocked
    return _page(
        request,
        "reports/table.html",
        title,
        headers,
        table,
        {
            "export_pdf_label": UNIFIED_PDF_LABEL,
            "export_csv_label": UNIFIED_CSV_LABEL,
        },
    )


def _export(request, title, headers, table, subtitle=""):
    kind = (request.GET.get("format") or "").strip()
    if kind == "csv":
        return _csv(title, headers, table)
    if kind == "pdf":
        return _pdf(title, headers, table, subtitle)
    return None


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
        "export_pdf_label": UNIFIED_PDF_LABEL,
        "export_csv_label": UNIFIED_CSV_LABEL,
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


def _pdf(title, headers, table, subtitle=""):
    _ensure_font()
    buffer = BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=A4)
    width, height = A4
    y = height - 40
    draw_rtl(pdf, get_profile().name_ar, width - 30, y, 16)
    y -= 22
    draw_rtl(pdf, title, width - 30, y, 13)
    if subtitle:
        y -= 16
        draw_rtl(pdf, subtitle, width - 30, y, 10)
    y -= 22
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


_VIEWS = {
    "students": students_report,
    "treasury": collections_report,
    "staff": staff_report,
}
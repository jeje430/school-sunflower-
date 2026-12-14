"""لوحة المصروفات وحساب المدرسة الموحّدة للمدير.

شاشة واحدة تجمع بطاقات الصحة المالية، فلتر السنة والشهر، تسجيل المصروف،
وسجل المصروفات مع تصدير PDF وExcel. المرفق يُخدم من هنا بعد فحص الصلاحية.
"""

import csv
from datetime import date, datetime, timedelta
from io import BytesIO

from django.http import FileResponse, Http404, HttpResponse, HttpResponseNotAllowed
from django.shortcuts import get_object_or_404, redirect, render
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

from apps.academics.models import AcademicYear
from apps.academics.profile import school_today
from apps.finance.balances import ZERO
from apps.finance.expenses import (
    TreasuryError,
    approve_expense,
    cancel_expense,
    record_expense,
    save_category,
)
from apps.finance.files import expense_file_path
from apps.finance.models import Expense, ExpenseCategory
from apps.finance.billing import current_academic_year
from apps.finance.presentation import academic_year_receipts
from apps.finance.receipts import _ensure_font, draw_rtl
from apps.finance.treasury import approval_threshold, save_threshold, threshold_unset, treasury_summary

ARABIC_MONTHS = (
    "يناير",
    "فبراير",
    "مارس",
    "أبريل",
    "مايو",
    "يونيو",
    "يوليو",
    "أغسطس",
    "سبتمبر",
    "أكتوبر",
    "نوفمبر",
    "ديسمبر",
)
EARLIEST = date(2000, 1, 1)


def _date(raw):
    try:
        return datetime.strptime((raw or "").strip(), "%Y-%m-%d").date()
    except ValueError:
        return None


def _banner(user):
    return bool(getattr(user, "role", None) == "admin" and threshold_unset())


def _month_label(key):
    try:
        return f"{ARABIC_MONTHS[int(key[5:7]) - 1]} {key[:4]}"
    except (ValueError, IndexError):
        return key


def _month_start(key):
    """YYYY-MM إلى أول الشهر، أو None إذا كان النص غير صالح."""
    text = (key or "").strip()
    if len(text) != 7 or text[4] != "-":
        return None
    try:
        return date(int(text[:4]), int(text[5:7]), 1)
    except ValueError:
        return None


def _window(request):
    """نافذة العرض من فلتر السنة الدراسية والشهر مع حفظ أرشيف المصروفات بلا حدّ."""
    today = school_today()
    raw_year = (request.GET.get("year") or "").strip()
    year = None
    if raw_year.isdigit():
        year = AcademicYear.objects.filter(pk=int(raw_year)).first()
    if year is not None:
        span_start = year.start_date or date(year.start_year, 1, 1)
        span_end = year.end_date or date(year.start_year + 1, 12, 31)
    else:
        span_start, span_end = EARLIEST, today
    month = _month_start(request.GET.get("month"))
    start, end = span_start, span_end
    if month is not None:
        following = (month + timedelta(days=31)).replace(day=1)
        start = max(span_start, month)
        end = min(span_end, following - timedelta(days=1))
        if start > end:
            start, end = end, start
    if span_start > span_end:
        span_start, span_end = span_end, span_start
    return {
        "year": year,
        "month": month.strftime("%Y-%m") if month is not None else "",
        "span_start": span_start,
        "span_end": span_end,
        "start": start,
        "end": end,
    }


def _ledger_rows(request):
    window = _window(request)
    rows = (
        Expense.objects.select_related("category", "recorded_by")
        .filter(expense_date__range=(window["start"], window["end"]))
    )
    return window, rows


def _ledger_context(request, error=""):
    window, rows = _ledger_rows(request)
    accounting_year = window["year"] or current_academic_year()
    months = [
        {"value": moment.strftime("%Y-%m"), "label": _month_label(moment.strftime("%Y-%m"))}
        for moment in Expense.objects.filter(
            expense_date__range=(window["span_start"], window["span_end"])
        )
        .dates("expense_date", "month", order="DESC")
    ]
    return {
        "active": "expenses",
        "rows": rows,
        "categories": ExpenseCategory.objects.filter(is_active=True),
        "methods": Expense.Method.choices,
        "error": error,
        "years": AcademicYear.objects.all(),
        "year": window["year"],
        "accounting_year": accounting_year,
        "year_receipts": academic_year_receipts(accounting_year),
        "month": window["month"],
        "months": months,
        "summary": treasury_summary((window["start"], window["end"])),
        "today": school_today(),
        "can_approve": request.user.role == "admin",
        "filter_start": window["start"],
        "filter_end": window["end"],
    }


def expenses_page(request):
    error = ""
    if request.method == "POST":
        try:
            record_expense(
                request.user,
                {
                    "expense_date": _date(request.POST.get("expense_date")),
                    "amount": request.POST.get("amount"),
                    "category_id": request.POST.get("category"),
                    "payee": request.POST.get("payee"),
                    "description": request.POST.get("description"),
                    "method": request.POST.get("method"),
                    "reference_number": request.POST.get("reference_number"),
                    "backdate_reason": request.POST.get("backdate_reason"),
                    "attachment": request.FILES.get("attachment"),
                },
                request,
            )
        except TreasuryError as exc:
            error = exc.message
        else:
            return redirect("finance:expenses")
    return render(request, "finance/expenses.html", _ledger_context(request, error))


def expenses_csv(request):
    _window_data, rows = _ledger_rows(request)
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="expenses.csv"'
    response.write("\ufeff")
    writer = csv.writer(response)
    writer.writerow(["التاريخ", "التصنيف", "البيان / الجهة", "طريقة الصرف", "المبلغ", "الحالة"])
    for row in rows:
        writer.writerow([
            row.expense_date.isoformat(),
            row.category.name,
            f"{row.description} — {row.payee}",
            row.get_method_display(),
            row.amount,
            row.display_status,
        ])
    return response


def expenses_pdf(request):
    window, rows = _ledger_rows(request)
    _ensure_font()
    buffer = BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=A4)
    width, height = A4
    y = height - 40
    draw_rtl(pdf, "كشف المصروفات", width - 30, y, 16)
    y -= 24
    draw_rtl(pdf, f"من {window['start'].isoformat()} إلى {window['end'].isoformat()}", width - 30, y, 11)
    y -= 22
    total = ZERO
    for row in rows:
        if row.status == Expense.Status.VALID:
            total += row.amount
        line = (
            f"{row.expense_date.isoformat()} | {row.category.name} | "
            f"{row.description} — {row.payee} | {row.get_method_display()} | {row.amount}"
        )
        draw_rtl(pdf, line, width - 30, y, 10)
        y -= 16
        if y < 50:
            pdf.showPage()
            _ensure_font()
            y = height - 40
    y -= 6
    draw_rtl(pdf, f"إجمالي المصروفات {total}", width - 30, y, 12)
    pdf.save()
    response = HttpResponse(buffer.getvalue(), content_type="application/pdf")
    response["Content-Disposition"] = 'attachment; filename="expenses.pdf"'
    return response


def categories_page(request):
    error = ""
    if request.method == "POST":
        action = request.POST.get("action") or "category"
        try:
            if action == "threshold":
                save_threshold(request.user, request.POST.get("threshold"), request)
            else:
                category = None
                raw_id = (request.POST.get("category_id") or "").strip()
                if raw_id:
                    category = get_object_or_404(ExpenseCategory, pk=raw_id)
                save_category(
                    request.user,
                    request.POST.get("name"),
                    request.POST.get("is_active") == "1",
                    request,
                    category,
                )
        except TreasuryError as exc:
            error = exc.message
        else:
            return redirect("finance:expense_categories")
    return render(
        request,
        "finance/categories.html",
        {
            "active": "expenses",
            "rows": ExpenseCategory.objects.all(),
            "error": error,
            "threshold_unset": _banner(request.user),
            "threshold": approval_threshold(),
        },
    )


def expense_approve(request, pk):
    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])
    expense = get_object_or_404(Expense, pk=pk)
    try:
        approve_expense(request.user, expense, request)
    except TreasuryError as exc:
        return render(
            request,
            "finance/expenses.html",
            _ledger_context(request, exc.message),
            status=400,
        )
    return redirect("finance:expenses")


def expense_cancel(request, pk):
    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])
    expense = get_object_or_404(Expense, pk=pk)
    try:
        cancel_expense(request.user, expense, request.POST.get("reason"), request)
    except TreasuryError as exc:
        return render(
            request,
            "finance/expenses.html",
            _ledger_context(request, exc.message),
            status=400,
        )
    return redirect("finance:expenses")


def expense_file(request, pk):
    expense = get_object_or_404(Expense, pk=pk)
    path = expense_file_path(expense.attachment)
    if path is None:
        raise Http404("المرفق غير موجود.")
    content_type = {
        ".pdf": "application/pdf",
        ".png": "image/png",
        ".jpg": "image/jpeg",
    }.get(path.suffix.lower(), "application/octet-stream")
    handle = path.open("rb")
    response = FileResponse(handle, content_type=content_type)
    response["Content-Disposition"] = f'attachment; filename="expense-{expense.pk}{path.suffix}"'
    response["X-Content-Type-Options"] = "nosniff"
    return response

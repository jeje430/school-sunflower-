"""شاشات المصروفات. المرفق يُخدم من هنا بعد فحص الصلاحية."""

from datetime import datetime

from django.http import FileResponse, Http404, HttpResponseNotAllowed
from django.shortcuts import get_object_or_404, redirect, render

from apps.finance.expenses import (
    TreasuryError,
    approve_expense,
    cancel_expense,
    record_expense,
    save_category,
)
from apps.finance.files import expense_file_path
from apps.finance.models import Expense, ExpenseCategory
from apps.finance.presentation import screen_figures
from apps.finance.treasury import approval_threshold, save_threshold, threshold_unset

def _date(raw):
    try:
        return datetime.strptime((raw or "").strip(), "%Y-%m-%d").date()
    except ValueError:
        return None


def _banner(user):
    return bool(getattr(user, "role", None) == "admin" and threshold_unset())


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
    rows = Expense.objects.select_related("category", "recorded_by").all()
    return render(
        request,
        "finance/expenses.html",
        {
            "active": "expenses",
            "rows": rows,
            "categories": ExpenseCategory.objects.filter(is_active=True),
            "methods": Expense.Method.choices,
            "error": error,
            "threshold_unset": _banner(request.user),
            "threshold": approval_threshold(),
            "can_approve": request.user.role == "admin",
            "kpis": screen_figures(),
        },
    )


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
            _expense_context(request, exc.message),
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
            _expense_context(request, exc.message),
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


def _expense_context(request, error):
    return {
        "active": "expenses",
        "rows": Expense.objects.select_related("category"),
        "categories": ExpenseCategory.objects.filter(is_active=True),
        "methods": Expense.Method.choices,
        "error": error,
        "threshold_unset": _banner(request.user),
        "threshold": approval_threshold(),
        "can_approve": request.user.role == "admin",
        "kpis": screen_figures(),
    }

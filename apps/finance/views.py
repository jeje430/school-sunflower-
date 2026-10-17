"""الرسوم والمدفوعات. الأرقام تُجمع من سجل الطلاب والدفعات."""

from datetime import datetime
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import Q, Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from apps.accounts.views import _admin_or_login
from apps.students.models import Student

from .models import Payment


def _guard(request):
    return _admin_or_login(request)


def _money(value):
    return value if value is not None else Decimal("0")


def _totals():
    """إجمالي المستحق والمحصّل والمتأخر من أعمدة الطالب، بلا أرقام مكتوبة يدويًا."""
    row = Student.objects.aggregate(
        due=Sum("annual_fee"),
        collected=Sum("amount_paid"),
        late=Sum("remaining_amount", filter=Q(remaining_amount__gt=0)),
    )
    return {
        "due_total": _money(row["due"]),
        "collected_total": _money(row["collected"]),
        "late_total": _money(row["late"]),
    }


def _students():
    return Student.objects.order_by("given_name", "father_name", "family_name")


@login_required
def fee_list(request):
    blocked = _guard(request)
    if blocked:
        return blocked
    return render(
        request,
        "finance/fees.html",
        {
            "active": "fees",
            "students": _students(),
            **_totals(),
        },
    )


@login_required
def payment_create(request):
    blocked = _guard(request)
    if blocked:
        return blocked
    students = _students()
    selected = request.GET.get("student", "")
    error = ""
    if request.method == "POST":
        selected = request.POST.get("student", "")
        student = students.filter(pk=selected).first() if str(selected).isdigit() else None
        amount = _amount(request.POST.get("amount", ""))
        paid_on = _date(request.POST.get("paid_on", ""))
        if student is None:
            error = "اختر الطالب."
        elif amount is None:
            error = "اكتب مبلغًا أكبر من صفر."
        elif paid_on is None:
            error = "تاريخ الدفع غير واضح."
        else:
            with transaction.atomic():
                payment = Payment.objects.create(
                    student=student,
                    amount=amount,
                    paid_on=paid_on,
                    note=request.POST.get("note", "").strip(),
                )
                student.apply_payment(amount)
            messages.success(request, f"سُجّلت دفعة {amount} على {student.full_name}.")
            return redirect("finance:receipt", pk=payment.pk)
    return render(
        request,
        "finance/payment_form.html",
        {
            "active": "payments",
            "students": students,
            "selected": selected,
            "today": timezone.localdate().isoformat(),
            "error": error,
        },
    )


@login_required
def payment_list(request):
    blocked = _guard(request)
    if blocked:
        return blocked
    return render(
        request,
        "finance/payments.html",
        {
            "active": "payments",
            "payments": Payment.objects.select_related("student"),
        },
    )


@login_required
def receipt_list(request):
    blocked = _guard(request)
    if blocked:
        return blocked
    return render(
        request,
        "finance/receipts.html",
        {
            "active": "receipts",
            "payments": Payment.objects.select_related("student"),
        },
    )


@login_required
def receipt_detail(request, pk):
    blocked = _guard(request)
    if blocked:
        return blocked
    payment = get_object_or_404(Payment.objects.select_related("student"), pk=pk)
    return render(
        request,
        "finance/receipt.html",
        {"active": "receipts", "payment": payment},
    )


@login_required
def finance_report(request):
    blocked = _guard(request)
    if blocked:
        return blocked
    students = list(_students())
    return render(
        request,
        "finance/report.html",
        {
            "active": "finance_report",
            "settled_count": sum(1 for item in students if item.fee_state == "settled"),
            "partial_count": sum(1 for item in students if item.fee_state == "partial"),
            "unpaid_count": sum(1 for item in students if item.fee_state == "unpaid"),
            **_totals(),
        },
    )


def _amount(value):
    try:
        amount = Decimal((value or "").strip().replace(",", "."))
    except InvalidOperation:
        return None
    if amount <= 0:
        return None
    return amount


def _date(value):
    value = (value or "").strip()
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError:
        return None

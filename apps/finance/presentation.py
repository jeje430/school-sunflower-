"""أرقام تُعرض في رأس الشاشة. الحساب يبقى في دوال الرصيد والصندوق."""

from datetime import date
from decimal import Decimal
from django.db.models import Sum

from apps.academics.profile import school_today

ZERO = Decimal("0.000")


def academic_year_receipts(year):
    """المقبوضات المحصلة والشيكات المعلقة لسنة إيصال محددة."""
    from .models import Payment

    empty = {
        "cash": ZERO,
        "bank_transfer": ZERO,
        "cleared_cheques": ZERO,
        "income_total": ZERO,
        "pending_cheques": ZERO,
    }
    if year is None:
        return empty
    valid = Payment.objects.filter(academic_year=year, status=Payment.Status.VALID)

    def amount(queryset):
        return queryset.aggregate(total=Sum("amount"))["total"] or ZERO

    cash = amount(valid.filter(method=Payment.Method.CASH))
    transfer = amount(valid.filter(method=Payment.Method.TRANSFER))
    cleared_cheques = amount(
        valid.filter(
            method=Payment.Method.CHEQUE,
            cheque_status=Payment.ChequeStatus.CLEARED,
        )
    )
    pending_cheques = amount(
        valid.filter(
            method=Payment.Method.CHEQUE,
            cheque_status=Payment.ChequeStatus.RECEIVED,
        )
    )
    return {
        "cash": cash,
        "bank_transfer": transfer,
        "cleared_cheques": cleared_cheques,
        "income_total": cash + transfer + cleared_cheques,
        "pending_cheques": pending_cheques,
    }


def screen_figures(user=None, year=None):
    """أرقام الرأس للسنة الدراسية النشطة."""
    from apps.accounts.models import User
    from apps.finance.balances import family_balance
    from apps.finance.billing import current_academic_year, family_balances
    from apps.finance.billing_annual_helpers import annual_arrears_summary
    from apps.finance.treasury import treasury_summary

    today = school_today()
    day = treasury_summary(today)
    month = treasury_summary((date(today.year, today.month, 1), today))
    year = year or current_academic_year()
    receipts = academic_year_receipts(year)
    year_collected = receipts["income_total"]
    total_due = ZERO
    if year is not None:
        total_due = annual_arrears_summary(year, today=today)["charged_total"]
    figures = {
        "today": day["income_total"],
        "income_total": year_collected,
        "year_collected": year_collected,
        "year_name": year.name if year is not None else "السنة الدراسية الحالية",
        "pending_cheques": receipts["pending_cheques"],
        "total_due": total_due,
        "arrears": None,
        "month_expense": month["expense_total"],
        "month_income": month["income_total"],
        "month_net": month["net"],
    }
    if user is None or not user.has_role(User.Role.ADMIN):
        return figures
    arrears = ZERO
    if year is not None:
        for row in family_balances():
            if row["family"] is not None:
                arrears += family_balance(row["family"], today).for_year(year.pk).overdue_amount
    figures["arrears"] = arrears
    return figures

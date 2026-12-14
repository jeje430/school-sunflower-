"""دوال مساعدة لحساب المتأخرات سنوياً وقيمة مدفوعة / غير مدفوعة."""

from decimal import Decimal
from .models import Invoice

ZERO = Decimal("0.000")
MONEY = Decimal("0.001")


def _money(val):
    return Decimal(val or 0).quantize(MONEY)


def annual_arrears_summary(academic_year, today=None):
    """يحسب إجمالي المتأخرات، القيمة المدفوعة، والقيمة غير المدفوعة لسنة دراسية محددة."""
    from .balances import invoice_figures

    if academic_year is None:
        return {
            "year": None,
            "charged_total": ZERO,
            "paid_total": ZERO,
            "unpaid_total": ZERO,
            "overdue_total": ZERO,
        }

    charged_total = ZERO
    paid_total = ZERO
    unpaid_total = ZERO
    overdue_total = ZERO

    invoices = Invoice.objects.filter(academic_year=academic_year).select_related("student", "family")
    for inv in invoices:
        charged, paid, remaining, overdue = invoice_figures(inv, today=today)
        charged_total += _money(charged)
        paid_total += _money(paid)
        unpaid_total += _money(remaining)
        overdue_total += _money(overdue)

    return {
        "year": academic_year,
        "charged_total": _money(charged_total),
        "paid_total": _money(paid_total),
        "unpaid_total": _money(unpaid_total),
        "overdue_total": _money(overdue_total),
    }


def student_balances_for_year(academic_year=None):
    """ترجع أرصدة الطلاب مفلترة بسنة دراسية محددة عند تمريرها."""
    from .billing import STATUS_LABELS, invoice_status, money_summary

    qs = Invoice.objects.select_related("student", "academic_year")
    if academic_year is not None:
        qs = qs.filter(academic_year=academic_year)

    rows = []
    for invoice in qs:
        charged, paid, balance = money_summary(invoice)
        rows.append(
            {
                "student": invoice.student,
                "year": invoice.academic_year,
                "charged": charged,
                "paid": paid,
                "balance": balance,
                "status": STATUS_LABELS[invoice_status(invoice)],
                "invoice": invoice,
            }
        )
    return rows
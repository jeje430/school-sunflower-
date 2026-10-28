"""أرقام تُعرض في رأس الشاشة. الحساب يبقى في دوال الرصيد والصندوق."""

from datetime import date
from decimal import Decimal

from apps.academics.profile import school_today

ZERO = Decimal("0.000")


def screen_figures():
    from apps.finance.balances import family_balance
    from apps.finance.billing import family_balances
    from apps.finance.treasury import treasury_summary

    today = school_today()
    day = treasury_summary(today)
    month = treasury_summary((date(today.year, today.month, 1), today))
    charged = ZERO
    paid = ZERO
    arrears = ZERO
    for row in family_balances():
        charged += row["charged"]
        paid += row["paid"]
        if row["family"] is not None:
            arrears += family_balance(row["family"], today).overdue_amount
    rate = ZERO if charged == 0 else (paid / charged * Decimal("100")).quantize(Decimal("0.1"))
    return {
        "today": day["income_total"],
        "arrears": arrears,
        "rate": rate,
        "month_expense": month["expense_total"],
        "month_income": month["income_total"],
        "month_net": month["net"],
    }

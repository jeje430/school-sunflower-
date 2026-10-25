"""شاشات الصندوق: الأرصدة، التحويل، الإقفال، والتقارير."""

import csv
from datetime import datetime
from io import BytesIO

from django.http import HttpResponse, HttpResponseNotAllowed
from django.shortcuts import redirect, render
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

from apps.finance.models import (
    DayClosing,
    DayReopen,
    OpeningBalance,
    TreasuryAdjustment,
    TreasuryTransfer,
)
from apps.finance.receipts import _ensure_font, draw_rtl
from apps.finance.treasury import (
    TreasuryError,
    close_day,
    expected_cash,
    reopen_day,
    set_opening_balance,
    record_adjustment,
    record_transfer,
    threshold_unset,
    treasury_summary,
)


def _date(raw):
    try:
        return datetime.strptime((raw or "").strip(), "%Y-%m-%d").date()
    except ValueError:
        return None


def _period(request):
    from apps.academics.profile import school_today

    today = school_today()
    kind = request.GET.get("span") or "month"
    raw = (request.GET.get("on") or "").strip()
    if kind == "day":
        day = _date(raw) or today
        return day, day, "day", day.isoformat()
    if kind == "year":
        year = int(raw) if raw.isdigit() else today.year
        return datetime(year, 1, 1).date(), datetime(year, 12, 31).date(), "year", str(year)
    month_raw = raw or today.strftime("%Y-%m")
    try:
        start = datetime.strptime(month_raw, "%Y-%m").date()
    except ValueError:
        start = today.replace(day=1)
        month_raw = start.strftime("%Y-%m")
    if start.month == 12:
        end = start.replace(year=start.year + 1, month=1, day=1)
    else:
        end = start.replace(month=start.month + 1, day=1)
    from datetime import timedelta

    return start, end - timedelta(days=1), "month", month_raw


def _banner(user):
    return bool(getattr(user, "role", None) == "admin" and threshold_unset())


def treasury_page(request):
    error = ""
    if request.method == "POST":
        action = request.POST.get("action")
        try:
            _post(request, action)
        except TreasuryError as exc:
            error = exc.message
        else:
            return redirect("finance:treasury")
    start, end, span, token = _period(request)
    summary = treasury_summary((start, end))
    close_on = _date(request.GET.get("close_on")) or end
    return render(
        request,
        "finance/treasury.html",
        {
            "active": "treasury",
            "error": error,
            "summary": summary,
            "span": span,
            "token": token,
            "threshold_unset": _banner(request.user),
            "can_admin": request.user.role == "admin",
            "openings": OpeningBalance.objects.all(),
            "adjustments": TreasuryAdjustment.objects.all()[:30],
            "transfers": TreasuryTransfer.objects.all()[:30],
            "closings": DayClosing.objects.all()[:30],
            "reopens": DayReopen.objects.all()[:30],
            "accounts": OpeningBalance.Account.choices,
            "directions": TreasuryTransfer.Direction.choices,
            "expected": expected_cash(close_on),
            "close_on": close_on,
        },
    )


def _post(request, action):
    if action == "transfer":
        record_transfer(
            request.user,
            _date(request.POST.get("transfer_date")),
            request.POST.get("amount"),
            request.POST.get("direction"),
            request.POST.get("note"),
            request,
        )
        return
    if action == "opening":
        set_opening_balance(
            request.user,
            request.POST.get("account"),
            request.POST.get("amount"),
            _date(request.POST.get("as_of")),
            request,
        )
        return
    if action == "adjustment":
        record_adjustment(
            request.user,
            request.POST.get("account"),
            request.POST.get("amount"),
            _date(request.POST.get("adjustment_date")),
            request.POST.get("reason"),
            request,
        )
        return
    if action == "close":
        close_day(
            request.user,
            _date(request.POST.get("day")),
            request.POST.get("counted"),
            request.POST.get("note"),
            request,
        )
        return
    if action == "reopen":
        reopen_day(
            request.user,
            _date(request.POST.get("day")),
            request.POST.get("reason"),
            request,
        )
        return
    raise TreasuryError("الإجراء غير معروف.")


def treasury_transfer(request):
    return _action_page(request, "transfer")


def treasury_opening(request):
    return _action_page(request, "opening")


def treasury_adjustment(request):
    return _action_page(request, "adjustment")


def treasury_close(request):
    return _action_page(request, "close")


def treasury_reopen(request):
    return _action_page(request, "reopen")


def _action_page(request, action):
    """مسار مستقل للمصفوفة. النموذج على صفحة الصندوق، وهذا المسار يقبل الإرسال."""
    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])
    try:
        _post(request, action)
    except TreasuryError as exc:
        start, end, span, token = _period(request)
        return render(
            request,
            "finance/treasury.html",
            {
                "active": "treasury",
                "error": exc.message,
                "summary": treasury_summary((start, end)),
                "span": span,
                "token": token,
                "threshold_unset": _banner(request.user),
                "can_admin": request.user.role == "admin",
                "openings": OpeningBalance.objects.all(),
                "adjustments": TreasuryAdjustment.objects.all()[:30],
                "transfers": TreasuryTransfer.objects.all()[:30],
                "closings": DayClosing.objects.all()[:30],
                "reopens": DayReopen.objects.all()[:30],
                "accounts": OpeningBalance.Account.choices,
                "directions": TreasuryTransfer.Direction.choices,
                "expected": expected_cash(end),
                "close_on": end,
            },
            status=400,
        )
    return redirect("finance:treasury")


def treasury_csv(request):
    start, end, _span, _token = _period(request)
    summary = treasury_summary((start, end))
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="treasury.csv"'
    response.write("\ufeff")
    writer = csv.writer(response)
    writer.writerow(["من", "إلى", "دخل نقدي", "دخل تحويل", "صكوك محصلة", "قيد التحصيل", "صكوك مرتجعة", "مصروف", "النتيجة", "الصندوق", "المصرف"])
    writer.writerow([
        summary["start"].isoformat(),
        summary["end"].isoformat(),
        summary["income"]["cash"],
        summary["income"]["bank_transfer"],
        summary["income"]["cheque"],
        summary["pending_cheques"],
        summary["bounced_cheques"],
        summary["expense_total"],
        summary["net"],
        summary["cash_balance"],
        summary["bank_balance"],
    ])
    writer.writerow(["التصنيف", "المصروف"])
    for row in summary["expenses_by_category"]:
        writer.writerow([row["name"], row["total"]])
    writer.writerow(["التسويات"])
    for row in TreasuryAdjustment.objects.filter(
        adjustment_date__gte=start,
        adjustment_date__lte=end,
    ):
        writer.writerow([row.adjustment_date.isoformat(), row.get_account_display(), row.amount, row.reason])
    return response


def treasury_pdf(request):
    start, end, _span, _token = _period(request)
    summary = treasury_summary((start, end))
    _ensure_font()
    buffer = BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=A4)
    width, height = A4
    y = height - 40
    draw_rtl(pdf, "تقرير الصندوق", width - 30, y, 16)
    y -= 28
    lines = [
        f"من {summary['start'].isoformat()} إلى {summary['end'].isoformat()}",
        f"الدخل {summary['income_total']} المصروف {summary['expense_total']} النتيجة {summary['net']}",
        f"الصندوق {summary['cash_balance']} المصرف {summary['bank_balance']}",
        f"قيد التحصيل {summary['pending_cheques']} مرتجع {summary['bounced_cheques']}",
    ]
    for row in summary["expenses_by_category"]:
        lines.append(f"{row['name']} {row['total']}")
    for row in TreasuryAdjustment.objects.filter(adjustment_date__gte=start, adjustment_date__lte=end):
        lines.append(f"تسوية {row.get_account_display()} {row.amount} {row.reason}")
    for line in lines:
        draw_rtl(pdf, line, width - 30, y, 11)
        y -= 18
        if y < 40:
            pdf.showPage()
            _ensure_font()
            y = height - 40
    pdf.save()
    payload = buffer.getvalue()
    response = HttpResponse(payload, content_type="application/pdf")
    response["Content-Disposition"] = 'attachment; filename="treasury.pdf"'
    return response

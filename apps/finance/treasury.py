"""ملخص الصندوق والمصرف. كل الشاشات والتقارير تمر من treasury_summary."""

from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from apps.academics.audit import write_audit
from apps.academics.models import SchoolSetting
from apps.academics.profile import school_today, school_zone
from apps.finance.balances import ZERO, _money

THRESHOLD_KEY = "expense_approval_threshold"


class TreasuryError(Exception):
    def __init__(self, message):
        self.message = message
        super().__init__(message)


class DayClosed(TreasuryError):
    def __init__(self, day):
        self.day = day
        super().__init__("هذا اليوم مقفل. إعادة الفتح للمدير بسبب.")


def school_day(moment):
    """تاريخ المدرسة لحظة تحصيل الصك، لا تاريخ استلامه."""
    if isinstance(moment, datetime):
        if timezone.is_naive(moment):
            moment = timezone.make_aware(moment, school_zone())
        return moment.astimezone(school_zone()).date()
    if isinstance(moment, date):
        return moment
    raise TreasuryError("التاريخ غير مفهوم.")


def period_bounds(period):
    """يوم واحد، أو زوج (بداية، نهاية) شامل."""
    if isinstance(period, tuple) and len(period) == 2:
        start, end = period
        if start > end:
            raise TreasuryError("بداية الفترة بعد نهايتها.")
        return start, end
    if isinstance(period, date):
        return period, period
    raise TreasuryError("الفترة غير مفهومة.")


def approval_threshold():
    """None حتى يحفظ المدير حدًا. لا مبلغ افتراضي في الكود."""
    row = SchoolSetting.objects.filter(key=THRESHOLD_KEY).first()
    if row is None or not (row.value or "").strip():
        return None
    try:
        return _money(row.value)
    except (InvalidOperation, ValueError):
        return None


def threshold_unset():
    return approval_threshold() is None


def day_is_closed(day):
    from apps.finance.models import DayClosing, DayReopen

    closing = DayClosing.objects.filter(day=day).order_by("-id").first()
    if closing is None:
        return False
    return not DayReopen.objects.filter(day=day, reopened_at__gt=closing.closed_at).exists()


def assert_day_open(day):
    if day_is_closed(day):
        raise DayClosed(day)


def _last_effective_close(before):
    from apps.finance.models import DayClosing, DayReopen

    closings = DayClosing.objects.filter(day__lt=before).order_by("-day", "-id")
    seen = set()
    for closing in closings:
        if closing.day in seen:
            continue
        seen.add(closing.day)
        reopened = DayReopen.objects.filter(day=closing.day, reopened_at__gt=closing.closed_at).exists()
        if not reopened:
            return closing
    return None


def _parse_money(value):
    try:
        return _money(value)
    except (InvalidOperation, TypeError, ValueError):
        raise TreasuryError("المبلغ غير مفهوم.") from None


def _sum(values):
    total = ZERO
    for value in values:
        total += _money(value)
    return total


def _posted_refunds(start, end, methods):
    from apps.finance.models import Refund

    rows = Refund.objects.filter(status=Refund.Status.POSTED, method__in=methods)
    if start is not None:
        rows = rows.filter(refund_date__gte=start)
    if end is not None:
        rows = rows.filter(refund_date__lte=end)
    return _sum(rows.values_list("amount", flat=True))


def _cash_movements(start, end):
    """حركة النقد بين تاريخين شاملين. start=None يعني من بداية السجلات."""
    from apps.finance.models import (
        Expense,
        OpeningBalance,
        Payment,
        Refund,
        TreasuryAdjustment,
        TreasuryTransfer,
    )

    payments = Payment.objects.filter(
        status=Payment.Status.VALID,
        method=Payment.Method.CASH,
    )
    expenses = Expense.objects.filter(
        status=Expense.Status.VALID,
        method=Expense.Method.CASH,
    )
    adjustments = TreasuryAdjustment.objects.filter(account=OpeningBalance.Account.CASH)
    incoming = TreasuryTransfer.objects.filter(direction=TreasuryTransfer.Direction.BANK_TO_CASH)
    outgoing = TreasuryTransfer.objects.filter(direction=TreasuryTransfer.Direction.CASH_TO_BANK)
    if start is not None:
        payments = payments.filter(payment_date__gte=start)
        expenses = expenses.filter(expense_date__gte=start)
        adjustments = adjustments.filter(adjustment_date__gte=start)
        incoming = incoming.filter(transfer_date__gte=start)
        outgoing = outgoing.filter(transfer_date__gte=start)
    if end is not None:
        payments = payments.filter(payment_date__lte=end)
        expenses = expenses.filter(expense_date__lte=end)
        adjustments = adjustments.filter(adjustment_date__lte=end)
        incoming = incoming.filter(transfer_date__lte=end)
        outgoing = outgoing.filter(transfer_date__lte=end)
    return (
        _sum(payments.values_list("amount", flat=True))
        + _sum(adjustments.values_list("amount", flat=True))
        + _sum(incoming.values_list("amount", flat=True))
        - _sum(expenses.values_list("amount", flat=True))
        - _sum(outgoing.values_list("amount", flat=True))
        - _posted_refunds(start, end, (Refund.Method.CASH,))
    )


def _bank_payments(start, end):
    from apps.finance.models import Payment

    rows = Payment.objects.filter(
        status=Payment.Status.VALID,
        method=Payment.Method.TRANSFER,
    )
    if start is not None:
        rows = rows.filter(payment_date__gte=start)
    if end is not None:
        rows = rows.filter(payment_date__lte=end)
    return _sum(rows.values_list("amount", flat=True))


def _cleared_cheques(start, end):
    """الصك المحصّل يدخل المصرف يوم تحصيله. المستلم والمرتجع لا يدخلان."""
    from apps.finance.models import Payment

    total = ZERO
    rows = Payment.objects.filter(
        status=Payment.Status.VALID,
        method=Payment.Method.CHEQUE,
        cheque_status=Payment.ChequeStatus.CLEARED,
    )
    for payment in rows.iterator():
        when = school_day(payment.cleared_at) if payment.cleared_at else payment.payment_date
        if start is not None and when < start:
            continue
        if end is not None and when > end:
            continue
        total += _money(payment.amount)
    return total


def _cheque_bucket(status, start, end):
    from apps.finance.models import Payment

    rows = Payment.objects.filter(
        status=Payment.Status.VALID,
        method=Payment.Method.CHEQUE,
        cheque_status=status,
    )
    if start is not None:
        rows = rows.filter(payment_date__gte=start)
    if end is not None:
        rows = rows.filter(payment_date__lte=end)
    return _sum(rows.values_list("amount", flat=True))


def _bank_expenses(start, end):
    from apps.finance.models import Expense

    rows = Expense.objects.filter(
        status=Expense.Status.VALID,
        method__in=(Expense.Method.TRANSFER, Expense.Method.CHEQUE),
    )
    if start is not None:
        rows = rows.filter(expense_date__gte=start)
    if end is not None:
        rows = rows.filter(expense_date__lte=end)
    return _sum(rows.values_list("amount", flat=True))


def _bank_transfers(start, end):
    from apps.finance.models import TreasuryTransfer

    incoming = TreasuryTransfer.objects.filter(direction=TreasuryTransfer.Direction.CASH_TO_BANK)
    outgoing = TreasuryTransfer.objects.filter(direction=TreasuryTransfer.Direction.BANK_TO_CASH)
    if start is not None:
        incoming = incoming.filter(transfer_date__gte=start)
        outgoing = outgoing.filter(transfer_date__gte=start)
    if end is not None:
        incoming = incoming.filter(transfer_date__lte=end)
        outgoing = outgoing.filter(transfer_date__lte=end)
    return _sum(incoming.values_list("amount", flat=True)) - _sum(outgoing.values_list("amount", flat=True))


def _bank_adjustments(start, end):
    from apps.finance.models import OpeningBalance, TreasuryAdjustment

    rows = TreasuryAdjustment.objects.filter(account=OpeningBalance.Account.BANK)
    if start is not None:
        rows = rows.filter(adjustment_date__gte=start)
    if end is not None:
        rows = rows.filter(adjustment_date__lte=end)
    return _sum(rows.values_list("amount", flat=True))


def _opening_amount(account, end):
    from apps.finance.models import OpeningBalance

    row = OpeningBalance.objects.filter(account=account).first()
    if row is None or (end is not None and row.as_of > end):
        return ZERO, None
    return _money(row.amount), row.as_of


def cash_balance(end):
    opening, as_of = _opening_amount("cash", end)
    start = as_of
    return opening + _cash_movements(start, end)


def bank_balance(end):
    from apps.finance.models import Refund

    opening, as_of = _opening_amount("bank", end)
    return (
        opening
        + _bank_payments(as_of, end)
        + _cleared_cheques(as_of, end)
        + _bank_adjustments(as_of, end)
        + _bank_transfers(as_of, end)
        - _bank_expenses(as_of, end)
        - _posted_refunds(as_of, end, (Refund.Method.TRANSFER, Refund.Method.CHEQUE))
    )


def expected_cash(day):
    """آخر مبلغ معدود، أو الرصيد الافتتاحي، زائد حركة النقد حتى هذا اليوم."""
    previous = _last_effective_close(day)
    if previous is not None:
        return _money(previous.counted_cash) + _cash_movements(previous.day + _one_day(), day)
    opening, as_of = _opening_amount("cash", day)
    return opening + _cash_movements(as_of, day)


def _one_day():
    from datetime import timedelta

    return timedelta(days=1)


UNALLOCATED = "غير موزّع"


def _income_payments(start, end):
    """نفس الدفعات التي تدخل دخل الصندوق: نقد وتحويل بتاريخهما، وصك يوم تحصيله."""
    from apps.finance.models import Payment

    rows = Payment.objects.filter(status=Payment.Status.VALID).prefetch_related(
        "allocations__installment__invoice__student__school_class",
        "allocations__installment__line__fee_item__fee_type",
    )
    dated = list(
        rows.filter(
            method__in=(Payment.Method.CASH, Payment.Method.TRANSFER),
            payment_date__gte=start,
            payment_date__lte=end,
        )
    )
    for payment in rows.filter(method=Payment.Method.CHEQUE, cheque_status=Payment.ChequeStatus.CLEARED):
        when = school_day(payment.cleared_at) if payment.cleared_at else payment.payment_date
        if start <= when <= end:
            dated.append(payment)
    return dated


def _pack_groups(bucket, loose):
    rows = [{"name": name, "total": total} for name, total in sorted(bucket.items())]
    if loose != ZERO:
        rows.append({"name": UNALLOCATED, "total": loose})
    return rows


def _income_groups(start, end):
    """تقسيم الدخل على الصف ونوع الرسم. غير الموزَّع، مثل رصيد العائلة الزائد، صف مستقل."""
    by_class = {}
    by_fee = {}
    loose_class = ZERO
    loose_fee = ZERO
    for payment in _income_payments(start, end):
        on_class = ZERO
        on_fee = ZERO
        for row in payment.allocations.all():
            amount = _money(row.amount)
            if row.is_reversal or amount == ZERO:
                continue
            if amount < ZERO:
                continue
            student = row.installment.invoice.student
            class_name = student.school_class.name if student.school_class_id else ""
            fee_name = ""
            line = row.installment.line
            if line is not None and line.fee_item_id and line.fee_item.fee_type_id:
                fee_name = line.fee_item.fee_type.name
            if class_name:
                by_class[class_name] = _money(by_class.get(class_name, ZERO) + amount)
                on_class = _money(on_class + amount)
            if fee_name:
                by_fee[fee_name] = _money(by_fee.get(fee_name, ZERO) + amount)
                on_fee = _money(on_fee + amount)
        loose_class = _money(loose_class + _money(payment.amount) - on_class)
        loose_fee = _money(loose_fee + _money(payment.amount) - on_fee)
    return _pack_groups(by_class, loose_class), _pack_groups(by_fee, loose_fee)


def treasury_start_date():
    """أقدم رصيد افتتاحي. لا نعدّ أيامًا قبله."""
    from apps.finance.models import OpeningBalance

    dates = list(OpeningBalance.objects.values_list("as_of", flat=True))
    if not dates:
        return None
    return min(dates)


def unclosed_school_days(today=None):
    """أيام الدراسة غير المقفلة من تاريخ الافتتاح حتى أمس. None إذا لم يُحدَّد افتتاح."""
    from datetime import timedelta

    from apps.students.attendance import is_school_day

    today = today or school_today()
    start = treasury_start_date()
    if start is None:
        return None
    days = []
    cursor = start
    while cursor < today:
        if is_school_day(cursor) and not day_is_closed(cursor):
            days.append(cursor)
        cursor += timedelta(days=1)
    return days


def treasury_summary(period):
    """الدخل والمصروف والنتيجة ورصيدا الصندوق والمصرف حتى نهاية الفترة."""
    from apps.finance.models import Expense, Payment

    start, end = period_bounds(period)
    income_cash = _cash_income(start, end)
    income_transfer = _bank_payments(start, end)
    income_cheque = _cleared_cheques(start, end)
    income_total = income_cash + income_transfer + income_cheque
    by_category = []
    categories = (
        Expense.objects.filter(
            status=Expense.Status.VALID,
            expense_date__gte=start,
            expense_date__lte=end,
        )
        .values("category_id", "category__name")
        .order_by("category__name")
    )
    seen = set()
    for row in categories:
        if row["category_id"] in seen:
            continue
        seen.add(row["category_id"])
        amount = _sum(
            Expense.objects.filter(
                status=Expense.Status.VALID,
                category_id=row["category_id"],
                expense_date__gte=start,
                expense_date__lte=end,
            ).values_list("amount", flat=True)
        )
        by_category.append({"name": row["category__name"], "total": amount})
    by_method = {}
    for method in (Expense.Method.CASH, Expense.Method.TRANSFER, Expense.Method.CHEQUE):
        by_method[method] = _sum(
            Expense.objects.filter(
                status=Expense.Status.VALID,
                method=method,
                expense_date__gte=start,
                expense_date__lte=end,
            ).values_list("amount", flat=True)
        )
    expense_total = by_method[Expense.Method.CASH] + by_method[Expense.Method.TRANSFER] + by_method[Expense.Method.CHEQUE]
    from apps.finance.models import Refund

    refunds_by_method = {
        method: _posted_refunds(start, end, (method,))
        for method in (Refund.Method.CASH, Refund.Method.TRANSFER, Refund.Method.CHEQUE)
    }
    refund_total = refunds_by_method[Refund.Method.CASH] + refunds_by_method[Refund.Method.TRANSFER] + refunds_by_method[Refund.Method.CHEQUE]
    income_by_class, income_by_fee_type = _income_groups(start, end)
    return {
        "start": start,
        "end": end,
        "income": {
            "cash": income_cash,
            "bank_transfer": income_transfer,
            "cheque": income_cheque,
        },
        "income_total": income_total,
        "income_by_class": income_by_class,
        "income_by_fee_type": income_by_fee_type,
        "pending_cheques": _cheque_bucket(Payment.ChequeStatus.RECEIVED, start, end),
        "bounced_cheques": _cheque_bucket(Payment.ChequeStatus.BOUNCED, start, end),
        "expenses_by_category": by_category,
        "expenses_by_method": by_method,
        "expense_total": expense_total,
        "refunds_by_method": refunds_by_method,
        "refund_total": refund_total,
        "net": income_total - expense_total - refund_total,
        "cash_balance": cash_balance(end),
        "bank_balance": bank_balance(end),
    }


def _cash_income(start, end):
    from apps.finance.models import Payment

    rows = Payment.objects.filter(
        status=Payment.Status.VALID,
        method=Payment.Method.CASH,
        payment_date__gte=start,
        payment_date__lte=end,
    )
    return _sum(rows.values_list("amount", flat=True))


def _guard_open(day):
    try:
        assert_day_open(day)
    except DayClosed as exc:
        raise TreasuryError(exc.message) from exc


@transaction.atomic
def set_opening_balance(user, account, amount, as_of, request):
    from apps.accounts.models import User
    from apps.finance.models import OpeningBalance

    if getattr(user, "role", None) != User.Role.ADMIN:
        raise TreasuryError("الرصيد الافتتاحي للمدير فقط.")
    if as_of is None:
        raise TreasuryError("التاريخ مطلوب.")
    if as_of > school_today():
        raise TreasuryError("تاريخ الرصيد الافتتاحي لا يكون في المستقبل.")
    if OpeningBalance.objects.filter(account=account).exists():
        raise TreasuryError("الرصيد الافتتاحي مُسجّل. التصحيح تسوية جديدة بسبب.")
    if account not in OpeningBalance.Account.values:
        raise TreasuryError("الحساب غير معروف.")
    amount = _parse_money(amount)
    row = OpeningBalance.objects.create(
        account=account,
        amount=amount,
        as_of=as_of,
        recorded_by=user,
    )
    write_audit(
        user,
        "set_opening_balance",
        "treasury_openings",
        row.pk,
        old_value={},
        new_value={"account": account, "amount": str(amount), "as_of": as_of.isoformat()},
        request=request,
    )
    return row


@transaction.atomic
def record_adjustment(user, account, amount, adjustment_date, reason, request):
    from apps.accounts.models import User
    from apps.finance.models import OpeningBalance, TreasuryAdjustment

    if getattr(user, "role", None) != User.Role.ADMIN:
        raise TreasuryError("التسوية للمدير فقط.")
    reason = (reason or "").strip()
    if not reason:
        raise TreasuryError("التسوية تحتاج سببًا.")
    if adjustment_date is None:
        raise TreasuryError("التاريخ مطلوب.")
    if adjustment_date > school_today():
        raise TreasuryError("تاريخ التسوية لا يكون في المستقبل.")
    _guard_open(adjustment_date)
    if account not in OpeningBalance.Account.values:
        raise TreasuryError("الحساب غير معروف.")
    amount = _parse_money(amount)
    if amount == ZERO:
        raise TreasuryError("مبلغ التسوية لا يكون صفرًا.")
    row = TreasuryAdjustment.objects.create(
        account=account,
        amount=amount,
        adjustment_date=adjustment_date,
        reason=reason,
        recorded_by=user,
    )
    write_audit(
        user,
        "treasury_adjustment",
        "treasury_adjustments",
        row.pk,
        old_value={},
        new_value={
            "account": account,
            "amount": str(amount),
            "date": adjustment_date.isoformat(),
            "reason": reason,
        },
        request=request,
    )
    return row


@transaction.atomic
def record_transfer(user, transfer_date, amount, direction, note, request):
    from apps.accounts.models import User
    from apps.finance.models import TreasuryTransfer

    if getattr(user, "role", None) not in (User.Role.ADMIN, User.Role.FINANCE):
        raise TreasuryError("تحويل الخزينة للمدير والحسابات.")
    if transfer_date is None:
        raise TreasuryError("التاريخ مطلوب.")
    if transfer_date > school_today():
        raise TreasuryError("تاريخ التحويل لا يكون في المستقبل.")
    _guard_open(transfer_date)
    if direction not in TreasuryTransfer.Direction.values:
        raise TreasuryError("اتجاه التحويل غير معروف.")
    amount = _parse_money(amount)
    if amount <= ZERO:
        raise TreasuryError("مبلغ التحويل أكبر من صفر.")
    row = TreasuryTransfer.objects.create(
        transfer_date=transfer_date,
        amount=amount,
        direction=direction,
        note=(note or "").strip(),
        recorded_by=user,
    )
    write_audit(
        user,
        "treasury_transfer",
        "treasury_transfers",
        row.pk,
        old_value={},
        new_value={
            "date": transfer_date.isoformat(),
            "amount": str(amount),
            "direction": direction,
        },
        request=request,
    )
    return row


@transaction.atomic
def close_day(user, day, counted, note, request):
    from apps.accounts.models import User
    from apps.finance.models import DayClosing

    if getattr(user, "role", None) not in (User.Role.ADMIN, User.Role.FINANCE):
        raise TreasuryError("إقفال الصندوق للمدير والحسابات.")
    if day is None:
        raise TreasuryError("التاريخ مطلوب.")
    if day > school_today():
        raise TreasuryError("لا يُقفل يوم لم يأتِ.")
    if day_is_closed(day):
        raise TreasuryError("هذا اليوم مقفل بالفعل.")
    expected = expected_cash(day)
    counted = _parse_money(counted)
    difference = counted - expected
    note = (note or "").strip()
    if difference != ZERO and not note:
        raise TreasuryError("الفرق بين المعدود والمتوقع يحتاج ملاحظة.")
    row = DayClosing.objects.create(
        day=day,
        expected_cash=expected,
        counted_cash=counted,
        difference=difference,
        note=note,
        closed_by=user,
    )
    write_audit(
        user,
        "close_day",
        "day_closings",
        row.pk,
        old_value={},
        new_value={
            "day": day.isoformat(),
            "expected": str(expected),
            "counted": str(counted),
            "difference": str(difference),
            "note": note,
        },
        request=request,
    )
    return row


@transaction.atomic
def reopen_day(user, day, reason, request):
    from apps.accounts.models import User
    from apps.finance.models import DayReopen

    if getattr(user, "role", None) != User.Role.ADMIN:
        raise TreasuryError("إعادة فتح اليوم للمدير فقط.")
    reason = (reason or "").strip()
    if not reason:
        raise TreasuryError("إعادة الفتح تحتاج سببًا.")
    if day is None:
        raise TreasuryError("التاريخ مطلوب.")
    if not day_is_closed(day):
        raise TreasuryError("هذا اليوم مفتوح.")
    row = DayReopen.objects.create(day=day, reason=reason, reopened_by=user)
    write_audit(
        user,
        "reopen_day",
        "day_reopens",
        row.pk,
        old_value={"closed": True},
        new_value={"day": day.isoformat(), "reason": reason, "closed": False},
        request=request,
    )
    return row


def save_threshold(user, raw, request):
    from apps.accounts.models import User

    if getattr(user, "role", None) != User.Role.ADMIN:
        raise TreasuryError("حد الموافقة للمدير فقط.")
    text = (raw or "").strip()
    old = SchoolSetting.objects.filter(key=THRESHOLD_KEY).first()
    old_value = old.value if old else ""
    if not text:
        if old is not None:
            old.delete()
        write_audit(
            user,
            "expense_threshold",
            "school_settings",
            0,
            old_value={"value": old_value},
            new_value={"value": ""},
            request=request,
        )
        return None
    try:
        amount = _money(text)
    except (InvalidOperation, ValueError):
        raise TreasuryError("حد الموافقة مبلغ غير مفهوم.")
    if amount < ZERO:
        raise TreasuryError("حد الموافقة لا يكون سالبًا.")
    row, _created = SchoolSetting.objects.update_or_create(
        key=THRESHOLD_KEY,
        defaults={"value": str(amount)},
    )
    write_audit(
        user,
        "expense_threshold",
        "school_settings",
        row.pk,
        old_value={"value": old_value},
        new_value={"value": str(amount)},
        request=request,
    )
    return amount

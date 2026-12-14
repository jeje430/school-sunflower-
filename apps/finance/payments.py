"""تسجيل الدفعة وتوزيعها وإلغاؤها. الدفعة نفسها لا تُعدَّل."""

from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.utils import timezone

from apps.academics.audit import write_audit
from apps.academics.profile import school_today
from apps.accounts.models import User

from .balances import _money, backdate_limit_days, family_balance, open_installments
from .models import Payment, PaymentAllocation, Receipt, ReceiptCounter
from .words import amount_in_words


class PaymentError(Exception):
    def __init__(self, message):
        super().__init__(message)
        self.message = message


def parse_amount(raw):
    text = (raw or "").strip().replace(",", ".")
    if not text:
        raise PaymentError("اكتب المبلغ.")
    try:
        amount = Decimal(text)
    except InvalidOperation:
        raise PaymentError("المبلغ غير صالح.")
    amount = _money(amount)
    if amount <= 0:
        raise PaymentError("المبلغ يجب أن يكون أكبر من صفر.")
    return amount


def date_problem(user, payment_date, reason):
    today = school_today()
    if payment_date is None:
        return "اختر تاريخ الدفعة."
    if payment_date > today:
        return "تاريخ الدفعة لا يكون في المستقبل."
    if (today - payment_date).days > backdate_limit_days():
        if getattr(user, "role", "") != User.Role.ADMIN:
            return "تجاوز تاريخ الدفعة المدة المسموحة. المدير فقط يسجله مع سبب."
        if not (reason or "").strip():
            return "تسجيل تاريخ قديم يحتاج سببًا."
    return ""


def can_record(user):
    return user.has_role(User.Role.ADMIN, User.Role.GENERAL_STAFF, User.Role.FINANCE)


def can_adjust(user):
    return getattr(user, "role", "") == User.Role.ADMIN


def _chosen_id(value, label):
    if value in (None, ""):
        return None
    if not str(value).isdigit():
        raise PaymentError(f"{label} غير صالح.")
    return int(value)


def plan_slices(family, amount, student_id=None, installment_id=None, installment_ids=None):
    """بنود مختارة أولًا، وإلا الأقدم بحسب بند السداد (قيد ثم زي وكتب ثم دراسية)."""
    rows = open_installments(family)
    installment_id = _chosen_id(installment_id, "القسط")
    student_id = _chosen_id(student_id, "الطالب")
    chosen = []
    for raw in installment_ids or []:
        value = _chosen_id(raw, "القسط")
        if value is not None and value not in chosen:
            chosen.append(value)
    if installment_id:
        if not any(item.id == installment_id and item.invoice.family_id == family.id for item, _room in rows):
            raise PaymentError("القسط مسدّد أو لا يخص هذه العائلة.")
        rows = [row for row in rows if row[0].id == installment_id] + [
            row for row in rows if row[0].id != installment_id
        ]
    elif chosen:
        picked = set(chosen)
        if not any(item.id in picked and item.invoice.family_id == family.id for item, _room in rows):
            raise PaymentError("البند مسدّد أو لا يخص هذه العائلة.")
        rows = [row for row in rows if row[0].id in picked] + [
            row for row in rows if row[0].id not in picked
        ]
    elif student_id:
        if not family.children.filter(pk=student_id).exists():
            raise PaymentError("الطالب لا يخص هذه العائلة.")
        rows = [row for row in rows if row[0].invoice.student_id == student_id] + [
            row for row in rows if row[0].invoice.student_id != student_id
        ]
    left = _money(amount)
    slices = []
    for installment, room in rows:
        if left <= 0:
            break
        take = room if left > room else left
        slices.append(
            {
                "installment": installment,
                "amount": _money(take),
                "student_name": installment.invoice.student.full_name,
                "due_date": installment.due_date,
                "year_name": installment.invoice.academic_year.name,
            }
        )
        left = _money(left - take)
    return slices, left


def _method_fields(method, data):
    if method == Payment.Method.CASH:
        return {}
    if method == Payment.Method.TRANSFER:
        reference = (data.get("reference_number") or "").strip()
        sender = (data.get("sender_name") or "").strip()
        if not reference or not sender:
            raise PaymentError("التحويل يحتاج رقم المرجع واسم المصرف أو المُرسل.")
        return {"reference_number": reference, "sender_name": sender}
    if method == Payment.Method.CHEQUE:
        number = (data.get("cheque_number") or "").strip()
        bank = (data.get("cheque_bank") or "").strip()
        cheque_date = data.get("cheque_date")
        if not number or not bank or cheque_date is None:
            raise PaymentError("الصك يحتاج رقمه ومصرفه وتاريخه.")
        return {
            "cheque_number": number,
            "cheque_bank": bank,
            "cheque_date": cheque_date,
            "cheque_status": Payment.ChequeStatus.RECEIVED,
        }
    raise PaymentError("طريقة الدفع غير معروفة.")


def next_receipt_sequence(year):
    """قفل صف العداد حتى لا يأخذ أمينان الرقم نفسه."""
    with transaction.atomic():
        ReceiptCounter.objects.get_or_create(academic_year=year, defaults={"last_value": 0})
        counter = ReceiptCounter.objects.select_for_update().get(academic_year=year)
        counter.last_value += 1
        counter.save(update_fields=["last_value"])
        return counter.last_value


def format_receipt_number(year, sequence):
    from .balances import receipt_number_format

    pattern = receipt_number_format()
    try:
        return pattern.format(year=year.start_year, seq=sequence)
    except (KeyError, ValueError, IndexError):
        return f"SS-{year.start_year}-{sequence:06d}"


def _receiver_name(user):
    return (user.get_full_name() or "").strip() or user.username


@transaction.atomic
def record_payment(user, family, year, amount, method, payment_date, data, request):
    if not can_record(user):
        raise PaymentError("تسجيل الدفعة للمدير والحسابات فقط.")
    if family is None or year is None:
        raise PaymentError("اختر العائلة. السنة الدراسية مطلوبة لرقم الإيصال.")
    problem = date_problem(user, payment_date, data.get("backdate_reason"))
    if problem:
        raise PaymentError(problem)
    from apps.finance.treasury import DayClosed, assert_day_open

    try:
        assert_day_open(payment_date)
    except DayClosed as exc:
        raise PaymentError(str(exc)) from exc
    amount = _money(amount)
    # رقم الإيصال من عداد السنة التي تُسجَّل فيها الدفعة، وهي السنة الحالية.
    # دفع فاتورة سنة سابقة لا يأخذ رقمها ولا يعيد استخدام رقم ولا يترك فراغًا في عداد السنة الحالية.
    from apps.finance.billing import current_academic_year

    recording_year = current_academic_year() or year
    extras = _method_fields(method, data)
    student_id = data.get("student_id") or None
    installment_id = data.get("installment_id") or None
    installment_ids = data.get("installment_ids") or None
    slices, credit = plan_slices(family, amount, student_id, installment_id, installment_ids)
    payment = Payment(
        family=family,
        academic_year=recording_year,
        amount=amount,
        method=method,
        payment_date=payment_date,
        received_by=user,
        notes=(data.get("notes") or "").strip(),
        backdate_reason=(data.get("backdate_reason") or "").strip(),
        status=Payment.Status.VALID,
        **extras,
    )
    payment.save()
    for piece in slices:
        PaymentAllocation.objects.create(
            payment=payment,
            installment=piece["installment"],
            amount=piece["amount"],
        )
    sequence = next_receipt_sequence(recording_year)
    number = format_receipt_number(recording_year, sequence)
    balance = family_balance(family)
    receipt = Receipt.objects.create(
        payment=payment,
        academic_year=recording_year,
        number=number,
        sequence=sequence,
        balance_after=balance.remaining,
        receiver_name=_receiver_name(user),
    )
    write_audit(
        user,
        "record_payment",
        "payments",
        payment.pk,
        old_value=None,
        new_value={
            "amount": str(payment.amount),
            "method": payment.method,
            "payment_date": str(payment.payment_date),
            "status": payment.status,
            "credit": str(credit),
            "allocations": [
                {"installment": piece["installment"].pk, "amount": str(piece["amount"])} for piece in slices
            ],
            "receipt": receipt.number,
            "balance_after": str(balance.remaining),
            "words": amount_in_words(amount),
        },
        request=request,
    )
    return payment


def _reverse_allocations(payment):
    for row in payment.allocations.filter(is_reversal=False):
        if row.reversals.exists():
            continue
        PaymentAllocation.objects.create(
            payment=payment,
            installment=row.installment,
            amount=_money(-row.amount),
            is_reversal=True,
            reverses=row,
        )


@transaction.atomic
def cancel_payment(user, payment, reason, request):
    if not can_adjust(user):
        raise PaymentError("إلغاء الدفعة للمدير فقط.")
    reason = (reason or "").strip()
    if not reason:
        raise PaymentError("الإلغاء يحتاج سببًا.")
    if payment.status != Payment.Status.VALID:
        raise PaymentError("هذه الدفعة ملغاة مسبقًا.")
    from apps.finance.treasury import DayClosed, assert_day_open

    try:
        assert_day_open(payment.payment_date)
        if payment.cleared_at:
            from apps.finance.treasury import school_day

            assert_day_open(school_day(payment.cleared_at))
    except DayClosed as exc:
        raise PaymentError(str(exc)) from exc
    before = {"status": payment.status, "balance": str(family_balance(payment.family).remaining)}
    _reverse_allocations(payment)
    payment.status = Payment.Status.CANCELLED
    payment.cancellation_reason = reason
    payment.cancelled_by = user
    payment.cancelled_at = timezone.now()
    payment.save(transition="cancel")
    after_balance = family_balance(payment.family)
    write_audit(
        user,
        "cancel_payment",
        "payments",
        payment.pk,
        old_value=before,
        new_value={
            "status": payment.status,
            "reason": reason,
            "balance": str(after_balance.remaining),
        },
        request=request,
    )
    return payment


@transaction.atomic
def set_cheque_status(user, payment, new_status, request):
    if not can_adjust(user):
        raise PaymentError("تحصيل الصك وإرجاعه للمدير فقط.")
    if payment.method != Payment.Method.CHEQUE:
        raise PaymentError("هذه الدفعة ليست صكًا.")
    if payment.status != Payment.Status.VALID:
        raise PaymentError("الصك الملغى لا تُغيَّر حالته.")
    if new_status not in (Payment.ChequeStatus.CLEARED, Payment.ChequeStatus.BOUNCED):
        raise PaymentError("الحالة الجديدة غير معروفة.")
    if payment.cheque_status == new_status:
        raise PaymentError("الصك في هذه الحالة بالفعل.")
    if payment.cheque_status == Payment.ChequeStatus.BOUNCED:
        raise PaymentError("الصك المرتجع لا يعود محصّلًا. سجّل دفعة جديدة.")
    from apps.academics.profile import school_today
    from apps.finance.treasury import DayClosed, assert_day_open, school_day

    try:
        assert_day_open(school_today())
        if payment.cleared_at:
            assert_day_open(school_day(payment.cleared_at))
    except DayClosed as exc:
        raise PaymentError(str(exc)) from exc
    before = {
        "cheque_status": payment.cheque_status,
        "balance": str(family_balance(payment.family).remaining),
    }
    if new_status == Payment.ChequeStatus.BOUNCED:
        _reverse_allocations(payment)
        payment.bounced_at = timezone.now()
    if new_status == Payment.ChequeStatus.CLEARED:
        payment.cleared_at = timezone.now()
    payment.cheque_status = new_status
    payment.save(transition="cheque")
    after_balance = family_balance(payment.family)
    write_audit(
        user,
        "cheque_status",
        "payments",
        payment.pk,
        old_value=before,
        new_value={
            "cheque_status": payment.cheque_status,
            "balance": str(after_balance.remaining),
        },
        request=request,
    )
    return payment


def visible_payments(user):
    """المدير والمالية والموظف العام يرون المدفوعات، وولي الأمر يرى عائلته."""
    if not getattr(user, "is_authenticated", False):
        return Payment.objects.none()
    if user.has_role(User.Role.ADMIN, User.Role.GENERAL_STAFF, User.Role.FINANCE):
        return Payment.objects.select_related("family", "academic_year", "received_by", "receipt")
    if user.role == User.Role.GUARDIAN:
        family_id = getattr(user, "family_id", None)
        if not family_id:
            return Payment.objects.none()
        return Payment.objects.filter(family_id=family_id).select_related("family", "receipt")
    return Payment.objects.none()


def bounced_cheques():
    return Payment.objects.filter(
        method=Payment.Method.CHEQUE,
        cheque_status=Payment.ChequeStatus.BOUNCED,
        status=Payment.Status.VALID,
    ).select_related("family")

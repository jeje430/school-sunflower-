"""سندات الصرف. الرقم من عداد مستقل، والمبلغ لا يتجاوز القابل للرد المحصّل."""

from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.utils import timezone

from apps.academics.audit import write_audit
from apps.academics.profile import apply_digits, format_when, get_profile, logo_file
from apps.accounts.models import User
from apps.finance.balances import ZERO, _money
from apps.finance.billing import current_academic_year
from apps.finance.models import Refund, RefundCounter
from apps.finance.receipts import build_voucher_pdf
from apps.finance.treasury import DayClosed, assert_day_open
from apps.finance.words import amount_in_words
from apps.students.models import WithdrawalCase
from apps.students.withdrawal import settlement


class RefundError(Exception):
    def __init__(self, message):
        super().__init__(message)
        self.message = message


def next_refund_sequence(year):
    """قفل صف العداد حتى لا يأخذ سندان الرقم نفسه."""
    with transaction.atomic():
        RefundCounter.objects.get_or_create(academic_year=year, defaults={"last_value": 0})
        counter = RefundCounter.objects.select_for_update().get(academic_year=year)
        counter.last_value += 1
        counter.save(update_fields=["last_value"])
        return counter.last_value


def format_refund_number(year, sequence):
    return f"صرف-{year.start_year}-{sequence:06d}"


def _reserved(case, ignore_pk=None):
    rows = Refund.objects.filter(case=case)
    if ignore_pk is not None:
        rows = rows.exclude(pk=ignore_pk)
    total = ZERO
    for amount in rows.values_list("amount", flat=True):
        total += _money(amount)
    return _money(total)


def refundable_room(case, ignore_pk=None):
    base = settlement(case)["refundable"]
    room = _money(base - _reserved(case, ignore_pk))
    return room if room > ZERO else ZERO


def _amount(raw):
    try:
        return _money(str(raw).strip().replace(",", "."))
    except (InvalidOperation, AttributeError):
        raise RefundError("المبلغ غير مفهوم.") from None


@transaction.atomic
def submit_refund(user, case, amount, method, reference, payee_name, payee_relation, refund_date, request):
    if getattr(user, "role", "") not in (User.Role.ADMIN, User.Role.FINANCE):
        raise RefundError("طلب الصرف للحسابات والمدير.")
    if case.status != WithdrawalCase.Status.COMPLETED:
        raise RefundError("أتم ملف الانسحاب قبل صرف المبلغ.")
    if case.student.family_id is None:
        raise RefundError("الطالب بلا عائلة.")
    payee_name = (payee_name or "").strip()
    payee_relation = (payee_relation or "").strip()
    if not payee_name or not payee_relation:
        raise RefundError("اسم المستلم وصلته بالطالب مطلوبان.")
    if method not in Refund.Method.values:
        raise RefundError("طريقة الصرف غير معروفة.")
    reference = (reference or "").strip()
    if method in (Refund.Method.TRANSFER, Refund.Method.CHEQUE) and not reference:
        raise RefundError("التحويل والصك يحتاجان مرجعًا.")
    if refund_date is None:
        raise RefundError("تاريخ الصرف مطلوب.")
    amount = _amount(amount)
    if amount <= ZERO:
        raise RefundError("المبلغ أكبر من صفر.")
    room = refundable_room(case)
    if amount > room:
        raise RefundError("المبلغ أكبر من القابل للصرف.")
    year = current_academic_year()
    if year is None:
        raise RefundError("حدّد السنة الدراسية الحالية قبل الصرف.")
    refund = Refund.objects.create(
        case=case,
        student=case.student,
        family=case.student.family,
        amount=amount,
        method=method,
        reference=reference,
        payee_name=payee_name,
        payee_relation=payee_relation,
        refund_date=refund_date,
        academic_year=year,
        created_by=user,
    )
    write_audit(
        user,
        "record_refund",
        "refunds",
        refund.pk,
        new_value={
            "amount": str(amount),
            "method": method,
            "payee_name": payee_name,
            "payee_relation": payee_relation,
            "refund_date": str(refund_date),
        },
        request=request,
    )
    return refund


@transaction.atomic
def approve_refund(user, refund, request):
    if getattr(user, "role", "") != User.Role.ADMIN:
        raise RefundError("اعتماد الصرف للمدير.")
    locked = Refund.objects.select_for_update().get(pk=refund.pk)
    if locked.status != Refund.Status.PENDING or locked.is_reversal:
        raise RefundError("هذا السند ليس بانتظار الاعتماد.")
    if locked.case.status != WithdrawalCase.Status.COMPLETED:
        raise RefundError("أتم ملف الانسحاب قبل صرف المبلغ.")
    try:
        assert_day_open(locked.refund_date)
    except DayClosed as exc:
        raise RefundError(exc.message) from exc
    room = refundable_room(locked.case, ignore_pk=locked.pk)
    if locked.amount > room:
        raise RefundError("المبلغ أكبر من القابل للصرف.")
    year = current_academic_year() or locked.academic_year
    sequence = next_refund_sequence(year)
    locked.sequence = sequence
    locked.number = format_refund_number(year, sequence)
    locked.status = Refund.Status.POSTED
    locked.approved_by = user
    locked.approved_at = timezone.now()
    locked.academic_year = year
    locked._transition = "approve"
    locked.save(
        update_fields=[
            "sequence",
            "number",
            "status",
            "approved_by",
            "approved_at",
            "academic_year",
        ]
    )
    write_audit(
        user,
        "approve_refund",
        "refunds",
        locked.pk,
        old_value={"status": Refund.Status.PENDING},
        new_value={"status": locked.status, "number": locked.number, "amount": str(locked.amount)},
        request=request,
    )
    return locked


@transaction.atomic
def cancel_refund(user, refund, reason, request):
    if getattr(user, "role", "") != User.Role.ADMIN:
        raise RefundError("إلغاء الصرف للمدير.")
    reason = (reason or "").strip()
    if not reason:
        raise RefundError("إلغاء الصرف يحتاج سببًا.")
    locked = Refund.objects.select_for_update().get(pk=refund.pk)
    if locked.status != Refund.Status.POSTED or locked.is_reversal:
        raise RefundError("يُلغى السند المصروف فقط.")
    if locked.reversals.exists():
        raise RefundError("هذا السند ملغى.")
    today = timezone.localdate()
    try:
        assert_day_open(today)
    except DayClosed as exc:
        raise RefundError(exc.message) from exc
    year = current_academic_year() or locked.academic_year
    reversal = Refund.objects.create(
        case=locked.case,
        student=locked.student,
        family=locked.family,
        amount=_money(-locked.amount),
        method=locked.method,
        reference=locked.reference,
        payee_name=locked.payee_name,
        payee_relation=locked.payee_relation,
        refund_date=today,
        academic_year=year,
        status=Refund.Status.POSTED,
        approved_by=user,
        approved_at=timezone.now(),
        is_reversal=True,
        reverses=locked,
        created_by=user,
        note=reason,
    )
    write_audit(
        user,
        "cancel_refund",
        "refunds",
        reversal.pk,
        old_value={"refund": locked.pk, "number": locked.number, "amount": str(locked.amount)},
        new_value={"amount": str(reversal.amount), "reason": reason},
        request=request,
    )
    return reversal


def voucher_payload(refund, reprint=False):
    profile = get_profile()
    cancelled = refund.reversals.exists()
    approver = ""
    if refund.approved_by_id:
        approver = (refund.approved_by.get_full_name() or "").strip() or refund.approved_by.username
    return {
        "school": profile.name_ar,
        "school_en": profile.name_en,
        "address": profile.address,
        "phones": profile.phones,
        "logo": str(logo_file(profile) or ""),
        "number": apply_digits(refund.number or ""),
        "date": format_when(refund.refund_date),
        "recorded": format_when(refund.recorded_at),
        "family": f"{refund.family.father_name} {refund.family.family_name}",
        "student": refund.student.full_name,
        "method": refund.get_method_display(),
        "reference": refund.reference,
        "amount": apply_digits(f"{refund.amount:.3f}"),
        "words": amount_in_words(refund.amount),
        "payee_name": refund.payee_name,
        "payee_relation": refund.payee_relation,
        "approver": approver,
        "reprint": reprint,
        "cancelled": cancelled,
        "title": "سند صرف",
    }


def render_voucher(refund):
    if refund.status != Refund.Status.POSTED or refund.is_reversal or not refund.number:
        raise RefundError("السند غير معتمد بعد.")
    reprint = refund.print_count >= 1
    pdf = build_voucher_pdf(voucher_payload(refund, reprint=reprint))
    refund.print_count += 1
    refund._transition = "print"
    refund.save(update_fields=["print_count"])
    return pdf

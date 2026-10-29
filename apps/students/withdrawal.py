"""تسوية الانسحاب والنقل. المبالغ من الفواتير، والسياسة من الجداول لا من الكود."""

from calendar import monthrange
from datetime import datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from django.db import transaction
from django.utils import timezone

from apps.academics.audit import write_audit
from apps.academics.models import SchoolSetting
from apps.accounts.models import User
from apps.finance.balances import ZERO, _money, family_balance
from apps.finance.billing import current_academic_year
from apps.finance.models import Installment, Invoice, InvoiceLine, Payment, PaymentAllocation

from .enrollment import apply_pointer, open_enrollment
from .models import (
    Enrollment,
    SettlementAdjustment,
    Student,
    WithdrawalCase,
    WithdrawalCaseCheck,
    WithdrawalChecklistItem,
    WithdrawalPolicy,
    WithdrawalPolicyBand,
    WithdrawalReason,
    WithdrawalSiblingFlag,
)

MONTH_KEY = "withdrawal_month_day_threshold"
BACKDATE_KEY = "withdrawal_effective_backdate_days"
YEAR_START_MESSAGE = "أدخل تاريخ بداية السنة الدراسية الحالية قبل حساب أشهر الحضور."
THRESHOLD_MESSAGE = "حدّد من الإعدادات عدد الأيام الذي يُحسب بعده الشهر شهر حضور."
OPEN_STATUSES = (
    WithdrawalCase.Status.DRAFT,
    WithdrawalCase.Status.READY,
    WithdrawalCase.Status.APPROVED,
)
RELEASE_NOTE = "تسوية انسحاب"


class WithdrawalError(Exception):
    def __init__(self, message):
        super().__init__(message)
        self.message = message


def _positive_setting(key):
    row = SchoolSetting.objects.filter(key=key).first()
    if row is None or not (row.value or "").strip():
        return None
    try:
        value = int(row.value)
    except ValueError:
        return None
    if value <= 0:
        return None
    return value


def month_day_threshold():
    return _positive_setting(MONTH_KEY)


def backdate_limit_days():
    return _positive_setting(BACKDATE_KEY)


def open_case_count():
    return WithdrawalCase.objects.filter(status__in=OPEN_STATUSES).count()


def _date(raw):
    if hasattr(raw, "year") and hasattr(raw, "month"):
        return raw
    try:
        return datetime.strptime((raw or "").strip(), "%Y-%m-%d").date()
    except ValueError:
        return None


def _amount(raw):
    try:
        return _money(str(raw).strip().replace(",", "."))
    except (InvalidOperation, AttributeError):
        raise WithdrawalError("المبلغ غير مفهوم.") from None


def backdate_problem(user, effective_date, reason, today=None):
    today = today or timezone.localdate()
    if effective_date is None:
        return "تاريخ السريان مطلوب."
    if effective_date >= today:
        return ""
    limit = backdate_limit_days()
    role = getattr(user, "role", "")
    late = limit is None or (today - effective_date).days > limit
    if not late:
        return ""
    if role == User.Role.ADMIN:
        if (reason or "").strip():
            return ""
        return "تجاوز حد الرجوع يحتاج سببًا."
    if limit is None:
        return "حدّد أيام الرجوع المسموحة، أو اطلب من المدير تسجيل تاريخ أقدم مع سبب."
    return "هذا التاريخ أقدم من الحد المسموح. المدير فقط يسجّله مع سبب."


def _collected(payment):
    """النقد والتحويل والصك المحصّل فقط. المعلّق والمرتجع والملغى لا تُرد."""
    if payment.status != Payment.Status.VALID:
        return False
    if payment.method in (Payment.Method.CASH, Payment.Method.TRANSFER):
        return True
    return payment.method == Payment.Method.CHEQUE and payment.cheque_status == Payment.ChequeStatus.CLEARED


def _paid_on_line(line):
    total = ZERO
    rows = PaymentAllocation.objects.filter(installment__line=line).select_related("payment")
    for row in rows:
        if _collected(row.payment):
            total += _money(row.amount)
    return _money(total)


def _open_billed(line):
    released = ZERO
    for amount in line.reversals.values_list("final_amount", flat=True):
        released += _money(amount)
    return _money(line.final_amount + released)


def withdrawal_boost(student):
    """ما أضافته تسوية هذا الطالب إلى الرصيد الدائن، حتى لا يُحسب مرتين."""
    total = ZERO
    amounts = Installment.objects.filter(
        invoice__student=student,
        amount__lt=0,
        line__is_reversal=True,
        line__description=RELEASE_NOTE,
    ).values_list("amount", flat=True)
    for amount in amounts:
        total += _money(-amount)
    return _money(total)


def _months_between(start, end, threshold):
    count = 0
    year, month = start.year, start.month
    while date_ok(year, month, end):
        last = monthrange(year, month)[1]
        month_start = start.__class__(year, month, 1)
        month_end = start.__class__(year, month, last)
        span_start = start if (year, month) == (start.year, start.month) else month_start
        span_end = end if (year, month) == (end.year, end.month) else month_end
        if span_end >= span_start:
            days = (span_end - span_start).days + 1
            if days > threshold:
                count += 1
        if month == 12:
            year, month = year + 1, 1
        else:
            month += 1
    return count


def date_ok(year, month, end):
    return (year, month) <= (end.year, end.month)


def months_attended(student, effective_date, year):
    if year is None or year.start_date is None:
        return None, YEAR_START_MESSAGE
    enrollment = open_enrollment(student, year)
    start = year.start_date
    if enrollment is not None and enrollment.created_at is not None:
        started = timezone.localtime(enrollment.created_at).date()
        if started > start:
            start = started
    if effective_date < start:
        return 0, ""
    threshold = month_day_threshold()
    if threshold is None:
        return None, THRESHOLD_MESSAGE
    return _months_between(start, effective_date, threshold), ""


def _band(policy, months):
    if months is None:
        return None
    return (
        WithdrawalPolicyBand.objects.filter(policy=policy, months_attended__lte=months)
        .order_by("-months_attended", "-id")
        .first()
    )


def _retained_for(line, months, messages):
    policy = WithdrawalPolicy.objects.filter(fee_type_id=line.fee_item.fee_type_id).first()
    billed = _money(line.final_amount)
    if policy is None:
        messages.append(f"{line.description}: لا توجد سياسة استرداد لهذا النوع، فيبقى المبلغ مطلوبًا.")
        return billed
    if not policy.is_refundable:
        messages.append(f"{line.description}: هذا النوع غير مسترد.")
        return billed
    band = _band(policy, months)
    if band is None:
        messages.append(f"{line.description}: لا توجد شريحة مطابقة لأشهر الحضور، فيبقى المبلغ مطلوبًا.")
        return billed
    percent = Decimal(band.retained_percent)
    kept = (billed * percent / Decimal("100")).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
    return _money(kept)


def _latest_adjustment(case, line):
    return case.adjustments.filter(invoice_line=line).order_by("-created_at", "-id").first()


def settlement(case):
    """حساب التسوية من غير تغيير السجلات."""
    year = current_academic_year()
    months, month_message = months_attended(case.student, case.effective_date, year)
    messages = []
    if month_message:
        messages.append(month_message)
    lines = []
    line_refundable = ZERO
    still_due = ZERO
    source = InvoiceLine.objects.filter(
        invoice__student=case.student,
        is_reversal=False,
    )
    if year is not None:
        source = source.filter(invoice__academic_year=year)
    for line in source.select_related("fee_item", "fee_item__fee_type", "invoice"):
        billed = _money(line.final_amount)
        note = ""
        if month_message:
            retained = billed
            note = month_message
        else:
            local = []
            retained = _retained_for(line, months, local)
            note = " ".join(local)
            messages.extend(local)
        adjustment = _latest_adjustment(case, line)
        if adjustment is not None:
            retained = _money(adjustment.retained_amount)
            note = f"تعديل: {adjustment.reason}"
        paid = _paid_on_line(line)
        due = _money(max(ZERO, retained - paid))
        back = _money(max(ZERO, paid - retained))
        release = _money(max(ZERO, _open_billed(line) - retained))
        line_refundable = _money(line_refundable + back)
        still_due = _money(still_due + due)
        lines.append(
            {
                "line": line,
                "billed": billed,
                "retained": retained,
                "paid": paid,
                "still_due": due,
                "refundable": back,
                "release": release,
                "note": note,
            }
        )
    included = ZERO
    credit = ZERO
    if case.student.family_id:
        credit = family_balance(case.student.family).credit
        if case.include_family_credit:
            included = _money(max(ZERO, credit - withdrawal_boost(case.student)))
    return {
        "lines": lines,
        "months": months,
        "messages": messages,
        "line_refundable": line_refundable,
        "family_credit": credit,
        "included_credit": included,
        "refundable": _money(line_refundable + included),
        "still_due": still_due,
        "cleared": family_balance_remaining_zero(case.student),
    }


def family_balance_remaining_zero(student):
    from apps.finance.balances import student_balance

    return student_balance(student).remaining == ZERO


def sibling_invoices(case):
    year = current_academic_year()
    if year is None or case.student.family_id is None:
        return []
    return list(
        Invoice.objects.filter(
            academic_year=year,
            student__family_id=case.student.family_id,
            student__status=Student.Status.ACTIVE,
        )
        .exclude(student_id=case.student_id)
        .select_related("student")
    )


def _waive_remaining(student, effective_date):
    """إسقاط باقي الرسوم: يعكس كل مبلغ غير مدفوع للسنة الحالية فيُغلق الحساب المالي."""
    year = current_academic_year()
    source = InvoiceLine.objects.filter(invoice__student=student, is_reversal=False)
    if year is not None:
        source = source.filter(invoice__academic_year=year)
    for line in source:
        outstanding = _money(_open_billed(line) - _paid_on_line(line))
        if outstanding > ZERO:
            _release(line, outstanding, effective_date)


@transaction.atomic
def record_profile_leave(user, student, case_type, effective_date, note, request, settlement_policy=""):
    """تسجيل الانسحاب أو النقل من ملف الطالب. التسوية المالية تبقى في ملف الانسحاب."""
    if not user.has_role(User.Role.ADMIN, User.Role.REGISTRAR):
        raise WithdrawalError("تسجيل الانسحاب والنقل للتسجيل والمدير.")
    if student is None or student.status != Student.Status.ACTIVE:
        raise WithdrawalError("الطالب ليس نشطًا.")
    if case_type not in (WithdrawalCase.Type.WITHDRAWAL, WithdrawalCase.Type.TRANSFER):
        raise WithdrawalError("اختر نقلًا أو انسحابًا.")
    note = (note or "").strip()
    if not note:
        raise WithdrawalError("اكتب سبب النقل أو المدرسة المنقول إليها.")
    effective = _date(effective_date)
    problem = backdate_problem(user, effective, note)
    if problem:
        raise WithdrawalError(problem)
    if WithdrawalCase.objects.filter(student=student, status__in=OPEN_STATUSES).exists():
        raise WithdrawalError("لهذا الطالب ملف انسحاب مفتوح.")
    policy = settlement_policy if settlement_policy in WithdrawalCase.SettlementPolicy.values else WithdrawalCase.SettlementPolicy.COLLECT
    from apps.academics.profile import school_today

    today = school_today()
    actor = (getattr(user, "get_full_name", lambda: "")() or user.username or "").strip() or "المدرسة"
    old_status = student.status
    case = WithdrawalCase.objects.create(
        student=student,
        school_class=student.school_class,
        case_type=case_type,
        request_date=today,
        effective_date=effective,
        backdate_reason=note if effective < today else "",
        note=note,
        requested_by=actor[:150],
        settlement_policy=policy,
        created_by=user,
    )
    if policy == WithdrawalCase.SettlementPolicy.WAIVE:
        _waive_remaining(student, effective)
    _copy_checks(case)
    target = (
        Enrollment.Status.TRANSFERRED
        if case_type == WithdrawalCase.Type.TRANSFER
        else Enrollment.Status.WITHDRAWN
    )
    year = current_academic_year()
    if year is not None:
        enrollment = open_enrollment(student, year)
        if enrollment is None:
            enrollment = Enrollment.objects.create(
                student=student,
                academic_year=year,
                school_class=student.school_class,
                section=student.section,
                status=target,
                started_on=today,
                ended_on=effective,
            )
        else:
            enrollment.status = target
            enrollment.ended_on = effective
            enrollment.save(update_fields=["status", "ended_on"])
        apply_pointer(student, enrollment)
    else:
        student.status = (
            Student.Status.TRANSFERRED
            if case_type == WithdrawalCase.Type.TRANSFER
            else Student.Status.WITHDRAWN
        )
        student._skip_enrollment_sync = True
        student.save()
    write_audit(
        user,
        "open_withdrawal",
        "withdrawal_cases",
        case.pk,
        old_value=None,
        new_value=_snapshot(case),
        request=request,
    )
    write_audit(
        user,
        "record_student_leave",
        "students",
        student.pk,
        old_value={"status": old_status},
        new_value={
            "status": student.status,
            "case": case.pk,
            "case_type": case_type,
            "effective_date": str(effective),
            "note": note,
        },
        request=request,
    )
    return case


def _copy_checks(case):
    for item in WithdrawalChecklistItem.objects.filter(is_active=True):
        WithdrawalCaseCheck.objects.get_or_create(case=case, item=item)


def _snapshot(case):
    return {
        "status": case.status,
        "effective_date": str(case.effective_date),
        "request_date": str(case.request_date),
        "case_type": case.case_type,
        "reason_id": case.reason_id,
        "note": case.note,
        "requested_by": case.requested_by,
        "backdate_reason": case.backdate_reason,
        "include_family_credit": case.include_family_credit,
        "sibling_choice": case.sibling_choice,
        "settlement_policy": case.settlement_policy,
    }


@transaction.atomic
def open_case(user, student, case_type, request_date, effective_date, reason, note, requested_by, backdate_reason, request):
    if getattr(user, "role", "") not in (User.Role.ADMIN, User.Role.REGISTRAR):
        raise WithdrawalError("فتح ملف الانسحاب للتسجيل والمدير.")
    if student is None or student.status != Student.Status.ACTIVE:
        raise WithdrawalError("اختر طالبًا نشطًا.")
    if case_type not in WithdrawalCase.Type.values:
        raise WithdrawalError("نوع الملف غير معروف.")
    request_date = _date(request_date)
    effective_date = _date(effective_date)
    if request_date is None:
        raise WithdrawalError("تاريخ الطلب مطلوب.")
    problem = backdate_problem(user, effective_date, backdate_reason)
    if problem:
        raise WithdrawalError(problem)
    requested_by = (requested_by or "").strip()
    if not requested_by:
        raise WithdrawalError("اسم مقدّم الطلب مطلوب.")
    active_reasons = WithdrawalReason.objects.filter(is_active=True)
    if active_reasons.exists():
        if reason is None or not active_reasons.filter(pk=getattr(reason, "pk", reason)).exists():
            raise WithdrawalError("اختر سببًا من القائمة.")
        if not isinstance(reason, WithdrawalReason):
            reason = active_reasons.get(pk=reason)
    else:
        reason = None
        if not (note or "").strip():
            raise WithdrawalError("أضف ملاحظة لأن قائمة الأسباب فارغة.")
    if WithdrawalCase.objects.filter(student=student, status__in=OPEN_STATUSES).exists():
        raise WithdrawalError("لهذا الطالب ملف انسحاب مفتوح.")
    case = WithdrawalCase.objects.create(
        student=student,
        school_class=student.school_class,
        case_type=case_type,
        request_date=request_date,
        effective_date=effective_date,
        backdate_reason=(backdate_reason or "").strip(),
        reason=reason,
        note=(note or "").strip(),
        requested_by=requested_by,
        created_by=user,
    )
    _copy_checks(case)
    write_audit(
        user,
        "open_withdrawal",
        "withdrawal_cases",
        case.pk,
        old_value=None,
        new_value=_snapshot(case),
        request=request,
    )
    return case


@transaction.atomic
def save_case(user, case, request_date, effective_date, case_type, reason, note, requested_by, backdate_reason, request):
    if getattr(user, "role", "") not in (User.Role.ADMIN, User.Role.REGISTRAR):
        raise WithdrawalError("تعديل المسودة للتسجيل والمدير.")
    if case.status != WithdrawalCase.Status.DRAFT:
        raise WithdrawalError("التعديل للمسودة فقط.")
    before = _snapshot(case)
    request_date = _date(request_date)
    effective_date = _date(effective_date)
    if request_date is None:
        raise WithdrawalError("تاريخ الطلب مطلوب.")
    problem = backdate_problem(user, effective_date, backdate_reason)
    if problem:
        raise WithdrawalError(problem)
    if case_type not in WithdrawalCase.Type.values:
        raise WithdrawalError("نوع الملف غير معروف.")
    requested_by = (requested_by or "").strip()
    if not requested_by:
        raise WithdrawalError("اسم مقدّم الطلب مطلوب.")
    case.request_date = request_date
    case.effective_date = effective_date
    case.case_type = case_type
    case.note = (note or "").strip()
    case.requested_by = requested_by
    case.backdate_reason = (backdate_reason or "").strip()
    if reason:
        case.reason = WithdrawalReason.objects.filter(pk=getattr(reason, "pk", reason), is_active=True).first()
    case.save(
        update_fields=[
            "request_date",
            "effective_date",
            "case_type",
            "note",
            "requested_by",
            "backdate_reason",
            "reason",
        ]
    )
    write_audit(user, "save_withdrawal", "withdrawal_cases", case.pk, old_value=before, new_value=_snapshot(case), request=request)
    return case


@transaction.atomic
def add_adjustment(user, case, line, retained, reason, request):
    if getattr(user, "role", "") not in (User.Role.ADMIN, User.Role.FINANCE):
        raise WithdrawalError("تعديل التسوية للحسابات والمدير.")
    if case.status not in (WithdrawalCase.Status.DRAFT, WithdrawalCase.Status.READY):
        raise WithdrawalError("التعديل قبل اعتماد الملف.")
    if line.invoice.student_id != case.student_id or line.is_reversal:
        raise WithdrawalError("السطر ليس من فاتورة هذا الطالب.")
    reason = (reason or "").strip()
    if not reason:
        raise WithdrawalError("تعديل المبلغ يحتاج سببًا.")
    amount = _amount(retained)
    if amount < ZERO or amount > _money(line.final_amount):
        raise WithdrawalError("المبلغ المبقّى بين صفر وأصل السطر.")
    row = SettlementAdjustment.objects.create(
        case=case,
        invoice_line=line,
        retained_amount=amount,
        reason=reason,
        created_by=user,
    )
    write_audit(
        user,
        "save_settlement_adjustment",
        "withdrawal_adjustments",
        row.pk,
        old_value=None,
        new_value={"line": line.pk, "retained": str(amount), "reason": reason},
        request=request,
    )
    return row


def _move(user, case, allowed_from, new_status, action, request):
    if case.status not in allowed_from:
        raise WithdrawalError("حالة الملف لا تسمح بهذه الخطوة.")
    before = _snapshot(case)
    case.status = new_status
    case.save(update_fields=["status"])
    write_audit(user, action, "withdrawal_cases", case.pk, old_value=before, new_value=_snapshot(case), request=request)
    return case


@transaction.atomic
def mark_ready(user, case, request):
    if getattr(user, "role", "") not in (User.Role.ADMIN, User.Role.FINANCE):
        raise WithdrawalError("تجهيز التسوية للحسابات والمدير.")
    return _move(user, case, (WithdrawalCase.Status.DRAFT,), WithdrawalCase.Status.READY, "mark_settlement_ready", request)


@transaction.atomic
def approve_case(user, case, request):
    if getattr(user, "role", "") != User.Role.ADMIN:
        raise WithdrawalError("اعتماد الانسحاب للمدير.")
    return _move(user, case, (WithdrawalCase.Status.READY,), WithdrawalCase.Status.APPROVED, "approve_withdrawal", request)


@transaction.atomic
def set_family_credit(user, case, include, request):
    if getattr(user, "role", "") != User.Role.ADMIN:
        raise WithdrawalError("ضم الرصيد الدائن للمدير.")
    if case.status in (WithdrawalCase.Status.COMPLETED, WithdrawalCase.Status.CANCELLED):
        raise WithdrawalError("الملف مغلق.")
    before = case.include_family_credit
    case.include_family_credit = bool(include)
    case.save(update_fields=["include_family_credit"])
    write_audit(
        user,
        "set_family_credit",
        "withdrawal_cases",
        case.pk,
        old_value={"include_family_credit": before},
        new_value={"include_family_credit": case.include_family_credit},
        request=request,
    )
    return case


def _release(line, amount, effective_date):
    if amount <= ZERO:
        return None
    reversal = InvoiceLine.objects.create(
        invoice=line.invoice,
        fee_item=line.fee_item,
        description=RELEASE_NOTE,
        base_amount=-amount,
        discount_amount=ZERO,
        final_amount=-amount,
        is_reversal=True,
        reverses_line=line,
    )
    last = line.invoice.installments.order_by("-sequence").values_list("sequence", flat=True).first() or 0
    Installment.objects.create(
        invoice=line.invoice,
        line=reversal,
        sequence=last + 1,
        due_date=effective_date,
        amount=-amount,
    )
    return reversal


def _student_status_for(case):
    if case.case_type == WithdrawalCase.Type.TRANSFER:
        return Enrollment.Status.TRANSFERRED
    return Enrollment.Status.WITHDRAWN


@transaction.atomic
def complete_case(user, case, checked_ids, sibling_choice, override_reason, request):
    if getattr(user, "role", "") != User.Role.ADMIN:
        raise WithdrawalError("إتمام الانسحاب للمدير.")
    if case.status != WithdrawalCase.Status.APPROVED:
        raise WithdrawalError("أتم الملف بعد الاعتماد.")
    override_reason = (override_reason or "").strip()
    missing = []
    for row in case.checks.select_related("item"):
        chosen = str(row.pk) in {str(item) for item in checked_ids}
        if chosen and not row.checked:
            row.checked = True
            row.checked_by = user
            row.checked_at = timezone.now()
            row.save(update_fields=["checked", "checked_by", "checked_at"])
        if row.item.is_mandatory and not (row.checked or chosen):
            missing.append(row.item.name)
    if missing and not override_reason:
        raise WithdrawalError("بنود التخليص الإلزامية لم تُعلَّم. المدير يتجاوزها بسبب.")
    invoices = sibling_invoices(case)
    choice = (sibling_choice or "").strip()
    if invoices and choice not in WithdrawalCase.SiblingChoice.values:
        raise WithdrawalError("اختر ما يُفعل بفواتير الإخوة: إبقاؤها أو تعليمها لإعادة الاحتساب.")
    if not invoices:
        choice = ""
    year = current_academic_year()
    if year is None:
        raise WithdrawalError("حدّد السنة الدراسية الحالية قبل إتمام الانسحاب.")
    before = _snapshot(case)
    result = settlement(case)
    for row in result["lines"]:
        _release(row["line"], row["release"], case.effective_date)
    enrollment = open_enrollment(case.student, year)
    target = _student_status_for(case)
    if enrollment is None:
        from apps.academics.profile import school_today

        enrollment = Enrollment.objects.create(
            student=case.student,
            academic_year=year,
            school_class=case.student.school_class,
            section=case.student.section,
            status=target,
            started_on=school_today(),
            ended_on=case.effective_date,
        )
    else:
        enrollment.status = target
        enrollment.ended_on = case.effective_date
        enrollment.save(update_fields=["status", "ended_on"])
    apply_pointer(case.student, enrollment)
    flags = []
    if choice == WithdrawalCase.SiblingChoice.RECALCULATE:
        for invoice in invoices:
            flag, _created = WithdrawalSiblingFlag.objects.get_or_create(
                case=case,
                invoice=invoice,
                defaults={"student": invoice.student},
            )
            flags.append(flag.pk)
    case.status = WithdrawalCase.Status.COMPLETED
    case.sibling_choice = choice
    case.checklist_override_reason = override_reason
    case.completed_at = timezone.now()
    case.save(update_fields=["status", "sibling_choice", "checklist_override_reason", "completed_at"])
    write_audit(
        user,
        "complete_withdrawal",
        "withdrawal_cases",
        case.pk,
        old_value=before,
        new_value={
            "status": case.status,
            "sibling_choice": choice,
            "sibling_invoices": [row.pk for row in invoices],
            "flags": flags,
            "override_reason": override_reason,
            "effective_date": str(case.effective_date),
            "recorded_at": case.recorded_at.isoformat(),
        },
        request=request,
    )
    return case


@transaction.atomic
def cancel_case(user, case, reason, request):
    if getattr(user, "role", "") != User.Role.ADMIN:
        raise WithdrawalError("إلغاء الملف للمدير.")
    if case.status == WithdrawalCase.Status.COMPLETED:
        raise WithdrawalError("الملف المكتمل لا يُلغى. أعد القيد إن لزم.")
    if case.status == WithdrawalCase.Status.CANCELLED:
        raise WithdrawalError("الملف ملغى.")
    reason = (reason or "").strip()
    if not reason:
        raise WithdrawalError("الإلغاء يحتاج سببًا.")
    before = _snapshot(case)
    case.status = WithdrawalCase.Status.CANCELLED
    case.cancel_reason = reason
    case.cancelled_at = timezone.now()
    case.save(update_fields=["status", "cancel_reason", "cancelled_at"])
    write_audit(
        user,
        "cancel_withdrawal",
        "withdrawal_cases",
        case.pk,
        old_value=before,
        new_value=_snapshot(case) | {"cancel_reason": reason},
        request=request,
    )
    return case


@transaction.atomic
def reinstate_student(user, case, reason, request):
    if getattr(user, "role", "") != User.Role.ADMIN:
        raise WithdrawalError("إعادة القيد للمدير.")
    reason = (reason or "").strip()
    if not reason:
        raise WithdrawalError("إعادة القيد تحتاج سببًا.")
    student = case.student
    if student.status not in (Student.Status.WITHDRAWN, Student.Status.TRANSFERRED):
        raise WithdrawalError("الطالب ليس منسحبًا أو منقولًا.")
    year = current_academic_year()
    enrollment = open_enrollment(student, year)
    if enrollment is None:
        raise WithdrawalError("لا يوجد قيد في السنة الحالية لإعادته.")
    before = {"status": student.status, "enrollment": enrollment.status}
    enrollment.status = Enrollment.Status.ACTIVE
    enrollment.ended_on = None
    enrollment.save(update_fields=["status", "ended_on"])
    apply_pointer(student, enrollment)
    write_audit(
        user,
        "reinstate_student",
        "students",
        student.pk,
        old_value=before,
        new_value={"status": student.status, "reason": reason, "case": case.pk},
        request=request,
    )
    return student


def save_setting(user, key, raw, request):
    if getattr(user, "role", "") != User.Role.ADMIN:
        raise WithdrawalError("إعدادات الانسحاب للمدير.")
    raw = (raw or "").strip()
    if raw:
        try:
            value = int(raw)
        except ValueError as exc:
            raise WithdrawalError("القيمة رقم صحيح أكبر من صفر.") from exc
        if value <= 0:
            raise WithdrawalError("القيمة رقم صحيح أكبر من صفر.")
        stored = str(value)
    else:
        stored = ""
    old = SchoolSetting.objects.filter(key=key).first()
    old_value = "" if old is None else old.value
    row, _created = SchoolSetting.objects.update_or_create(key=key, defaults={"value": stored})
    write_audit(
        user,
        "save_withdrawal_policy",
        "school_settings",
        row.pk,
        old_value={"key": key, "value": old_value},
        new_value={"key": key, "value": stored},
        request=request,
    )


@transaction.atomic
def save_policy(user, fee_type, refundable, bands, request):
    if getattr(user, "role", "") != User.Role.ADMIN:
        raise WithdrawalError("سياسة الانسحاب للمدير.")
    policy, _created = WithdrawalPolicy.objects.get_or_create(fee_type=fee_type)
    before = {
        "refundable": policy.is_refundable,
        "bands": [
            {"months": band.months_attended, "percent": str(band.retained_percent)}
            for band in policy.bands.all()
        ],
    }
    policy.is_refundable = bool(refundable)
    policy.save(update_fields=["is_refundable"])
    policy.bands.all().delete()
    seen = set()
    cleaned = []
    for months, percent in bands:
        try:
            months = int(months)
            percent = Decimal(str(percent).strip())
        except (InvalidOperation, TypeError, ValueError) as exc:
            raise WithdrawalError("شريحة الأشهر غير مفهومة.") from exc
        if months < 0 or percent < 0 or percent > 100:
            raise WithdrawalError("الأشهر لا تكون سالبة، والنسبة بين صفر و100.")
        if months in seen:
            raise WithdrawalError("عدد الأشهر مكرر في الشرائح.")
        seen.add(months)
        band = WithdrawalPolicyBand.objects.create(
            policy=policy,
            months_attended=months,
            retained_percent=percent.quantize(Decimal("0.001")),
        )
        cleaned.append({"months": band.months_attended, "percent": str(band.retained_percent)})
    write_audit(
        user,
        "save_withdrawal_policy",
        "withdrawal_policies",
        policy.pk,
        old_value=before,
        new_value={"refundable": policy.is_refundable, "bands": cleaned},
        request=request,
    )
    return policy


@transaction.atomic
def add_reason(user, name, request):
    if getattr(user, "role", "") != User.Role.ADMIN:
        raise WithdrawalError("أسباب الانسحاب للمدير.")
    name = (name or "").strip()
    if not name:
        raise WithdrawalError("اكتب السبب.")
    row = WithdrawalReason.objects.create(name=name)
    write_audit(user, "save_withdrawal_policy", "withdrawal_reasons", row.pk, new_value={"name": name}, request=request)
    return row


@transaction.atomic
def deactivate_reason(user, reason, request):
    if getattr(user, "role", "") != User.Role.ADMIN:
        raise WithdrawalError("أسباب الانسحاب للمدير.")
    before = reason.is_active
    reason.is_active = False
    reason.save(update_fields=["is_active"])
    write_audit(
        user,
        "save_withdrawal_policy",
        "withdrawal_reasons",
        reason.pk,
        old_value={"active": before},
        new_value={"active": False},
        request=request,
    )


@transaction.atomic
def add_checklist_item(user, name, mandatory, request):
    if getattr(user, "role", "") != User.Role.ADMIN:
        raise WithdrawalError("قائمة التخليص للمدير.")
    name = (name or "").strip()
    if not name:
        raise WithdrawalError("اكتب البند.")
    row = WithdrawalChecklistItem.objects.create(name=name, is_mandatory=bool(mandatory))
    write_audit(
        user,
        "save_checklist",
        "withdrawal_checklist_items",
        row.pk,
        new_value={"name": name, "mandatory": row.is_mandatory},
        request=request,
    )
    return row


@transaction.atomic
def deactivate_checklist_item(user, item, request):
    if getattr(user, "role", "") != User.Role.ADMIN:
        raise WithdrawalError("قائمة التخليص للمدير.")
    item.is_active = False
    item.save(update_fields=["is_active"])
    write_audit(
        user,
        "save_checklist",
        "withdrawal_checklist_items",
        item.pk,
        new_value={"active": False},
        request=request,
    )


def cases_for_report(start, end, class_id, reason_id):
    rows = WithdrawalCase.objects.select_related("student", "reason", "school_class")
    if start is not None:
        rows = rows.filter(effective_date__gte=start)
    if end is not None:
        rows = rows.filter(effective_date__lte=end)
    if class_id:
        rows = rows.filter(school_class_id=class_id)
    if reason_id:
        rows = rows.filter(reason_id=reason_id)
    return rows.order_by("-effective_date", "-id")

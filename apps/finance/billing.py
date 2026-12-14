"""إنشاء الفواتير والأقساط من بنود الرسوم المحفوظة.

النسخة تُؤخذ لحظة التسجيل. تغيير السعر لاحقًا لا يمس الأسطر القديمة
إلا إذا طلب المدير إعادة الاحتساب، وهي تضيف سطر تسوية جديد.
"""

from decimal import Decimal

from django.db.models import Sum
from django.utils import timezone

from apps.academics.audit import write_audit
from apps.academics.models import AcademicYear, SchoolSetting, SiblingDiscountRule
from apps.academics.pricing import calculateSiblingPricing
from apps.accounts.models import User

from .models import FeeItem, FeeType, Installment, InstallmentPlan, Invoice, InvoiceLine

MONEY = Decimal("0.001")
ZERO = Decimal("0.000")
DEFAULT_PLAN_KEY = "default_installment_plan_id"
CURRENT_YEAR_KEY = "current_academic_year_id"
DUE_ERROR = "لا يمكن إنشاء الفاتورة. حدّد خطة أقساط صالحة من الإعدادات، أو تاريخ استحقاق للبند."
STATUS_LABELS = {
    "unpaid": "غير مدفوع",
    "partial": "جزئي",
    "paid": "خالص",
    "overdue": "متأخر",
}


def _money(value):
    return Decimal(value).quantize(MONEY)


def percentage_total(plan):
    total = sum((item.percentage for item in plan.items.all()), Decimal("0"))
    return _money(total)


class InvoiceBlocked(Exception):
    """إنشاء الفاتورة توقف لأن القسط بلا تاريخ استحقاق."""

    def __init__(self, message):
        super().__init__(message)
        self.message = message


def _line_schedule(fee_type, due_date, plan):
    """خطة صالحة بكل تواريخها، أو تاريخ البند. بلا أحد الاثنين لا قسط."""
    if fee_type.follows_installment_plan and plan is not None and percentages_valid(plan):
        items = list(plan.items.order_by("sequence", "id"))
        if items and all(item.due_date for item in items):
            return "plan", items
    if due_date:
        return "date", due_date
    return None, None


def percentages_valid(plan):
    return percentage_total(plan) == Decimal("100.000")


def default_plan():
    row = SchoolSetting.objects.filter(key=DEFAULT_PLAN_KEY).first()
    if row is None or not str(row.value).isdigit():
        return None
    plan = InstallmentPlan.objects.filter(pk=int(row.value), is_active=True).first()
    if plan is not None and percentages_valid(plan):
        return plan
    return None


def chosen_plan(request):
    """الخطة الافتراضية، أو خطة يختارها المدير مع سبب. موظف التسجيل لا يغيّرها."""
    raw = (request.POST.get("installment_plan") or "").strip()
    reason = (request.POST.get("plan_reason") or "").strip()
    current = default_plan()
    if not raw:
        return {"plan": current, "reason": ""}
    plan = InstallmentPlan.objects.filter(pk=raw, is_active=True).first() if raw.isdigit() else None
    if plan is None:
        return {"error": "خطة الأقساط غير موجودة."}
    if not percentages_valid(plan):
        return {"error": "نسب خطة الأقساط لا تساوي 100."}
    if current is not None and plan.pk == current.pk:
        return {"plan": plan, "reason": ""}
    if getattr(request.user, "role", "") != User.Role.ADMIN:
        return {"forbidden": True}
    if not reason:
        return {"error": "تغيير خطة الأقساط يحتاج سببًا."}
    return {"plan": plan, "reason": reason}


def _rules():
    return [
        {
            "id": rule.pk,
            "min_siblings": rule.min_siblings,
            "rule_type": rule.rule_type,
            "value": rule.value,
            "is_active": rule.is_active,
            "priority": rule.priority,
        }
        for rule in SiblingDiscountRule.objects.all()
    ]


def mandatory_items(year, school_class):
    rows = FeeItem.objects.filter(
        academic_year=year,
        is_active=True,
        fee_type__is_active=True,
        fee_type__is_optional=False,
    ).exclude(fee_type__kind=FeeType.Kind.REGISTRATION).select_related("fee_type", "school_class")
    chosen = []
    for item in rows:
        if item.fee_type.pricing_mode == FeeType.Mode.PER_CLASS:
            if school_class is not None and item.school_class_id == school_class.id:
                chosen.append(item)
        elif item.school_class_id is None:
            chosen.append(item)
    if school_class is not None:
        from .fees import registration_item

        registration = registration_item(year, school_class)
        if (
            registration is not None
            and registration.fee_type.is_active
            and not registration.fee_type.is_optional
        ):
            chosen.append(registration)
    return chosen


def _priced(item, student, group, year):
    """مبلغ السطر. تخفيض الإخوة على المقيدين النشطين في السنة فقط."""
    from apps.students.enrollment import billing_class

    fee_type = item.fee_type
    if fee_type.legacy_tuition:
        from apps.academics.models import StudentFee

        stored = StudentFee.objects.filter(student=student, academic_year=year).first()
        if stored is not None:
            return stored.base_amount, stored.discount_amount, stored.final_amount
    if not fee_type.applies_sibling_discount or len(group) <= 1:
        return item.amount, ZERO, item.amount
    siblings = []
    class_fees = {}
    for child in group:
        klass = billing_class(child, year)
        class_id = klass.pk if klass is not None else 0
        siblings.append({"key": child.pk, "class_id": class_id})
        if fee_type.pricing_mode == FeeType.Mode.FLAT:
            class_fees[class_id] = item.amount
        else:
            if not class_id:
                return None
            match = FeeItem.objects.filter(
                academic_year=year,
                fee_type=fee_type,
                school_class_id=class_id,
                is_active=True,
            ).first()
            if match is None:
                return None
            class_fees[class_id] = match.amount
    rows = calculateSiblingPricing(siblings, class_fees, _rules())
    found = next(row for row in rows if row["key"] == student.pk)
    return found["base_amount"], found["discount_amount"], found["final_amount"]


def _split(total, plan_items):
    total = _money(total)
    rows = list(plan_items)
    parts = []
    running = ZERO
    for index, row in enumerate(rows):
        if index == len(rows) - 1:
            part = _money(total - running)
        else:
            part = _money(total * row.percentage / Decimal("100"))
            running += part
        parts.append(part)
    return parts


def _next_sequence(invoice):
    last = invoice.installments.order_by("-sequence").first()
    return (last.sequence if last else 0) + 1


def _installments_for_line(invoice, line, fee_type, due_date, plan):
    amount = _money(line.final_amount)
    if amount == 0:
        return
    kind, detail = _line_schedule(fee_type, due_date, plan)
    if kind is None:
        raise InvoiceBlocked(DUE_ERROR)
    sequence = _next_sequence(invoice)
    if kind == "date":
        Installment.objects.create(
            invoice=invoice,
            line=line,
            sequence=sequence,
            due_date=detail,
            amount=amount,
        )
        return
    for plan_item, part in zip(detail, _split(amount, detail)):
        Installment.objects.create(
            invoice=invoice,
            line=line,
            sequence=sequence,
            due_date=plan_item.due_date,
            amount=part,
        )
        sequence += 1


def generate_invoices(students, year, plan, reason, request):
    """فاتورة لكل طالب من البنود الإلزامية. ترجع رسالة عربية إذا تعذّر التاريخ."""
    from apps.students.enrollment import active_for_discount, billing_class

    group = active_for_discount(list(students), year)
    pending = []
    for student in group:
        if Invoice.objects.filter(student=student, academic_year=year).exists():
            continue
        items = mandatory_items(year, billing_class(student, year))
        if not items:
            continue
        lines = []
        for item in items:
            priced = _priced(item, student, group, year)
            if priced is None:
                continue
            base, discount, final = priced
            if _money(final) != 0 and _line_schedule(item.fee_type, item.due_date, plan)[0] is None:
                return DUE_ERROR
            lines.append((item, _money(base), _money(discount), _money(final)))
        pending.append((student, lines))
    for student, lines in pending:
        invoice = Invoice.objects.create(
            student=student,
            family=student.family,
            academic_year=year,
            plan=plan,
            plan_override_reason=reason or "",
        )
        for item, base, discount, final in lines:
            line = InvoiceLine.objects.create(
                invoice=invoice,
                fee_item=item,
                description=item.name,
                base_amount=base,
                discount_amount=discount,
                final_amount=final,
            )
            _installments_for_line(invoice, line, item.fee_type, item.due_date, plan)
        write_audit(
            request.user if request is not None else None,
            "create_invoice",
            "invoices",
            invoice.pk,
            old_value=None,
            new_value={"student": student.pk, "year": year.pk, "plan": plan.pk if plan else None},
            request=request,
        )
    return ""


def add_optional(students, fee_item, actor, request):
    if not fee_item.is_active or not fee_item.fee_type.is_optional or not fee_item.fee_type.is_active:
        return "هذا البند ليس اختياريًا مفعّلًا."
    group = []
    for student in students:
        if (
            fee_item.fee_type.pricing_mode == FeeType.Mode.PER_CLASS
            and fee_item.school_class_id != student.school_class_id
        ):
            continue
        group.append(student)
    if not group:
        return "لا طالب مطابق لهذا البند."
    prepared = []
    for student in group:
        priced = _priced(fee_item, student, group, fee_item.academic_year)
        if priced is None:
            continue
        base, discount, final = (_money(part) for part in priced)
        invoice = Invoice.objects.filter(student=student, academic_year=fee_item.academic_year).first()
        plan = None
        if fee_item.fee_type.follows_installment_plan:
            plan = invoice.plan if invoice is not None else default_plan()
        if final != 0 and _line_schedule(fee_item.fee_type, fee_item.due_date, plan)[0] is None:
            return DUE_ERROR
        prepared.append((student, invoice, base, discount, final, plan))
    for student, invoice, base, discount, final, plan in prepared:
        before = ZERO
        if invoice is not None:
            before = money_summary(invoice)[2]
        else:
            invoice = Invoice.objects.create(
                student=student,
                family=student.family,
                academic_year=fee_item.academic_year,
                plan=default_plan(),
            )
        line = InvoiceLine.objects.create(
            invoice=invoice,
            fee_item=fee_item,
            description=fee_item.name,
            base_amount=base,
            discount_amount=discount,
            final_amount=final,
        )
        use_plan = plan if fee_item.fee_type.follows_installment_plan else None
        _installments_for_line(invoice, line, fee_item.fee_type, fee_item.due_date, use_plan)
        write_audit(
            actor,
            "add_optional_fee",
            "invoice_lines",
            line.pk,
            old_value={"balance": str(before)},
            new_value={
                "balance": str(money_summary(invoice)[2]),
                "final_amount": str(line.final_amount),
                "fee_item": fee_item.pk,
            },
            request=request,
        )
    return ""


def reverse_line(line, actor, request):
    if line.is_reversal:
        return "لا يمكن عكس سطر عكسي."
    if line.reversals.exists():
        return "عُكس هذا السطر مسبقًا."
    originals = list(line.installments.all())
    if _money(line.final_amount) != 0:
        if originals:
            if any(item.due_date is None for item in originals) and line.fee_item.due_date is None:
                return DUE_ERROR
        elif line.fee_item.due_date is None:
            return DUE_ERROR
    before = money_summary(line.invoice)[2]
    reversal = InvoiceLine.objects.create(
        invoice=line.invoice,
        fee_item=line.fee_item,
        description=f"عكس: {line.description}",
        base_amount=_money(-line.base_amount),
        discount_amount=_money(-line.discount_amount),
        final_amount=_money(-line.final_amount),
        is_reversal=True,
        reverses_line=line,
    )
    sequence = _next_sequence(line.invoice)
    if not originals and _money(line.final_amount) != 0:
        Installment.objects.create(
            invoice=line.invoice,
            line=reversal,
            sequence=sequence,
            due_date=line.fee_item.due_date,
            amount=_money(-line.final_amount),
        )
    for installment in originals:
        Installment.objects.create(
            invoice=line.invoice,
            line=reversal,
            sequence=sequence,
            due_date=installment.due_date or line.fee_item.due_date,
            amount=_money(-installment.amount),
        )
        sequence += 1
    write_audit(
        actor,
        "reverse_invoice_line",
        "invoice_lines",
        reversal.pk,
        old_value={"line": line.pk, "final_amount": str(line.final_amount), "balance": str(before)},
        new_value={
            "final_amount": str(reversal.final_amount),
            "balance": str(money_summary(line.invoice)[2]),
        },
        request=request,
    )
    return ""


def _recalc_group(invoice):
    student = invoice.student
    if not student.family_id:
        return [student]
    from apps.students.models import Student

    group = list(Student.objects.filter(family=student.family, registration_year=invoice.academic_year.start_year))
    return group or [student]


def preview_recalculation(invoice):
    """فرق كل بند قبل الكتابة: الطالب، المبلغ السابق، المبلغ الجديد."""
    rows = []
    group = _recalc_group(invoice)
    for item in mandatory_items(invoice.academic_year, invoice.student.school_class):
        priced = _priced(item, invoice.student, group, invoice.academic_year)
        if priced is None:
            continue
        final = _money(priced[2])
        current = invoice.lines.filter(fee_item=item).aggregate(total=Sum("final_amount"))["total"] or ZERO
        current = _money(current)
        rows.append({
            "student": invoice.student,
            "item": item,
            "before": current,
            "after": final,
            "delta": _money(final - current),
        })
    return rows


def apply_recalculation(invoice, actor, request, reason):
    """ينفّذ التسوية بعد السبب. التحقق يسبق أي كتابة حتى تبقى العملية واحدة."""
    reason = (reason or "").strip()
    if not reason:
        return "إعادة الاحتساب تحتاج سببًا."
    rows = preview_recalculation(invoice)
    for row in rows:
        if row["delta"] == 0:
            continue
        if _line_schedule(row["item"].fee_type, row["item"].due_date, invoice.plan)[0] is None:
            return DUE_ERROR
    for row in rows:
        if row["delta"] == 0:
            continue
        line = InvoiceLine.objects.create(
            invoice=invoice,
            fee_item=row["item"],
            description=f"تسوية: {row['item'].name}",
            base_amount=row["delta"],
            discount_amount=ZERO,
            final_amount=row["delta"],
        )
        _installments_for_line(invoice, line, row["item"].fee_type, row["item"].due_date, invoice.plan)
    write_audit(
        actor,
        "recalculate_invoice",
        "invoices",
        invoice.pk,
        old_value={
            "student": invoice.student_id,
            "amounts": [{"item": row["item"].pk, "final_amount": str(row["before"])} for row in rows],
        },
        new_value={
            "student": invoice.student_id,
            "amounts": [{"item": row["item"].pk, "final_amount": str(row["after"])} for row in rows],
            "reason": reason,
        },
        request=request,
    )
    return ""


def money_summary(invoice):
    """المطلوب والمدفوع والمتبقي من رصيد الطالب. لا حساب ثانٍ."""
    from .balances import invoice_figures

    charged, paid, remaining, _overdue = invoice_figures(invoice)
    return charged, paid, remaining


def invoice_status(invoice, today=None):
    """الحالة محسوبة: غير مدفوع، جزئي، خالص، متأخر. لا تُخزَّن."""
    from .balances import invoice_figures

    _charged, paid, remaining, overdue = invoice_figures(invoice, today=today)
    if remaining <= 0:
        return "paid"
    if overdue > 0:
        return "overdue"
    if paid > 0:
        return "partial"
    return "unpaid"


def visible_invoices(user):
    """المدير والمالية والموظف العام يرون فواتير المدرسة."""
    if not getattr(user, "is_authenticated", False):
        return Invoice.objects.none()
    if user.has_role(User.Role.ADMIN, User.Role.GENERAL_STAFF, User.Role.FINANCE):
        return Invoice.objects.select_related("student", "family", "academic_year")
    if user.role == User.Role.GUARDIAN:
        return Invoice.objects.none()
    return Invoice.objects.none()


def family_balances():
    """رصيد كل أسرة من family_balance، وهو مصدر الرصيد الوحيد."""
    from .balances import family_balance, student_balance

    rows = []
    seen = set()
    for invoice in Invoice.objects.select_related("family", "student").order_by("family_id", "id"):
        key = invoice.family_id or f"student-{invoice.student_id}"
        if key in seen:
            continue
        seen.add(key)
        if invoice.family_id:
            balance = family_balance(invoice.family)
            label = f"أسرة {invoice.student.family_name}"
            family = invoice.family
        else:
            balance = student_balance(invoice.student)
            label = invoice.student.full_name
            family = None
        ready = False
        if family is not None and balance.remaining > 0:
            from apps.students.phones import contact_choice

            ready = contact_choice(family)["valid"]
        rows.append(
            {
                "label": label,
                "family": family,
                "charged": balance.charged,
                "paid": balance.paid,
                "balance": balance.remaining,
                "credit": balance.credit,
                "pending_cheques": balance.pending_cheques,
                "whatsapp": ready,
            }
        )
    return rows


def student_balances():
    rows = []
    for invoice in Invoice.objects.select_related("student", "academic_year"):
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


def current_academic_year():
    """السنة التي يختارها المدير، وإلا أحدث سنة محفوظة."""
    row = SchoolSetting.objects.filter(key=CURRENT_YEAR_KEY).first()
    if row is not None and str(row.value).isdigit():
        year = AcademicYear.objects.filter(pk=int(row.value)).first()
        if year is not None:
            return year
    return AcademicYear.objects.order_by("-start_year", "-id").first()


def owing_student_ids(students, year):
    """التخليص للسنة المعطاة. الحساب من student_balance لا من حقل يدوي."""
    from .balances import owing_ids

    return owing_ids(students, year)

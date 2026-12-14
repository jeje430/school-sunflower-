"""هيكل الرسوم الموحّد: أربعة بنود ثابتة تُبنى منها فاتورة كل طالب.

البند القياسي يُعرَّف بـ FeeType.kind، فالسعر يُقرأ من الجدول لا من الكود،
ورسم تجديد القيد وحده ثابت بمقدار 50.000 د.ل لكل الصفوف والسنوات.
"""

from decimal import Decimal

from apps.academics.models import SchoolClass
from apps.academics.profile import school_today

from .models import FeeItem, FeeType, RegistrationFeeRate

ZERO = Decimal("0.000")
CANONICAL_NAMES = {
    FeeType.Kind.REGISTRATION: "تجديد القيد",
    FeeType.Kind.TUITION: "رسوم دراسية",
    FeeType.Kind.BOOKS: "كتب مدرسية",
    FeeType.Kind.UNIFORM: "زي مدرسي",
}
PER_CLASS_KINDS = (
    FeeType.Kind.REGISTRATION,
    FeeType.Kind.TUITION,
    FeeType.Kind.BOOKS,
    FeeType.Kind.UNIFORM,
)
# ترتيب السداد الافتراضي: القيد أولًا ثم الزي والكتب ثم الأقساط الدراسية.
KIND_PRIORITY = {
    FeeType.Kind.REGISTRATION: 0,
    FeeType.Kind.UNIFORM: 1,
    FeeType.Kind.BOOKS: 2,
    FeeType.Kind.TUITION: 3,
    FeeType.Kind.OTHER: 4,
}


def kind_label(kind):
    return FeeType.Kind(kind).label if kind in FeeType.Kind.values else FeeType.Kind.OTHER.label


def priority_of(kind):
    return KIND_PRIORITY.get(kind, KIND_PRIORITY[FeeType.Kind.OTHER])


def kind_for_name(name, legacy_tuition=False):
    """يصنّف اسم الرسم إلى بند قياسي. البند علامة على الصف لا حسابًا في الكود."""
    if legacy_tuition:
        return FeeType.Kind.TUITION
    text = name or ""
    if "كتب" in text:
        return FeeType.Kind.BOOKS
    if "زي" in text:
        return FeeType.Kind.UNIFORM
    if "تسجيل" in text or "قيد" in text:
        return FeeType.Kind.REGISTRATION
    if "تعليم" in text or "دارس" in text or "دراسي" in text:
        return FeeType.Kind.TUITION
    return FeeType.Kind.OTHER


def line_kind(line):
    """بند سطر الفاتورة. السطر بلا رسم يُعدّ بندًا آخر."""
    if line is None or line.fee_item_id is None:
        return FeeType.Kind.OTHER
    return line.fee_item.fee_type.kind


def installment_kind(installment):
    return line_kind(installment.line)


def statement_label(kind, student_name):
    """بيان البند في الإيصال: الرسوم الدراسية تُذكر دفعةً من الرسوم."""
    if kind == FeeType.Kind.TUITION:
        return f"دفعة من الرسوم الدراسية للطالب: {student_name}"
    return kind_label(kind)


def canonical_type(kind):
    """نوع الرسم القياسي للبند. يفضّل نوع التعليم المنقول إن وُجد حتى لا يتكرر البند."""
    rows = FeeType.objects.filter(kind=kind)
    existing = None
    if kind == FeeType.Kind.TUITION:
        existing = rows.filter(legacy_tuition=True).order_by("id").first()
    if existing is None:
        existing = rows.order_by("id").first()
    if existing is not None:
        return existing
    per_class = kind in PER_CLASS_KINDS
    return FeeType.objects.create(
        name=CANONICAL_NAMES[kind],
        kind=kind,
        pricing_mode=FeeType.Mode.PER_CLASS if per_class else FeeType.Mode.FLAT,
        is_optional=False,
        applies_sibling_discount=(kind == FeeType.Kind.TUITION),
        follows_installment_plan=False,
        is_active=True,
    )


def _apply_amount(item, amount):
    if item.amount != amount:
        item.amount = amount
        item.save(update_fields=["amount"])


def registration_general_amount(year):
    rate = RegistrationFeeRate.objects.filter(academic_year=year, school_class__isnull=True).first()
    return rate.amount if rate is not None else ZERO


def registration_override(year, school_class):
    return RegistrationFeeRate.objects.filter(
        academic_year=year,
        school_class=school_class,
    ).first()


def registration_amount(year, school_class):
    override = registration_override(year, school_class)
    return override.amount if override is not None else registration_general_amount(year)


def set_registration_general_amount(year, amount):
    rate, _created = RegistrationFeeRate.objects.update_or_create(
        academic_year=year,
        school_class=None,
        defaults={"amount": amount},
    )
    return rate


def set_registration_override(year, school_class, amount):
    if amount is None:
        RegistrationFeeRate.objects.filter(
            academic_year=year,
            school_class=school_class,
        ).delete()
        return None
    rate, _created = RegistrationFeeRate.objects.update_or_create(
        academic_year=year,
        school_class=school_class,
        defaults={"amount": amount},
    )
    return rate


def registration_item(year, school_class):
    """سطر الرسوم الدراسية للفصل، بمبلغ العام أو استثناء الفصل."""
    fee_type = canonical_type(FeeType.Kind.REGISTRATION)
    if fee_type.pricing_mode != FeeType.Mode.PER_CLASS:
        fee_type.pricing_mode = FeeType.Mode.PER_CLASS
        fee_type.save(update_fields=["pricing_mode"])
    amount = registration_amount(year, school_class)
    due = year.start_date or school_today()
    item = FeeItem.objects.filter(
        academic_year=year, fee_type=fee_type, school_class=school_class
    ).first()
    if item is None:
        if amount <= 0:
            return None
        return FeeItem.objects.create(
            academic_year=year,
            fee_type=fee_type,
            name=f"{fee_type.name} — {school_class.name}",
            amount=amount,
            due_date=due,
            school_class=school_class,
            is_active=True,
        )
    changed = False
    if item.amount != amount:
        item.amount = amount
        changed = True
    if item.due_date is None:
        item.due_date = due
        changed = True
    active = amount > 0
    if item.is_active != active:
        item.is_active = active
        changed = True
    if changed:
        item.save(update_fields=["amount", "due_date", "is_active"])
    return item if active else None


def class_item(year, school_class, kind):
    return FeeItem.objects.filter(
        academic_year=year,
        fee_type=canonical_type(kind),
        school_class=school_class,
    ).first()


def set_class_price(year, school_class, kind, amount):
    """يحدّث أو ينشئ سعر بند صف. المبلغ None يعني لا تغيير."""
    if amount is None:
        return class_item(year, school_class, kind)
    fee_type = canonical_type(kind)
    due = year.start_date or school_today()
    item = FeeItem.objects.filter(
        academic_year=year, fee_type=fee_type, school_class=school_class
    ).first()
    if item is None:
        item = FeeItem.objects.create(
            academic_year=year,
            fee_type=fee_type,
            name=fee_type.name,
            amount=amount,
            due_date=due,
            school_class=school_class,
            is_active=True,
        )
        return item
    changed = False
    if item.amount != amount:
        item.amount = amount
        changed = True
    if item.due_date is None:
        item.due_date = due
        changed = True
    if not item.is_active:
        item.is_active = True
        changed = True
    if changed:
        item.save(update_fields=["amount", "due_date", "is_active"])
    return item


def grid_rows(year, classes):
    """صفوف جدول الإعداد مع سعر القيد الفعلي لكل صف."""
    items = FeeItem.objects.filter(
        academic_year=year,
        fee_type__kind__in=PER_CLASS_KINDS,
        school_class__in=list(classes),
    ).select_related("fee_type")
    index = {}
    for item in items:
        index[(item.school_class_id, item.fee_type.kind)] = item
    rows = []
    for school_class in classes:
        override = registration_override(year, school_class)
        registration = override.amount if override is not None else registration_general_amount(year)
        tuition = index.get((school_class.pk, FeeType.Kind.TUITION))
        books = index.get((school_class.pk, FeeType.Kind.BOOKS))
        uniform = index.get((school_class.pk, FeeType.Kind.UNIFORM))
        total = registration
        for item in (tuition, books, uniform):
            if item is not None:
                total += item.amount
        rows.append(
            {
                "school_class": school_class,
                "registration": registration,
                "registration_override": override.amount if override is not None else None,
                "tuition": tuition,
                "books": books,
                "uniform": uniform,
                "total": total,
            }
        )
    return rows


def classes_for_grid():
    return list(SchoolClass.objects.filter(is_active=True).order_by("sort_order", "id"))

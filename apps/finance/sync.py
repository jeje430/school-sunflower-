"""ينسخ سعر الصف الحالي إلى بند رسوم التعليم حتى تبقى الفواتير والصفحات القديمة على مصدر واحد."""

from .models import FeeItem, FeeType


def tuition_type():
    return FeeType.objects.filter(legacy_tuition=True).first()


def mirror_class_fee(year, school_class, amount):
    fee_type = tuition_type()
    if fee_type is None or amount is None:
        return None
    item = FeeItem.objects.filter(
        academic_year=year,
        fee_type=fee_type,
        school_class=school_class,
    ).first()
    if item is None:
        return FeeItem.objects.create(
            academic_year=year,
            fee_type=fee_type,
            school_class=school_class,
            name=fee_type.name,
            amount=amount,
            is_active=True,
        )
    item.amount = amount
    item.is_active = True
    item.save(update_fields=["amount", "is_active"])
    return item


def retire_class_fee(year, school_class):
    fee_type = tuition_type()
    if fee_type is None:
        return
    FeeItem.objects.filter(
        academic_year=year,
        fee_type=fee_type,
        school_class=school_class,
    ).update(is_active=False)

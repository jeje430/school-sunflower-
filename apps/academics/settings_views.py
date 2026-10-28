"""إعدادات الصفوف وأسعارها وقواعد خصم الإخوة. التعديل للمدير فقط."""

from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render

from apps.accounts.views import forbid_unless_admin
from apps.finance.balances import backdate_limit_days, receipt_number_format
from apps.finance.payment_views import _save_payment_settings

from .audit import write_audit
from .models import AcademicYear, ClassFee, SchoolClass, SchoolSetting, SiblingDiscountRule

LIMIT_KEYS = ("min_siblings_on_form", "max_siblings_on_form")


def _money(value):
    value = (value or "").strip().replace(",", ".")
    if value == "":
        return None
    try:
        amount = Decimal(value)
    except InvalidOperation:
        return False
    if amount < 0:
        return False
    return amount


def _setting_map():
    return {item.key: item.value for item in SchoolSetting.objects.filter(key__in=LIMIT_KEYS)}


@login_required
def school_settings(request):
    blocked = forbid_unless_admin(request)
    if blocked:
        return blocked
    error = ""
    if request.method == "POST":
        error = _handle(request)
        if error == "":
            return redirect("academics:settings")
    years = AcademicYear.objects.all()
    selected_id = request.GET.get("year", "")
    selected = years.filter(pk=selected_id).first() if str(selected_id).isdigit() else years.first()
    classes = list(SchoolClass.objects.all())
    fees = {}
    if selected is not None:
        fees = {item.school_class_id: item.tuition_amount for item in selected.class_fees.all()}
    price_rows = [
        {"pk": item.pk, "name": item.name, "amount": fees.get(item.pk, "")}
        for item in classes
        if item.is_active
    ]
    return render(
        request,
        "academics/settings.html",
        {
            "active": "settings",
            "error": error,
            "classes": classes,
            "years": years,
            "selected": selected,
            "fees": fees,
            "price_rows": price_rows,
            "rules": SiblingDiscountRule.objects.all(),
            "rule_types": SiblingDiscountRule.RuleType.choices,
            "limits": _setting_map(),
            "backdate_days": backdate_limit_days(),
            "receipt_format": receipt_number_format(),
        },
    )


def _handle(request):
    action = request.POST.get("action", "")
    if action == "add_class":
        return _add_class(request)
    if action == "save_classes":
        return _save_classes(request)
    if action == "save_prices":
        return _save_prices(request)
    if action == "add_rule":
        return _add_rule(request)
    if action == "save_rules":
        return _save_rules(request)
    if action == "save_limits":
        return _save_limits(request)
    if action == "save_payment_settings":
        return _save_payment_settings(request)
    return "الإجراء غير معروف."


def _add_class(request):
    name = request.POST.get("name", "").strip()
    order = request.POST.get("sort_order", "").strip()
    if not name:
        return "اكتب اسم الصف."
    if SchoolClass.objects.filter(name=name).exists():
        return "هذا الصف موجود."
    sort_order = int(order) if order.isdigit() else 0
    school_class = SchoolClass.objects.create(name=name, sort_order=sort_order)
    write_audit(request.user, "add_class", "classes", school_class.pk, {"name": name}, request=request)
    messages.success(request, f"أُضيف الصف {name}.")
    return ""


def _save_classes(request):
    for item in SchoolClass.objects.all():
        name = request.POST.get(f"name_{item.pk}", "").strip()
        order = request.POST.get(f"order_{item.pk}", "").strip()
        active = request.POST.get(f"active_{item.pk}") == "1"
        if not name:
            return "اسم الصف لا يُترك فارغًا."
        if not order.isdigit():
            return "ترتيب الصف رقم."
        before = {"name": item.name, "sort_order": item.sort_order, "is_active": item.is_active}
        after = {"name": name, "sort_order": int(order), "is_active": active}
        if before != after:
            item.name = name
            item.sort_order = int(order)
            item.is_active = active
            item.save(update_fields=["name", "sort_order", "is_active"])
            write_audit(request.user, "edit_class", "classes", item.pk, {"before": before, "after": after}, request=request)
    messages.success(request, "حُفظت الصفوف.")
    return ""


def _save_prices(request):
    year = AcademicYear.objects.filter(pk=request.POST.get("year", "")).first()
    if year is None:
        return "اختر السنة أولًا."
    for item in SchoolClass.objects.filter(is_active=True):
        amount = _money(request.POST.get(f"price_{item.pk}", ""))
        if amount is False:
            return "سعر الصف رقم، أو اتركه فارغًا."
        current = ClassFee.objects.filter(academic_year=year, school_class=item).first()
        before = None if current is None else str(current.tuition_amount)
        if amount is None:
            if current is not None:
                current.delete()
                from apps.finance.sync import retire_class_fee

                retire_class_fee(year, item)
                write_audit(
                    request.user,
                    "clear_class_fee",
                    "class_fees",
                    item.pk,
                    {"year": year.name, "class": item.name, "before": before},
                    request=request,
                )
            continue
        fee, _created = ClassFee.objects.update_or_create(
            academic_year=year,
            school_class=item,
            defaults={"tuition_amount": amount},
        )
        from apps.finance.sync import mirror_class_fee

        mirror_class_fee(year, item, amount)
        if before != str(amount):
            write_audit(
                request.user,
                "set_class_fee",
                "class_fees",
                fee.pk,
                {"year": year.name, "class": item.name, "before": before, "after": str(amount)},
                request=request,
            )
    messages.success(request, "حُفظت أسعار السنة.")
    return ""


def _rule_value(rule_type, raw):
    amount = _money(raw)
    if rule_type == SiblingDiscountRule.RuleType.LOWEST:
        return None, ""
    if amount is None or amount is False:
        return None, "اكتب قيمة القاعدة."
    return amount, ""


def _sibling_floor():
    raw = SchoolSetting.objects.filter(key="min_siblings_on_form").values_list("value", flat=True).first()
    if raw and str(raw).isdigit():
        return int(raw)
    return None


def _add_rule(request):
    minimum = request.POST.get("min_siblings", "").strip()
    rule_type = request.POST.get("rule_type", "")
    priority = request.POST.get("priority", "").strip()
    floor = _sibling_floor()
    if floor is None:
        return "عرّف الحد الأدنى لعدد الإخوة في الإعدادات أولًا."
    if not minimum.isdigit() or int(minimum) < floor:
        return "أقل عدد للإخوة لا ينزل عن الحد المحفوظ في الإعدادات."
    if rule_type not in SiblingDiscountRule.RuleType.values:
        return "نوع القاعدة غير معروف."
    value, error = _rule_value(rule_type, request.POST.get("value", ""))
    if error:
        return error
    rule = SiblingDiscountRule.objects.create(
        min_siblings=int(minimum),
        rule_type=rule_type,
        value=value,
        is_active=True,
        priority=int(priority) if priority.lstrip("-").isdigit() else 0,
    )
    write_audit(
        request.user,
        "add_rule",
        "sibling_discount_rules",
        rule.pk,
        {"min_siblings": rule.min_siblings, "rule_type": rule.rule_type, "value": None if value is None else str(value)},
        request=request,
    )
    messages.success(request, "أُضيفت قاعدة الخصم.")
    return ""


def _save_rules(request):
    for rule in SiblingDiscountRule.objects.all():
        active = request.POST.get(f"active_{rule.pk}") == "1"
        priority = request.POST.get(f"priority_{rule.pk}", "").strip()
        minimum = request.POST.get(f"min_{rule.pk}", "").strip()
        floor = _sibling_floor()
        if floor is None:
            return "عرّف الحد الأدنى لعدد الإخوة في الإعدادات أولًا."
        if not minimum.isdigit() or int(minimum) < floor:
            return "أقل عدد للإخوة لا ينزل عن الحد المحفوظ في الإعدادات."
        if not priority.lstrip("-").isdigit():
            return "الأولوية رقم."
        value, error = _rule_value(rule.rule_type, request.POST.get(f"value_{rule.pk}", ""))
        if error:
            return error
        before = {
            "min_siblings": rule.min_siblings,
            "is_active": rule.is_active,
            "priority": rule.priority,
            "value": None if rule.value is None else str(rule.value),
        }
        after = {
            "min_siblings": int(minimum),
            "is_active": active,
            "priority": int(priority),
            "value": None if value is None else str(value),
        }
        if before != after:
            rule.min_siblings = int(minimum)
            rule.is_active = active
            rule.priority = int(priority)
            rule.value = value
            rule.save(update_fields=["min_siblings", "is_active", "priority", "value"])
            write_audit(
                request.user,
                "edit_rule",
                "sibling_discount_rules",
                rule.pk,
                {"before": before, "after": after},
                request=request,
            )
    messages.success(request, "حُفظت قواعد الخصم.")
    return ""


def _save_limits(request):
    cleaned = {}
    for key in LIMIT_KEYS:
        raw = request.POST.get(key, "").strip()
        if not raw.isdigit() or int(raw) < 1:
            return "حدود عدد الإخوة أرقام أكبر من صفر."
        cleaned[key] = raw
    if int(cleaned["min_siblings_on_form"]) > int(cleaned["max_siblings_on_form"]):
        return "الحد الأدنى لا يكون أكبر من الحد الأعلى."
    for key, value in cleaned.items():
        current = SchoolSetting.objects.filter(key=key).first()
        before = None if current is None else current.value
        SchoolSetting.objects.update_or_create(key=key, defaults={"value": value})
        if before != value:
            write_audit(request.user, "edit_setting", "school_settings", key, {"before": before, "after": value}, request=request)
    messages.success(request, "حُفظت حدود النموذج.")
    return ""

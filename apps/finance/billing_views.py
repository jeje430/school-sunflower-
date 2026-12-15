"""شاشات إعداد الرسوم والفواتير. الكتابة على الإعدادات للمدير فقط."""

from calendar import monthrange
from decimal import Decimal, InvalidOperation, ROUND_DOWN

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.db.models import Q
from django.http import HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.views.decorators.http import require_POST

from apps.academics.audit import write_audit
from apps.academics.models import AuditLog, SchoolClass, SchoolSetting
from apps.academics.profile import school_today
from apps.accounts.models import User
from apps.students.models import Enrollment, Student

from .billing import (
    DEFAULT_PLAN_KEY,
    STATUS_LABELS,
    add_optional,
    current_academic_year,
    default_plan,
    family_balances,
    invoice_status,
    money_summary,
    percentages_valid,
    percentage_total,
    preview_recalculation,
    apply_recalculation,
    reverse_line,
    visible_invoices,
)
from . import fees
from .models import FeeItem, FeeType, InstallmentPlan, InstallmentPlanItem, Invoice, InvoiceLine
from .presentation import screen_figures


def _login_or_forbidden(request, allowed, message):
    if not request.user.is_authenticated:
        from django.shortcuts import redirect as login_redirect

        return login_redirect("accounts:login")
    if not request.user.has_role(*allowed):
        return HttpResponseForbidden(message)
    return None


def _admin(request):
    return _login_or_forbidden(request, (User.Role.ADMIN,), "إعداد الرسوم للمدير فقط.")


def _invoice_reader(request):
    return _login_or_forbidden(
        request,
        (User.Role.ADMIN, User.Role.GENERAL_STAFF, User.Role.FINANCE),
        "الفواتير للمدير والحسابات فقط.",
    )


def _optional_editor(request):
    return _login_or_forbidden(
        request,
        (User.Role.ADMIN,),
        "إضافة البند الاختياري للمدير فقط.",
    )


def _money(raw):
    text = (raw or "").strip().replace(",", ".")
    if not text:
        return None
    try:
        return Decimal(text).quantize(Decimal("0.001"))
    except InvalidOperation:
        return None


def _snapshot_type(fee_type):
    return {
        "name": fee_type.name,
        "kind": fee_type.kind,
        "pricing_mode": fee_type.pricing_mode,
        "is_optional": fee_type.is_optional,
        "applies_sibling_discount": fee_type.applies_sibling_discount,
        "follows_installment_plan": fee_type.follows_installment_plan,
        "is_active": fee_type.is_active,
    }


def _price_type(name, school_class):
    kind = fees.kind_for_name(name)
    legacy = FeeType.objects.filter(legacy_tuition=True).first()
    if legacy is not None and (name == legacy.name or kind == FeeType.Kind.TUITION):
        fee_type = legacy
    else:
        fee_type = FeeType.objects.filter(name=name, legacy_tuition=False).first()
    mode = FeeType.Mode.PER_CLASS if school_class is not None else FeeType.Mode.FLAT
    if fee_type is not None and fee_type.pricing_mode != mode:
        if fee_type.legacy_tuition and school_class is None:
            return None, None, "رسوم التعليم تُكتب لكل صف."
        return None, None, "هذا الاسم مستخدم لنطاق مختلف. اختر الاسم مع نفس نطاق الصف."
    if fee_type is None:
        fee_type = FeeType(
            name=name,
            kind=kind,
            pricing_mode=mode,
            legacy_tuition=False,
        )
    before = _snapshot_type(fee_type) if fee_type.pk else None
    if not fee_type.legacy_tuition:
        fee_type.name = name
        fee_type.pricing_mode = mode
        fee_type.kind = kind
    fee_type.is_optional = False
    fee_type.applies_sibling_discount = fee_type.kind == FeeType.Kind.TUITION
    fee_type.follows_installment_plan = False
    fee_type.is_active = True
    fee_type.save()
    return fee_type, before, ""


def _due_for(year, current):
    if current:
        return current
    if year.start_date:
        return year.start_date
    return school_today()


@login_required
def fee_types(request):
    blocked = _admin(request)
    if blocked:
        return blocked
    return redirect("finance:fee_items")


def _remember_type(request, fee_type, before):
    if before != _snapshot_type(fee_type):
        write_audit(
            request.user,
            "save_fee_type",
            "fee_types",
            fee_type.pk,
            old_value=before,
            new_value=_snapshot_type(fee_type),
            request=request,
        )


def _apply_type_flags(fee_type, name, school_class, keep_pk=None):
    mode = FeeType.Mode.PER_CLASS if school_class is not None else FeeType.Mode.FLAT
    others = fee_type.items.exclude(pk=keep_pk).exists() if fee_type.pk else False
    if fee_type.pricing_mode != mode:
        if fee_type.legacy_tuition and school_class is None:
            return "رسوم التعليم تُكتب لكل صف."
        if others:
            return "هذا الاسم مستخدم لنطاق مختلف. اختر الاسم مع نفس نطاق الصف."
        fee_type.pricing_mode = mode
    if not fee_type.legacy_tuition:
        fee_type.name = name
        fee_type.kind = fees.kind_for_name(name)
    fee_type.is_optional = False
    fee_type.applies_sibling_discount = fee_type.kind == FeeType.Kind.TUITION
    fee_type.follows_installment_plan = False
    fee_type.is_active = True
    fee_type.save()
    return ""


def _save_price(request, year):
    name = (request.POST.get("name") or "").strip()
    amount = _money(request.POST.get("amount"))
    class_raw = (request.POST.get("school_class") or "").strip()
    school_class = SchoolClass.objects.filter(pk=class_raw).first() if class_raw.isdigit() else None
    pk = (request.POST.get("pk") or "").strip()
    if not name:
        return "اكتب اسم الرسم."
    if class_raw and school_class is None:
        return "اختر الصف."
    if amount is None or amount <= 0:
        return "اكتب المبلغ بالدينار، مثل 35.000."
    item = FeeItem.objects.filter(pk=pk).select_related("fee_type").first() if pk.isdigit() else None
    if pk and item is None:
        return "الرسم غير موجود."
    if item is not None:
        fee_type = item.fee_type
        type_before = _snapshot_type(fee_type)
        type_error = _apply_type_flags(fee_type, name, school_class, item.pk)
        if type_error:
            return type_error
        _remember_type(request, fee_type, type_before)
    else:
        fee_type, type_before, type_error = _price_type(name, school_class)
        if type_error:
            return type_error
        _remember_type(request, fee_type, type_before)
    before = None
    if item is None:
        lookup = {"academic_year": year, "fee_type": fee_type, "school_class": school_class}
        if school_class is None:
            item = FeeItem.objects.filter(**lookup, name=name).first()
        else:
            item = FeeItem.objects.filter(**lookup).first()
    if item is None:
        item = FeeItem(academic_year=year, fee_type=fee_type, due_date=_due_for(year, None))
    else:
        before = {"amount": str(item.amount), "name": item.name, "due_date": str(item.due_date or "")}
        item.due_date = _due_for(year, item.due_date)
    item.fee_type = fee_type
    item.school_class = school_class
    item.name = name
    item.amount = amount
    item.is_active = True
    try:
        item.full_clean()
        item.save()
    except (ValidationError, IntegrityError) as exc:
        if isinstance(exc, ValidationError):
            return " ".join(exc.messages)
        return "هذا الرسم موجود لهذا الصف. عدّل المبلغ من الجدول."
    write_audit(
        request.user,
        "save_fee_item",
        "fee_items",
        item.pk,
        old_value=before,
        new_value={"amount": str(item.amount), "name": item.name, "due_date": str(item.due_date or "")},
        request=request,
    )
    messages.success(request, "حُفظ الرسم.")
    return ""


def _delete_price(request):
    item = FeeItem.objects.filter(pk=request.POST.get("pk") or 0).select_related("fee_type").first()
    if item is None:
        return "الرسم غير موجود."
    if InvoiceLine.objects.filter(fee_item=item).exists():
        return "هذا الرسم داخل فواتير. لا يُحذف، والسجلات المالية تبقى."
    fee_type = item.fee_type
    before = {"amount": str(item.amount), "name": item.name}
    item.delete()
    write_audit(
        request.user,
        "delete_fee_item",
        "fee_items",
        item.pk,
        old_value=before,
        new_value=None,
        request=request,
    )
    if not fee_type.legacy_tuition and not fee_type.items.exists():
        fee_type.delete()
    messages.success(request, "حُذف الرسم.")
    return ""


def _price_rows(year, query):
    items = FeeItem.objects.select_related("academic_year", "fee_type", "school_class")
    if year is not None:
        items = items.filter(academic_year=year)
    if query:
        items = items.filter(
            Q(name__icontains=query) | Q(fee_type__name__icontains=query) | Q(school_class__name__icontains=query)
        )
    items = list(items.order_by("fee_type__name", "school_class__name", "id"))
    added = {}
    if items:
        logs = AuditLog.objects.filter(
            table_name="fee_items",
            row_id__in=[str(item.pk) for item in items],
        ).order_by("id")
        for log in logs:
            added.setdefault(log.row_id, log.created_at)
    rows = []
    for item in items:
        rows.append(
            {
                "item": item,
                "name": item.name or item.fee_type.name,
                "class_name": item.school_class.name if item.school_class_id else "لكل المدرسة",
                "added": added.get(str(item.pk)),
            }
        )
    return rows


@login_required
def fee_items(request):
    return _fee_management(request)


@login_required
def financial_management(request):
    blocked = _admin(request)
    if blocked:
        return blocked
    return render(request, "finance/management.html", {"active": "finance"})


GRID_FIELDS = (
    ("tuition", FeeType.Kind.TUITION),
    ("books", FeeType.Kind.BOOKS),
    ("uniform", FeeType.Kind.UNIFORM),
)


def _grid_value(raw):
    """قيمة خانة في جدول الرسوم. الفراغ يعني لا تغيير."""
    text = (raw or "").strip().replace(",", ".")
    if not text:
        return None, ""
    try:
        amount = Decimal(text).quantize(Decimal("0.001"))
    except InvalidOperation:
        return None, "اكتب المبالغ بالدينار، مثل 350.000."
    if amount < 0:
        return None, "المبلغ لا يكون سالبًا."
    return amount, ""


def _grid_scope(request, classes):
    only = (request.POST.get("only") or "").strip()
    if only.isdigit():
        return [item for item in classes if str(item.pk) == only]
    return classes


def _collect_grid(request, classes):
    """يقرأ خانات الجدول. يعيد القيم أو خطأ الإدخال."""
    general, error = _grid_value(request.POST.get("registration_general"))
    if error or general is None:
        return None, error or "اكتب مبلغ تجديد القيد العام."
    values = {}
    for school_class in classes:
        row = {}
        override, error = _grid_value(request.POST.get(f"registration_override_{school_class.pk}"))
        if error:
            return None, error
        row["registration_override"] = override
        for field, kind in GRID_FIELDS:
            amount, error = _grid_value(request.POST.get(f"{field}_{school_class.pk}"))
            if error:
                return None, error
            row[kind] = amount
        values[school_class.pk] = row
    return {"general_registration": general, "classes": values}, ""


def _save_grid(request, year, classes, values):
    """يحفظ السعر العام واستثناءات الصفوف وأسعار البنود مع سجل تدقيق."""
    with transaction.atomic():
        old_general = fees.registration_general_amount(year)
        new_general = values["general_registration"]
        fees.set_registration_general_amount(year, new_general)
        if old_general != new_general:
            write_audit(
                request.user,
                "save_registration_general",
                "registration_fee_rates",
                year.pk,
                old_value={"amount": str(old_general)},
                new_value={"amount": str(new_general), "year": year.name},
                request=request,
            )
        for school_class in classes:
            row = values["classes"][school_class.pk]
            previous_override = fees.registration_override(year, school_class)
            before_override = str(previous_override.amount) if previous_override is not None else None
            new_override = row["registration_override"]
            if before_override != (str(new_override) if new_override is not None else None):
                updated_override = fees.set_registration_override(year, school_class, new_override)
                write_audit(
                    request.user,
                    "save_registration_class",
                    "registration_fee_rates",
                    updated_override.pk if updated_override is not None else (
                        previous_override.pk if previous_override is not None else year.pk
                    ),
                    old_value={"amount": before_override, "class": school_class.name},
                    new_value={
                        "amount": str(new_override) if new_override is not None else None,
                        "class": school_class.name,
                        "year": year.name,
                    },
                    request=request,
                )
            for _field, kind in GRID_FIELDS:
                amount = row[kind]
                if amount is None:
                    continue
                current = fees.class_item(year, school_class, kind)
                before = str(current.amount) if current is not None else None
                item = fees.set_class_price(year, school_class, kind, amount)
                after = str(item.amount) if item is not None else None
                if before != after:
                    write_audit(
                        request.user,
                        "save_fee_item",
                        "fee_items",
                        item.pk,
                        old_value={"amount": before, "name": item.name},
                        new_value={"amount": after, "name": item.name},
                        request=request,
                    )


def _fee_management(request):
    """إعداد رسم القيد وأسعار الرسوم الإضافية من صفحة واحدة."""
    blocked = _admin(request)
    if blocked:
        return blocked
    error = ""
    year = current_academic_year()
    classes = fees.classes_for_grid()
    route_name = getattr(request.resolver_match, "url_name", "")
    action = request.POST.get("action") or ""
    price_action = action in ("price_save", "price_delete") or route_name == "fee_items"
    if request.method == "POST":
        if year is None:
            error = "حدّد السنة الدراسية أولًا."
        elif price_action:
            if action == "price_delete":
                error = _delete_price(request)
            elif action == "delete":
                error = _delete_price(request)
            else:
                error = _save_price(request, year)
            if not error:
                return redirect("finance:fee_settings")
        elif action == "save":
            scope = _grid_scope(request, classes)
            values, error = _collect_grid(request, scope)
            if not error:
                _save_grid(request, year, scope, values)
                messages.success(request, "حُفظ هيكل الرسوم.")
                return redirect("finance:fee_settings")
        else:
            error = "تعذّر تحديد الإجراء المطلوب."
    rows = fees.grid_rows(year, classes) if year is not None else []
    query = (request.GET.get("q") or request.POST.get("q") or "").strip()
    edit_id = (request.GET.get("edit") or "").strip()
    if not edit_id and error and price_action:
        edit_id = (request.POST.get("pk") or "").strip()
    editing = None
    if edit_id.isdigit():
        editing = FeeItem.objects.filter(pk=edit_id).select_related("school_class").first()
    return render(
        request,
        "finance/fee_settings.html",
        {
            "active": "finance",
            "rows": rows,
            "year": year,
            "registration_general_amount": fees.registration_general_amount(year),
            "price_rows": _price_rows(year, query),
            "classes": SchoolClass.objects.filter(is_active=True),
            "query": query,
            "editing": editing,
            "error": error,
        },
    )


@login_required
def fee_settings(request):
    """إعداد هيكل الرسوم وأسعار الصفوف في صفحة موحدة."""
    return _fee_management(request)


@login_required
def plans(request):
    blocked = _admin(request)
    if blocked:
        return blocked
    error = ""
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "create":
            name = (request.POST.get("plan_name") or "").strip()
            start_date = parse_date((request.POST.get("start_date") or "").strip())
            try:
                interval_months = int(request.POST.get("interval_months") or "")
                installments_count = int(request.POST.get("installments_count") or "")
            except ValueError:
                interval_months = installments_count = 0

            if not name or len(name) > 120:
                error = "أدخل اسمًا للخطة لا يتجاوز 120 حرفًا."
            elif start_date is None:
                error = "أدخل تاريخًا صحيحًا لاستحقاق أول قسط."
            elif interval_months not in (1, 2, 3, 4):
                error = "اختر فاصلًا زمنيًا من شهر إلى أربعة أشهر."
            elif not 1 <= installments_count <= 12:
                error = "عدد الأقساط يجب أن يكون بين 1 و12."
            else:
                year = current_academic_year()
                base_percentage = (
                    Decimal("100.000") / Decimal(installments_count)
                ).quantize(Decimal("0.001"), rounding=ROUND_DOWN)
                last_percentage = Decimal("100.000") - base_percentage * (installments_count - 1)
                schedule = []
                for index in range(installments_count):
                    month_offset = start_date.month - 1 + index * interval_months
                    year_number = start_date.year + month_offset // 12
                    month_number = month_offset % 12 + 1
                    day = min(start_date.day, monthrange(year_number, month_number)[1])
                    due_date = start_date.replace(year=year_number, month=month_number, day=day)
                    percentage = last_percentage if index == installments_count - 1 else base_percentage
                    schedule.append((index + 1, due_date, percentage))

                if year is not None and any(
                    (year.start_date and due_date < year.start_date)
                    or (year.end_date and due_date > year.end_date)
                    for _, due_date, _ in schedule
                ):
                    error = "يجب أن تقع تواريخ الأقساط ضمن حدود السنة الدراسية المحددة."
                else:
                    try:
                        with transaction.atomic():
                            plan = InstallmentPlan.objects.create(name=name, is_active=True)
                            for sequence, due_date, percentage in schedule:
                                item = InstallmentPlanItem(
                                    plan=plan,
                                    sequence=sequence,
                                    due_date=due_date,
                                    percentage=percentage,
                                )
                                item.full_clean()
                                item.save()
                            write_audit(
                                request.user,
                                "create_installment_plan",
                                "installment_plans",
                                plan.pk,
                                old_value=None,
                                new_value={
                                    "name": plan.name,
                                    "installments": installments_count,
                                    "percentage_total": "100.000",
                                },
                                request=request,
                            )
                    except (IntegrityError, ValidationError) as exc:
                        error = (
                            " ".join(exc.messages)
                            if isinstance(exc, ValidationError)
                            else "تعذّر حفظ خطة الأقساط."
                        )
                    else:
                        messages.success(request, "تم إنشاء خطة الأقساط بمجموع نسب 100%.")
                        return redirect("finance:plans")
        elif action == "default":
            raw_plan = (request.POST.get("plan") or "").strip()
            plan = InstallmentPlan.objects.filter(pk=raw_plan).first() if raw_plan.isdigit() else None
            if plan is None or not plan.is_active or not plan.items.exists() or not percentages_valid(plan):
                error = "اختر خطة مفعّلة ومكتملة مجموع نسبها 100%."
            else:
                with transaction.atomic():
                    setting = SchoolSetting.objects.filter(key=DEFAULT_PLAN_KEY).first()
                    before = None if setting is None else setting.value
                    if setting is None:
                        SchoolSetting.objects.create(key=DEFAULT_PLAN_KEY, value=str(plan.pk))
                    elif setting.value != str(plan.pk):
                        setting.value = str(plan.pk)
                        setting.save(update_fields=["value"])
                    if before != str(plan.pk):
                        write_audit(
                            request.user,
                            "set_default_installment_plan",
                            "school_settings",
                            DEFAULT_PLAN_KEY,
                            old_value={"plan": before},
                            new_value={"plan": plan.pk},
                            request=request,
                        )
                messages.success(request, "تم تحديد الخطة الافتراضية للطلاب الجدد.")
                return redirect("finance:plans")
        else:
            error = "تعذّر تحديد الإجراء المطلوب."

    plans_list = list(InstallmentPlan.objects.prefetch_related("items").all())
    current = default_plan()
    for plan in plans_list:
        plan.is_default = current is not None and current.pk == plan.pk
        plan.percentage_total = percentage_total(plan)
        plan.can_set_default = plan.is_active and plan.items.exists() and percentages_valid(plan)
    return render(
        request,
        "finance/plans.html",
        {
            "active": "finance",
            "plans": plans_list,
            "error": error,
            "plan_name": request.POST.get("plan_name", "") if error else "",
            "start_date": request.POST.get("start_date", "") if error else "",
        },
    )


@login_required
@require_POST
def toggle_plan_status(request, pk):
    blocked = _admin(request)
    if blocked:
        return blocked
    with transaction.atomic():
        plan = get_object_or_404(InstallmentPlan.objects.select_for_update(), pk=pk)
        before = plan.is_active
        if before and SchoolSetting.objects.filter(key=DEFAULT_PLAN_KEY, value=str(plan.pk)).exists():
            messages.error(request, "عيّن خطة بديلة كافتراضية قبل تعطيل الخطة الحالية.")
            return redirect("finance:plans")
        plan.is_active = not before
        plan.save(update_fields=["is_active"])
        write_audit(
            request.user,
            "toggle_installment_plan",
            "installment_plans",
            plan.pk,
            old_value={"is_active": before},
            new_value={"is_active": plan.is_active},
            request=request,
        )
    messages.success(request, "تم تغيير حالة خطة الأقساط.")
    return redirect("finance:plans")


def _fee_catalog_role(enable, restore):
    with connection.cursor() as cursor:
        cursor.execute("SELECT set_config('app.user_role', %s, false)", ["admin" if enable else restore])


def _enrolled(year):
    return Student.objects.filter(status=Student.Status.ACTIVE).filter(
        Q(enrollments__academic_year=year, enrollments__status=Enrollment.Status.ACTIVE)
        | Q(registration_year=year.start_year)
    ).distinct()


def _new_optional_item(request, year, name, fee_type, amount, due):
    restore = "admin" if request.user.role == User.Role.ADMIN else ""
    _fee_catalog_role(True, restore)
    try:
        if fee_type is None:
            fee_type = FeeType.objects.create(
                name=name,
                pricing_mode=FeeType.Mode.FLAT,
                is_optional=True,
                follows_installment_plan=False,
                applies_sibling_discount=False,
                is_active=True,
            )
        existing = FeeItem.objects.filter(
            academic_year=year,
            fee_type=fee_type,
            name=name,
            school_class__isnull=True,
        ).first()
        if existing is not None:
            if existing.amount != amount or (existing.due_date or None) != due:
                return None, "هذا الاسم مستخدم بمبلغ أو تاريخ مختلف. اكتب اسمًا يميز هذا النشاط."
            return existing, ""
        item = FeeItem(
            academic_year=year,
            fee_type=fee_type,
            name=name,
            amount=amount,
            due_date=due,
            is_active=True,
        )
        item.full_clean()
        item.save()
        write_audit(
            request.user,
            "save_fee_item",
            "fee_items",
            item.pk,
            old_value=None,
            new_value={"amount": str(item.amount), "name": item.name, "due_date": str(item.due_date or "")},
            request=request,
        )
        return item, ""
    except (ValidationError, IntegrityError):
        return None, "تعذّر حفظ البند. راجع الاسم والمبلغ."
    finally:
        _fee_catalog_role(False, restore)


def _optional_groups(lines):
    grouped = {}
    order = []
    for line in lines:
        added = timezone.localtime(line.created_at).date()
        key = (line.fee_item_id, added)
        if key not in grouped:
            grouped[key] = []
            order.append(key)
        grouped[key].append(line)
    rows = []
    for fee_item_id, added in order:
        batch = grouped[(fee_item_id, added)]
        students = []
        seen = set()
        classes = set()
        for line in batch:
            student = line.invoice.student
            if student.pk in seen:
                continue
            seen.add(student.pk)
            students.append(student)
            if student.school_class_id:
                classes.add(student.school_class_id)
        count = len(students)
        if count == 1:
            target = students[0].full_name
        elif count > 1 and len(classes) > 1:
            target = f"{len(classes)} فصول"
        elif count > 1 and len(classes) == 1 and students[0].school_class_id:
            target = students[0].school_class.name
        else:
            target = f"{count} طلاب"
        rows.append(
            {
                "name": batch[0].fee_item.name,
                "amount": batch[0].final_amount,
                "target": target,
                "count": count,
                "added": added,
                "fee_item": fee_item_id,
            }
        )
    year = current_academic_year()
    if year is not None:
        enrolled = set(_enrolled(year).values_list("pk", flat=True))
        for row, (_fee_item_id, added) in zip(rows, order):
            batch = grouped[(_fee_item_id, added)]
            ids = {line.invoice.student_id for line in batch}
            if enrolled and ids == enrolled:
                row["target"] = "المدرسة كاملة"
    return rows


@login_required
def optional_fee(request):
    blocked = _optional_editor(request)
    if blocked:
        return blocked
    error = ""
    if request.method == "POST" and request.POST.get("action") == "add" and request.POST.get("fee_item"):
        item = FeeItem.objects.filter(pk=request.POST.get("fee_item") or 0).select_related("fee_type").first()
        if item is None:
            error = "اختر البند الاختياري."
        else:
            target = request.POST.get("target") or ""
            if target == "class":
                school_class = SchoolClass.objects.filter(pk=request.POST.get("school_class") or 0).first()
                students = Student.objects.filter(
                    school_class=school_class,
                    registration_year=item.academic_year.start_year,
                    status=Student.Status.ACTIVE,
                ) if school_class else Student.objects.none()
            else:
                ids = request.POST.getlist("students")
                students = Student.objects.filter(pk__in=ids, status=Student.Status.ACTIVE)
            if not students.exists():
                error = "اختر طلابًا أو صفًا فيه طلاب."
            else:
                with transaction.atomic():
                    error = add_optional(students, item, request.user, request)
                if not error:
                    messages.success(request, "أُضيف البند إلى الفواتير.")
                    return redirect("finance:optional")
    elif request.method == "POST" and request.POST.get("action") == "add":
        year = current_academic_year()
        name = (request.POST.get("item_name") or "").strip()
        amount = _money(request.POST.get("amount"))
        due = parse_date(request.POST.get("due_date") or "")
        target = request.POST.get("target") or ""
        if year is None:
            error = "حدّد السنة الدراسية أولًا."
        elif not name:
            error = "اكتب اسم البند."
        elif amount is None or amount <= 0:
            error = "اكتب المبلغ بالدينار، مثل 35.000."
        else:
            if target == "school":
                students = _enrolled(year).distinct()
            elif target == "classes":
                class_ids = request.POST.getlist("classes")
                students = _enrolled(year).filter(
                    Q(school_class_id__in=class_ids)
                    | Q(enrollments__school_class_id__in=class_ids, enrollments__academic_year=year)
                ).distinct()
            else:
                students = Student.objects.filter(
                    pk__in=request.POST.getlist("students"),
                    status=Student.Status.ACTIVE,
                )
            if not students.exists():
                error = "اختر طلابًا أو فصولًا فيها طلاب."
            else:
                with transaction.atomic():
                    item, error = _new_optional_item(request, year, name, None, amount, due)
                    if not error:
                        error = add_optional(list(students), item, request.user, request)
                    if error:
                        transaction.set_rollback(True)
                if not error:
                    messages.success(request, "أُضيف البند إلى الفواتير.")
                    return redirect("finance:optional")
    if request.method == "POST" and request.POST.get("action") == "remove":
        line = InvoiceLine.objects.filter(pk=request.POST.get("line") or 0).select_related("fee_item__fee_type").first()
        if line is None or not line.fee_item.fee_type.is_optional or line.is_reversal:
            error = "اختر سطر بند اختياري لعكسه."
        else:
            with transaction.atomic():
                error = reverse_line(line, request.user, request)
            if not error:
                return redirect("finance:optional")
    if request.method == "POST" and request.POST.get("action") == "remove_group":
        day = parse_date(request.POST.get("added_on") or "")
        batch = InvoiceLine.objects.filter(
            fee_item_id=request.POST.get("fee_item") or 0,
            is_reversal=False,
            created_at__date=day,
        ).exclude(reversals__isnull=False).select_related("fee_item__fee_type")
        if day is None or not batch.exists():
            error = "اختر سطر بند اختياري لعكسه."
        else:
            with transaction.atomic():
                for line in batch:
                    if not line.fee_item.fee_type.is_optional:
                        error = "اختر سطر بند اختياري لعكسه."
                        break
                    error = reverse_line(line, request.user, request)
                    if error:
                        break
                if error:
                    transaction.set_rollback(True)
            if not error:
                return redirect("finance:optional")
    lines = (
        InvoiceLine.objects.filter(fee_item__fee_type__is_optional=True, is_reversal=False)
        .exclude(reversals__isnull=False)
        .select_related("invoice__student__school_class", "fee_item")
        .order_by("-created_at", "-id")
    )
    return render(
        request,
        "finance/optional.html",
        {
            "active": "fees",
            "classes": SchoolClass.objects.filter(is_active=True),
            "students": Student.objects.filter(status=Student.Status.ACTIVE).order_by("given_name"),
            "groups": _optional_groups(lines),
            "error": error,
        },
    )


def _ledger(request):
    blocked = _invoice_reader(request)
    if blocked:
        return blocked
    rows = []
    for invoice in visible_invoices(request.user):
        charged, paid, balance = money_summary(invoice)
        rows.append(
            {
                "invoice": invoice,
                "charged": charged,
                "paid": paid,
                "balance": balance,
                "status": STATUS_LABELS[invoice_status(invoice)],
            }
        )
    return render(
        request,
        "finance/invoices.html",
        {"active": "fees", "rows": rows, "families": family_balances(), "kpis": screen_figures(request.user)},
    )


@login_required
def invoices(request):
    return _ledger(request)


@login_required
def balances(request):
    return _ledger(request)


@login_required
def invoice_detail(request, pk):
    blocked = _invoice_reader(request)
    if blocked:
        return blocked
    invoice = get_object_or_404(visible_invoices(request.user), pk=pk)
    error = ""
    if request.method == "POST" and request.POST.get("action") == "recalculate":
        if request.user.role != User.Role.ADMIN:
            return HttpResponseForbidden("إعادة الاحتساب للمدير فقط.")
        reason = request.POST.get("reason") or ""
        if request.POST.get("confirm") != "1" or not reason.strip():
            error = "اكتب سبب إعادة الاحتساب وأكّد التنفيذ."
        else:
            with transaction.atomic():
                error = apply_recalculation(invoice, request.user, request, reason)
                if error:
                    transaction.set_rollback(True)
            if not error:
                messages.success(request, "أُضيفت تسوية إن وُجد فرق. الأسطر القديمة لم تتغير.")
                return redirect("finance:invoice", pk=invoice.pk)
    if request.method == "POST" and request.POST.get("action") == "override":
        if request.user.role != User.Role.ADMIN:
            return HttpResponseForbidden("تغيير خطة الطالب للمدير فقط.")
        plan = InstallmentPlan.objects.filter(pk=request.POST.get("plan") or 0, is_active=True).first()
        reason = (request.POST.get("reason") or "").strip()
        if plan is None or not percentages_valid(plan):
            error = "اختر خطة نسبها 100."
        elif not reason:
            error = "تغيير الخطة يحتاج سببًا."
        else:
            before = {"plan": invoice.plan_id, "reason": invoice.plan_override_reason}
            invoice.plan = plan
            invoice.plan_override_reason = reason
            invoice.save(update_fields=["plan", "plan_override_reason"])
            write_audit(
                request.user,
                "override_installment_plan",
                "invoices",
                invoice.pk,
                old_value=before,
                new_value={"plan": plan.pk, "reason": reason},
                request=request,
            )
            messages.success(request, "حُفظت الخطة للطالب. الأقساط السابقة بقيت، والبنود الجديدة تتبع الخطة.")
            return redirect("finance:invoice", pk=invoice.pk)
    charged, paid, balance = money_summary(invoice)
    from apps.students.enrollment import open_enrollment

    year_enrollment = open_enrollment(invoice.student, invoice.academic_year)
    year_class = year_enrollment.school_class if year_enrollment is not None else invoice.student.school_class
    return render(
        request,
        "finance/invoice.html",
        {
            "active": "fees",
            "invoice": invoice,
            "lines": invoice.lines.select_related("fee_item"),
            "installments": invoice.installments.all(),
            "charged": charged,
            "paid": paid,
            "balance": balance,
            "status": STATUS_LABELS[invoice_status(invoice)],
            "plans": InstallmentPlan.objects.filter(is_active=True),
            "can_edit": request.user.role == User.Role.ADMIN,
            "preview": preview_recalculation(invoice) if request.user.role == User.Role.ADMIN else [],
            "error": error,
            "year_class": year_class,
            "sibling_recalc": _sibling_recalc(invoice),
        },
    )


def _sibling_recalc(invoice):
    from apps.students.models import WithdrawalSiblingFlag

    return WithdrawalSiblingFlag.objects.filter(invoice=invoice).exists()

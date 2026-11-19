"""شاشات إعداد الرسوم والفواتير. الكتابة على الإعدادات للمدير فقط."""

from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.db.models import Q
from django.http import HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.dateparse import parse_date

from apps.academics.audit import write_audit
from apps.academics.models import AuditLog, SchoolClass
from apps.academics.profile import school_today
from apps.accounts.models import User
from apps.students.models import Enrollment, Student

from .billing import (
    STATUS_LABELS,
    add_optional,
    current_academic_year,
    family_balances,
    invoice_status,
    money_summary,
    percentages_valid,
    preview_recalculation,
    apply_recalculation,
    reverse_line,
    visible_invoices,
)
from . import fees
from .models import FeeItem, FeeType, InstallmentPlan, Invoice, InvoiceLine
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
        (User.Role.ADMIN, User.Role.FINANCE),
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
    blocked = _admin(request)
    if blocked:
        return blocked
    error = ""
    year = current_academic_year()
    if request.method == "POST":
        if year is None:
            error = "حدّد السنة الدراسية أولًا."
        elif request.POST.get("action") == "delete":
            error = _delete_price(request)
        else:
            error = _save_price(request, year)
        if not error:
            return redirect("finance:fee_items")
    query = (request.GET.get("q") or "").strip()
    editing = None
    edit_id = (request.GET.get("edit") or "").strip()
    if edit_id.isdigit():
        editing = FeeItem.objects.filter(pk=edit_id).select_related("school_class").first()
    return render(
        request,
        "finance/fee_items.html",
        {
            "active": "fees",
            "rows": _price_rows(year, query),
            "classes": SchoolClass.objects.filter(is_active=True),
            "year": year,
            "query": query,
            "editing": editing,
            "error": error,
        },
    )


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
    values = {}
    for school_class in classes:
        row = {}
        for field, kind in GRID_FIELDS:
            amount, error = _grid_value(request.POST.get(f"{field}_{school_class.pk}"))
            if error:
                return None, error
            row[kind] = amount
        values[school_class.pk] = row
    return values, ""


def _save_grid(request, year, classes, values):
    """يثبّت أسعار البنود الثلاثة لكل صف مع سجل تدقيق لكل تغيير."""
    with transaction.atomic():
        for school_class in classes:
            row = values[school_class.pk]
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


@login_required
def fee_settings(request):
    """جدول هيكل الرسوم: رسم القيد ثابت، وأسعار البنود الثلاثة لكل صف في شاشة واحدة."""
    blocked = _admin(request)
    if blocked:
        return blocked
    error = ""
    year = current_academic_year()
    classes = fees.classes_for_grid()
    if request.method == "POST":
        scope = _grid_scope(request, classes)
        if year is None:
            error = "حدّد السنة الدراسية أولًا."
        else:
            values, error = _collect_grid(request, scope)
            if not error:
                _save_grid(request, year, scope, values)
                messages.success(request, "حُفظ هيكل الرسوم.")
                return redirect("finance:fee_settings")
    rows = fees.grid_rows(year, classes) if year is not None else []
    return render(
        request,
        "finance/fee_settings.html",
        {
            "active": "fees",
            "rows": rows,
            "year": year,
            "registration_amount": fees.REGISTRATION_AMOUNT,
            "error": error,
        },
    )


@login_required
def plans(request):
    blocked = _admin(request)
    if blocked:
        return blocked
    return redirect("finance:fee_items")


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

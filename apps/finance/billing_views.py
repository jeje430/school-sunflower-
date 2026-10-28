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
from apps.academics.models import AcademicYear, SchoolClass, SchoolSetting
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
    preview_recalculation,
    apply_recalculation,
    reverse_line,
    visible_invoices,
)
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
        (User.Role.ADMIN, User.Role.FINANCE),
        "الفواتير للمدير والحسابات فقط.",
    )


def _optional_editor(request):
    return _login_or_forbidden(
        request,
        (User.Role.ADMIN, User.Role.REGISTRAR),
        "إضافة البند الاختياري للمدير وموظف التسجيل.",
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
        "pricing_mode": fee_type.pricing_mode,
        "is_optional": fee_type.is_optional,
        "applies_sibling_discount": fee_type.applies_sibling_discount,
        "follows_installment_plan": fee_type.follows_installment_plan,
        "is_active": fee_type.is_active,
    }


@login_required
def fee_types(request):
    blocked = _admin(request)
    if blocked:
        return blocked
    error = ""
    if request.method == "POST":
        name = (request.POST.get("name") or "").strip()
        mode = request.POST.get("pricing_mode") or ""
        if not name or mode not in FeeType.Mode.values:
            error = "اكتب اسم النوع واختر طريقة التسعير."
        else:
            pk = (request.POST.get("pk") or "").strip()
            before = None
            if pk.isdigit():
                fee_type = get_object_or_404(FeeType, pk=pk)
                before = _snapshot_type(fee_type)
            else:
                fee_type = FeeType(legacy_tuition=False)
            fee_type.name = name
            fee_type.pricing_mode = mode
            fee_type.is_optional = request.POST.get("is_optional") == "1"
            fee_type.applies_sibling_discount = request.POST.get("applies_sibling_discount") == "1"
            fee_type.follows_installment_plan = request.POST.get("follows_installment_plan") == "1"
            fee_type.is_active = request.POST.get("is_active") != "0"
            fee_type.save()
            write_audit(
                request.user,
                "save_fee_type",
                "fee_types",
                fee_type.pk,
                old_value=before,
                new_value=_snapshot_type(fee_type),
                request=request,
            )
            messages.success(request, "حُفظ نوع الرسم.")
            return redirect("finance:fee_types")
    return render(
        request,
        "finance/fee_types.html",
        {
            "active": "fees",
            "types": FeeType.objects.all(),
            "modes": FeeType.Mode.choices,
            "error": error,
        },
    )


@login_required
def fee_items(request):
    blocked = _admin(request)
    if blocked:
        return blocked
    error = ""
    if request.method == "POST":
        year = AcademicYear.objects.filter(pk=request.POST.get("year") or 0).first()
        fee_type = FeeType.objects.filter(pk=request.POST.get("fee_type") or 0).first()
        amount = _money(request.POST.get("amount"))
        name = (request.POST.get("name") or "").strip()
        school_class = SchoolClass.objects.filter(pk=request.POST.get("school_class") or 0).first()
        due = parse_date(request.POST.get("due_date") or "")
        if year is None or fee_type is None or amount is None or not name:
            error = "اختر السنة والنوع واكتب الاسم والمبلغ."
        elif fee_type.pricing_mode == FeeType.Mode.PER_CLASS and school_class is None:
            error = "هذا النوع حسب الصف. اختر الصف."
        elif fee_type.pricing_mode == FeeType.Mode.FLAT:
            school_class = None
        if not error:
            before = None
            pk = (request.POST.get("pk") or "").strip()
            if pk.isdigit():
                item = get_object_or_404(FeeItem, pk=pk)
                before = {"amount": str(item.amount), "name": item.name, "due_date": str(item.due_date or "")}
            else:
                item = FeeItem(academic_year=year, fee_type=fee_type)
            item.academic_year = year
            item.fee_type = fee_type
            item.school_class = school_class
            item.name = name
            item.amount = amount
            item.due_date = due
            item.is_active = True
            try:
                item.full_clean()
                item.save()
            except ValidationError as exc:
                error = " ".join(exc.messages)
            else:
                write_audit(
                    request.user,
                    "save_fee_item",
                    "fee_items",
                    item.pk,
                    old_value=before,
                    new_value={"amount": str(item.amount), "name": item.name, "due_date": str(item.due_date or "")},
                    request=request,
                )
                messages.success(request, "حُفظ بند الرسم.")
                return redirect("finance:fee_items")
    return render(
        request,
        "finance/fee_items.html",
        {
            "active": "fees",
            "items": FeeItem.objects.select_related("academic_year", "fee_type", "school_class"),
            "years": AcademicYear.objects.all(),
            "types": FeeType.objects.filter(is_active=True),
            "classes": SchoolClass.objects.filter(is_active=True),
            "error": error,
        },
    )


@login_required
def plans(request):
    blocked = _admin(request)
    if blocked:
        return blocked
    error = ""
    if request.method == "POST" and request.POST.get("action") == "plan":
        name = (request.POST.get("name") or "").strip()
        if not name:
            error = "اكتب اسم الخطة."
        else:
            plan = InstallmentPlan.objects.create(name=name, is_active=True)
            write_audit(
                request.user,
                "create_installment_plan",
                "installment_plans",
                plan.pk,
                old_value=None,
                new_value={"name": plan.name},
                request=request,
            )
            messages.success(request, "أُضيفت الخطة. أضف نسب الأقساط حتى يصبح مجموعها 100.")
            return redirect("finance:plans")
    if request.method == "POST" and request.POST.get("action") == "item":
        plan = InstallmentPlan.objects.filter(pk=request.POST.get("plan") or 0).first()
        percentage = _money(request.POST.get("percentage"))
        due = parse_date(request.POST.get("due_date") or "")
        sequence = (request.POST.get("sequence") or "").strip()
        if plan is None or percentage is None or due is None or not sequence.isdigit():
            error = "اختر الخطة والترتيب والتاريخ والنسبة."
        else:
            row = InstallmentPlanItem(
                plan=plan,
                sequence=int(sequence),
                due_date=due,
                percentage=percentage,
            )
            try:
                row.full_clean()
                row.save()
            except ValidationError as exc:
                error = " ".join(exc.messages)
            else:
                write_audit(
                    request.user,
                    "add_plan_item",
                    "installment_plan_items",
                    row.pk,
                    old_value={"total": str(sum((item.percentage for item in plan.items.exclude(pk=row.pk)), Decimal("0")))},
                    new_value={"percentage": str(row.percentage), "due_date": str(row.due_date), "sequence": row.sequence},
                    request=request,
                )
                messages.success(request, "أُضيف القسط إلى الخطة.")
                return redirect("finance:plans")
    if request.method == "POST" and request.POST.get("action") == "default":
        plan = InstallmentPlan.objects.filter(pk=request.POST.get("plan") or 0).first()
        if plan is None or not percentages_valid(plan):
            error = "الخطة الافتراضية يجب أن تكون نسبها 100 بالضبط."
        else:
            setting, _created = SchoolSetting.objects.get_or_create(
                key=DEFAULT_PLAN_KEY,
                defaults={"value": str(plan.pk)},
            )
            before = setting.value
            setting.value = str(plan.pk)
            setting.save(update_fields=["value"])
            write_audit(
                request.user,
                "set_default_installment_plan",
                "school_settings",
                setting.pk,
                old_value={"value": before},
                new_value={"value": setting.value},
                request=request,
            )
            messages.success(request, "حُفظت الخطة الافتراضية.")
            return redirect("finance:plans")
    current = default_plan()
    return render(
        request,
        "finance/plans.html",
        {
            "active": "fees",
            "plans": InstallmentPlan.objects.prefetch_related("items"),
            "current": current,
            "error": error,
        },
    )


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
        fee_type = FeeType.objects.filter(
            pk=request.POST.get("fee_type") or 0,
            is_optional=True,
            is_active=True,
        ).first()
        if not name and fee_type is not None:
            name = fee_type.name
        amount = _money(request.POST.get("amount"))
        due = parse_date(request.POST.get("due_date") or "")
        target = request.POST.get("target") or ""
        if year is None:
            error = "حدّد السنة الدراسية أولًا."
        elif not name:
            error = "اكتب اسم البند أو اختر نوعًا موجودًا."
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
                    item, error = _new_optional_item(request, year, name, fee_type, amount, due)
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
                messages.success(request, "أُضيف سطر عكسي. السطر الأصلي بقي كما هو.")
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
                messages.success(request, "أُضيف سطر عكسي. السطر الأصلي بقي كما هو.")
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
            "types": FeeType.objects.filter(is_optional=True, is_active=True).order_by("name"),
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
        {"active": "fees", "rows": rows, "families": family_balances(), "kpis": screen_figures()},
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

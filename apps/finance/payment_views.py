"""شاشات الدفع والإيصال. التسجيل للحسابات والمدير، والإلغاء للمدير فقط."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Q
from django.http import HttpResponse, HttpResponseForbidden, HttpResponseNotAllowed
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.dateparse import parse_date
from django.views.decorators.http import require_GET

from apps.academics.audit import write_audit
from apps.academics.models import AcademicYear, SchoolSetting
from apps.academics.profile import apply_digits, school_today
from apps.accounts.models import User
from apps.students.models import Family, Student

from .balances import (
    BACKDATE_SETTING,
    RECEIPT_FORMAT_SETTING,
    backdate_limit_days,
    family_balance,
    family_open_items,
    setting_value,
)
from .billing import current_academic_year
from .models import FeeItem, FeeType, Payment
from .presentation import screen_figures
from .payments import (
    PaymentError,
    bounced_cheques,
    cancel_payment,
    can_adjust,
    can_record,
    parse_amount,
    plan_slices,
    record_payment,
    set_cheque_status,
    visible_payments,
)
from .receipts import receipt_payload, render_payment_pdf

# البنود الأربعة المعتمدة لكل سنة دراسية: الأقساط السنوية، تجديد القيد، الكتب، الزي المدرسي
FOUR_FEE_KINDS = (
    ("tuition", "الأقساط السنوية", FeeType.Kind.TUITION),
    ("registration", "تجديد القيد", FeeType.Kind.REGISTRATION),
    ("books", "الكتب", FeeType.Kind.BOOKS),
    ("uniform", "الزي المدرسي", FeeType.Kind.UNIFORM),
)


def _staff(request):
    if not request.user.is_authenticated:
        return redirect("accounts:login")
    if not request.user.has_role(User.Role.ADMIN, User.Role.GENERAL_STAFF, User.Role.FINANCE):
        return HttpResponseForbidden("الدفعات للمدير والحسابات فقط.")
    return None


def _families():
    return Family.objects.order_by("family_name", "father_name", "id")


def _years():
    return AcademicYear.objects.order_by("-start_year", "-id")


def _selected_year(request):
    raw = (request.GET.get("year") or request.POST.get("year") or "").strip()
    if raw.isdigit():
        year = AcademicYear.objects.filter(pk=int(raw)).first()
        if year is not None:
            return year
    return current_academic_year()


def _base_amounts_for_year(year):
    """القيم الأساسية لكل بند من البنود الأربعة للسنة المختارة كما أدخلها المدير."""
    defaults = {key: None for key, _label, _kind in FOUR_FEE_KINDS}
    if year is None:
        return defaults
    kind_to_key = {kind: key for key, _label, kind in FOUR_FEE_KINDS}
    items = FeeItem.objects.filter(
        academic_year=year,
        is_active=True,
        fee_type__is_active=True,
    ).select_related("fee_type", "school_class")
    for item in items:
        key = kind_to_key.get(item.fee_type.kind)
        if not key:
            continue
        if defaults[key] is None:
            defaults[key] = item.amount
    return defaults


def _student_payment_options(student, year):
    """خيارات الدفع الأربعة لكل طالب على حدة مع القيمة الأساسية للسنة."""
    base_map = _base_amounts_for_year(year)
    options = []
    for key, label, _kind in FOUR_FEE_KINDS:
        base_val = base_map.get(key)
        options.append(
            {
                "key": key,
                "label": label,
                "base_amount": apply_digits(f"{base_val:.3f}") if base_val is not None else "غير محدد",
                "raw_base": str(base_val) if base_val is not None else "",
            }
        )
    return {
        "student_id": student.pk,
        "student_name": student.full_name,
        "class_name": student.school_class.name if student.school_class else "—",
        "options": options,
    }


def _cashier_catalog(families, year=None):
    """بيانات كل عائلة وطلابها لشاشة الدفع: المتأخر، البنود المفتوحة، وخيارات الدفع الأربعة لكل طالب."""
    catalog = {}
    for family in families:
        balance, items = family_open_items(family)
        children_options = [
            _student_payment_options(child, year)
            for child in family.children.select_related("school_class").order_by("given_name", "id")
        ]
        catalog[str(family.pk)] = {
            "name": f"{family.father_name} {family.family_name}".strip(),
            "overdue": apply_digits(balance.overdue_amount),
            "children": children_options,
            "items": [
                {
                    "id": str(row["installment_id"]),
                    "student": row["student_name"],
                    "label": row["label"],
                    "amount": apply_digits(f"{row['amount']:.3f}"),
                }
                for row in items
            ],
        }
    return catalog


def _save_payment_settings(request):
    if request.user.role != User.Role.ADMIN:
        return "إعدادات الدفع للمدير فقط."
    days = (request.POST.get("backdate_days") or "").strip()
    if not days.isdigit():
        return "مدة الرجوع بالتاريخ رقم أيام."
    pattern = (request.POST.get("receipt_format") or "").strip()
    if "{seq" not in pattern or "{year" not in pattern or len(pattern) > 60:
        return "صيغة الإيصال تحتاج {year} و{seq} ولا تتجاوز 60 حرفًا."
    updates = {
        BACKDATE_SETTING: days,
        RECEIPT_FORMAT_SETTING: pattern,
    }
    for key, value in updates.items():
        current = setting_value(key)
        if current == value and SchoolSetting.objects.filter(key=key).exists():
            continue
        row, _created = SchoolSetting.objects.get_or_create(key=key, defaults={"value": value})
        before = row.value
        row.value = value
        row.save(update_fields=["value"])
        write_audit(
            request.user,
            "payment_setting",
            "school_settings",
            row.pk,
            old_value={"key": key, "value": before},
            new_value={"key": key, "value": value},
            request=request,
        )
    messages.success(request, "حُفظت إعدادات الدفع.")
    return ""


def _form_context(request, error="", preview=None, credit=None):
    families = list(_families())
    selected_year = _selected_year(request)
    family_id = request.POST.get("family") or request.GET.get("family") or ""
    family = next((item for item in families if str(item.pk) == str(family_id)), None)
    entered = parse_date(request.POST.get("payment_date") or "")
    too_old = bool(entered and (school_today() - entered).days > backdate_limit_days())
    balance = family_balance(family) if family else None
    children = (
        list(family.children.select_related("school_class").order_by("given_name", "id"))
        if family
        else []
    )
    return {
        "active": "fees",
        "error": error,
        "years": _years(),
        "selected_year": selected_year,
        "families": families,
        "family": family,
        "children": children,
        "four_options": FOUR_FEE_KINDS,
        "year_base_amounts": _base_amounts_for_year(selected_year),
        "methods": Payment.Method.choices,
        "selected_family": family_id,
        "preview": preview or [],
        "credit": credit,
        "can_backdate": request.user.role == User.Role.ADMIN,
        "show_backdate": request.user.role == User.Role.ADMIN and too_old,
        "backdate_days": backdate_limit_days(),
        "today": school_today().isoformat(),
        "payment_date": request.POST.get("payment_date") or school_today().isoformat(),
        "overdue": apply_digits(balance.overdue_amount) if balance else "",
        "pay_catalog": _cashier_catalog(families, selected_year),
        "selected_items": request.POST.getlist("items"),
        "post": request.POST,
        "alerts": bounced_cheques(),
    }


@login_required
def payments_list(request):
    blocked = _staff(request)
    if blocked:
        return blocked
    error = ""
    selected_year = _selected_year(request)
    rows = visible_payments(request.user)
    if selected_year is not None:
        rows = rows.filter(academic_year=selected_year)
    query = (request.GET.get("q") or "").strip()
    method = (request.GET.get("method") or "").strip()
    status = (request.GET.get("status") or "").strip()
    if query:
        rows = rows.filter(
            Q(family__family_name__icontains=query)
            | Q(family__father_name__icontains=query)
            | Q(receipt__number__icontains=query)
            | Q(reference_number__icontains=query)
            | Q(cheque_number__icontains=query)
        )
    if method in Payment.Method.values:
        rows = rows.filter(method=method)
    if status in Payment.Status.values:
        rows = rows.filter(status=status)
    return render(
        request,
        "finance/payments.html",
        {
            "active": "fees",
            "years": _years(),
            "selected_year": selected_year,
            "rows": rows.order_by("-payment_date", "-id")[:200],
            "query": query,
            "method": method,
            "status": status,
            "methods": Payment.Method.choices,
            "statuses": Payment.Status.choices,
            "alerts": bounced_cheques() if request.user.has_role(User.Role.ADMIN, User.Role.FINANCE) else [],
            "can_record": can_record(request.user),
            "is_admin": request.user.role == User.Role.ADMIN,
            "error": error,
            "kpis": screen_figures(request.user, selected_year),
        },
    )


@login_required
def payment_create(request):
    blocked = _staff(request)
    if blocked:
        return blocked
    if request.method != "POST":
        return render(request, "finance/payment_form.html", _form_context(request))
    family = Family.objects.filter(pk=request.POST.get("family") or 0).first()
    year = _selected_year(request) or current_academic_year()
    try:
        amount = parse_amount(request.POST.get("amount"))
        if family is None:
            raise PaymentError("اختر العائلة.")
        slices, credit = plan_slices(family, amount)
    except PaymentError as exc:
        return render(request, "finance/payment_form.html", _form_context(request, exc.message))
    if request.POST.get("action") != "save":
        context = _form_context(request, preview=slices, credit=credit)
        return render(request, "finance/payment_form.html", context)
    try:
        payment = record_payment(
            request.user,
            family,
            year,
            amount,
            request.POST.get("method") or "",
            parse_date(request.POST.get("payment_date") or ""),
            {
                "reference_number": request.POST.get("reference_number"),
                "sender_name": request.POST.get("sender_name"),
                "cheque_number": request.POST.get("cheque_number"),
                "cheque_bank": request.POST.get("cheque_bank"),
                "cheque_date": parse_date(request.POST.get("cheque_date") or ""),
                "notes": request.POST.get("notes"),
                "backdate_reason": request.POST.get("backdate_reason"),
                "installment_ids": request.POST.getlist("items"),
            },
            request,
        )
    except PaymentError as exc:
        return render(request, "finance/payment_form.html", _form_context(request, exc.message, slices, credit))
    messages.success(request, f"سُجّلت الدفعة. الإيصال {payment.receipt.number}.")
    response = redirect("finance:receipt", pk=payment.pk)
    if request.POST.get("after") == "pdf":
        response["Location"] = response["Location"] + "?pdf=1"
    return response


@login_required
@require_GET
def payment_preview(request):
    blocked = _staff(request)
    if blocked:
        return blocked
    family = Family.objects.filter(pk=request.GET.get("family") or 0).first()
    if family is None:
        return render(request, "finance/payment_preview.html", {"preview": [], "credit": None, "error": ""})
    try:
        amount = parse_amount(request.GET.get("amount"))
        slices, credit = plan_slices(family, amount)
    except PaymentError as exc:
        return render(request, "finance/payment_preview.html", {"preview": [], "credit": None, "error": exc.message})
    return render(request, "finance/payment_preview.html", {"preview": slices, "credit": credit, "error": ""})


@login_required
def payment_receipt(request, pk):
    blocked = _staff(request)
    if blocked:
        return blocked
    payment = get_object_or_404(visible_payments(request.user), pk=pk)
    receipt = payment.receipt
    if request.GET.get("pdf") == "1":
        page = "a5" if request.GET.get("size") == "a5" else "a4"
        pdf = render_payment_pdf(receipt, page=page)
        response = HttpResponse(pdf, content_type="application/pdf")
        response["Content-Disposition"] = f'inline; filename="{receipt.number}.pdf"'
        return response
    balance = family_balance(payment.family)
    return render(
        request,
        "finance/receipt.html",
        {
            "active": "fees",
            "payment": payment,
            "receipt": receipt,
            "balance": balance,
            "statement": receipt_payload(receipt),
            "can_adjust": can_adjust(request.user),
            "lines": payment.allocations.filter(is_reversal=False).select_related(
                "installment__invoice__student"
            ),
            "reversals": payment.allocations.filter(is_reversal=True),
        },
    )


@login_required
def payment_cancel(request, pk):
    if request.user.role != User.Role.ADMIN:
        return HttpResponseForbidden("إلغاء الدفعة للمدير فقط.")
    payment = get_object_or_404(Payment, pk=pk)
    if request.method != "POST":
        return render(
            request,
            "finance/payment_cancel.html",
            {"active": "fees", "payment": payment, "error": ""},
        )
    try:
        cancel_payment(request.user, payment, request.POST.get("reason"), request)
    except PaymentError as exc:
        return render(
            request,
            "finance/payment_cancel.html",
            {"active": "fees", "payment": payment, "error": exc.message},
        )
    messages.success(request, "أُلغيت الدفعة وبقي الإيصال ظاهرًا بعلامة ملغى.")
    return redirect("finance:receipt", pk=payment.pk)


@login_required
def cheque_action(request, pk):
    if request.user.role != User.Role.ADMIN:
        return HttpResponseForbidden("تحصيل الصك وإرجاعه للمدير فقط.")
    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])
    payment = get_object_or_404(Payment, pk=pk)
    try:
        set_cheque_status(request.user, payment, request.POST.get("cheque_status") or "", request)
    except PaymentError as exc:
        messages.error(request, exc.message)
    else:
        messages.success(request, "تحدّثت حالة الصك.")
    return redirect("finance:receipt", pk=payment.pk)


@login_required
def family_page(request, pk):
    blocked = _staff(request)
    if blocked:
        return blocked
    family = get_object_or_404(Family, pk=pk)
    balance = family_balance(family)
    payments = visible_payments(request.user).filter(family=family)
    can_add_guardian = request.user.role == User.Role.ADMIN
    return render(
        request,
        "finance/family.html",
        {
            "active": "fees",
            "family": family,
            "children": family.children.select_related("school_class"),
            "balance": balance,
            "payments": payments,
            "can_record": can_record(request.user),
            "can_open_student": request.user.has_role(
                User.Role.ADMIN,
                User.Role.GENERAL_STAFF,
                User.Role.REGISTRAR,
            ),
            "can_add_guardian": can_add_guardian,
            "guardians": family.guardians.select_related("user") if can_add_guardian else [],
            "guardian_email": family.parent_email or "",
        },
    )
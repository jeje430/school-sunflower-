"""شاشات الانسحاب والنقل والتسوية والصرف."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render

from apps.academics.models import SchoolSetting
from apps.accounts.models import User
from apps.finance.models import FeeType, InvoiceLine, Refund
from apps.finance.refunds import RefundError, approve_refund, cancel_refund, render_voucher, submit_refund

from .models import Student, WithdrawalCase, WithdrawalChecklistItem, WithdrawalPolicy, WithdrawalReason
from .withdrawal import (
    BACKDATE_KEY,
    MONTH_KEY,
    WithdrawalError,
    add_adjustment,
    add_checklist_item,
    add_reason,
    approve_case,
    backdate_limit_days,
    cancel_case,
    complete_case,
    deactivate_checklist_item,
    deactivate_reason,
    mark_ready,
    month_day_threshold,
    open_case,
    reinstate_student,
    save_case,
    save_policy,
    save_setting,
    set_family_credit,
    settlement,
    sibling_invoices,
)

def _case(pk):
    return get_object_or_404(
        WithdrawalCase.objects.select_related("student", "student__family", "reason", "school_class", "created_by"),
        pk=pk,
    )


def _go(case):
    return redirect("withdrawals:withdrawal_case", pk=case.pk)


def _date(raw):
    from datetime import datetime

    try:
        return datetime.strptime((raw or "").strip(), "%Y-%m-%d").date()
    except ValueError:
        return None


@login_required
def withdrawal_list(request):
    rows = WithdrawalCase.objects.select_related("student", "reason", "school_class")
    return render(request, "withdrawals/list.html", {"active": "withdrawal", "rows": rows})


@login_required
def withdrawal_create(request):
    if request.method != "POST":
        return render(
            request,
            "withdrawals/form.html",
            {
                "active": "withdrawal",
                "students": Student.objects.filter(status=Student.Status.ACTIVE).order_by("given_name", "id"),
                "reasons": WithdrawalReason.objects.filter(is_active=True),
                "types": WithdrawalCase.Type.choices,
            },
        )
    student = Student.objects.filter(pk=request.POST.get("student") or 0).first()
    reason = WithdrawalReason.objects.filter(pk=request.POST.get("reason") or 0).first()
    try:
        case = open_case(
            request.user,
            student,
            request.POST.get("case_type"),
            request.POST.get("request_date"),
            request.POST.get("effective_date"),
            reason,
            request.POST.get("note"),
            request.POST.get("requested_by"),
            request.POST.get("backdate_reason"),
            request,
        )
    except WithdrawalError as exc:
        messages.error(request, exc.message)
        return redirect("withdrawals:withdrawal_create")
    return redirect("withdrawals:withdrawal_case", pk=case.pk)


@login_required
def withdrawal_case(request, pk):
    case = _case(pk)
    result = settlement(case)
    role = request.user.role
    return render(
        request,
        "withdrawals/case.html",
        {
            "active": "withdrawal",
            "case": case,
            "settlement": result,
            "siblings": sibling_invoices(case),
            "checks": case.checks.select_related("item"),
            "refunds": case.refunds.select_related("approved_by"),
            "reasons": WithdrawalReason.objects.filter(is_active=True),
            "types": WithdrawalCase.Type.choices,
            "is_admin": role == User.Role.ADMIN,
            "is_finance": role in (User.Role.ADMIN, User.Role.FINANCE),
            "is_registrar": role in (User.Role.ADMIN, User.Role.REGISTRAR),
            "reinstated": case.status == WithdrawalCase.Status.COMPLETED
            and case.student.status == Student.Status.ACTIVE,
            "invoices": case.student.invoices.all(),
        },
    )


@login_required
def withdrawal_save(request, pk):
    case = _case(pk)
    if request.method != "POST":
        return _go(case)
    reason = WithdrawalReason.objects.filter(pk=request.POST.get("reason") or 0).first()
    try:
        save_case(
            request.user,
            case,
            request.POST.get("request_date"),
            request.POST.get("effective_date"),
            request.POST.get("case_type"),
            reason,
            request.POST.get("note"),
            request.POST.get("requested_by"),
            request.POST.get("backdate_reason"),
            request,
        )
    except WithdrawalError as exc:
        messages.error(request, exc.message)
    return _go(case)


@login_required
def withdrawal_adjust(request, pk):
    case = _case(pk)
    if request.method != "POST":
        return _go(case)
    line = InvoiceLine.objects.filter(pk=request.POST.get("line") or 0).first()
    try:
        if line is None:
            raise WithdrawalError("اختر سطر الفاتورة.")
        add_adjustment(request.user, case, line, request.POST.get("retained"), request.POST.get("reason"), request)
    except WithdrawalError as exc:
        messages.error(request, exc.message)
    return _go(case)


def _step(request, pk, action):
    case = _case(pk)
    if request.method != "POST":
        return _go(case)
    try:
        action(request.user, case, request)
    except WithdrawalError as exc:
        messages.error(request, exc.message)
    return _go(case)


@login_required
def withdrawal_ready(request, pk):
    return _step(request, pk, mark_ready)


@login_required
def withdrawal_approve(request, pk):
    return _step(request, pk, approve_case)


@login_required
def withdrawal_credit(request, pk):
    case = _case(pk)
    if request.method != "POST":
        return _go(case)
    try:
        set_family_credit(request.user, case, request.POST.get("include") == "1", request)
    except WithdrawalError as exc:
        messages.error(request, exc.message)
    return _go(case)


@login_required
def withdrawal_complete(request, pk):
    case = _case(pk)
    if request.method != "POST":
        return _go(case)
    try:
        complete_case(
            request.user,
            case,
            request.POST.getlist("check"),
            request.POST.get("sibling_choice"),
            request.POST.get("override_reason"),
            request,
        )
    except WithdrawalError as exc:
        messages.error(request, exc.message)
    return _go(case)


@login_required
def withdrawal_cancel(request, pk):
    case = _case(pk)
    if request.method != "POST":
        return _go(case)
    try:
        cancel_case(request.user, case, request.POST.get("reason"), request)
    except WithdrawalError as exc:
        messages.error(request, exc.message)
    return _go(case)


@login_required
def withdrawal_reinstate(request, pk):
    case = _case(pk)
    if request.method != "POST":
        return _go(case)
    try:
        reinstate_student(request.user, case, request.POST.get("reason"), request)
        messages.warning(request, "أُعيد الطالب. السجلات المالية بقيت كما هي. أعد الاحتساب من شاشة الفاتورة إن لزم.")
    except WithdrawalError as exc:
        messages.error(request, exc.message)
    return _go(case)


@login_required
def withdrawal_policy(request):
    if request.method == "POST":
        action = request.POST.get("action") or ""
        try:
            if action == "settings":
                save_setting(request.user, MONTH_KEY, request.POST.get("month_days"), request)
                save_setting(request.user, BACKDATE_KEY, request.POST.get("backdate_days"), request)
            elif action == "reason":
                add_reason(request.user, request.POST.get("name"), request)
            elif action == "reason_off":
                reason = get_object_or_404(WithdrawalReason, pk=request.POST.get("reason") or 0)
                deactivate_reason(request.user, reason, request)
            elif action == "check":
                add_checklist_item(request.user, request.POST.get("name"), request.POST.get("mandatory") == "1", request)
            elif action == "check_off":
                item = get_object_or_404(WithdrawalChecklistItem, pk=request.POST.get("item") or 0)
                deactivate_checklist_item(request.user, item, request)
            elif action == "policy":
                fee_type = get_object_or_404(FeeType, pk=request.POST.get("fee_type") or 0)
                months = request.POST.getlist("band_months")
                percents = request.POST.getlist("band_percent")
                bands = [(month, percent) for month, percent in zip(months, percents) if str(month).strip() and str(percent).strip()]
                save_policy(request.user, fee_type, request.POST.get("refundable") == "1", bands, request)
            else:
                raise WithdrawalError("الإجراء غير معروف.")
        except WithdrawalError as exc:
            messages.error(request, exc.message)
        return redirect("withdrawals:withdrawal_policy")
    policies = []
    for fee_type in FeeType.objects.filter(is_active=True).order_by("name", "id"):
        try:
            policy = fee_type.withdrawal_policy
        except WithdrawalPolicy.DoesNotExist:
            policy = None
        policies.append({"fee_type": fee_type, "policy": policy, "bands": [] if policy is None else list(policy.bands.all())})
    month_row = SchoolSetting.objects.filter(key=MONTH_KEY).first()
    back_row = SchoolSetting.objects.filter(key=BACKDATE_KEY).first()
    return render(
        request,
        "withdrawals/policy.html",
        {
            "active": "withdrawal",
            "policies": policies,
            "reasons": WithdrawalReason.objects.all(),
            "items": WithdrawalChecklistItem.objects.all(),
            "month_days": "" if month_row is None else month_row.value,
            "backdate_days": "" if back_row is None else back_row.value,
            "threshold": month_day_threshold(),
            "backdate": backdate_limit_days(),
        },
    )


@login_required
def withdrawal_refund(request, pk):
    case = _case(pk)
    if request.method != "POST":
        return _go(case)
    try:
        submit_refund(
            request.user,
            case,
            request.POST.get("amount"),
            request.POST.get("method"),
            request.POST.get("reference"),
            request.POST.get("payee_name"),
            request.POST.get("payee_relation"),
            _date(request.POST.get("refund_date")),
            request,
        )
    except (RefundError, WithdrawalError) as exc:
        messages.error(request, exc.message)
    return _go(case)


@login_required
def withdrawal_refund_approve(request, pk):
    refund = get_object_or_404(Refund, pk=pk)
    if request.method != "POST":
        return _go(refund.case)
    try:
        approve_refund(request.user, refund, request)
    except RefundError as exc:
        messages.error(request, exc.message)
    return _go(refund.case)


@login_required
def withdrawal_refund_cancel(request, pk):
    refund = get_object_or_404(Refund, pk=pk)
    if request.method != "POST":
        return _go(refund.case)
    try:
        cancel_refund(request.user, refund, request.POST.get("reason"), request)
    except RefundError as exc:
        messages.error(request, exc.message)
    return _go(refund.case)


@login_required
def withdrawal_voucher(request, pk):
    refund = get_object_or_404(Refund, pk=pk, is_reversal=False)
    try:
        pdf = render_voucher(refund)
    except RefundError as exc:
        messages.error(request, exc.message)
        return _go(refund.case)
    response = HttpResponse(pdf, content_type="application/pdf")
    response["Content-Disposition"] = f'inline; filename="{refund.number}.pdf"'
    return response

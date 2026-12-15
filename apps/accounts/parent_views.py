"""بوابة ولي الأمر. الجلسة والرمز منفصلان عن حساب الموظف ولو تطابق البريد."""

from datetime import timedelta

from django.contrib.auth import authenticate, login, logout
from django.core.exceptions import ObjectDoesNotExist
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django.views import View
from django.views.decorators.http import require_POST

from apps.academics.audit import client_ip, write_audit
from apps.academics.models import MonthlyReport
from apps.academics.profile import school_today
from apps.finance.balances import family_balance, student_balance
from apps.finance.models import Payment
from apps.finance.receipts import build_receipt_pdf, receipt_payload
from apps.students.attendance import attendance_summary
from apps.students.models import Student

from .activity import device_summary
from .models import GuardianProfile, LoginLock, User
from .security import (
    GENERIC_LOGIN_ERROR,
    account_is_locked,
    account_key,
    clear_account_lock,
    clear_lock,
    code_length,
    code_problems,
    find_guardian,
    locked,
    register_failure,
    session_timeout_minutes,
)

DUE_SOON_DAYS = 7


def _safe_next(request, target):
    if not target or not target.startswith("/parents/"):
        return None
    if target.startswith("/parents/login"):
        return None
    if url_has_allowed_host_and_scheme(
        target,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return target
    return None


def _profile(user):
    if getattr(user, "role", "") != User.Role.GUARDIAN:
        raise Http404
    profile = GuardianProfile.objects.select_related("family").filter(user=user).first()
    if profile is None:
        raise Http404
    return profile


def _children(family):
    return family.children.filter(status=Student.Status.ACTIVE).select_related("school_class").order_by("given_name", "id")


def _former(family):
    return family.children.filter(
        status__in=(Student.Status.WITHDRAWN, Student.Status.TRANSFERRED)
    ).order_by("given_name", "id")


class ParentLoginView(View):
    template_name = "parents/login.html"

    def get(self, request):
        if request.user.is_authenticated and request.user.role == User.Role.GUARDIAN:
            if request.user.must_change_password:
                return redirect("parents:password_change")
            return redirect("parents:home")
        next_url = _safe_next(request, request.GET.get("next", ""))
        return render(request, self.template_name, {"next": next_url or ""})

    def post(self, request):
        identifier = (request.POST.get("identifier") or "").strip()
        password = request.POST.get("code") or request.POST.get("password") or ""
        next_url = _safe_next(request, request.POST.get("next", ""))
        account = find_guardian(identifier)
        ip = client_ip(request) or ""
        user = None
        reason = "rejected"
        ip_blocked = bool(ip) and locked(LoginLock.Kind.IP, ip)
        account_blocked = account is not None and account_is_locked(account)
        if ip_blocked or account_blocked:
            reason = "locked"
        elif account is not None and account.is_active and account.role == User.Role.GUARDIAN:
            user = authenticate(request, username=account.username, password=password)
            if user is None or not user.is_active or user.role != User.Role.GUARDIAN:
                user = None
                register_failure(LoginLock.Kind.ACCOUNT, account_key(account))
                if ip:
                    register_failure(LoginLock.Kind.IP, ip)
            else:
                reason = ""
        elif ip:
            register_failure(LoginLock.Kind.IP, ip)

        if user is None:
            write_audit(
                account,
                "login_locked" if reason == "locked" else "login_failure",
                "accounts_user",
                "" if account is None else account.pk,
                new_value={"reason": reason, "identifier": identifier, "device": device_summary(request), "portal": "parent"},
                request=request,
            )
            return render(
                request,
                self.template_name,
                {"error": GENERIC_LOGIN_ERROR, "identifier": identifier, "next": next_url or ""},
            )

        clear_account_lock(user)
        if ip:
            clear_lock(LoginLock.Kind.IP, ip)
        login(request, user)
        request.session.set_expiry(session_timeout_minutes() * 60)
        write_audit(
            user,
            "login_success",
            "accounts_user",
            user.pk,
            new_value={"email": user.email, "device": device_summary(request), "portal": "parent"},
            request=request,
        )
        if user.must_change_password:
            return redirect("parents:password_change")
        return redirect(next_url or "parents:home")


def parent_home(request):
    profile = _profile(request.user)
    from apps.academics.sheets import new_sheet_students

    fresh = {student.pk for student in new_sheet_students(profile.family, request.user)}
    return render(
        request,
        "parents/home.html",
        {
            "profile": profile,
            "children": _children(profile.family),
            "former": _former(profile.family),
            "fresh_sheets": fresh,
        },
    )


def parent_fees(request):
    profile = _profile(request.user)
    family = profile.family
    today = school_today()
    balance = family_balance(family, today)
    upcoming = balance.next_installment
    due_soon = False
    if balance.overdue_amount <= 0 and upcoming and upcoming.get("due_date"):
        due_soon = today <= upcoming["due_date"] <= today + timedelta(days=DUE_SOON_DAYS)
    child_rows = []
    for student in _children(family):
        child_rows.append({"student": student, "balance": student_balance(student, today)})
    payments = Payment.objects.filter(family=family).select_related("receipt")
    return render(
        request,
        "parents/fees.html",
        {
            "profile": profile,
            "balance": balance,
            "children": child_rows,
            "payments": payments,
            "overdue": balance.overdue_amount > 0,
            "due_soon": due_soon,
            "pending": balance.pending_cheques > 0,
        },
    )


def parent_receipt(request, pk):
    profile = _profile(request.user)
    payment = get_object_or_404(Payment, pk=pk, family=profile.family)
    try:
        receipt = payment.receipt
    except ObjectDoesNotExist as exc:
        raise Http404 from exc
    payload = receipt_payload(receipt, reprint=receipt.print_count >= 1)
    pdf = build_receipt_pdf(payload)
    response = HttpResponse(pdf, content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="{receipt.number}.pdf"'
    return response


def parent_reports(request):
    profile = _profile(request.user)
    reports = MonthlyReport.objects.filter(
        student__in=_children(profile.family),
        status=MonthlyReport.Status.PUBLISHED,
    ).select_related("student", "student__school_class")
    return render(
        request,
        "parents/reports.html",
        {"profile": profile, "reports": reports},
    )


def parent_report(request, pk):
    profile = _profile(request.user)
    report = get_object_or_404(
        MonthlyReport.objects.select_related("student", "student__school_class"),
        pk=pk,
        status=MonthlyReport.Status.PUBLISHED,
        student__family=profile.family,
        student__status=Student.Status.ACTIVE,
    )
    lines = [line for line in report.lines.all() if line.subject]
    return render(
        request,
        "parents/report.html",
        {"profile": profile, "report": report, "lines": lines},
    )


def parent_attendance(request):
    profile = _profile(request.user)
    rows = []
    for child in _children(profile.family):
        rows.append({"student": child, "summary": attendance_summary(child, school_today())})
    return render(request, "parents/attendance.html", {"profile": profile, "rows": rows})


def parent_attendance_student(request, pk):
    profile = _profile(request.user)
    student = get_object_or_404(
        Student,
        pk=pk,
        family=profile.family,
        status=Student.Status.ACTIVE,
    )
    summary = attendance_summary(student, school_today())
    return render(
        request,
        "parents/attendance_student.html",
        {"profile": profile, "student": student, "summary": summary},
    )


def parent_former(request, pk):
    profile = _profile(request.user)
    student = get_object_or_404(
        profile.family.children,
        pk=pk,
        status__in=(Student.Status.WITHDRAWN, Student.Status.TRANSFERRED),
    )
    payments = (
        Payment.objects.filter(family=profile.family, allocations__installment__invoice__student=student)
        .distinct()
        .select_related("receipt")
    )
    from apps.finance.models import Refund

    refunds = Refund.objects.filter(
        family=profile.family,
        student=student,
        is_reversal=False,
        status=Refund.Status.POSTED,
    )
    return render(
        request,
        "parents/former.html",
        {
            "profile": profile,
            "student": student,
            "balance": student_balance(student),
            "payments": payments,
            "refunds": refunds,
        },
    )


def parent_refund_voucher(request, pk):
    profile = _profile(request.user)
    from apps.finance.models import Refund
    from apps.finance.refunds import RefundError, render_voucher

    refund = get_object_or_404(
        Refund,
        pk=pk,
        family=profile.family,
        is_reversal=False,
        student__status__in=(Student.Status.WITHDRAWN, Student.Status.TRANSFERRED),
    )
    try:
        pdf = render_voucher(refund)
    except RefundError as exc:
        raise Http404 from exc
    response = HttpResponse(pdf, content_type="application/pdf")
    response["Content-Disposition"] = f'inline; filename="{refund.number}.pdf"'
    return response


def parent_password(request):
    if request.user.role != User.Role.GUARDIAN:
        raise Http404
    if not request.user.must_change_password:
        return redirect("parents:home")
    error = ""
    if request.method == "POST":
        new = request.POST.get("password") or ""
        again = request.POST.get("again") or ""
        if new != again:
            error = "الرمزان غير متطابقين."
        else:
            problems = code_problems(new, request.user.email)
            if problems:
                error = problems[0]
            else:
                request.user.set_password(new)
                request.user.must_change_password = False
                request.user.save(update_fields=["password", "must_change_password"])
                login(request, request.user)
                write_audit(
                    request.user,
                    "change_code",
                    "accounts_user",
                    request.user.pk,
                    new_value={"changed": True, "portal": "parent"},
                    request=request,
                )
                return redirect("parents:home")
    return render(
        request,
        "parents/password.html",
        {"error": error, "code_length": code_length()},
    )


def _family_student(profile, pk):
    student = Student.objects.filter(pk=pk, family=profile.family).first()
    if student is None:
        raise Http404()
    return student


def parent_sheets(request):
    profile = _profile(request.user)
    from apps.academics.models import ReportSnapshot

    students = profile.family.children.filter(report_snapshots__is_current=True).distinct().order_by("given_name", "id")
    return render(request, "parents/sheets.html", {"profile": profile, "students": students})


def parent_sheet(request, pk):
    profile = _profile(request.user)
    student = _family_student(profile, pk)
    from apps.academics.models import ReportSnapshot
    from apps.academics.sheets import history_snapshots, mark_viewed, sheet_context, yearly_sheet

    sheet = yearly_sheet(student)
    official_reports = list(
        ReportSnapshot.objects.filter(student=student, is_current=True)
        .select_related("academic_year", "term", "month")
        .order_by("-published_at")
    )
    if sheet is None and not official_reports:
        raise Http404()
    mark_viewed(request.user, student)
    month_id = request.GET.get("month")
    history = []
    if str(month_id).isdigit():
        from apps.academics.models import GradingMonth

        month = GradingMonth.objects.filter(pk=int(month_id)).first()
        if month is not None:
            history = history_snapshots(student, month)
    context = {
        "profile": profile,
        "student": student,
        "history": history,
        "sheet": sheet,
        "official_reports": official_reports,
    }
    if sheet is not None:
        context.update(sheet_context(sheet))
    return render(request, "parents/sheet.html", context)


@require_POST
def parent_sheet_ack(request, pk):
    profile = _profile(request.user)
    student = _family_student(profile, pk)
    from apps.academics.sheets import SheetError, acknowledge

    try:
        acknowledge(request.user, student, profile.full_name)
    except SheetError as exc:
        raise Http404(exc.message) from exc
    return redirect("parents:sheet", pk=student.pk)


def parent_sheet_pdf(request, pk):
    profile = _profile(request.user)
    student = _family_student(profile, pk)
    from apps.academics.models import ReportSnapshot
    from apps.academics.official_pdf import render_papers
    from apps.academics.sheet_pdf import render_pdf
    from apps.academics.sheets import yearly_sheet

    snapshot = (
        ReportSnapshot.objects.filter(student=student, is_current=True)
        .order_by("-published_at")
        .first()
    )
    official_paper = None if snapshot is None else snapshot.payload.get("official_paper")
    if official_paper is not None:
        payload = render_papers([official_paper])
        response = HttpResponse(payload, content_type="application/pdf")
        response["Content-Disposition"] = f'attachment; filename="official-sheet-{student.pk}.pdf"'
        return response
    sheet = yearly_sheet(student)
    if sheet is None:
        raise Http404()
    payload = render_pdf([sheet])
    response = HttpResponse(payload, content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="sheet-{student.pk}.pdf"'
    return response


def parent_sheet_png(request, pk):
    profile = _profile(request.user)
    student = _family_student(profile, pk)
    from apps.academics.models import ReportSnapshot
    from apps.academics.official_pdf import render_papers
    from apps.academics.sheet_pdf import render_pdf, render_png
    from apps.academics.sheets import yearly_sheet

    snapshot = (
        ReportSnapshot.objects.filter(student=student, is_current=True)
        .order_by("-published_at")
        .first()
    )
    official_paper = None if snapshot is None else snapshot.payload.get("official_paper")
    if official_paper is not None:
        payload = render_png(render_papers([official_paper]))
        response = HttpResponse(payload, content_type="image/png")
        response["Content-Disposition"] = f'attachment; filename="official-sheet-{student.pk}.png"'
        return response
    sheet = yearly_sheet(student)
    if sheet is None:
        raise Http404()
    payload = render_png(render_pdf([sheet]))
    response = HttpResponse(payload, content_type="image/png")
    response["Content-Disposition"] = f'attachment; filename="sheet-{student.pk}.png"'
    return response


@require_POST
def parent_logout(request):
    if not getattr(request, "session_is_fallback", False):
        logout(request)
    return redirect("parents:login")

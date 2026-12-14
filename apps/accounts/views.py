"""شاشات الدخول. كل الموظفين يدخلون بكلمة مرور، والرسالة عند الفشل واحدة."""

from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.decorators import login_required
from django.http import Http404, HttpResponseForbidden
from django.shortcuts import redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django.views import View

from apps.academics.audit import client_ip, write_audit
from apps.academics.profile import apply_digits, school_now

from .activity import device_summary
from .models import LoginLock, User
from .security import (
    GENERIC_LOGIN_ERROR,
    account_is_locked,
    account_key,
    clear_account_lock,
    clear_lock,
    find_account,
    locked,
    register_failure,
    session_timeout_minutes,
)

STAFF_ROLES = (
    User.Role.ADMIN,
    User.Role.GENERAL_STAFF,
    User.Role.FINANCE,
    User.Role.REGISTRAR,
    User.Role.TEACHER,
    User.Role.EXAMS,
)

# صفحات القائمة. العدد يُحسب من الجداول الموجودة، وما نضع أرقامًا ثابتة.
SECTIONS = {
    "students": "الطلاب",
    "teachers": "المعلمون",
    "staff": "الموظفون",
    "classes": "الفصول",
    "absence": "الغياب",
    "reports": "الصحف الشهرية",
    "schedule": "جدول دراسي",
    "finance": "الرسوم",
}

_WEEKDAYS = ("الإثنين", "الثلاثاء", "الأربعاء", "الخميس", "الجمعة", "السبت", "الأحد")
_MONTHS = (
    "يناير", "فبراير", "مارس", "أبريل", "مايو", "يونيو",
    "يوليو", "أغسطس", "سبتمبر", "أكتوبر", "نوفمبر", "ديسمبر",
)


def _safe_next(request, target):
    """لا نعيد التوجيه إلا إلى عنوان داخل نفس الموقع."""
    if target and url_has_allowed_host_and_scheme(
        target,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return target
    return None


class SchoolLoginView(View):
    """بطاقة الدخول بلون دوار الشمس."""

    template_name = "accounts/login.html"

    def get(self, request):
        if request.user.is_authenticated and request.user.uses_password_login:
            return redirect("accounts:welcome")
        next_url = _safe_next(request, request.GET.get("next", ""))
        return render(request, self.template_name, {"next": next_url or ""})

    def post(self, request):
        identifier = request.POST.get("identifier", "").strip()
        password = request.POST.get("code", "") or request.POST.get("password", "")
        next_url = _safe_next(request, request.POST.get("next", ""))
        account = find_account(identifier)
        ip = client_ip(request) or ""
        user = None
        reason = "rejected"
        ip_blocked = bool(ip) and locked(LoginLock.Kind.IP, ip)
        account_blocked = (
            account is not None and account.uses_password_login and account_is_locked(account)
        )
        if ip_blocked or account_blocked:
            reason = "locked"
        elif account is not None and account.uses_password_login and account.is_active:
            user = authenticate(request, username=account.username, password=password)
            if user is None or not user.is_active or not user.uses_password_login:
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
                new_value={"reason": reason, "identifier": identifier, "device": device_summary(request)},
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
            new_value={"email": user.email, "device": device_summary(request)},
            request=request,
        )
        if user.must_change_password:
            return redirect("accounts:password_change")
        return redirect(next_url or "accounts:welcome")


def _admin_or_login(request):
    """صفحات المدير. الحساب الممنوع يأخذ 403 ويبقى داخلًا."""
    if not request.user.is_authenticated:
        return redirect("accounts:login")
    if request.user.role != User.Role.ADMIN:
        return HttpResponseForbidden("هذه الصفحة للمدير فقط.")
    return None


def forbid_unless_admin(request):
    """صفحات الإعدادات وتعديل السعر. غير المدير يأخذ 403 حتى لو أرسل الطلب مباشرة."""
    if not request.user.is_authenticated:
        return redirect("accounts:login")
    if request.user.role != User.Role.ADMIN:
        return HttpResponseForbidden("هذه الصفحة للمدير فقط.")
    return None


def _clock(now):
    """تاريخ ووقت عربيان من ساعة الخادم، بلا قيم مكتوبة يدويًا."""
    hour = now.hour
    shown = hour % 12 or 12
    period = "صباحًا" if hour < 12 else "مساءً"
    return {
        "weekday": _WEEKDAYS[now.weekday()],
        "date_label": apply_digits(f"{now.day} {_MONTHS[now.month - 1]} {now.year}"),
        "time_label": apply_digits(f"{shown:02d}:{now.minute:02d} {period}"),
    }


def _counts():
    """أعداد من الجداول: الطلاب والفصول المستخدمة فعليًا، والمعلمون والموظفون من الحسابات."""
    from apps.students.models import Student

    from apps.academics.models import MonthlyReport

    now = school_now()
    return {
        "student_count": Student.objects.count(),
        "guardian_count": User.objects.filter(role=User.Role.GUARDIAN).count(),
        "staff_count": User.objects.filter(role__in=STAFF_ROLES).count(),
        "paper_count": MonthlyReport.objects.filter(
            status=MonthlyReport.Status.PUBLISHED,
            year=now.year,
            month=now.month,
        ).count(),
        "staff_accounts": User.objects.filter(role__in=STAFF_ROLES).order_by("first_name", "username"),
    }


@login_required
def welcome(request):
    """لوحة حسب الدور. المعلم لا يرى أعداد الطلاب."""
    now = school_now()
    role = request.user.role
    if role == User.Role.GENERAL_STAFF:
        return render(
            request,
            "accounts/general_home.html",
            {"active": "dashboard", **_clock(now)},
        )
    if role == User.Role.TEACHER:
        from apps.academics.marks import teacher_tasks

        return render(
            request,
            "accounts/teacher_home.html",
            {"active": "dashboard", **teacher_tasks(request.user), **_clock(now)},
        )
    from apps.accounts.dashboards import admin_context, finance_context, registrar_context, save_attention_amount
    from apps.finance.billing import current_academic_year
    from apps.finance.treasury import TreasuryError, threshold_unset

    if role == User.Role.FINANCE:
        return render(
            request,
            "accounts/finance_home.html",
            {
                "active": "dashboard",
                **finance_context(),
                **_clock(now),
            },
        )
    if role == User.Role.EXAMS:
        from apps.academics.marks import late_rows, submitted_count

        return render(
            request,
            "accounts/exams_home.html",
            {
                "active": "dashboard",
                "late_mark_rows": late_rows(),
                "submitted_count": submitted_count(),
                **_clock(now),
            },
        )
    if role == User.Role.REGISTRAR:
        return render(
            request,
            "accounts/registrar_home.html",
            {
                "active": "dashboard",
                **registrar_context(),
                **_clock(now),
            },
        )
    if role != User.Role.ADMIN:
        return HttpResponseForbidden("هذه الصفحة غير متاحة لهذا الحساب.")
    attention_error = ""
    if request.method == "POST" and request.POST.get("action") == "attention":
        try:
            save_attention_amount(request.user, request.POST.get("amount"), request)
        except TreasuryError as exc:
            attention_error = exc.message
        else:
            return redirect("accounts:welcome")
    context = {
        "active": "dashboard",
        "now": now,
        "academic_year": current_academic_year(),
        "threshold_unset": threshold_unset(),
        "attention_error": attention_error,
        **_clock(now),
        **_counts(),
        **admin_context(),
    }
    return render(request, "accounts/dashboard.html", context)


@login_required
def section(request, key):
    """صفحة أقسام المدير، مع قائمة المعلمين لموظف عام."""
    if not request.user.is_authenticated:
        return redirect("accounts:login")
    if key == "teachers" and request.user.has_role(User.Role.ADMIN, User.Role.GENERAL_STAFF):
        teachers = (
            User.objects.with_role(User.Role.TEACHER)
            .filter(is_active=True)
            .only("first_name", "last_name")
            .order_by("first_name", "last_name", "id")
        )
        return render(
            request,
            "accounts/teachers.html",
            {"active": "teachers", "teachers": teachers},
        )
    if request.user.role != User.Role.ADMIN:
        return HttpResponseForbidden("هذه الصفحة للمدير فقط.")
    if key == "students":
        return redirect("students:list")
    if key == "reports":
        return redirect("academics:report")
    if key == "finance":
        return redirect("finance:invoices")
    title = SECTIONS.get(key)
    if title is None:
        raise Http404
    now = school_now()
    return render(
        request,
        "accounts/dashboard.html",
        {
            "active": key,
            "section_title": title,
            "now": now,
            **_clock(now),
            **_counts(),
        },
    )


def logout_view(request):
    """إنهاء الجلسة والرجوع إلى بطاقة الدخول."""
    if request.method == "POST":
        logout(request)
    return redirect("accounts:login")

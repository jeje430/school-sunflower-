"""شاشات الدخول.

هذه الصفحة حاليًا لدخول المدير: اسم مستخدم أو بريد، مع كلمة المرور.
المعلم والموظف سيدخلان لاحقًا برمز الإيميل، وولي الأمر من رابطه الخاص.
"""

from django.contrib import messages
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views import View

from .forms import StaffInviteForm
from .models import User

STAFF_ROLES = (
    User.Role.ADMIN,
    User.Role.FINANCE,
    User.Role.REGISTRAR,
    User.Role.TEACHER,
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
    "activity": "سجل العمليات",
    "settings": "الإعدادات",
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
        password = request.POST.get("password", "")
        next_url = _safe_next(request, request.POST.get("next", ""))
        error = "بيانات الدخول غير صحيحة."

        account = self._find_account(identifier)
        # المدير فقط يكمل بكلمة المرور. باقي الأدوار لها شاشات لاحقة.
        if account is not None and not account.uses_password_login:
            error = "هذا الحساب لا يدخل من هنا. الموظف والمعلم يدخلان برمز البريد، وولي الأمر من رابطه الخاص."
        elif account is not None and not account.is_active:
            error = "هذا الحساب موقوف. راجع إدارة المدرسة."
        else:
            username = account.username if account is not None else identifier
            user = authenticate(request, username=username, password=password)
            if user is not None and user.uses_password_login and user.is_active:
                login(request, user)
                return redirect(next_url or "accounts:welcome")

        return render(
            request,
            self.template_name,
            {"error": error, "identifier": identifier, "next": next_url or ""},
        )

    @staticmethod
    def _find_account(identifier):
        """يقبل اسم المستخدم أو البريد، بدون تمييز لحالة الأحرف في البريد."""
        if not identifier:
            return None
        if "@" in identifier:
            return User.objects.filter(email__iexact=identifier).first()
        return User.objects.filter(username__iexact=identifier).first()


def _admin_or_login(request):
    """لوحة المدرسة للمدير فقط."""
    if not request.user.is_authenticated:
        return redirect("accounts:login")
    if not request.user.uses_password_login:
        logout(request)
        return redirect("accounts:login")
    return None


def _clock(now):
    """تاريخ ووقت عربيان من ساعة الخادم، بلا قيم مكتوبة يدويًا."""
    hour = now.hour
    shown = hour % 12 or 12
    period = "صباحًا" if hour < 12 else "مساءً"
    return {
        "weekday": _WEEKDAYS[now.weekday()],
        "date_label": f"{now.day} {_MONTHS[now.month - 1]} {now.year}",
        "time_label": f"{shown:02d}:{now.minute:02d} {period}",
    }


def _counts():
    """أعداد من الجداول: الطلاب والفصول المستخدمة فعليًا، والمعلمون والموظفون من الحسابات."""
    from apps.students.models import Student

    from apps.academics.models import MonthlyReport

    now = timezone.localtime()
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
    """لوحة التحكم بعد دخول المدير."""
    blocked = _admin_or_login(request)
    if blocked:
        return blocked
    now = timezone.localtime()
    context = {
        "active": "dashboard",
        "now": now,
        **_clock(now),
        **_counts(),
    }
    return render(request, "accounts/dashboard.html", context)


@login_required
def section(request, key):
    """صفحة قسم من القائمة. فارغة إلى أن نبني سجلاتها."""
    blocked = _admin_or_login(request)
    if blocked:
        return blocked
    if key == "students":
        return redirect("students:list")
    if key == "reports":
        return redirect("academics:report")
    if key == "finance":
        return redirect("finance:fees")
    title = SECTIONS.get(key)
    if title is None:
        raise Http404
    now = timezone.localtime()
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


@login_required
def staff_invite(request):
    """المدير ينشئ حساب موظف. الدخول برمز البريد يُبنى لاحقًا."""
    blocked = _admin_or_login(request)
    if blocked:
        return blocked
    form = StaffInviteForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        account = form.save()
        messages.success(request, f"تمت إضافة {account.get_full_name() or account.username}.")
        return redirect("accounts:welcome")
    return render(
        request,
        "accounts/invite.html",
        {"active": "staff", "form": form},
    )


@login_required
def staff_toggle(request, pk):
    """إيقاف حساب موظف أو إعادته. المدير لا يوقف حسابه وهو داخل."""
    blocked = _admin_or_login(request)
    if blocked:
        return blocked
    account = get_object_or_404(User, pk=pk, role__in=STAFF_ROLES)
    if request.method == "POST":
        if account.pk == request.user.pk:
            messages.error(request, "لا يمكن إيقاف حسابك وأنت داخل به.")
        else:
            account.is_active = not account.is_active
            account.save(update_fields=["is_active"])
            state = "تفعيل" if account.is_active else "إيقاف"
            messages.success(request, f"تم {state} {account.get_full_name() or account.username}.")
    return redirect("accounts:welcome")


def logout_view(request):
    """إنهاء الجلسة والرجوع إلى بطاقة الدخول."""
    if request.method == "POST":
        logout(request)
    return redirect("accounts:login")

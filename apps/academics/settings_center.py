"""مركز الإعدادات العامة. ثلاثة تبويبات، والمدير فقط."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse

from apps.accounts.activity_views import audit_context
from apps.accounts.security import REQUIRE_CHANGE_KEY
from apps.accounts.views import forbid_unless_admin

from .audit import write_audit
from .models import AcademicYear, SchoolProfile, SchoolSetting
from .profile import ZONES, get_profile
from .profile_views import current_year_id, save_school_profile
from .settings_views import classes_context, handle_settings_post

TABS = (
    ("school", "بيانات المدرسة والشعار 🏫"),
    ("classes", "الفصول والسنوات الدراسية 📅"),
    ("security", "الأمان وسجل العمليات 🛡️"),
)
TAB_KEYS = tuple(key for key, _label in TABS)

# كل إجراء يعرف تبويبه حتى يرجع المستخدم إلى مكانه بعد الحفظ.
POST_ACTIONS = {
    "add_year": "classes",
    "add_class": "classes",
    "save_classes": "classes",
    "save_prices": "classes",
    "add_rule": "classes",
    "save_rules": "classes",
    "save_limits": "classes",
    "save_payment_settings": "classes",
    "require_change": "security",
}


def _tabs(active):
    return [{"key": key, "label": label, "active": key == active} for key, label in TABS]


def _profile_context():
    return {
        "profile": SchoolProfile.objects.first() or get_profile(),
        "years": AcademicYear.objects.order_by("-start_year", "name"),
        "current_year": current_year_id(),
        "zones": ZONES,
        "date_formats": SchoolProfile.DateFormat.choices,
        "digit_choices": SchoolProfile.Digits.choices,
    }


def _save_require_change(request):
    value = "1" if request.POST.get("require_change") == "1" else "0"
    row, _created = SchoolSetting.objects.get_or_create(key=REQUIRE_CHANGE_KEY, defaults={"value": value})
    before = row.value
    if before != value:
        row.value = value
        row.save(update_fields=["value"])
        write_audit(
            request.user,
            "security_settings",
            "school_settings",
            row.pk,
            {"before": before, "after": value},
            request=request,
        )
    messages.success(request, "حُفظت سياسة الأمان.")
    return ""


def _handle_post(request):
    action = request.POST.get("action", "")
    if action == "require_change":
        return _save_require_change(request)
    if action in POST_ACTIONS:
        return handle_settings_post(request)
    return save_school_profile(request)


def _posted_tab(request):
    return POST_ACTIONS.get(request.POST.get("action", ""), "school")


@login_required
def settings_center(request):
    blocked = forbid_unless_admin(request)
    if blocked:
        return blocked
    error = ""
    if request.method == "POST":
        error = _handle_post(request)
        if error == "":
            return redirect(f"{reverse('settings:home')}?tab={_posted_tab(request)}")
        tab = _posted_tab(request)
    else:
        wanted = (request.GET.get("tab") or "").strip()
        tab = wanted if wanted in TAB_KEYS else "school"
    context = {"active": "settings", "tabs": _tabs(tab), "tab": tab, "error": error}
    if tab == "classes":
        context.update(classes_context(request))
    elif tab == "security":
        audit = audit_context(request)
        if isinstance(audit, HttpResponse):
            return audit
        context.update(audit)
    else:
        context.update(_profile_context())
    return render(request, "settings/center.html", context)

"""مركز الإعدادات العامة. أربعة تبويبات، والمدير فقط."""

import json
import re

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
    ("custom", "تخصيص الواجهة 🎨"),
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
    "save_customization": "custom",
}

CUSTOM_KEYS = {
    "label_treasury": "الخزينة",
    "label_invoices": "المستحقات",
    "label_optional": "رسوم إضافية وأنشطة",
    "label_fee_settings": "هيكل الرسوم",
    "label_fee_items": "أسعار ورسوم الصفوف",
    "custom_css": "",
    "custom_links": "[]",
}


def _safe_css(css):
    css = (css or "").strip()
    if len(css) > 20000:
        return None, "كود CSS يتجاوز الحد المسموح."
    blocked = (
        r"</?style",
        r"</?script",
        r"@import",
        r"url\s*\(",
        r"expression\s*\(",
        r"javascript\s*:",
        r"behavior\s*:",
        r"-moz-binding",
    )
    if any(re.search(pattern, css, re.IGNORECASE) for pattern in blocked):
        return None, "كود CSS غير مسموح. لا تستخدم imports أو عناوين خارجية أو JavaScript."
    return css, ""


def _customization_context():
    values = dict(
        SchoolSetting.objects.filter(key__in=CUSTOM_KEYS)
        .values_list("key", "value")
    )
    links = []
    try:
        links = json.loads(values.get("custom_links", "[]"))
    except json.JSONDecodeError:
        links = []
    if not isinstance(links, list):
        links = []
    while len(links) < 3:
        links.append({"label": "", "url": ""})
    links = links[:3]
    context = {"custom_links": links}
    for key, fallback in CUSTOM_KEYS.items():
        if key not in ("custom_links",):
            context[key] = values.get(key, fallback)
    return context


def _save_customization(request):
    labels = (
        ("label_treasury", "الخزينة"),
        ("label_invoices", "المستحقات"),
        ("label_optional", "رسوم إضافية وأنشطة"),
        ("label_fee_settings", "هيكل الرسوم"),
        ("label_fee_items", "أسعار ورسوم الصفوف"),
    )
    for key, fallback in labels:
        value = (request.POST.get(key) or "").strip()[:120] or fallback
        row, _created = SchoolSetting.objects.get_or_create(key=key, defaults={"value": value})
        if row.value != value:
            before = row.value
            row.value = value
            row.save(update_fields=["value"])
            write_audit(
                request.user,
                "ui_customization",
                "school_settings",
                row.pk,
                {"before": before, "after": value, "key": key},
                request=request,
            )

    css, css_error = _safe_css(request.POST.get("custom_css", ""))
    if css_error:
        return css_error
    row, _created = SchoolSetting.objects.get_or_create(key="custom_css", defaults={"value": css})
    if row.value != css:
        before = row.value
        row.value = css
        row.save(update_fields=["value"])
        write_audit(
            request.user,
            "ui_customization",
            "school_settings",
            row.pk,
            {"before_length": len(before), "after_length": len(css), "key": "custom_css"},
            request=request,
        )

    links = []
    for index in range(1, 4):
        label = (request.POST.get(f"link_label_{index}") or "").strip()[:80]
        url = (request.POST.get(f"link_url_{index}") or "").strip()
        if not label and not url:
            continue
        if not label or not url:
            return "لكل رابط مخصص، اكتب الاسم والعنوان معًا."
        if not url.startswith("/") or url.startswith("//") or any(char in url for char in ("\r", "\n")):
            return "الروابط المخصصة يجب أن تبدأ داخل المنظومة، مثل /fees/invoices/"
        links.append({"label": label, "url": url})

    encoded_links = json.dumps(links, ensure_ascii=False)
    row, _created = SchoolSetting.objects.get_or_create(
        key="custom_links",
        defaults={"value": encoded_links},
    )
    if row.value != encoded_links:
        before = row.value
        row.value = encoded_links
        row.save(update_fields=["value"])
        write_audit(
            request.user,
            "ui_customization",
            "school_settings",
            row.pk,
            {"before": before, "after": encoded_links, "key": "custom_links"},
            request=request,
        )
    messages.success(request, "حُفِظ تخصيص الواجهة.")
    return ""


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
    if action == "save_customization":
        return _save_customization(request)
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
    elif tab == "custom":
        context.update(_customization_context())
    elif tab == "security":
        audit = audit_context(request)
        if isinstance(audit, HttpResponse):
            return audit
        context.update(audit)
    else:
        context.update(_profile_context())
    return render(request, "settings/center.html", context)

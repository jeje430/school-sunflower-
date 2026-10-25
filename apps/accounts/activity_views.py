"""شاشة نشاط الموظفين. المدير فقط، والعرض لا يطبع حمولة السجل."""

import csv
from datetime import datetime, timedelta

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.sessions.models import Session
from django.db.models import Count, Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.views.decorators.http import require_POST

from apps.academics.audit import write_audit
from apps.academics.models import AuditLog, SchoolSetting

from apps.academics.profile import format_when

from .activity import (
    ACTION_LABELS,
    EXPORT_LIMIT,
    HISTORY_KEY,
    LOGIN_ACTIONS,
    ONLINE_KEY,
    PAGE_SIZE,
    login_history_days,
    object_names,
    online_minutes,
    present,
    purge_login_history,
)
from .models import User
from .security import CODE_LENGTH_KEY, REQUIRE_CHANGE_KEY, code_length, require_code_change
from .staff_views import STAFF_ROLES, is_last_active_admin

ROLE_LABELS = {
    User.Role.ADMIN: "مدير",
    User.Role.FINANCE: "موظف مالي",
    User.Role.REGISTRAR: "موظف تسجيل",
    User.Role.TEACHER: "معلم",
    User.Role.EXAMS: "منسق الامتحانات",
}


def _filters(request):
    data = request.GET if request.method == "GET" else request.POST
    return {
        "user": (data.get("user") or "").strip(),
        "role": (data.get("role") or "").strip(),
        "action": (data.get("action") or "").strip(),
        "date_from": (data.get("date_from") or "").strip(),
        "date_to": (data.get("date_to") or "").strip(),
    }


def _aware(value, end=False):
    parsed = parse_date(value)
    if parsed is None:
        return None
    moment = datetime.combine(parsed, datetime.max.time() if end else datetime.min.time())
    return timezone.make_aware(moment, timezone.get_current_timezone())


def filtered_logs(params):
    rows = AuditLog.objects.select_related("actor")
    if params["user"].isdigit():
        rows = rows.filter(actor_id=int(params["user"]))
    if params["role"] in ROLE_LABELS:
        rows = rows.filter(actor_role=params["role"])
    if params["action"] in ACTION_LABELS:
        rows = rows.filter(action=params["action"])
    start = _aware(params["date_from"])
    end = _aware(params["date_to"], end=True)
    if start is not None:
        rows = rows.filter(created_at__gte=start)
    if end is not None:
        rows = rows.filter(created_at__lte=end)
    return rows.order_by("-created_at", "-id")


def _present_page(rows):
    rows = list(rows)
    names = object_names(rows)
    return [present(row, names) for row in rows]


def _staff_rows():
    since = timezone.now() - timedelta(hours=24)
    window = timezone.now() - timedelta(minutes=online_minutes())
    accounts = (
        User.objects.filter(role__in=STAFF_ROLES)
        .annotate(
            failed_24h=Count(
                "audit_rows",
                filter=Q(audit_rows__action__in=("login_failure", "login_locked"), audit_rows__created_at__gte=since),
            )
        )
        .order_by("first_name", "email")
    )
    for account in accounts:
        account.online_now = bool(account.last_seen and account.last_seen >= window)
        account.role_label = ROLE_LABELS.get(account.role, account.role)
    return accounts


@login_required
def activity_page(request):
    purge_login_history()
    if request.method == "POST" and request.POST.get("action") == "security":
        return _save_security(request)
    params = _filters(request)
    rows = filtered_logs(params)
    if request.GET.get("export") == "csv":
        return _csv(rows)
    page_number = request.GET.get("page") or "1"
    try:
        page = max(int(page_number), 1)
    except ValueError:
        page = 1
    total = rows.count()
    start = (page - 1) * PAGE_SIZE
    shown = _present_page(rows[start : start + PAGE_SIZE])
    pages = max((total + PAGE_SIZE - 1) // PAGE_SIZE, 1)
    return render(
        request,
        "accounts/activity.html",
        {
            "active": "activity",
            "staff": _staff_rows(),
            "feed": shown,
            "params": params,
            "page": page,
            "pages": pages,
            "total": total,
            "actions": ACTION_LABELS,
            "roles": ROLE_LABELS,
            "users": User.objects.filter(role__in=STAFF_ROLES).order_by("email"),
            "online_minutes": online_minutes(),
            "code_length": code_length(),
            "require_change": require_code_change(),
            "history_days": login_history_days(),
        },
    )


def _save_security(request):
    online = (request.POST.get("online_minutes") or "").strip()
    length = (request.POST.get("code_length") or "").strip()
    history = (request.POST.get("history_days") or "").strip()
    if not (online.isdigit() and 1 <= int(online) <= 120 and length.isdigit() and 6 <= int(length) <= 32 and history.isdigit() and 7 <= int(history) <= 3650):
        messages.error(request, "راجع أرقام بطاقة الأمان.")
        return redirect("accounts:activity")
    require = "1" if request.POST.get("require_change") == "1" else "0"
    for key, value in (
        (ONLINE_KEY, str(int(online))),
        (CODE_LENGTH_KEY, str(int(length))),
        (REQUIRE_CHANGE_KEY, require),
        (HISTORY_KEY, str(int(history))),
    ):
        SchoolSetting.objects.update_or_create(key=key, defaults={"value": value})
    purge_login_history()
    write_audit(
        request.user,
        "security_settings",
        "school_settings",
        "security",
        new_value={
            "online_minutes": int(online),
            "code_length": int(length),
            "require_change": require == "1",
            "history_days": int(history),
        },
        request=request,
    )
    messages.success(request, "حُفظت إعدادات الأمان.")
    return redirect("accounts:activity")


def _csv(rows):
    limited = list(rows[:EXPORT_LIMIT])
    shown = _present_page(limited)
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="activity.csv"'
    response.write("\ufeff")
    writer = csv.writer(response)
    writer.writerow(["الوقت", "المستخدم", "الدور", "الإجراء", "الشيء"])
    for item in shown:
        writer.writerow([
            format_when(item["when"]),
            item["user"],
            item["role"],
            item["action"],
            item["obj"],
        ])
    return response


@login_required
def activity_user(request, pk):
    purge_login_history()
    account = get_object_or_404(User, pk=pk, role__in=STAFF_ROLES)
    rows = list(
        AuditLog.objects.filter(actor=account).select_related("actor").order_by("-created_at", "-id")[:100]
    )
    names = object_names(rows)
    history = [
        present(row, names)
        for row in AuditLog.objects.filter(actor=account, action__in=LOGIN_ACTIONS).select_related("actor").order_by("-created_at", "-id")[:100]
    ]
    return render(
        request,
        "accounts/activity_user.html",
        {
            "active": "activity",
            "account": account,
            "role_label": ROLE_LABELS.get(account.role, account.role),
            "feed": [present(row, names) for row in rows],
            "history": history,
        },
    )


@login_required
@require_POST
def end_session(request, pk):
    account = get_object_or_404(User, pk=pk, role__in=STAFF_ROLES)
    if account.pk == request.user.pk:
        messages.error(request, "لا يمكن إنهاء جلستك من هذه الشاشة.")
        return redirect("accounts:activity_user", pk=pk)
    ended = 0
    now = timezone.now()
    for session in Session.objects.filter(expire_date__gte=now):
        data = session.get_decoded()
        if str(data.get("_auth_user_id")) == str(account.pk):
            session.delete()
            ended += 1
    write_audit(
        request.user,
        "end_session",
        "accounts_user",
        account.pk,
        new_value={"email": account.email, "sessions": ended},
        request=request,
    )
    messages.success(request, f"أُنهيت جلسات {account.get_full_name() or account.email}.")
    return redirect("accounts:activity_user", pk=pk)


@login_required
@require_POST
def activity_disable(request, pk):
    account = get_object_or_404(User, pk=pk, role__in=STAFF_ROLES)
    if account.is_active and is_last_active_admin(account):
        messages.error(request, "لا يمكن إيقاف آخر مدير نشط.")
    elif account.pk == request.user.pk:
        messages.error(request, "لا يمكن إيقاف حسابك وأنت داخل به.")
    else:
        account.is_active = not account.is_active
        account.save(update_fields=["is_active"])
        write_audit(
            request.user,
            "enable_user" if account.is_active else "disable_user",
            "accounts_user",
            account.pk,
            new_value={"email": account.email, "is_active": account.is_active},
            request=request,
        )
        messages.success(request, "تحدّثت حالة الحساب.")
    return redirect("accounts:activity_user", pk=pk)

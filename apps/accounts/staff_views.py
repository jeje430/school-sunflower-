"""شاشة المستخدمين: إنشاء، إيقاف، إعادة كلمة مرور، وفك القفل."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from apps.academics.audit import write_audit
from apps.academics.models import SchoolSetting

from .forms import StaffCreateForm
from .models import User
from .security import (
    CODE_LENGTH_KEY,
    REQUIRE_CHANGE_KEY,
    account_is_locked,
    clear_account_lock,
    code_length,
    generate_access_code,
    require_code_change,
    session_timeout_minutes,
)

STAFF_ROLES = (
    User.Role.ADMIN,
    User.Role.FINANCE,
    User.Role.REGISTRAR,
    User.Role.TEACHER,
)
TIMEOUT_KEY = "session_timeout_minutes"


def is_last_active_admin(account):
    if account.role != User.Role.ADMIN or not account.is_active:
        return False
    return User.objects.filter(role=User.Role.ADMIN, is_active=True).count() <= 1


def _staff_accounts():
    return User.objects.filter(role__in=STAFF_ROLES).order_by("first_name", "username")


@login_required
def users_page(request):
    creating = request.method == "POST" and request.POST.get("action") == "create"
    form = StaffCreateForm(request.POST if creating else None)
    if request.method == "POST" and request.POST.get("action") == "timeout":
        raw = (request.POST.get("minutes") or "").strip()
        if raw.isdigit() and 5 <= int(raw) <= 720:
            SchoolSetting.objects.update_or_create(
                key=TIMEOUT_KEY,
                defaults={"value": str(int(raw))},
            )
            write_audit(
                request.user,
                "session_timeout",
                "school_settings",
                TIMEOUT_KEY,
                new_value={"minutes": int(raw)},
                request=request,
            )
            messages.success(request, "حُفظت مهلة الجلسة.")
        else:
            messages.error(request, "مهلة الجلسة بين 5 و 720 دقيقة.")
        return redirect("accounts:users")
    if request.method == "POST" and request.POST.get("action") == "code_settings":
        raw = (request.POST.get("code_length") or "").strip()
        if raw.isdigit() and 6 <= int(raw) <= 32:
            SchoolSetting.objects.update_or_create(key=CODE_LENGTH_KEY, defaults={"value": str(int(raw))})
            require = "1" if request.POST.get("require_change") == "1" else "0"
            SchoolSetting.objects.update_or_create(key=REQUIRE_CHANGE_KEY, defaults={"value": require})
            write_audit(
                request.user,
                "code_settings",
                "school_settings",
                CODE_LENGTH_KEY,
                new_value={"length": int(raw), "require_change": require == "1"},
                request=request,
            )
            messages.success(request, "حُفظت إعدادات الرمز.")
        else:
            messages.error(request, "طول الرمز بين 6 و 32.")
        return redirect("accounts:users")
    if creating and form.is_valid():
        account, password = form.save()
        write_audit(
            request.user,
            "create_user",
            "accounts_user",
            account.pk,
            new_value={
                "username": account.username,
                "role": account.role,
                "email": account.email or "",
                "phone": account.phone,
            },
            request=request,
        )
        request.session["temporary_password"] = password
        request.session["temporary_username"] = account.username
        return redirect("accounts:user_reveal")
    accounts = list(_staff_accounts())
    for account in accounts:
        account.locked_now = account_is_locked(account)
    return render(
        request,
        "accounts/users.html",
        {
            "active": "staff",
            "form": form,
            "accounts": accounts,
            "timeout_minutes": session_timeout_minutes(),
            "code_length": code_length(),
            "require_change": require_code_change(),
        },
    )


@login_required
def user_reveal(request):
    password = request.session.pop("temporary_password", "")
    username = request.session.pop("temporary_username", "")
    request.session.modified = True
    return render(
        request,
        "accounts/password_reveal.html",
        {"active": "staff", "password": password, "username": username},
    )


@login_required
@require_POST
def staff_toggle(request, pk):
    account = get_object_or_404(User, pk=pk, role__in=STAFF_ROLES)
    if account.is_active and is_last_active_admin(account):
        messages.error(request, "لا يمكن إيقاف آخر مدير نشط.")
    elif account.pk == request.user.pk:
        messages.error(request, "لا يمكن إيقاف حسابك وأنت داخل به.")
    else:
        account.is_active = not account.is_active
        account.save(update_fields=["is_active"])
        action = "enable_user" if account.is_active else "disable_user"
        state = "تفعيل" if account.is_active else "إيقاف"
        write_audit(
            request.user,
            action,
            "accounts_user",
            account.pk,
            new_value={"username": account.username, "is_active": account.is_active},
            request=request,
        )
        messages.success(request, f"تم {state} {account.get_full_name() or account.username}.")
    return redirect(request.POST.get("next") or "accounts:users")


@login_required
@require_POST
def user_reset(request, pk):
    account = get_object_or_404(User, pk=pk, role__in=STAFF_ROLES)
    password = generate_access_code()
    account.set_password(password)
    account.must_change_password = require_code_change()
    account.save(update_fields=["password", "must_change_password"])
    clear_account_lock(account)
    if account.pk == request.user.pk:
        from django.contrib.auth import login

        login(request, account)
    write_audit(
        request.user,
        "reset_code",
        "accounts_user",
        account.pk,
        new_value={"email": account.email},
        request=request,
    )
    request.session["temporary_password"] = password
    request.session["temporary_username"] = account.username
    return redirect("accounts:user_reveal")


@login_required
@require_POST
def user_unlock(request, pk):
    account = get_object_or_404(User, pk=pk, role__in=STAFF_ROLES)
    if account.pk == request.user.pk:
        messages.error(request, "فك القفل يكون من مدير آخر أو من طرفية الخادم.")
        return redirect("accounts:users")
    clear_account_lock(account)
    write_audit(
        request.user,
        "unlock_user",
        "accounts_user",
        account.pk,
        new_value={"username": account.username},
        request=request,
    )
    messages.success(request, f"فُك قفل {account.get_full_name() or account.username}.")
    return redirect("accounts:users")


@login_required
def password_change(request):
    if not request.user.must_change_password:
        return redirect("accounts:welcome")
    error = ""
    if request.method == "POST":
        new = request.POST.get("password") or ""
        again = request.POST.get("again") or ""
        if new != again:
            error = "الرمزان غير متطابقين."
        else:
            from .security import code_problems

            problems = code_problems(new, request.user.email)
            if problems:
                error = problems[0]
            else:
                request.user.set_password(new)
                request.user.must_change_password = False
                request.user.save(update_fields=["password", "must_change_password"])
                from django.contrib.auth import login

                login(request, request.user)
                write_audit(
                    request.user,
                    "change_code",
                    "accounts_user",
                    request.user.pk,
                    new_value={"changed": True},
                    request=request,
                )
                messages.success(request, "تم تغيير الرمز.")
                return redirect("accounts:welcome")
    from .security import code_length

    return render(
        request,
        "accounts/password_change.html",
        {"active": "dashboard", "error": error, "code_length": code_length()},
    )


@login_required
def attendance(request):
    return render(
        request,
        "accounts/attendance.html",
        {"active": "attendance"},
    )

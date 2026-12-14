"""شاشة المستخدمين: إنشاء، إيقاف، إعادة كلمة مرور، وفك القفل."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from apps.academics.audit import write_audit

from .forms import StaffCreateForm
from .models import User
from .security import (
    account_is_locked,
    clear_account_lock,
    generate_access_code,
    require_code_change,
)

STAFF_ROLES = (
    User.Role.ADMIN,
    User.Role.GENERAL_STAFF,
    User.Role.FINANCE,
    User.Role.REGISTRAR,
    User.Role.TEACHER,
    User.Role.EXAMS,
)


def is_last_active_admin(account):
    if account.role != User.Role.ADMIN or not account.is_active:
        return False
    return User.objects.filter(role=User.Role.ADMIN, is_active=True).count() <= 1


def _staff_accounts():
    return User.objects.filter(role__in=STAFF_ROLES).order_by("first_name", "username")


def _posted_roles(post):
    if post.get("director") == "1":
        return [User.Role.ADMIN]
    order = (
        User.Role.GENERAL_STAFF,
        User.Role.REGISTRAR,
        User.Role.FINANCE,
        User.Role.TEACHER,
        User.Role.EXAMS,
    )
    posted = set(post.getlist("roles"))
    return [role for role in order if role in posted]


@login_required
def users_page(request):
    creating = request.method == "POST" and request.POST.get("action") == "create"
    form = StaffCreateForm(request.POST if creating else None)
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
                "roles": account.ordered_roles(),
                "email": account.email or "",
                "phone": account.phone,
            },
            request=request,
        )
        request.session["temporary_password"] = password
        request.session["temporary_username"] = account.username
        return redirect("accounts:user_reveal")
    if request.method == "POST" and request.POST.get("action") == "roles":
        account = get_object_or_404(User, pk=request.POST.get("account") or 0, role__in=STAFF_ROLES)
        chosen = _posted_roles(request.POST)
        if not chosen:
            messages.error(request, "اختر دورًا واحدًا على الأقل، أو حساب المدير.")
            return redirect("accounts:users")
        if account.role == User.Role.ADMIN and User.Role.ADMIN not in chosen and is_last_active_admin(account):
            messages.error(request, "لا يمكن إنزال آخر مدير.")
            return redirect("accounts:users")
        previous, current = account.replace_roles(chosen)
        write_audit(
            request.user,
            "staff_roles",
            "user_roles",
            account.pk,
            old_value={"roles": previous},
            new_value={"roles": current},
            request=request,
        )
        messages.success(request, "حُفظت الأدوار.")
        return redirect("accounts:users")
    accounts = list(_staff_accounts().prefetch_related("role_rows"))
    for account in accounts:
        account.locked_now = account_is_locked(account)
    return render(
        request,
        "accounts/users.html",
        {
            "active": "staff",
            "form": form,
            "accounts": accounts,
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
        {
            "active": "staff",
            "password": password,
            "username": username,
            "back_url": "accounts:users",
            "back_label": "رجوع إلى المستخدمين",
        },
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

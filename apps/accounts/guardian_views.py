"""حسابات أولياء الأمور. الرمز يُعرض مرة واحدة، والحساب منفصل عن الموظف."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from apps.academics.audit import write_audit
from apps.students.models import Family

from .forms import GuardianCreateForm
from .models import GuardianProfile, User
from .security import account_is_locked, clear_account_lock, generate_access_code, require_code_change


def _guardians():
    return (
        GuardianProfile.objects.select_related("user", "family")
        .order_by("family__family_name", "full_name")
    )


@login_required
def guardians_page(request):
    form = GuardianCreateForm(request.POST or None)
    if request.method == "POST":
        if form.is_valid():
            account, code = form.save()
            profile = account.guardian_profile
            write_audit(
                request.user,
                "create_guardian",
                "guardian_profiles",
                profile.pk,
                new_value={
                    "email": account.email,
                    "family_id": profile.family_id,
                    "relation": profile.relation,
                },
                request=request,
            )
            request.session["temporary_password"] = code
            request.session["temporary_email"] = account.email
            request.session["temporary_kind"] = "guardian"
            return redirect("accounts:guardian_reveal")
        family_id = request.POST.get("family_id")
        if family_id and str(family_id).isdigit() and Family.objects.filter(pk=family_id).exists():
            message = "تعذر إنشاء حساب ولي الأمر."
            for errors in form.errors.values():
                if errors:
                    message = errors[0]
                    break
            messages.error(request, message)
            return redirect("finance:family", pk=family_id)
    rows = []
    for profile in _guardians():
        profile.locked_now = account_is_locked(profile.user)
        rows.append(profile)
    return render(
        request,
        "accounts/guardians.html",
        {"active": "guardians", "rows": rows, "form": form},
    )


@login_required
def guardian_reveal(request):
    password = request.session.pop("temporary_password", "")
    email = request.session.pop("temporary_email", "")
    request.session.pop("temporary_kind", "")
    request.session.modified = True
    return render(
        request,
        "accounts/password_reveal.html",
        {
            "active": "guardians",
            "password": password,
            "username": email,
            "back_url": "accounts:guardians",
            "back_label": "رجوع إلى أولياء الأمور",
        },
    )


@login_required
@require_POST
def guardian_toggle(request, pk):
    profile = get_object_or_404(GuardianProfile, pk=pk, user__role=User.Role.GUARDIAN)
    account = profile.user
    account.is_active = not account.is_active
    account.save(update_fields=["is_active"])
    action = "enable_user" if account.is_active else "disable_user"
    write_audit(
        request.user,
        action,
        "accounts_user",
        account.pk,
        new_value={"email": account.email, "is_active": account.is_active},
        request=request,
    )
    return redirect("accounts:guardians")


@login_required
@require_POST
def guardian_reset(request, pk):
    profile = get_object_or_404(GuardianProfile, pk=pk, user__role=User.Role.GUARDIAN)
    account = profile.user
    code = generate_access_code()
    account.set_password(code)
    account.must_change_password = require_code_change()
    account.save(update_fields=["password", "must_change_password"])
    clear_account_lock(account)
    write_audit(
        request.user,
        "reset_code",
        "accounts_user",
        account.pk,
        new_value={"email": account.email},
        request=request,
    )
    request.session["temporary_password"] = code
    request.session["temporary_email"] = account.email
    request.session["temporary_kind"] = "guardian"
    return redirect("accounts:guardian_reveal")

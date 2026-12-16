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
        {
            "active": "guardians",
            "rows": rows,
            "form": form,
            "families": Family.objects.order_by("family_name", "father_name"),
            "relation_choices": GuardianProfile.Relation.choices,
        },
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
@login_required
@require_POST
def guardian_edit(request, pk):
    from django.core.exceptions import ValidationError
    from django.core.validators import validate_email
    from django.db import transaction
    from django.http import HttpResponseForbidden

    if request.user.role != User.Role.ADMIN:
        return HttpResponseForbidden("هذه الصلاحية للمدير فقط.")
    profile = get_object_or_404(GuardianProfile.objects.select_related("user", "family"), pk=pk, user__role=User.Role.GUARDIAN)
    account = profile.user
    email = (request.POST.get("email") or "").strip()
    full_name = (request.POST.get("full_name") or "").strip() or profile.full_name
    relation = request.POST.get("relation") or profile.relation
    valid_relations = {choice[0] for choice in GuardianProfile.Relation.choices}
    if relation not in valid_relations:
        relation = profile.relation
    try:
        validate_email(email)
    except ValidationError:
        messages.error(request, "أدخل بريدًا إلكترونيًا صحيحًا.")
        return redirect("accounts:guardians")
    if User.objects.filter(role=User.Role.GUARDIAN, email__iexact=email).exclude(pk=account.pk).exists():
        messages.error(request, "هذا البريد مستخدم لحساب ولي أمر آخر.")
        return redirect("accounts:guardians")

    old_email = account.email
    reset_code = request.POST.get("reset_code") == "1"
    code = generate_access_code() if reset_code else ""
    with transaction.atomic():
        account.email = email
        account.first_name = full_name[:150]
        fields = ["email", "first_name"]
        if reset_code:
            account.set_password(code)
            account.must_change_password = require_code_change()
            fields.extend(["password", "must_change_password"])
            clear_account_lock(account)
        account.save(update_fields=fields)
        profile.full_name = full_name[:150]
        profile.relation = relation
        profile.save(update_fields=["full_name", "relation"])
        if not profile.family.parent_email or profile.family.parent_email.casefold() == old_email.casefold():
            profile.family.parent_email = email
            profile.family.save(update_fields=["parent_email"])
    write_audit(
        request.user,
        "edit_guardian",
        "guardian_profiles",
        profile.pk,
        old_value={"email": old_email},
        new_value={"email": email, "reset_code": reset_code},
        request=request,
    )
    if reset_code:
        request.session["temporary_password"] = code
        request.session["temporary_email"] = account.email
        request.session["temporary_kind"] = "guardian"
        return redirect("accounts:guardian_reveal")
    messages.success(request, "تم تحديث بيانات وإيميل ولي الأمر بنجاح.")
    return redirect("accounts:guardians")


@login_required
@require_POST
def family_guardian_save(request, family_id):
    import secrets
    from django.core.exceptions import ValidationError
    from django.core.validators import validate_email
    from django.db import transaction
    from django.http import HttpResponseForbidden

    if request.user.role != User.Role.ADMIN:
        return HttpResponseForbidden("هذه الصلاحية للمدير فقط.")
    family = get_object_or_404(Family, pk=family_id)
    email = (request.POST.get("email") or "").strip()
    full_name = (request.POST.get("full_name") or "").strip() or f"{family.father_name} {family.family_name}".strip()
    relation = request.POST.get("relation") or GuardianProfile.Relation.FATHER
    valid_relations = {choice[0] for choice in GuardianProfile.Relation.choices}
    if relation not in valid_relations:
        relation = GuardianProfile.Relation.FATHER
    try:
        validate_email(email)
    except ValidationError:
        messages.error(request, "أدخل بريدًا إلكترونيًا صحيحًا لولي الأمر.")
        return redirect("finance:family", pk=family.pk)

    existing = GuardianProfile.objects.filter(family=family).select_related("user").order_by("id").first()
    conflict_qs = User.objects.filter(role=User.Role.GUARDIAN, email__iexact=email)
    if existing is not None:
        conflict_qs = conflict_qs.exclude(pk=existing.user_id)
    if conflict_qs.exists():
        messages.error(request, "هذا البريد مستخدم لحساب ولي أمر في عائلة أخرى.")
        return redirect("finance:family", pk=family.pk)

    code = generate_access_code()
    with transaction.atomic():
        family.parent_email = email
        family.save(update_fields=["parent_email"])
        if existing is None:
            account = User(
                username=f"g-{secrets.token_hex(16)}",
                email=email,
                first_name=full_name[:150],
                role=User.Role.GUARDIAN,
                is_active=True,
                must_change_password=require_code_change(),
            )
            account.set_password(code)
            account.save()
            existing = GuardianProfile.objects.create(
                user=account,
                family=family,
                full_name=full_name[:150],
                relation=relation,
            )
            action = "create_guardian"
        else:
            account = existing.user
            account.email = email
            account.first_name = full_name[:150]
            account.is_active = True
            account.set_password(code)
            account.must_change_password = require_code_change()
            account.save(update_fields=["email", "first_name", "is_active", "password", "must_change_password"])
            clear_account_lock(account)
            existing.full_name = full_name[:150]
            existing.relation = relation
            existing.save(update_fields=["full_name", "relation"])
            action = "reset_code"

    write_audit(
        request.user,
        action,
        "guardian_profiles",
        existing.pk,
        new_value={"email": account.email, "family_id": family.pk},
        request=request,
    )
    request.session["temporary_password"] = code
    request.session["temporary_email"] = account.email
    request.session["temporary_kind"] = "guardian"
    return redirect("accounts:guardian_reveal")

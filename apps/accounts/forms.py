"""إنشاء موظف أو ولي أمر. رمز الدخول يولّده النظام ولا يُكتب في النموذج."""

import secrets

from django import forms

from apps.students.models import Family

from .models import GuardianProfile, User
from .security import generate_access_code, require_code_change

ORDINARY_ROLE_CHOICES = (
    (User.Role.GENERAL_STAFF, "موظف عام"),
    (User.Role.REGISTRAR, "موظف تسجيل وحضور"),
    (User.Role.FINANCE, "موظف مالية"),
    (User.Role.TEACHER, "معلم"),
    (User.Role.EXAMS, "منسق امتحانات"),
)


class StaffCreateForm(forms.Form):
    full_name = forms.CharField(label="الاسم الكامل", max_length=150)
    roles = forms.MultipleChoiceField(
        label="الأدوار",
        choices=ORDINARY_ROLE_CHOICES,
        required=False,
        widget=forms.CheckboxSelectMultiple,
    )
    director = forms.BooleanField(label="المدير", required=False)
    email = forms.EmailField(label="البريد الإلكتروني")
    phone = forms.CharField(label="الهاتف", max_length=30)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name, field in self.fields.items():
            if name in {"roles", "director"}:
                continue
            field.widget.attrs.setdefault("class", "form-control")

    def clean(self):
        cleaned = super().clean()
        if self.errors:
            return cleaned
        if cleaned.get("director") or self.data.get("role") == User.Role.ADMIN:
            cleaned["roles"] = [User.Role.ADMIN]
            return cleaned
        roles = list(cleaned.get("roles") or [])
        single = self.data.get("role")
        allowed = {value for value, _label in ORDINARY_ROLE_CHOICES}
        if single in allowed and single not in roles:
            roles.append(single)
        if not roles:
            raise forms.ValidationError("اختر دورًا واحدًا على الأقل، أو حساب المدير.")
        cleaned["roles"] = roles
        return cleaned

    def clean_phone(self):
        phone = self.cleaned_data["phone"].strip()
        if not phone:
            raise forms.ValidationError("الهاتف مطلوب.")
        return phone

    def clean_email(self):
        email = self.cleaned_data["email"].strip()
        if User.objects.filter(email__iexact=email).exclude(role=User.Role.GUARDIAN).exists() or User.objects.filter(username__iexact=email).exists():
            raise forms.ValidationError("هذا البريد مستخدم لحساب موظف آخر.")
        return email

    def save(self):
        email = self.cleaned_data["email"]
        parts = self.cleaned_data["full_name"].split()
        roles = self.cleaned_data["roles"]
        code = generate_access_code()
        account = User(
            username=email,
            email=email,
            phone=self.cleaned_data["phone"],
            first_name=parts[0],
            last_name=" ".join(parts[1:]),
            role=roles[0],
            is_active=True,
            must_change_password=require_code_change(),
        )
        account.set_password(code)
        account.save()
        account.replace_roles(roles)
        return account, code


class GuardianCreateForm(forms.Form):
    family_id = forms.IntegerField(widget=forms.HiddenInput)
    full_name = forms.CharField(label="الاسم", max_length=150)
    relation = forms.ChoiceField(label="القرابة", choices=GuardianProfile.Relation.choices)
    email = forms.EmailField(label="البريد الإلكتروني")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "form-control")

    def clean_family_id(self):
        family_id = self.cleaned_data["family_id"]
        if not Family.objects.filter(pk=family_id).exists():
            raise forms.ValidationError("العائلة غير موجودة.")
        return family_id

    def clean_email(self):
        email = self.cleaned_data["email"].strip()
        if User.objects.filter(role=User.Role.GUARDIAN, email__iexact=email).exists():
            raise forms.ValidationError("هذا البريد مستخدم لولي أمر آخر.")
        return email

    def save(self):
        family = Family.objects.get(pk=self.cleaned_data["family_id"])
        code = generate_access_code()
        account = User(
            username=f"g-{secrets.token_hex(16)}",
            email=self.cleaned_data["email"],
            first_name=self.cleaned_data["full_name"][:150],
            role=User.Role.GUARDIAN,
            is_active=True,
            must_change_password=require_code_change(),
        )
        account.set_password(code)
        account.save()
        GuardianProfile.objects.create(
            user=account,
            family=family,
            full_name=self.cleaned_data["full_name"],
            relation=self.cleaned_data["relation"],
        )
        return account, code

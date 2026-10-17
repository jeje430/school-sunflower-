"""دعوة موظف. المدير ينشئ الحساب، ولا يوجد تسجيل عام."""

from django import forms
from django.contrib.auth.password_validation import validate_password

from .models import User

STAFF_ROLE_CHOICES = (
    (User.Role.ADMIN, "إدارة"),
    (User.Role.FINANCE, "مالية"),
    (User.Role.REGISTRAR, "تسجيل"),
    (User.Role.TEACHER, "معلم"),
)


class StaffInviteForm(forms.Form):
    full_name = forms.CharField(label="اسم الموظف", max_length=150)
    email = forms.EmailField(label="البريد الإلكتروني")
    role = forms.ChoiceField(label="الدور", choices=STAFF_ROLE_CHOICES)
    password = forms.CharField(label="كلمة المرور", widget=forms.PasswordInput)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "form-control")

    def clean_email(self):
        email = self.cleaned_data["email"].strip()
        if User.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError("هذا البريد مستخدم لحساب آخر.")
        return email

    def clean_password(self):
        password = self.cleaned_data["password"]
        validate_password(password)
        return password

    def save(self):
        """ينشئ الحساب مفعّلًا. الدخول بالبريد ما زال لاحقًا لغير المدير."""
        email = self.cleaned_data["email"]
        base = email.split("@", 1)[0] or "user"
        username = base
        number = 1
        while User.objects.filter(username__iexact=username).exists():
            number += 1
            username = f"{base}{number}"
        parts = self.cleaned_data["full_name"].split()
        role = self.cleaned_data["role"]
        account = User(
            username=username,
            email=email,
            first_name=parts[0],
            last_name=" ".join(parts[1:]),
            role=role,
            is_active=True,
            is_staff=role == User.Role.ADMIN,
        )
        account.set_password(self.cleaned_data["password"])
        account.save()
        return account

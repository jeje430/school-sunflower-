"""إنشاء موظف. رمز الدخول يولّده النظام ولا يُكتب في النموذج."""

from django import forms

from .models import User
from .security import generate_access_code, require_code_change

STAFF_ROLE_CHOICES = (
    (User.Role.ADMIN, "إدارة"),
    (User.Role.FINANCE, "مالية"),
    (User.Role.REGISTRAR, "تسجيل"),
    (User.Role.TEACHER, "معلم"),
)


class StaffCreateForm(forms.Form):
    full_name = forms.CharField(label="الاسم الكامل", max_length=150)
    role = forms.ChoiceField(label="الدور", choices=STAFF_ROLE_CHOICES)
    email = forms.EmailField(label="البريد الإلكتروني")
    phone = forms.CharField(label="الهاتف", max_length=30)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "form-control")

    def clean_phone(self):
        phone = self.cleaned_data["phone"].strip()
        if not phone:
            raise forms.ValidationError("الهاتف مطلوب.")
        return phone

    def clean_email(self):
        email = self.cleaned_data["email"].strip()
        if User.objects.filter(email__iexact=email).exists() or User.objects.filter(username__iexact=email).exists():
            raise forms.ValidationError("هذا البريد مستخدم لحساب آخر.")
        return email

    def save(self):
        email = self.cleaned_data["email"]
        parts = self.cleaned_data["full_name"].split()
        role = self.cleaned_data["role"]
        code = generate_access_code()
        account = User(
            username=email,
            email=email,
            phone=self.cleaned_data["phone"],
            first_name=parts[0],
            last_name=" ".join(parts[1:]),
            role=role,
            is_active=True,
            is_staff=role == User.Role.ADMIN,
            is_superuser=role == User.Role.ADMIN,
            must_change_password=require_code_change(),
        )
        account.set_password(code)
        account.save()
        return account, code

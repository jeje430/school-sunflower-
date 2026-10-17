"""نموذج إدخال الطالب. الحقول الإلزامية تُرفض فارغة، ورقم الجلوس والصورة اختياريان."""

from decimal import Decimal

from django import forms

from apps.accounts.models import User

from .models import Student


class StudentForm(forms.ModelForm):
    use_seat_number = forms.BooleanField(
        label="تفعيل رقم الجلوس",
        required=False,
        help_text="اختياري. إذا كُتب لا يتكرر لطالب آخر.",
    )

    class Meta:
        model = Student
        fields = [
            "given_name",
            "father_name",
            "grandfather_name",
            "family_name",
            "mother_name",
            "father_phone",
            "mother_phone",
            "second_phone",
            "grade",
            "registration_year",
            "nationality",
            "national_id",
            "address",
            "gender",
            "birth_date",
            "seat_number",
            "status",
            "photo",
            "advisor",
            "annual_fee",
            "amount_paid",
            "remaining_amount",
        ]
        widgets = {
            "birth_date": forms.DateInput(attrs={"type": "date"}),
            "address": forms.TextInput(),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["advisor"].queryset = User.objects.filter(
            role=User.Role.TEACHER, is_active=True
        ).order_by("first_name", "username")
        self.fields["advisor"].required = False
        self.fields["seat_number"].required = False
        self.fields["photo"].required = False
        self.fields["remaining_amount"].required = False
        self.fields["birth_date"].widget.format = "%Y-%m-%d"
        self.fields["birth_date"].input_formats = ["%Y-%m-%d"]
        self.fields["amount_paid"].required = False
        if self.instance.pk and self.instance.seat_number:
            self.fields["use_seat_number"].initial = True
        for name, field in self.fields.items():
            field.widget.attrs.setdefault("class", "form-control")

    def clean(self):
        cleaned = super().clean()
        annual = cleaned.get("annual_fee") or Decimal("0")
        paid = cleaned.get("amount_paid") or Decimal("0")
        expected = annual - paid
        typed = cleaned.get("remaining_amount")
        # الخانة الفارغة تأخذ الحساب. إذا اختلف الرقم نثبّته كتعديل يدوي.
        if typed is None:
            cleaned["remaining_amount"] = expected
            self.instance.remaining_is_manual = False
        else:
            self.instance.remaining_is_manual = typed != expected
        if not cleaned.get("use_seat_number"):
            cleaned["seat_number"] = ""
        self._reject_duplicate_name(cleaned)
        self._reject_duplicate_seat(cleaned.get("seat_number") or "")
        return cleaned

    def _reject_duplicate_name(self, cleaned):
        """يمنع تكرار الاسم الرباعي مع اسم الأم."""
        keys = ("given_name", "father_name", "grandfather_name", "family_name", "mother_name")
        if any(cleaned.get(key) is None for key in keys[:4]):
            return
        others = Student.objects.filter(**{key: cleaned.get(key) or "" for key in keys})
        if self.instance.pk:
            others = others.exclude(pk=self.instance.pk)
        if others.exists():
            raise forms.ValidationError("هذا الاسم الرباعي مع اسم الأم مسجّل مسبقًا.")

    def _reject_duplicate_seat(self, seat):
        """رقم الجلوس المكتوب خاص بطالب واحد."""
        if not seat:
            return
        others = Student.objects.filter(seat_number=seat)
        if self.instance.pk:
            others = others.exclude(pk=self.instance.pk)
        if others.exists():
            self.add_error("seat_number", "رقم الجلوس مستخدم لطالب آخر.")

    def save(self, commit=True):
        student = super().save(commit=False)
        student.amount_paid = self.cleaned_data.get("amount_paid") or Decimal("0")
        student.remaining_amount = self.cleaned_data["remaining_amount"]
        if commit:
            student.save()
        return student

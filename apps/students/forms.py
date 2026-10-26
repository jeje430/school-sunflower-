"""نموذج إدخال الطالب. الحقول الإلزامية تُرفض فارغة، ورقم الجلوس والصورة اختياريان."""

from types import SimpleNamespace

from django import forms
from django.core.files.uploadedfile import UploadedFile

from apps.accounts.models import User
from apps.academics.models import SchoolClass

from .models import Student
from .normalize import identity_key, normalize_arabic
from .phones import contact_choice, normalize_phone


class StudentForm(forms.ModelForm):
    use_seat_number = forms.BooleanField(
        label="تفعيل رقم الجلوس",
        required=False,
        help_text="اختياري. إذا كُتب لا يتكرر لطالب آخر.",
    )
    whatsapp_number = forms.CharField(
        label="واتساب العائلة",
        required=False,
        help_text="اختياري. إن تُرك فارغًا يُستخدم هاتف الأب ثم هاتف الأم.",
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
            "school_class",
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
        ]
        widgets = {
            "birth_date": forms.DateInput(attrs={"type": "date"}),
            "address": forms.TextInput(),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["school_class"].queryset = SchoolClass.objects.filter(is_active=True)
        self.fields["school_class"].required = True
        if self.instance.pk and self.instance.school_class_id is None and self.instance.grade:
            match = SchoolClass.objects.filter(legacy_code=self.instance.grade).first()
            if match is not None:
                self.initial.setdefault("school_class", match.pk)
        self.fields["advisor"].queryset = User.objects.with_role(User.Role.TEACHER).filter(
            is_active=True
        ).order_by("first_name", "username")
        self.fields["advisor"].required = False
        self.fields["seat_number"].required = False
        self.fields["national_id"].required = False
        self.phone_warning = ""
        self.contact_note = ""
        if self.instance.pk and self.instance.family_id:
            self.fields["whatsapp_number"].initial = self.instance.family.whatsapp_number
        self._refresh_contact_note()
        self.fields["photo"].required = False
        self.fields["birth_date"].widget.format = "%Y-%m-%d"
        self.fields["birth_date"].input_formats = ["%Y-%m-%d"]
        if self.instance.pk and self.instance.seat_number:
            self.fields["use_seat_number"].initial = True
        for name, field in self.fields.items():
            field.widget.attrs.setdefault("class", "form-control")

    def clean_photo(self):
        uploaded = self.cleaned_data.get("photo")
        if not isinstance(uploaded, UploadedFile):
            return uploaded
        name = (uploaded.name or "").lower()
        raw = uploaded.read()
        uploaded.seek(0)
        if name.endswith(".svg") or b"<svg" in raw[:500].lower():
            raise forms.ValidationError("صيغة SVG غير مقبولة.")
        if not (raw.startswith(b"\x89PNG\r\n\x1a\n") or raw.startswith(b"\xff\xd8\xff")):
            raise forms.ValidationError("يُقبل PNG و JPG فقط.")
        if len(raw) > 2 * 1024 * 1024:
            raise forms.ValidationError("حجم الصورة يتجاوز 2 ميغابايت.")
        return uploaded

    def clean(self):
        cleaned = super().clean()
        if not cleaned.get("use_seat_number"):
            cleaned["seat_number"] = ""
        cleaned["national_id"] = (cleaned.get("national_id") or "").strip()
        self._reject_duplicate_name(cleaned)
        self._reject_duplicate_seat(cleaned.get("seat_number") or "")
        self._reject_duplicate_national_id(cleaned.get("national_id") or "")
        self._note_phone_and_given(cleaned)
        self._refresh_contact_note()
        return cleaned

    def _reject_duplicate_name(self, cleaned):
        """يمنع تكرار الاسم الرباعي مع اسم الأم بعد توحيد الكتابة."""
        keys = ("given_name", "father_name", "grandfather_name", "family_name")
        if any(cleaned.get(key) is None for key in keys):
            return
        key = identity_key(
            cleaned.get("given_name"),
            cleaned.get("father_name"),
            cleaned.get("grandfather_name"),
            cleaned.get("family_name"),
            cleaned.get("mother_name") or "",
        )
        others = Student.objects.filter(name_key=key)
        if self.instance.pk:
            others = others.exclude(pk=self.instance.pk)
        existing = others.first()
        if existing is not None:
            raise forms.ValidationError(
                "هذا الاسم الرباعي مع اسم الأم مسجّل مسبقًا، حتى لو اختلف التشكيل أو المسافات."
            )

    def _reject_duplicate_national_id(self, national_id):
        if not national_id:
            return
        others = Student.objects.filter(national_id=national_id)
        if self.instance.pk:
            others = others.exclude(pk=self.instance.pk)
        if others.exists():
            self.add_error("national_id", "الرقم الوطني مستخدم لطالب آخر.")

    def _note_phone_and_given(self, cleaned):
        """تنبيه بلا منع إذا تطابق هاتف الأب مع اسم الابن."""
        phone = (cleaned.get("father_phone") or "").strip()
        given = normalize_arabic(cleaned.get("given_name") or "")
        if not phone or not given:
            return
        others = Student.objects.filter(father_phone=phone)
        if self.instance.pk:
            others = others.exclude(pk=self.instance.pk)
        for student in others:
            if normalize_arabic(student.given_name) == given:
                self.phone_warning = (
                    f"تنبيه: يوجد طالب ({student.full_name}) بنفس اسم الابن ورقم هاتف الأب. الحفظ غير ممنوع."
                )
                return

    def _reject_duplicate_seat(self, seat):
        """رقم الجلوس المكتوب خاص بطالب واحد."""
        if not seat:
            return
        others = Student.objects.filter(seat_number=seat)
        if self.instance.pk:
            others = others.exclude(pk=self.instance.pk)
        if others.exists():
            self.add_error("seat_number", "رقم الجلوس مستخدم لطالب آخر.")

    def _refresh_contact_note(self):
        self.contact_note = ""
        if not self.instance.pk or not self.instance.family_id:
            return
        family = self.instance.family
        raw = self.data.get("whatsapp_number") if self.is_bound else family.whatsapp_number
        number, _valid = normalize_phone(raw)
        preview = SimpleNamespace(
            whatsapp_number=number,
            father_phone=family.father_phone,
            mother_phone=family.mother_phone,
        )
        choice = contact_choice(preview)
        if choice["valid"]:
            self.contact_note = f"سيُستخدم {choice['label']}: {choice['number']}"
        elif choice["number"]:
            self.contact_note = f"الرقم الذي سيُستخدم ({choice['label']}) لا يبدو صالحًا: {choice['number']}"
        else:
            self.contact_note = "لا يوجد رقم لإرسال واتساب."

    def save(self, commit=True):
        student = super().save(commit=False)
        school_class = self.cleaned_data.get("school_class")
        if school_class is not None and school_class.legacy_code:
            student.grade = school_class.legacy_code
        elif school_class is not None and not student.grade:
            student.grade = f"c{school_class.pk}"
        if student.family_id:
            number, valid = normalize_phone(self.cleaned_data.get("whatsapp_number"))
            family = student.family
            family.whatsapp_number = number
            if number and not valid:
                note = "رقم واتساب لا يبدو صالحًا، وحُفظ بعد توحيد كتابته."
                self.phone_warning = f"{self.phone_warning} {note}".strip()
            if commit:
                family.save(update_fields=["whatsapp_number"])
        if commit:
            student.save()
        return student

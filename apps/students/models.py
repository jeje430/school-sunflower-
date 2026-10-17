"""سجل الطالب. الحقول الإلزامية هي بيانات المدرسة المتفق عليها، بلا صفوف تجريبية."""

from decimal import Decimal

from django.conf import settings
from django.db import models


class Student(models.Model):
    """طالب واحد. الرقم يُولَّد عند الحفظ، والمتبقي يُحسب من الرسوم والمدفوع."""

    class Grade(models.TextChoices):
        NURSERY = "nursery", "حضانة"
        PRE_KG = "pre_kg", "pre-KG"
        KG1 = "kg1", "KG1"
        KG2 = "kg2", "KG2"
        G1 = "g1", "فصل أول"
        G2 = "g2", "فصل ثاني"
        G3 = "g3", "فصل ثالث"
        G4 = "g4", "فصل رابع"
        G5 = "g5", "فصل خامس"
        G6 = "g6", "فصل سادس"
        G7 = "g7", "فصل سابع"
        G8 = "g8", "فصل ثامن"
        G9 = "g9", "فصل تاسع"
        S1 = "s1", "أولى ثانوي"
        S2 = "s2", "ثانية ثانوي"
        S3 = "s3", "ثالثة ثانوي"

    class Gender(models.TextChoices):
        MALE = "male", "ذكر"
        FEMALE = "female", "أنثى"

    class Status(models.TextChoices):
        ACTIVE = "active", "نشط"
        ARCHIVED = "archived", "مؤرشف"

    # رقم يظهر في الجدول، مثل 2026001، ويُنشأ من سنة التسجيل.
    number = models.CharField("الرقم", max_length=20, unique=True, editable=False)
    given_name = models.CharField("اسم الطالب", max_length=80)
    father_name = models.CharField("اسم الوالد", max_length=80)
    grandfather_name = models.CharField("اسم الجد", max_length=80)
    family_name = models.CharField("اللقب", max_length=80)
    mother_name = models.CharField("اسم الأم", max_length=80, blank=True)
    father_phone = models.CharField("هاتف الأب", max_length=30)
    mother_phone = models.CharField("هاتف الأم", max_length=30, blank=True)
    second_phone = models.CharField("هاتف ثانٍ", max_length=30)
    grade = models.CharField("الفصل", max_length=20, choices=Grade.choices)
    registration_year = models.PositiveIntegerField("سنة التسجيل")
    nationality = models.CharField("الجنسية", max_length=80)
    national_id = models.CharField("الرقم الوطني / الهوية", max_length=40, unique=True)
    address = models.CharField("عنوان السكن", max_length=255)
    gender = models.CharField("الجنس", max_length=10, choices=Gender.choices)
    birth_date = models.DateField("تاريخ الميلاد")
    # رقم الجلوس اختياري. إذا كُتب لا يتكرر لطالب آخر.
    seat_number = models.CharField("رقم الجلوس", max_length=20, blank=True)
    status = models.CharField(
        "حالة الطالب",
        max_length=20,
        choices=Status.choices,
        default=Status.ACTIVE,
    )
    photo = models.ImageField("صورة الطالب", upload_to="students/photos/", blank=True)
    # المرشد معلم مسجّل. يبقى فارغًا إذا لم يُعيَّن أحد.
    advisor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="المرشد",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="advised_students",
    )
    annual_fee = models.DecimalField("الرسوم السنوية", max_digits=10, decimal_places=3)
    amount_paid = models.DecimalField("المدفوع", max_digits=10, decimal_places=3, default=Decimal("0"))
    remaining_amount = models.DecimalField("المتبقي", max_digits=10, decimal_places=3, default=Decimal("0"))
    # إذا عدّل الموظف المتبقي بيده نثبّت رقمه ولا نعيد الحساب فوقه.
    remaining_is_manual = models.BooleanField("المتبقي معدّل يدويًا", default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "طالب"
        verbose_name_plural = "الطلاب"
        ordering = ("-registration_year", "family_name", "given_name")
        indexes = [
            models.Index(fields=["grade"]),
            models.Index(fields=["gender"]),
            models.Index(fields=["status"]),
        ]
        constraints = [
            # نفس الاسم الرباعي مع اسم الأم لا يُسجَّل مرتين.
            models.UniqueConstraint(
                fields=(
                    "given_name",
                    "father_name",
                    "grandfather_name",
                    "family_name",
                    "mother_name",
                ),
                name="student_unique_full_name",
            ),
            # رقم الجلوس الفارغ مسموح لأكثر من طالب، والمكتوب لا يتكرر.
            models.UniqueConstraint(
                fields=("seat_number",),
                condition=~models.Q(seat_number=""),
                name="student_unique_seat",
            ),
        ]

    def __str__(self):
        return self.full_name

    @property
    def full_name(self):
        return " ".join(
            part for part in (self.given_name, self.father_name, self.grandfather_name, self.family_name) if part
        )

    @property
    def fee_state(self):
        """مسدّد إذا لم يبقَ شيء، جزئي إذا دُفع بعضه، وغير مسدّد إذا لم يُدفع."""
        remaining = self.remaining_amount or Decimal("0")
        paid = self.amount_paid or Decimal("0")
        if remaining <= 0:
            return "settled"
        if paid > 0:
            return "partial"
        return "unpaid"

    def apply_payment(self, amount):
        """يزيد المدفوع. المتبقي اليدوي يُنقص، وغير اليدوي يُعاد حسابه عند الحفظ."""
        self.amount_paid = (self.amount_paid or Decimal("0")) + amount
        if self.remaining_is_manual:
            self.remaining_amount = (self.remaining_amount or Decimal("0")) - amount
        self.save()

    @property
    def calculated_remaining(self):
        """المتبقي الحسابي: الرسوم السنوية ناقص المدفوع."""
        return (self.annual_fee or Decimal("0")) - (self.amount_paid or Decimal("0"))

    def save(self, *args, **kwargs):
        if not self.remaining_is_manual:
            self.remaining_amount = self.calculated_remaining
        if not self.number:
            self.number = self._next_number()
        super().save(*args, **kwargs)

    def _next_number(self):
        """يبني الرقم من سنة التسجيل وآخر تسلسل لنفس السنة."""
        prefix = str(self.registration_year)
        last = (
            Student.objects.filter(number__startswith=prefix)
            .order_by("-number")
            .values_list("number", flat=True)
            .first()
        )
        sequence = 1
        if last and last.startswith(prefix) and last[len(prefix):].isdigit():
            sequence = int(last[len(prefix):]) + 1
        return f"{prefix}{sequence:03d}"

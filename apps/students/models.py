"""سجل الطالب. الحقول الإلزامية هي بيانات المدرسة المتفق عليها، بلا صفوف تجريبية."""

from decimal import Decimal

from django.conf import settings
from django.db import models

from apps.core.storage import private_storage


class Family(models.Model):
    """بيانات العائلة تُكتب مرة واحدة ويشترك فيها الإخوة."""

    father_name = models.CharField("اسم الأب", max_length=60)
    grandfather_name = models.CharField("اسم الجد", max_length=60)
    family_name = models.CharField("اللقب", max_length=60)
    mother_name = models.CharField("اسم الأم", max_length=80, blank=True)
    father_phone = models.CharField("هاتف الأب", max_length=30)
    mother_phone = models.CharField("هاتف الأم", max_length=30, blank=True)
    whatsapp_number = models.CharField("واتساب العائلة", max_length=20, blank=True, default="")
    address = models.CharField("العنوان", max_length=200)
    parent_email = models.EmailField("بريد ولي الأمر", blank=True)

    class Meta:
        db_table = "families"
        verbose_name = "عائلة"
        verbose_name_plural = "العائلات"

    def __str__(self):
        return f"{self.father_name} {self.family_name}"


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
        GRADUATED = "graduated", "متخرج"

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
    # فارغ مسموح لأكثر من طالب. إذا كُتب لا يتكرر.
    national_id = models.CharField("الرقم الوطني / الهوية", max_length=40, blank=True, default="")
    name_key = models.CharField("مفتاح الاسم الموحّد", max_length=500, editable=False, default="")
    address = models.CharField("عنوان السكن", max_length=255)
    gender = models.CharField("الجنس", max_length=10, choices=Gender.choices)
    birth_date = models.DateField("تاريخ الميلاد")
    # رقم الجلوس اختياري. إذا كُتب لا يتكرر لطالب آخر.
    family = models.ForeignKey(
        Family,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="children",
        verbose_name="العائلة",
    )
    school_class = models.ForeignKey(
        "academics.SchoolClass",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="students",
        verbose_name="الصف",
    )
    section = models.ForeignKey(
        "academics.ClassSection",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="students",
        verbose_name="الشعبة",
    )
    seat_number = models.CharField("رقم الجلوس", max_length=20, blank=True)
    has_health_note = models.BooleanField("ملاحظة صحية", default=False)
    health_details = models.TextField("تفاصيل الملاحظة الصحية", blank=True)
    is_settled = models.BooleanField("مخلّص", default=False)
    fee_due_date = models.DateField("تاريخ الاستحقاق", null=True, blank=True)
    status = models.CharField(
        "حالة الطالب",
        max_length=20,
        choices=Status.choices,
        default=Status.ACTIVE,
    )
    photo = models.ImageField(
        "صورة الطالب",
        upload_to="students/photos/",
        storage=private_storage,
        blank=True,
    )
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
            models.Index(fields=["created_at"], name="student_created_idx"),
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
            models.UniqueConstraint(fields=("name_key",), name="student_unique_name_key"),
            models.UniqueConstraint(
                fields=("national_id",),
                condition=~models.Q(national_id=""),
                name="student_unique_national_id",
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

    @property
    def calculated_remaining(self):
        """المتبقي الحسابي: الرسوم السنوية ناقص المدفوع."""
        return (self.annual_fee or Decimal("0")) - (self.amount_paid or Decimal("0"))

    def save(self, *args, **kwargs):
        from .normalize import identity_key

        self.national_id = (self.national_id or "").strip()
        self.name_key = identity_key(
            self.given_name,
            self.father_name,
            self.grandfather_name,
            self.family_name,
            self.mother_name,
        )
        if not self.remaining_is_manual:
            self.remaining_amount = self.calculated_remaining
        if not self.number:
            self.number = self._next_number()
        update_fields = kwargs.get("update_fields")
        if update_fields is not None:
            kwargs["update_fields"] = list(set(update_fields) | {"name_key"})
        skip_enrollment = getattr(self, "_skip_enrollment_sync", False)
        self._skip_enrollment_sync = False
        from django.db import transaction

        with transaction.atomic():
            super().save(*args, **kwargs)
            if not skip_enrollment:
                from .enrollment import sync_enrollment_from_student

                sync_enrollment_from_student(self)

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


class AttendanceMark(models.Model):
    """علامة حضور ليوم واحد. اليوم بلا علامة لا يُحسب غيابًا."""

    class Status(models.TextChoices):
        PRESENT = "present", "حاضر"
        ABSENT = "absent", "غائب"
        LATE = "late", "متأخر"
        EXCUSED = "excused", "بعذر"

    student = models.ForeignKey(
        Student,
        verbose_name="الطالب",
        on_delete=models.CASCADE,
        related_name="attendance_marks",
    )
    day = models.DateField("اليوم")
    status = models.CharField("الحالة", max_length=20, choices=Status.choices)
    note = models.TextField("ملاحظة الموظف", blank=True)
    reason = models.ForeignKey(
        "academics.ExcuseReason",
        verbose_name="سبب العذر",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="marks",
    )
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="سجّلها",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="attendance_marks",
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "attendance_marks"
        verbose_name = "حضور"
        verbose_name_plural = "سجل الحضور"
        constraints = [
            models.UniqueConstraint(fields=("student", "day"), name="one_mark_per_student_day"),
        ]
        indexes = [
            models.Index(fields=["day"], name="attendance_day_idx"),
        ]
        ordering = ("day", "student")

    def __str__(self):
        return f"{self.student} {self.day} {self.get_status_display()}"


class AbsenceNotice(models.Model):
    """من أبلغ العائلة بغياب هذا اليوم، ومتى."""

    student = models.ForeignKey(
        Student,
        verbose_name="الطالب",
        on_delete=models.CASCADE,
        related_name="absence_notices",
    )
    day = models.DateField("اليوم")
    notified_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="أبلغ",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="absence_notices",
    )
    notified_at = models.DateTimeField("وقت الإبلاغ")

    class Meta:
        db_table = "absence_notices"
        verbose_name = "إبلاغ غياب"
        verbose_name_plural = "إبلاغات الغياب"
        constraints = [
            models.UniqueConstraint(fields=("student", "day"), name="one_notice_per_student_day"),
        ]

    def __str__(self):
        return f"{self.student} {self.day}"


class Enrollment(models.Model):
    """قيد الطالب في سنة. الصف القديم يبقى على قيد تلك السنة."""

    class Status(models.TextChoices):
        ACTIVE = "active", "نشط"
        GRADUATED = "graduated", "متخرج"
        LEFT = "left", "لا يعود"
        REVERTED = "reverted", "تراجع"

    student = models.ForeignKey(Student, verbose_name="الطالب", on_delete=models.CASCADE, related_name="enrollments")
    academic_year = models.ForeignKey(
        "academics.AcademicYear",
        verbose_name="السنة",
        on_delete=models.PROTECT,
        related_name="enrollments",
    )
    school_class = models.ForeignKey(
        "academics.SchoolClass",
        verbose_name="الصف",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="enrollments",
    )
    section = models.ForeignKey(
        "academics.ClassSection",
        verbose_name="الشعبة",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="enrollments",
    )
    status = models.CharField("الحالة", max_length=20, choices=Status.choices, default=Status.ACTIVE)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "enrollments"
        verbose_name = "قيد"
        verbose_name_plural = "القيود"
        ordering = ("academic_year", "id")
        constraints = [
            models.UniqueConstraint(
                fields=("student", "academic_year"),
                condition=~models.Q(status="reverted"),
                name="one_open_enrollment_per_year",
            ),
        ]

    def __str__(self):
        return f"{self.student} {self.academic_year}"


class YearRollover(models.Model):
    """مسودة إغلاق سنة. لا تصبح السنة الجديدة حالية إلا بعد التأكيد."""

    class Status(models.TextChoices):
        DRAFT = "draft", "مسودة"
        CONFIRMED = "confirmed", "مؤكد"
        UNDONE = "undone", "تراجع"

    source_year = models.ForeignKey(
        "academics.AcademicYear",
        verbose_name="السنة المغلقة",
        on_delete=models.PROTECT,
        related_name="rollovers_from",
    )
    target_year = models.ForeignKey(
        "academics.AcademicYear",
        verbose_name="السنة الجديدة",
        on_delete=models.PROTECT,
        related_name="rollovers_to",
    )
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.DRAFT)
    fees_copied = models.BooleanField(default=False)
    holidays_copied = models.BooleanField(default=False)
    copied_plan = models.ForeignKey(
        "finance.InstallmentPlan",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="rollovers",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        on_delete=models.PROTECT,
        related_name="rollovers",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    confirmed_at = models.DateTimeField(null=True, blank=True)
    undone_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "year_rollovers"
        ordering = ("-id",)

    def __str__(self):
        return f"{self.source_year} → {self.target_year}"


class PromotionDecision(models.Model):
    """قرار ترفيع قبل التأكيد. يمكن تعديله حتى إغلاق السنة."""

    class Decision(models.TextChoices):
        PROMOTE = "promote", "ترفيع"
        REPEAT = "repeat", "إعادة"
        GRADUATE = "graduate", "تخريج"
        NOT_RETURNING = "not_returning", "لا يعود"

    rollover = models.ForeignKey(YearRollover, on_delete=models.PROTECT, related_name="decisions")
    student = models.ForeignKey(Student, on_delete=models.CASCADE, related_name="promotion_decisions")
    decision = models.CharField(max_length=20, choices=Decision.choices, blank=True)
    target_class = models.ForeignKey(
        "academics.SchoolClass",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="promotion_targets",
    )
    target_section = models.ForeignKey(
        "academics.ClassSection",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="promotion_targets",
    )
    override_reason = models.CharField("سبب التجاوز", max_length=300, blank=True)

    class Meta:
        db_table = "promotion_decisions"
        constraints = [
            models.UniqueConstraint(fields=("rollover", "student"), name="one_decision_per_rollover_student"),
        ]

"""صحيفة الطالب الشهرية، وتعريف السنة والصفوف والشعب. المواد يكتبها المدير."""

from django.db import models


class MonthlyReport(models.Model):
    """صحيفة واحدة لطالب في شهر معيّن. المسودة لا تُحسب منشورة."""

    class Status(models.TextChoices):
        DRAFT = "draft", "مسودة"
        PUBLISHED = "published", "منشورة"

    student = models.ForeignKey(
        "students.Student",
        verbose_name="الطالب",
        on_delete=models.CASCADE,
        related_name="monthly_reports",
    )
    year = models.PositiveIntegerField("السنة")
    month = models.PositiveSmallIntegerField("الشهر")
    absence_days = models.PositiveSmallIntegerField("أيام الغياب", default=0)
    notes = models.TextField("ملاحظات الإدارة", blank=True)
    status = models.CharField(
        "الحالة",
        max_length=20,
        choices=Status.choices,
        default=Status.DRAFT,
    )
    published_at = models.DateTimeField("تاريخ النشر", null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "صحيفة شهرية"
        verbose_name_plural = "الصحف الشهرية"
        ordering = ("-year", "-month", "student")
        constraints = [
            models.UniqueConstraint(
                fields=("student", "year", "month"),
                name="one_report_per_student_month",
            ),
        ]

    def __str__(self):
        return f"{self.student} {self.month}/{self.year}"


class ReportLine(models.Model):
    """سطر مادة ودرجة داخل الصحيفة. الاسم فارغ يعني أن السطر لم يُستخدم."""

    report = models.ForeignKey(
        MonthlyReport,
        on_delete=models.CASCADE,
        related_name="lines",
    )
    position = models.PositiveSmallIntegerField("الترتيب")
    subject = models.CharField("المادة", max_length=80, blank=True)
    score = models.CharField("الدرجة", max_length=20, blank=True)

    class Meta:
        ordering = ("position",)
        constraints = [
            models.UniqueConstraint(
                fields=("report", "position"),
                name="one_line_per_position",
            ),
        ]


class AcademicYear(models.Model):
    """سنة دراسية يسمّيها المدير، مثل 2026-2027."""

    name = models.CharField("اسم السنة", max_length=40, unique=True)
    start_year = models.PositiveIntegerField("سنة البداية")
    start_date = models.DateField("بداية السنة", null=True, blank=True)
    end_date = models.DateField("نهاية السنة", null=True, blank=True)

    class Meta:
        db_table = "academic_years"
        verbose_name = "سنة دراسية"
        verbose_name_plural = "السنوات الدراسية"
        ordering = ("-start_year", "name")

    def __str__(self):
        return self.name


class ClassStep(models.Model):
    """ترتيب الصفوف للترفيع. الأسماء من جدول الصفوف، والأخير يُعلَّم للتخريج."""

    school_class = models.OneToOneField(
        "SchoolClass",
        verbose_name="الصف",
        on_delete=models.CASCADE,
        related_name="step",
    )
    position = models.PositiveIntegerField("الترتيب")
    is_final = models.BooleanField("صف التخرج", default=False)

    class Meta:
        db_table = "class_steps"
        verbose_name = "ترتيب صف"
        verbose_name_plural = "ترتيب الصفوف"
        ordering = ("position", "id")
        constraints = [
            models.UniqueConstraint(fields=("position",), name="class_step_unique_position"),
        ]

    def __str__(self):
        return self.school_class.name


class GradeFee(models.Model):
    """سعر رسوم صف واحد داخل سنة. الفارغ يعني أن السعر لم يُحدَّد بعد."""

    year = models.ForeignKey(AcademicYear, on_delete=models.CASCADE, related_name="fees")
    grade = models.CharField("الصف", max_length=20)
    amount = models.DecimalField("سعر الرسوم", max_digits=10, decimal_places=3, null=True, blank=True)

    class Meta:
        verbose_name = "سعر صف"
        verbose_name_plural = "أسعار الصفوف"
        constraints = [
            models.UniqueConstraint(fields=("year", "grade"), name="one_fee_per_grade_year"),
        ]

    def __str__(self):
        return f"{self.year} {self.grade}"


class SchoolClass(models.Model):
    """صف يعرّفه المدير من الإعدادات. الاسم مخزّن في الجدول وليس في الكود."""

    name = models.CharField("اسم الصف", max_length=80)
    sort_order = models.PositiveIntegerField("الترتيب", default=0)
    is_active = models.BooleanField("ظاهر", default=True)
    legacy_code = models.CharField("الرمز القديم", max_length=20, blank=True, null=True, unique=True)

    class Meta:
        db_table = "classes"
        verbose_name = "صف"
        verbose_name_plural = "الصفوف"
        ordering = ("sort_order", "name")

    def __str__(self):
        return self.name


class ClassFee(models.Model):
    """رسوم التعليم لصف في سنة. لا يوجد سعر مكتوب في الكود."""

    school_class = models.ForeignKey(SchoolClass, on_delete=models.CASCADE, related_name="fees")
    academic_year = models.ForeignKey(AcademicYear, on_delete=models.CASCADE, related_name="class_fees")
    tuition_amount = models.DecimalField("رسوم التعليم", max_digits=12, decimal_places=3)

    class Meta:
        db_table = "class_fees"
        verbose_name = "رسوم صف"
        verbose_name_plural = "رسوم الصفوف"
        constraints = [
            models.UniqueConstraint(
                fields=("school_class", "academic_year"),
                name="one_tuition_per_class_year",
            ),
        ]


class SiblingDiscountRule(models.Model):
    """قاعدة خصم الإخوة. المدير يفعّلها أو يوقفها من الإعدادات."""

    class RuleType(models.TextChoices):
        LOWEST = "lowest_class_price", "أقل سعر صف بين الإخوة"
        PERCENTAGE = "percentage", "نسبة من سعر كل طالب"
        FIXED = "fixed_amount", "مبلغ ثابت لكل طالب"

    min_siblings = models.PositiveIntegerField("أقل عدد إخوة", default=2)
    rule_type = models.CharField("نوع القاعدة", max_length=32, choices=RuleType.choices)
    value = models.DecimalField("القيمة", max_digits=12, decimal_places=3, null=True, blank=True)
    is_active = models.BooleanField("مفعّلة", default=True)
    priority = models.IntegerField("الأولوية عند التعادل", default=0)

    class Meta:
        db_table = "sibling_discount_rules"
        verbose_name = "قاعدة خصم إخوة"
        verbose_name_plural = "قواعد خصم الإخوة"
        ordering = ("-min_siblings", "-priority")


class SchoolSetting(models.Model):
    """إعداد واحد قابل للتعديل، مثل الحد الأعلى لعدد الإخوة في النموذج."""

    key = models.CharField("المفتاح", max_length=60, unique=True)
    value = models.CharField("القيمة", max_length=60)

    class Meta:
        db_table = "school_settings"
        verbose_name = "إعداد"
        verbose_name_plural = "الإعدادات"


class SchoolProfile(models.Model):
    """بيانات المدرسة الظاهرة على الإيصال والدخول. صف واحد."""

    class DateFormat(models.TextChoices):
        DMY = "dmy", "يوم/شهر/سنة"
        MDY = "mdy", "شهر/يوم/سنة"

    class Digits(models.TextChoices):
        WESTERN = "western", "أرقام غربية"
        ARABIC = "arabic", "أرقام عربية"

    name_ar = models.CharField("الاسم بالعربية", max_length=120, default="مدرسة دوار الشمس")
    name_en = models.CharField("الاسم بالإنجليزية", max_length=120, default="SUNFLOWER SCHOOL")
    logo = models.CharField("ملف الشعار", max_length=80, blank=True)
    stamp = models.CharField("ملف الختم", max_length=80, blank=True)
    address = models.TextField("العنوان", blank=True)
    phones = models.TextField("الهواتف", blank=True)
    email = models.EmailField("البريد", blank=True)
    website = models.CharField("الموقع", max_length=200, blank=True)
    receipt_footer = models.TextField("ذيل الإيصال", blank=True)
    timezone = models.CharField("المنطقة الزمنية", max_length=64, default="Africa/Tripoli")
    date_format = models.CharField(
        "صيغة التاريخ",
        max_length=8,
        choices=DateFormat.choices,
        default=DateFormat.DMY,
    )
    digits = models.CharField(
        "الأرقام",
        max_length=8,
        choices=Digits.choices,
        default=Digits.WESTERN,
    )

    class Meta:
        db_table = "school_profile"
        verbose_name = "بيانات المدرسة"
        verbose_name_plural = "بيانات المدرسة"


class AuditLog(models.Model):
    """أثر كل تغيير على الأسعار والقواعد وتعديل سعر طالب."""

    actor = models.ForeignKey(
        "accounts.User",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="audit_rows",
    )
    actor_role = models.CharField("دور المنفّذ", max_length=20, blank=True)
    ip_address = models.GenericIPAddressField("عنوان الجهاز", null=True, blank=True)
    action = models.CharField("الإجراء", max_length=40)
    table_name = models.CharField("الجدول", max_length=60)
    row_id = models.CharField("السجل", max_length=40, blank=True)
    old_value = models.JSONField("القيمة السابقة", null=True, blank=True)
    new_value = models.JSONField("القيمة الجديدة", null=True, blank=True)
    payload = models.JSONField("التفاصيل", default=dict)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "audit_log"
        ordering = ("-created_at",)


class StudentFee(models.Model):
    """رسوم طالب في سنة. التعديل اليدوي لا يُمسَح عند إعادة الحساب."""

    student = models.ForeignKey("students.Student", on_delete=models.CASCADE, related_name="fee_rows")
    academic_year = models.ForeignKey(AcademicYear, on_delete=models.PROTECT, related_name="student_fees")
    base_amount = models.DecimalField(max_digits=12, decimal_places=3)
    discount_amount = models.DecimalField(max_digits=12, decimal_places=3, default=0)
    final_amount = models.DecimalField(max_digits=12, decimal_places=3)
    rule = models.ForeignKey(SiblingDiscountRule, null=True, blank=True, on_delete=models.SET_NULL)
    is_manual_override = models.BooleanField(default=False)
    override_reason = models.TextField(blank=True)
    overridden_by = models.ForeignKey(
        "accounts.User",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="fee_overrides",
    )
    overridden_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "student_fees"
        constraints = [
            models.UniqueConstraint(
                fields=("student", "academic_year"),
                name="one_fee_row_per_student_year",
            ),
        ]


class ClassSection(models.Model):
    """شعبة داخل صف. الاسم حر، والسعة اختيارية حتى يبقى التقسيم مرنًا."""

    year = models.ForeignKey(AcademicYear, on_delete=models.CASCADE, related_name="sections")
    grade = models.CharField("الصف", max_length=20, blank=True)
    school_class = models.ForeignKey(
        SchoolClass,
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="sections",
    )
    name = models.CharField("اسم الشعبة", max_length=40)
    capacity = models.PositiveIntegerField("السعة", null=True, blank=True)

    class Meta:
        verbose_name = "شعبة"
        verbose_name_plural = "الشعب"
        ordering = ("grade", "name")
        constraints = [
            models.UniqueConstraint(
                fields=("year", "school_class", "name"),
                name="unique_section_per_class",
            ),
        ]

    def __str__(self):
        return self.name


class Holiday(models.Model):
    """عطلة بتاريخ بداية ونهاية. أيامها لا يُسجَّل فيها حضور."""

    name = models.CharField("الاسم", max_length=80)
    start_date = models.DateField("من")
    end_date = models.DateField("إلى")

    class Meta:
        db_table = "school_holidays"
        verbose_name = "عطلة"
        verbose_name_plural = "العطل"
        ordering = ("-start_date",)

    def __str__(self):
        return self.name


class ExcuseReason(models.Model):
    """سبب غياب بعذر يضيفه المدير، مثل مرض أو ظرف عائلي."""

    name = models.CharField("السبب", max_length=80, unique=True)

    class Meta:
        db_table = "excuse_reasons"
        verbose_name = "سبب العذر"
        verbose_name_plural = "أسباب الأعذار"
        ordering = ("name",)

    def __str__(self):
        return self.name


class AttendanceTemplate(models.Model):
    """نص رسالة غياب اليوم. يُرسل عبر واتساب فقط."""

    body = models.TextField("النص")

    class Meta:
        db_table = "attendance_templates"
        verbose_name = "قالب الغياب"
        verbose_name_plural = "قوالب الغياب"

    def __str__(self):
        return "قالب الغياب"

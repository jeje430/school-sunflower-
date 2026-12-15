"""صحيفة الطالب الشهرية، وتعريف السنة والصفوف والشعب. المواد يكتبها المدير."""

from django.conf import settings
from django.db import models
from django.db.models import Q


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
    value = models.CharField("القيمة", max_length=20000)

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


class Program(models.Model):
    """منهج يعرّفه المدير، مثل الوزارة أو الدولي."""

    class Direction(models.TextChoices):
        RTL = "rtl", "من اليمين"
        LTR = "ltr", "من اليسار"

    title = models.CharField("الاسم", max_length=120)
    direction = models.CharField("اتجاه النص", max_length=3, choices=Direction.choices, default=Direction.RTL)
    show_total = models.BooleanField("إظهار المجموع", default=False)
    position = models.PositiveIntegerField("الترتيب", default=0)

    class Meta:
        db_table = "programs"
        ordering = ("position", "id")

    def __str__(self):
        return self.title


class Subject(models.Model):
    """مادة بأي لغة. النوع رقمي أو تقدير وصفي."""

    class GradingType(models.TextChoices):
        NUMERIC = "numeric", "رقمية"
        RATING = "rating", "تقدير وصفي"

    name = models.CharField("الاسم", max_length=160)
    is_active = models.BooleanField("مفعّلة", default=True)
    grading_type = models.CharField("نوع التقدير", max_length=20, choices=GradingType.choices)

    class Meta:
        db_table = "subjects"
        ordering = ("name", "id")

    def __str__(self):
        return self.name


class RatingScale(models.Model):
    """سلم تقدير يسمّيه المدير."""

    name = models.CharField("الاسم", max_length=120)

    class Meta:
        db_table = "rating_scales"
        ordering = ("name", "id")

    def __str__(self):
        return self.name


class RatingLabel(models.Model):
    """تسمية داخل السلم، وقيمتها الرقمية اختيارية."""

    scale = models.ForeignKey(RatingScale, on_delete=models.CASCADE, related_name="labels")
    text = models.CharField("التسمية", max_length=80)
    position = models.PositiveIntegerField("الترتيب", default=0)
    value = models.DecimalField("القيمة", max_digits=8, decimal_places=3, null=True, blank=True)

    class Meta:
        db_table = "rating_labels"
        ordering = ("position", "id")
        constraints = [
            models.UniqueConstraint(fields=("scale", "position"), name="one_label_position_per_scale"),
        ]


class ClassProgram(models.Model):
    """البرامج التي يتبعها الصف في سنة. قد يتبع أكثر من برنامج."""

    academic_year = models.ForeignKey(AcademicYear, on_delete=models.PROTECT, related_name="class_programs")
    school_class = models.ForeignKey(SchoolClass, on_delete=models.PROTECT, related_name="class_programs")
    program = models.ForeignKey(Program, on_delete=models.PROTECT, related_name="class_links")

    class Meta:
        db_table = "class_programs"
        constraints = [
            models.UniqueConstraint(
                fields=("academic_year", "school_class", "program"),
                name="one_program_per_class_year",
            ),
        ]


class ClassSubject(models.Model):
    """مادة الصف في برنامج وسنة. الدرجة النهائية حد المادة الرقمية."""

    academic_year = models.ForeignKey(AcademicYear, on_delete=models.PROTECT, related_name="class_subjects")
    school_class = models.ForeignKey(SchoolClass, on_delete=models.PROTECT, related_name="class_subjects")
    program = models.ForeignKey(Program, on_delete=models.PROTECT, related_name="class_subjects")
    subject = models.ForeignKey(Subject, on_delete=models.PROTECT, related_name="class_subjects")
    final_grade = models.DecimalField("الدرجة النهائية", max_digits=8, decimal_places=3, null=True, blank=True)
    position = models.PositiveIntegerField("الترتيب", default=0)
    rating_scale = models.ForeignKey(
        RatingScale,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="class_subjects",
    )

    class Meta:
        db_table = "class_subjects"
        ordering = ("position", "id")
        constraints = [
            models.UniqueConstraint(
                fields=("academic_year", "school_class", "program", "subject"),
                name="one_subject_per_class_program_year",
            ),
        ]


class EvaluationItem(models.Model):
    """بند تقويم شهري. أيام الغياب بند ثابت مفتاحه absence وعنوانه قابل للتعديل."""

    academic_year = models.ForeignKey(AcademicYear, on_delete=models.PROTECT, related_name="evaluation_items")
    school_class = models.ForeignKey(SchoolClass, on_delete=models.PROTECT, related_name="evaluation_items")
    name = models.CharField("الاسم", max_length=120)
    rating_scale = models.ForeignKey(
        RatingScale,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="evaluation_items",
    )
    position = models.PositiveIntegerField("الترتيب", default=0)
    source = models.CharField("المصدر", max_length=20, blank=True)
    show_on_report = models.BooleanField("يظهر في الصحيفة", default=True)

    class Meta:
        db_table = "evaluation_items"
        ordering = ("position", "id")
        constraints = [
            models.UniqueConstraint(
                fields=("academic_year", "school_class", "source"),
                condition=Q(source="absence"),
                name="one_absence_item_per_class_year",
            ),
        ]


class GradingTerm(models.Model):
    """فصل دراسي داخل سنة. العدد من إعداد المدير."""

    academic_year = models.ForeignKey(AcademicYear, on_delete=models.PROTECT, related_name="grading_terms")
    name = models.CharField("الاسم", max_length=80)
    position = models.PositiveIntegerField("الترتيب", default=0)

    class Meta:
        db_table = "grading_terms"
        ordering = ("position", "id")
        constraints = [
            models.UniqueConstraint(fields=("academic_year", "name"), name="one_term_name_per_year"),
        ]

    def __str__(self):
        return self.name


class GradingMonth(models.Model):
    """شهر تقدير تابع لفصل واحد. المغلق لا يُعدَّل قبل إعادة فتحه."""

    class Status(models.TextChoices):
        OPEN = "open", "مفتوح"
        CLOSED = "closed", "مغلق"

    academic_year = models.ForeignKey(AcademicYear, on_delete=models.PROTECT, related_name="grading_months")
    term = models.ForeignKey(GradingTerm, on_delete=models.PROTECT, related_name="months")
    name = models.CharField("الاسم", max_length=80)
    start_date = models.DateField("من")
    end_date = models.DateField("إلى")
    status = models.CharField("الحالة", max_length=10, choices=Status.choices, default=Status.OPEN)

    class Meta:
        db_table = "grading_months"
        ordering = ("start_date", "id")
        constraints = [
            models.UniqueConstraint(fields=("academic_year", "name"), name="one_month_name_per_year"),
        ]

    def __str__(self):
        return self.name


class Mark(models.Model):
    """درجة طالب في مادة وشهر. لا شاشة إدخال في هذه المهمة.

    entered درجة مُدخلة وتدخل في المجموع لاحقًا.
    absent غائب.
    exempt معفى ولا يُحسب في المجموع.
    الصحف المنشورة لا تُعاد كتابتها من هذا الجدول.
    """

    class State(models.TextChoices):
        ENTERED = "entered", "مُدخلة"
        ABSENT = "absent", "غائب"
        EXEMPT = "exempt", "معفى"

    student = models.ForeignKey("students.Student", on_delete=models.PROTECT, related_name="marks")
    class_subject = models.ForeignKey(ClassSubject, on_delete=models.PROTECT, related_name="marks")
    month = models.ForeignKey(GradingMonth, on_delete=models.PROTECT, related_name="marks")
    state = models.CharField("الحالة", max_length=20, choices=State.choices)
    value = models.DecimalField("الدرجة", max_digits=8, decimal_places=3, null=True, blank=True)
    note = models.TextField("ملاحظة", blank=True, default="")
    rating_label = models.ForeignKey(
        "RatingLabel",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="marks",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "marks"
        constraints = [
            models.UniqueConstraint(
                fields=("student", "class_subject", "month"),
                name="one_mark_per_student_subject_month",
            ),
        ]


class TeacherAssignment(models.Model):
    """توزيع معلم على شعبة ومادة وبرنامج. المسودة لا تصبح سارية قبل التأكيد."""

    class Status(models.TextChoices):
        DRAFT = "draft", "مسودة"
        ACTIVE = "active", "سارية"

    academic_year = models.ForeignKey(AcademicYear, on_delete=models.PROTECT, related_name="teacher_assignments")
    school_class = models.ForeignKey(SchoolClass, on_delete=models.PROTECT, related_name="teacher_assignments")
    section = models.ForeignKey(ClassSection, on_delete=models.PROTECT, related_name="teacher_assignments")
    subject = models.ForeignKey(Subject, on_delete=models.PROTECT, related_name="teacher_assignments")
    program = models.ForeignKey(Program, on_delete=models.PROTECT, related_name="teacher_assignments")
    teacher = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="teaching_assignments",
    )
    weekly_classes = models.PositiveIntegerField("الحصص الأسبوعية", default=4)
    class_rate = models.DecimalField("سعر الحصة", max_digits=10, decimal_places=2, default=0)
    status = models.CharField("الحالة", max_length=20, choices=Status.choices, default=Status.ACTIVE)

    class Meta:
        db_table = "teacher_assignments"
        constraints = [
            models.UniqueConstraint(
                fields=("academic_year", "section", "subject", "program", "teacher", "status"),
                name="one_assignment_state_per_teacher",
            ),
        ]


class AssignmentCopyFlag(models.Model):
    """سطر لم يُنسخ من السنة السابقة لأن المعلم متوقف أو المادة أو الشعبة غير موجودة."""

    class Reason(models.TextChoices):
        DISABLED = "disabled", "المعلم متوقف"
        MISSING_SUBJECT = "missing_subject", "المادة ليست في الهيكل الجديد"
        MISSING_SECTION = "missing_section", "الشعبة ليست في السنة الجديدة"

    target_year = models.ForeignKey(AcademicYear, on_delete=models.CASCADE, related_name="assignment_flags")
    school_class = models.ForeignKey(SchoolClass, on_delete=models.PROTECT, related_name="assignment_flags")
    section_name = models.CharField("الشعبة", max_length=40)
    subject_name = models.CharField("المادة", max_length=160)
    program_title = models.CharField("البرنامج", max_length=120)
    teacher_name = models.CharField("المعلم", max_length=150)
    reason = models.CharField("السبب", max_length=30, choices=Reason.choices)

    class Meta:
        db_table = "assignment_copy_flags"


class HomeroomTeacher(models.Model):
    """معلم الفصل الذي سيُدخل بنود التقويم. فارغ يعني المدير أو منسق الامتحانات."""

    academic_year = models.ForeignKey(AcademicYear, on_delete=models.PROTECT, related_name="homeroom_teachers")
    section = models.OneToOneField(ClassSection, on_delete=models.PROTECT, related_name="homeroom")
    teacher = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="homeroom_sections",
    )

    class Meta:
        db_table = "homeroom_teachers"


class MarkWorkflow(models.Model):
    """مسودة ثم تسليم ثم إرجاع بملاحظة ثم اعتماد. النسخة تمنع الكتابة فوق حفظ آخر."""

    class Status(models.TextChoices):
        DRAFT = "draft", "مسودة"
        SUBMITTED = "submitted", "مُسلَّمة"
        RETURNED = "returned", "مُرجَعة"
        APPROVED = "approved", "معتمدة"

    status = models.CharField("الحالة", max_length=20, choices=Status.choices, default=Status.DRAFT)
    version = models.PositiveIntegerField("النسخة", default=0)
    return_note = models.TextField("ملاحظة الإرجاع", blank=True)
    missing_reason = models.TextField("سبب النقص", blank=True)

    class Meta:
        abstract = True


class MarkSet(MarkWorkflow):
    """درجات شعبة واحدة في مادة وشهر."""

    section = models.ForeignKey(ClassSection, on_delete=models.PROTECT, related_name="mark_sets")
    class_subject = models.ForeignKey(ClassSubject, on_delete=models.PROTECT, related_name="mark_sets")
    month = models.ForeignKey(GradingMonth, on_delete=models.PROTECT, related_name="mark_sets")

    class Meta:
        db_table = "mark_sets"
        constraints = [
            models.UniqueConstraint(fields=("section", "class_subject", "month"), name="one_mark_set"),
        ]


class EvaluationSet(MarkWorkflow):
    """بنود تقويم شعبة في شهر. الغياب يُعرض ولا يُكتب."""

    section = models.ForeignKey(ClassSection, on_delete=models.PROTECT, related_name="evaluation_sets")
    month = models.ForeignKey(GradingMonth, on_delete=models.PROTECT, related_name="evaluation_sets")

    class Meta:
        db_table = "evaluation_sets"
        constraints = [
            models.UniqueConstraint(fields=("section", "month"), name="one_evaluation_set"),
        ]


class EvaluationMark(models.Model):
    """تقدير بند لطالب في شهر. ليس درجة مادة ولا يدخل المجموع."""

    student = models.ForeignKey("students.Student", on_delete=models.PROTECT, related_name="evaluation_marks")
    item = models.ForeignKey(EvaluationItem, on_delete=models.PROTECT, related_name="marks")
    month = models.ForeignKey(GradingMonth, on_delete=models.PROTECT, related_name="evaluation_marks")
    rating_label = models.ForeignKey(RatingLabel, null=True, blank=True, on_delete=models.PROTECT, related_name="evaluation_marks")
    note = models.TextField("ملاحظة", blank=True, default="")

    class Meta:
        db_table = "evaluation_marks"
        constraints = [
            models.UniqueConstraint(fields=("student", "item", "month"), name="one_evaluation_mark"),
        ]


class MarkReminderTemplate(models.Model):
    """نص رسالة واتساب لتأخير التسليم. صف يعدّله المدير."""

    body = models.TextField("النص")

    class Meta:
        db_table = "mark_reminder_templates"


class IssuedReport(models.Model):
    """علامة أن شهر الشعبة نُشر. فك الاعتماد لا يمسّها."""

    section = models.ForeignKey(ClassSection, on_delete=models.PROTECT, related_name="issued_reports")
    month = models.ForeignKey(GradingMonth, on_delete=models.PROTECT, related_name="issued_reports")
    status = models.CharField("الحالة", max_length=20, default="published")
    issued_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "issued_reports"


class ReportTemplate(models.Model):
    """قالب الصحيفة. العناوين والترتيب بيانات يعدّلها المدير."""

    header_lines = models.TextField("أسطر الترويسة", blank=True)
    title = models.CharField("العنوان", max_length=120)
    subject_heading = models.CharField("عمود المادة", max_length=80)
    final_heading = models.CharField("عمود الدرجة النهائية", max_length=80)
    subject_heading_ltr = models.CharField("عمود المادة من اليسار", max_length=80)
    final_heading_ltr = models.CharField("عمود الدرجة من اليسار", max_length=80)
    evaluation_title = models.CharField("عنوان التقويم", max_length=80)
    show_evaluation = models.BooleanField("إظهار التقويم", default=True)
    show_signoff = models.BooleanField("إظهار التوقيع", default=True)
    signoff_admin = models.CharField("توقيع الإدارة", max_length=80)
    signoff_exams = models.CharField("توقيع الامتحانات", max_length=80)
    signoff_homeroom = models.CharField("توقيع مربي الصف", max_length=80, default="مربي الصف")
    signoff_registrar = models.CharField("توقيع مسجل الطلاب", max_length=80, default="مسجل الطلاب")
    signoff_parent = models.CharField("توقيع ولي الأمر", max_length=80)
    show_average = models.BooleanField("متوسط الشعبة", default=False)
    show_rank = models.BooleanField("ترتيب الطالب", default=False)
    block_order = models.CharField("ترتيب الأقسام", max_length=80, default="programs,evaluation,signoff")
    version = models.PositiveIntegerField("نسخة القالب", default=1)

    class Meta:
        db_table = "report_templates"


class ReportNoticeTemplate(models.Model):
    """نص واتساب بلا درجات. يعدّله المدير."""

    body = models.TextField("النص")

    class Meta:
        db_table = "report_notice_templates"


class ClassReportSettings(models.Model):
    """أنواع الصحائف المفعّلة لصف وسنة."""

    academic_year = models.ForeignKey(AcademicYear, on_delete=models.PROTECT, related_name="report_settings")
    school_class = models.ForeignKey(SchoolClass, on_delete=models.PROTECT, related_name="report_settings")
    enabled_types = models.JSONField(default=list)

    class Meta:
        db_table = "class_report_settings"
        constraints = [
            models.UniqueConstraint(
                fields=("academic_year", "school_class"),
                name="one_report_setting_per_class_year",
            ),
        ]


class ReportStructureLock(models.Model):
    """القفل ومحاولات الفك لهكيل الدرجات في سنة واحدة."""

    academic_year = models.OneToOneField(AcademicYear, on_delete=models.PROTECT, related_name="report_structure_lock")
    is_locked = models.BooleanField(default=False)
    unlock_attempts_used = models.PositiveSmallIntegerField(default=0)

    class Meta:
        db_table = "report_structure_locks"


class ReportFinalDecision(models.Model):
    """قرار إداري لطالب دون حد النجاح الآلي في الصحيفة النهائية."""

    class Decision(models.TextChoices):
        SECOND_ROUND = "second_round", "دور ثانٍ بالمواد"
        FAILED = "failed", "راسب"

    student = models.ForeignKey("students.Student", on_delete=models.PROTECT, related_name="report_decisions")
    academic_year = models.ForeignKey(AcademicYear, on_delete=models.PROTECT, related_name="report_decisions")
    school_class = models.ForeignKey(SchoolClass, on_delete=models.PROTECT, related_name="report_decisions")
    decision = models.CharField(max_length=20, choices=Decision.choices)
    second_round_subjects = models.TextField(blank=True)
    updated_by = models.ForeignKey(
        "accounts.User",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="report_decisions",
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "report_final_decisions"
        constraints = [
            models.UniqueConstraint(
                fields=("student", "academic_year"),
                name="one_final_decision_per_student_year",
            ),
        ]


class ReportSnapshot(models.Model):
    """نسخة منشورة لطالب. لا تُعدَّل بعد النشر. التصحيح نسخة جديدة."""

    class ReportType(models.TextChoices):
        MONTHLY = "monthly", "شهرية"
        MIDTERM = "midterm", "نصفية"
        FINAL = "final", "نهائية"

    student = models.ForeignKey("students.Student", on_delete=models.PROTECT, related_name="report_snapshots")
    section = models.ForeignKey(ClassSection, on_delete=models.PROTECT, related_name="report_snapshots")
    report_type = models.CharField(max_length=12, choices=ReportType.choices, default=ReportType.MONTHLY)
    academic_year = models.ForeignKey(
        AcademicYear,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="report_snapshots",
    )
    term = models.ForeignKey(
        GradingTerm,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="report_snapshots",
    )
    month = models.ForeignKey(
        GradingMonth,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="report_snapshots",
    )
    version = models.PositiveIntegerField("النسخة", default=1)
    is_current = models.BooleanField("الحالية", default=True)
    payload = models.JSONField("المحتوى")
    template_version = models.PositiveIntegerField("نسخة القالب", default=1)
    published_by = models.ForeignKey(
        "accounts.User", null=True, blank=True, on_delete=models.SET_NULL, related_name="published_sheets"
    )
    published_at = models.DateTimeField(auto_now_add=True)
    reason = models.TextField("سبب إعادة الإصدار", blank=True)
    approver_name = models.CharField("منسق الاعتماد", max_length=120, blank=True)
    approver_at = models.DateTimeField("وقت الاعتماد", null=True, blank=True)

    class Meta:
        db_table = "report_snapshots"
        ordering = ("month__start_date", "version")
        constraints = [
            models.UniqueConstraint(
                fields=("student", "month", "version"),
                condition=Q(report_type="monthly"),
                name="one_sheet_version",
            ),
            models.UniqueConstraint(
                fields=("student", "term", "version"),
                condition=Q(report_type="midterm"),
                name="one_midterm_sheet_version",
            ),
            models.UniqueConstraint(
                fields=("student", "academic_year", "version"),
                condition=Q(report_type="final"),
                name="one_final_sheet_version",
            ),
            models.UniqueConstraint(
                fields=("student", "month"),
                condition=Q(is_current=True, report_type="monthly"),
                name="one_current_sheet",
            ),
            models.UniqueConstraint(
                fields=("student", "term"),
                condition=Q(is_current=True, report_type="midterm"),
                name="one_current_midterm_sheet",
            ),
            models.UniqueConstraint(
                fields=("student", "academic_year"),
                condition=Q(is_current=True, report_type="final"),
                name="one_current_final_sheet",
            ),
        ]


class ReportAcknowledgement(models.Model):
    """اطلاع ولي الأمر على نسخة. لا يُحذف عند إعادة الإصدار."""

    snapshot = models.ForeignKey(ReportSnapshot, on_delete=models.PROTECT, related_name="acknowledgements")
    guardian = models.ForeignKey(
        "accounts.User", null=True, blank=True, on_delete=models.SET_NULL, related_name="sheet_acknowledgements"
    )
    guardian_name = models.CharField("اسم ولي الأمر", max_length=120)
    acknowledged_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "report_acknowledgements"


class ReportView(models.Model):
    """فتح الصحيفة. يُسقط شارة جديدة دون أن يملأ التوقيع."""

    snapshot = models.ForeignKey(ReportSnapshot, on_delete=models.CASCADE, related_name="views")
    guardian = models.ForeignKey("accounts.User", on_delete=models.CASCADE, related_name="sheet_views")
    viewed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "report_views"
        constraints = [
            models.UniqueConstraint(fields=("snapshot", "guardian"), name="one_sheet_view"),
        ]


class ReportNotice(models.Model):
    """تسجيل أن العائلة أُبلغت برابط البوابة. بلا درجات."""

    family = models.ForeignKey("students.Family", on_delete=models.CASCADE, related_name="report_notices")
    student = models.ForeignKey("students.Student", on_delete=models.CASCADE, related_name="report_notices")
    month = models.ForeignKey(GradingMonth, on_delete=models.CASCADE, related_name="report_notices")
    snapshot = models.ForeignKey(ReportSnapshot, null=True, blank=True, on_delete=models.SET_NULL, related_name="notices")
    notified_by = models.ForeignKey(
        "accounts.User", null=True, blank=True, on_delete=models.SET_NULL, related_name="report_notices"
    )
    notified_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "report_notices"

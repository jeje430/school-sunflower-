"""صحيفة الطالب الشهرية. المواد يكتبها المدير، ولا نضع موادًا جاهزة."""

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

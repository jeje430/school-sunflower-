"""دفعة مسجّلة على طالب. مجموع الدفعات هو الذي يحرّك المدفوع في سجل الطالب."""

from decimal import Decimal

from django.db import models


class Payment(models.Model):
    """مبلغ واحد استلمته المدرسة من ولي أمر طالب."""

    student = models.ForeignKey(
        "students.Student",
        verbose_name="الطالب",
        on_delete=models.PROTECT,
        related_name="payments",
    )
    amount = models.DecimalField("المبلغ", max_digits=10, decimal_places=3)
    paid_on = models.DateField("تاريخ الدفع")
    note = models.CharField("ملاحظة", max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "دفعة"
        verbose_name_plural = "المدفوعات"
        ordering = ("-paid_on", "-id")

    def __str__(self):
        return f"{self.student} — {self.amount}"

    @property
    def receipt_number(self):
        return f"{self.pk:05d}"

"""أنواع الرسوم وبنودها وخطط الأقساط والفواتير والدفعات.

سجلات الفاتورة والأقساط والدفعات لا تُعدَّل ولا تُحذف.
تصحيح الدفعة إلغاء بسبب، ثم دفعة جديدة إن لزم.
الأسعار والنسب والتواريخ تأتي من الجداول، لا من الكود.
"""

from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q


class FeeType(models.Model):
    """نوع رسم يعدّله المدير: تعليم، تسجيل، كتب، زي، رحلة، نشاط، أو أي اسم آخر."""

    class Mode(models.TextChoices):
        PER_CLASS = "per_class", "حسب الصف"
        FLAT = "flat", "مبلغ واحد للسنة"

    class Kind(models.TextChoices):
        REGISTRATION = "registration", "تجديد القيد"
        TUITION = "tuition", "رسوم دراسية"
        BOOKS = "books", "كتب مدرسية"
        UNIFORM = "uniform", "زي مدرسي"
        OTHER = "other", "رسوم إضافية وأنشطة"

    name = models.CharField("الاسم", max_length=120)
    kind = models.CharField("البند القياسي", max_length=20, choices=Kind.choices, default=Kind.OTHER)
    pricing_mode = models.CharField("طريقة التسعير", max_length=20, choices=Mode.choices)
    is_optional = models.BooleanField("اختياري", default=False)
    applies_sibling_discount = models.BooleanField("يشمله تخفيض الإخوة", default=False)
    follows_installment_plan = models.BooleanField("يتبع خطة الأقساط", default=True)
    is_active = models.BooleanField("مفعّل", default=True)
    legacy_tuition = models.BooleanField("رسوم التعليم المنقولة", default=False)

    class Meta:
        verbose_name = "نوع رسم"
        verbose_name_plural = "أنواع الرسوم"
        ordering = ("name", "id")

    def __str__(self):
        return self.name


class FeeItem(models.Model):
    """سعر نوع رسم في سنة. الصف مطلوب فقط عندما يعتمد السعر على الصف."""

    academic_year = models.ForeignKey(
        "academics.AcademicYear",
        verbose_name="السنة الدراسية",
        on_delete=models.PROTECT,
        related_name="fee_items",
    )
    fee_type = models.ForeignKey(
        FeeType,
        verbose_name="نوع الرسم",
        on_delete=models.PROTECT,
        related_name="items",
    )
    name = models.CharField("الاسم", max_length=160)
    amount = models.DecimalField("المبلغ", max_digits=12, decimal_places=3)
    due_date = models.DateField("تاريخ الاستحقاق", null=True, blank=True)
    school_class = models.ForeignKey(
        "academics.SchoolClass",
        verbose_name="الصف",
        on_delete=models.PROTECT,
        related_name="fee_items",
        null=True,
        blank=True,
    )
    is_active = models.BooleanField("مفعّل", default=True)

    class Meta:
        verbose_name = "بند رسم"
        verbose_name_plural = "بنود الرسوم"
        ordering = ("academic_year", "fee_type", "school_class", "name")
        constraints = [
            models.UniqueConstraint(
                fields=("academic_year", "fee_type", "school_class"),
                condition=Q(school_class__isnull=False),
                name="fee_item_unique_class",
            ),
            models.UniqueConstraint(
                fields=("academic_year", "fee_type", "name"),
                condition=Q(school_class__isnull=True),
                name="fee_item_unique_flat",
            ),
        ]

    def __str__(self):
        return self.name

    def clean(self):
        if self.fee_type_id and self.fee_type.pricing_mode == FeeType.Mode.PER_CLASS and not self.school_class_id:
            raise ValidationError("بند حسب الصف يحتاج صفًا.")
        if self.fee_type_id and self.fee_type.pricing_mode == FeeType.Mode.FLAT and self.school_class_id:
            raise ValidationError("البند الموحّد لا يرتبط بصف.")


class RegistrationFeeRate(models.Model):
    """السعر العام لتجديد القيد في سنة، مع سعر بديل اختياري لكل صف."""

    academic_year = models.ForeignKey(
        "academics.AcademicYear",
        verbose_name="السنة الدراسية",
        on_delete=models.PROTECT,
        related_name="registration_fee_rates",
    )
    school_class = models.ForeignKey(
        "academics.SchoolClass",
        verbose_name="الصف",
        on_delete=models.PROTECT,
        related_name="registration_fee_rates",
        null=True,
        blank=True,
    )
    amount = models.DecimalField("المبلغ", max_digits=12, decimal_places=3)

    class Meta:
        verbose_name = "سعر تجديد قيد"
        verbose_name_plural = "أسعار تجديد القيد"
        constraints = [
            models.UniqueConstraint(
                fields=("academic_year",),
                condition=Q(school_class__isnull=True),
                name="reg_fee_unique_year_general",
            ),
            models.UniqueConstraint(
                fields=("academic_year", "school_class"),
                condition=Q(school_class__isnull=False),
                name="reg_fee_unique_year_class",
            ),
        ]


class InstallmentPlan(models.Model):
    """خطة أقساط يضعها المدير. لا يوجد عدد أقساط ثابت في الكود."""

    name = models.CharField("الاسم", max_length=120)
    is_active = models.BooleanField("مفعّلة", default=True)

    class Meta:
        verbose_name = "خطة أقساط"
        verbose_name_plural = "خطط الأقساط"
        ordering = ("name", "id")

    def __str__(self):
        return self.name


class InstallmentPlanItem(models.Model):
    plan = models.ForeignKey(
        InstallmentPlan,
        verbose_name="الخطة",
        on_delete=models.CASCADE,
        related_name="items",
    )
    sequence = models.PositiveIntegerField("الترتيب")
    due_date = models.DateField("تاريخ الاستحقاق")
    percentage = models.DecimalField("النسبة", max_digits=6, decimal_places=3)

    class Meta:
        verbose_name = "قسط في الخطة"
        verbose_name_plural = "أقساط الخطة"
        ordering = ("plan", "sequence", "id")
        constraints = [
            models.UniqueConstraint(fields=("plan", "sequence"), name="plan_item_unique_sequence"),
        ]

    def clean(self):
        if self.percentage is None or self.percentage <= 0:
            raise ValidationError("النسبة يجب أن تكون أكبر من صفر.")
        others = InstallmentPlanItem.objects.filter(plan=self.plan)
        if self.pk:
            others = others.exclude(pk=self.pk)
        total = sum((row.percentage for row in others), Decimal("0")) + self.percentage
        if total > Decimal("100"):
            raise ValidationError("مجموع النسب يتجاوز 100.")


class Invoice(models.Model):
    """فاتورة طالب في سنة. المبالغ المنسوخة فيها لا تتغير إذا تغيّر السعر لاحقًا."""

    student = models.ForeignKey(
        "students.Student",
        verbose_name="الطالب",
        on_delete=models.PROTECT,
        related_name="invoices",
    )
    family = models.ForeignKey(
        "students.Family",
        verbose_name="الأسرة",
        on_delete=models.PROTECT,
        related_name="invoices",
        null=True,
        blank=True,
    )
    academic_year = models.ForeignKey(
        "academics.AcademicYear",
        verbose_name="السنة الدراسية",
        on_delete=models.PROTECT,
        related_name="invoices",
    )
    plan = models.ForeignKey(
        InstallmentPlan,
        verbose_name="خطة الأقساط",
        on_delete=models.PROTECT,
        related_name="invoices",
        null=True,
        blank=True,
    )
    plan_override_reason = models.CharField("سبب تغيير الخطة", max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "فاتورة"
        verbose_name_plural = "الفواتير"
        constraints = [
            models.UniqueConstraint(
                fields=("student", "academic_year"),
                name="invoice_unique_student_year",
            ),
        ]


class InvoiceLine(models.Model):
    """سطر فاتورة. العكس سطر جديد بمبلغ سالب، والسطر الأصلي يبقى."""

    invoice = models.ForeignKey(Invoice, on_delete=models.PROTECT, related_name="lines")
    fee_item = models.ForeignKey(FeeItem, on_delete=models.PROTECT, related_name="lines")
    description = models.CharField("البيان", max_length=200)
    base_amount = models.DecimalField(max_digits=12, decimal_places=3)
    discount_amount = models.DecimalField(max_digits=12, decimal_places=3)
    final_amount = models.DecimalField(max_digits=12, decimal_places=3)
    is_reversal = models.BooleanField(default=False)
    reverses_line = models.ForeignKey(
        "self",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="reversals",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "سطر فاتورة"
        verbose_name_plural = "أسطر الفاتورة"


class Installment(models.Model):
    """قسط مستحق على فاتورة. التعديل قسط جديد، لا حذف."""

    invoice = models.ForeignKey(Invoice, on_delete=models.PROTECT, related_name="installments")
    line = models.ForeignKey(
        InvoiceLine,
        on_delete=models.PROTECT,
        related_name="installments",
        null=True,
        blank=True,
    )
    sequence = models.PositiveIntegerField("الترتيب")
    due_date = models.DateField("تاريخ الاستحقاق")
    amount = models.DecimalField(max_digits=12, decimal_places=3)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "قسط"
        verbose_name_plural = "الأقساط"
        ordering = ("invoice", "due_date", "sequence", "id")
        indexes = [
            models.Index(fields=["due_date"], name="installment_due_idx"),
        ]


class FrozenQuerySet(models.QuerySet):
    """السجل المالي لا يُحذف ولا يُستبدل بجملة تحديث."""

    def delete(self):
        raise ValidationError("السجل المالي لا يُحذف.")

    def update(self, **kwargs):
        raise ValidationError("السجل المالي لا يُعدَّل.")

    def bulk_update(self, objs, fields, batch_size=None):
        raise ValidationError("السجل المالي لا يُعدَّل.")


class FrozenManager(models.Manager):
    def get_queryset(self):
        return FrozenQuerySet(self.model, using=self._db)


class ReceiptQuerySet(FrozenQuerySet):
    """عداد الطباعة وحده يتغير حتى تُوسَم النسخة المعادة."""

    def update(self, **kwargs):
        if set(kwargs) - {"print_count"}:
            raise ValidationError("الإيصال لا يُعدَّل.")
        return models.QuerySet.update(self, **kwargs)


class ReceiptManager(models.Manager):
    def get_queryset(self):
        return ReceiptQuerySet(self.model, using=self._db)


class Payment(models.Model):
    """دفعة عائلة. لا تُعدَّل ولا تُحذف. الخطأ يُصحَّح بالإلغاء ثم دفعة جديدة."""

    class Method(models.TextChoices):
        CASH = "cash", "نقدًا"
        TRANSFER = "bank_transfer", "تحويل مصرفي"
        CHEQUE = "cheque", "صك"

    class Status(models.TextChoices):
        VALID = "valid", "صالحة"
        CANCELLED = "cancelled", "ملغى"

    class ChequeStatus(models.TextChoices):
        RECEIVED = "received", "مستلم"
        CLEARED = "cleared", "محصّل"
        BOUNCED = "bounced", "مرتجع"

    family = models.ForeignKey(
        "students.Family",
        verbose_name="العائلة",
        on_delete=models.PROTECT,
        related_name="payments",
    )
    academic_year = models.ForeignKey(
        "academics.AcademicYear",
        verbose_name="سنة الإيصال",
        on_delete=models.PROTECT,
        related_name="payments",
    )
    amount = models.DecimalField("المبلغ", max_digits=12, decimal_places=3)
    method = models.CharField("الطريقة", max_length=20, choices=Method.choices)
    payment_date = models.DateField("تاريخ الدفعة")
    received_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="المستلم",
        on_delete=models.PROTECT,
        related_name="payments_received",
    )
    notes = models.TextField("ملاحظات", blank=True)
    status = models.CharField(
        "الحالة",
        max_length=20,
        choices=Status.choices,
        default=Status.VALID,
    )
    cancellation_reason = models.CharField("سبب الإلغاء", max_length=300, blank=True)
    cancelled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="ألغاها",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="payments_cancelled",
    )
    cancelled_at = models.DateTimeField("وقت الإلغاء", null=True, blank=True)
    backdate_reason = models.CharField("سبب التاريخ القديم", max_length=300, blank=True)
    reference_number = models.CharField("رقم المرجع", max_length=80, blank=True)
    sender_name = models.CharField("المصرف أو المُرسل", max_length=120, blank=True)
    cheque_number = models.CharField("رقم الصك", max_length=80, blank=True)
    cheque_bank = models.CharField("مصرف الصك", max_length=120, blank=True)
    cheque_date = models.DateField("تاريخ الصك", null=True, blank=True)
    cleared_at = models.DateTimeField("وقت التحصيل", null=True, blank=True)
    bounced_at = models.DateTimeField("وقت الارتجاع", null=True, blank=True)
    cheque_status = models.CharField(
        "حالة الصك",
        max_length=20,
        choices=ChequeStatus.choices,
        blank=True,
    )
    created_at = models.DateTimeField(auto_now_add=True)

    objects = FrozenManager()

    class Meta:
        verbose_name = "دفعة"
        verbose_name_plural = "الدفعات"
        ordering = ("-payment_date", "-id")
        indexes = [
            models.Index(fields=["payment_date", "status"], name="payment_date_status_idx"),
        ]

    def __str__(self):
        return f"{self.amount} {self.get_method_display()}"

    def save(self, *args, transition=None, **kwargs):
        if self.pk:
            previous = Payment.objects.get(pk=self.pk)
            if transition == "cancel":
                self._reject_money_change(previous)
                if previous.status != self.Status.VALID or self.status != self.Status.CANCELLED:
                    raise ValidationError("الإلغاء مرة واحدة من حالة صالحة.")
            elif transition == "cheque":
                self._reject_money_change(previous)
                if previous.cheque_status == self.cheque_status:
                    raise ValidationError("حالة الصك لم تتغير.")
                if previous.status != self.Status.VALID or self.status != previous.status:
                    raise ValidationError("تغيير حالة الصك لا يلغي الدفعة.")
            else:
                raise ValidationError("لا يمكن تعديل الدفعة. التصحيح إلغاء ثم دفعة جديدة.")
        super().save(*args, **kwargs)

    def _reject_money_change(self, previous):
        locked = (
            "family_id",
            "academic_year_id",
            "amount",
            "method",
            "payment_date",
            "received_by_id",
            "notes",
            "backdate_reason",
            "reference_number",
            "sender_name",
            "cheque_number",
            "cheque_bank",
            "cheque_date",
        )
        for name in locked:
            if getattr(self, name) != getattr(previous, name):
                raise ValidationError("بيانات الدفعة الأصلية ثابتة.")

    def delete(self, *args, **kwargs):
        raise ValidationError("الدفعة لا تُحذف.")

    @property
    def counts_toward_balance(self):
        from .balances import payment_counts

        return payment_counts(self)

    @property
    def display_status(self):
        if self.status == self.Status.CANCELLED:
            return "ملغى"
        if self.method == self.Method.CHEQUE and self.cheque_status == self.ChequeStatus.BOUNCED:
            return "مرتجع"
        if self.method == self.Method.CHEQUE and self.cheque_status == self.ChequeStatus.RECEIVED:
            return "بانتظار التحصيل"
        if self.method == self.Method.CHEQUE and self.cheque_status == self.ChequeStatus.CLEARED:
            return "محصّل"
        return "صالحة"


class PaymentAllocation(models.Model):
    """حصة دفعة على قسط. العكس سجل جديد بمبلغ سالب."""

    payment = models.ForeignKey(Payment, on_delete=models.PROTECT, related_name="allocations")
    installment = models.ForeignKey(
        Installment,
        on_delete=models.PROTECT,
        related_name="allocations",
    )
    amount = models.DecimalField(max_digits=12, decimal_places=3)
    is_reversal = models.BooleanField(default=False)
    reverses = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="reversals",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    objects = FrozenManager()

    class Meta:
        verbose_name = "توزيع دفعة"
        verbose_name_plural = "توزيعات الدفعات"
        ordering = ("payment", "installment__due_date", "id")

    def save(self, *args, **kwargs):
        if self.pk:
            raise ValidationError("توزيع الدفعة لا يُعدَّل.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("توزيع الدفعة لا يُحذف.")


class ReceiptCounter(models.Model):
    """آخر رقم إيصال في سنة. يُقفَل الصف أثناء إصدار الرقم."""

    academic_year = models.OneToOneField(
        "academics.AcademicYear",
        on_delete=models.PROTECT,
        related_name="receipt_counter",
    )
    last_value = models.PositiveIntegerField(default=0)

    class Meta:
        verbose_name = "عداد الإيصالات"
        verbose_name_plural = "عدادات الإيصالات"


class Receipt(models.Model):
    """إيصال واحد لدفعة واحدة. رقمه لا يُعاد استخدامه."""

    payment = models.OneToOneField(Payment, on_delete=models.PROTECT, related_name="receipt")
    academic_year = models.ForeignKey(
        "academics.AcademicYear",
        on_delete=models.PROTECT,
        related_name="receipts",
    )
    number = models.CharField("رقم الإيصال", max_length=40, unique=True)
    sequence = models.PositiveIntegerField()
    balance_after = models.DecimalField(max_digits=12, decimal_places=3)
    receiver_name = models.CharField("اسم المستلم", max_length=150)
    print_count = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    objects = ReceiptManager()

    class Meta:
        verbose_name = "إيصال"
        verbose_name_plural = "الإيصالات"
        ordering = ("-id",)
        constraints = [
            models.UniqueConstraint(
                fields=("academic_year", "sequence"),
                name="receipt_sequence_unique_per_year",
            ),
        ]

    def __str__(self):
        return self.number

    def save(self, *args, **kwargs):
        if self.pk:
            previous = Receipt.objects.get(pk=self.pk)
            if previous.number != self.number or previous.sequence != self.sequence or previous.payment_id != self.payment_id or previous.balance_after != self.balance_after or previous.receiver_name != self.receiver_name:
                raise ValidationError("الإيصال لا يُعدَّل.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("الإيصال لا يُحذف.")


class ReminderTemplate(models.Model):
    """نص التذكير. أطول من حقل الإعدادات، لذلك يبقى في جدول خاص ويعدّله المدير."""

    body = models.TextField("نص الرسالة")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "reminder_templates"
        verbose_name = "قالب التذكير"
        verbose_name_plural = "قوالب التذكير"


class ReminderLog(models.Model):
    """كل تواصل مع عائلة. النص المحفوظ هو النص الذي بُني وقت الإرسال."""

    class Channel(models.TextChoices):
        WHATSAPP = "whatsapp", "واتساب"
        EMAIL = "email", "بريد"

    family = models.ForeignKey(
        "students.Family",
        on_delete=models.PROTECT,
        related_name="reminder_logs",
        verbose_name="العائلة",
    )
    channel = models.CharField("القناة", max_length=20, choices=Channel.choices)
    message = models.TextField("نص الرسالة")
    remaining_amount = models.DecimalField("المتبقي وقت الإرسال", max_digits=12, decimal_places=3)
    contacted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="reminders_sent",
        verbose_name="أرسلها",
    )
    status = models.CharField("الحالة", max_length=20, default="sent")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "reminder_log"
        verbose_name = "سجل تذكير"
        verbose_name_plural = "سجل التذكير"
        ordering = ("-created_at", "-id")


class InstallmentReminder(models.Model):
    """يمنع إرسال بريد التذكير نفسه مرتين لنفس القسط."""

    class Kind(models.TextChoices):
        BEFORE = "before", "قبل الاستحقاق"
        AFTER = "after", "بعد الاستحقاق"

    installment = models.ForeignKey(
        Installment,
        on_delete=models.PROTECT,
        related_name="email_reminders",
        verbose_name="القسط",
    )
    kind = models.CharField("النوع", max_length=20, choices=Kind.choices)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "installment_reminders"
        verbose_name = "تذكير قسط"
        verbose_name_plural = "تذكيرات الأقساط"
        constraints = [
            models.UniqueConstraint(fields=("installment", "kind"), name="installment_reminder_once"),
        ]


class ExpenseCategory(models.Model):
    """تصنيف مصروف يعدّله المدير. المستخدم في مصروف يُعطَّل ولا يُحذف."""

    name = models.CharField("الاسم", max_length=120)
    is_active = models.BooleanField("مفعّل", default=True)

    class Meta:
        db_table = "expense_categories"
        verbose_name = "تصنيف مصروف"
        verbose_name_plural = "تصنيفات المصروفات"
        ordering = ("name", "id")

    def __str__(self):
        return self.name

    def delete(self, *args, **kwargs):
        raise ValidationError("التصنيف لا يُحذف. عطّله إن لم تعد تحتاجه.")


class Expense(models.Model):
    """مصروف ثابت. الخطأ يُلغى بسبب، ولا يُعدَّل المبلغ ولا يُحذف الصف."""

    class Method(models.TextChoices):
        CASH = "cash", "نقدًا"
        TRANSFER = "bank_transfer", "تحويل مصرفي"
        CHEQUE = "cheque", "صك"

    class Status(models.TextChoices):
        VALID = "valid", "صالح"
        PENDING = "pending_approval", "بانتظار الموافقة"
        CANCELLED = "cancelled", "ملغى"

    expense_date = models.DateField("التاريخ")
    amount = models.DecimalField("المبلغ", max_digits=12, decimal_places=3)
    category = models.ForeignKey(
        ExpenseCategory,
        verbose_name="التصنيف",
        on_delete=models.PROTECT,
        related_name="expenses",
    )
    payee = models.CharField("الجهة", max_length=200)
    description = models.TextField("البيان")
    method = models.CharField("الطريقة", max_length=20, choices=Method.choices)
    reference_number = models.CharField("رقم المرجع", max_length=80, blank=True)
    attachment = models.CharField("المرفق", max_length=80, blank=True)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="سجّله",
        on_delete=models.PROTECT,
        related_name="expenses_recorded",
    )
    status = models.CharField(
        "الحالة",
        max_length=20,
        choices=Status.choices,
        default=Status.VALID,
    )
    cancellation_reason = models.CharField("سبب الإلغاء", max_length=300, blank=True)
    cancelled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="ألغاه",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="expenses_cancelled",
    )
    cancelled_at = models.DateTimeField("وقت الإلغاء", null=True, blank=True)
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="اعتمده",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="expenses_approved",
    )
    approved_at = models.DateTimeField("وقت الاعتماد", null=True, blank=True)
    backdate_reason = models.CharField("سبب التاريخ القديم", max_length=300, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "expenses"
        verbose_name = "مصروف"
        verbose_name_plural = "المصروفات"
        ordering = ("-expense_date", "-id")
        indexes = [
            models.Index(fields=["expense_date", "status"], name="expense_date_status_idx"),
        ]

    def __str__(self):
        return f"{self.amount} {self.payee}"

    def save(self, *args, transition=None, **kwargs):
        if self.pk:
            previous = Expense.objects.get(pk=self.pk)
            if transition == "cancel":
                self._reject_locked(previous)
                if previous.status == self.Status.CANCELLED or self.status != self.Status.CANCELLED:
                    raise ValidationError("الإلغاء مرة واحدة من حالة غير ملغاة.")
            elif transition == "approve":
                self._reject_locked(previous)
                if previous.status != self.Status.PENDING or self.status != self.Status.VALID:
                    raise ValidationError("الاعتماد من حالة بانتظار الموافقة فقط.")
            else:
                raise ValidationError("المصروف لا يُعدَّل. التصحيح إلغاء بسبب.")
        super().save(*args, **kwargs)

    def _reject_locked(self, previous):
        locked = (
            "expense_date",
            "amount",
            "category_id",
            "payee",
            "description",
            "method",
            "reference_number",
            "attachment",
            "recorded_by_id",
            "backdate_reason",
        )
        for name in locked:
            if getattr(self, name) != getattr(previous, name):
                raise ValidationError("بيانات المصروف الأصلية ثابتة.")

    def delete(self, *args, **kwargs):
        raise ValidationError("المصروف لا يُحذف.")

    @property
    def display_status(self):
        return self.get_status_display()


class OpeningBalance(models.Model):
    """رصيد افتتاحي واحد لكل حساب. التصحيح تسوية جديدة لا تعديل هذا الصف."""

    class Account(models.TextChoices):
        CASH = "cash", "الصندوق"
        BANK = "bank", "المصرف"

    account = models.CharField("الحساب", max_length=20, choices=Account.choices, unique=True)
    amount = models.DecimalField("المبلغ", max_digits=12, decimal_places=3)
    as_of = models.DateField("بداية اليوم")
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="سجّله",
        on_delete=models.PROTECT,
        related_name="opening_balances",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "treasury_openings"
        verbose_name = "رصيد افتتاحي"
        verbose_name_plural = "الأرصدة الافتتاحية"

    def save(self, *args, **kwargs):
        if self.pk:
            raise ValidationError("الرصيد الافتتاحي لا يُعدَّل. التصحيح تسوية جديدة.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("الرصيد الافتتاحي لا يُحذف.")


class TreasuryAdjustment(models.Model):
    """تسوية ثابتة بسبب. تُحسب في الملخص ولا تغيّر الرصيد الافتتاحي."""

    account = models.CharField("الحساب", max_length=20, choices=OpeningBalance.Account.choices)
    amount = models.DecimalField("المبلغ", max_digits=12, decimal_places=3)
    adjustment_date = models.DateField("التاريخ")
    reason = models.CharField("السبب", max_length=300)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="سجّلها",
        on_delete=models.PROTECT,
        related_name="treasury_adjustments",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "treasury_adjustments"
        verbose_name = "تسوية صندوق"
        verbose_name_plural = "تسويات الصندوق"
        ordering = ("-adjustment_date", "-id")

    def save(self, *args, **kwargs):
        if self.pk:
            raise ValidationError("التسوية لا تُعدَّل.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("التسوية لا تُحذف.")


class TreasuryTransfer(models.Model):
    """نقل بين الصندوق والمصرف. لا يُلغى؛ التصحيح نقل عكسي في يوم مفتوح."""

    class Direction(models.TextChoices):
        CASH_TO_BANK = "cash_to_bank", "من الصندوق إلى المصرف"
        BANK_TO_CASH = "bank_to_cash", "من المصرف إلى الصندوق"

    transfer_date = models.DateField("التاريخ")
    amount = models.DecimalField("المبلغ", max_digits=12, decimal_places=3)
    direction = models.CharField("الاتجاه", max_length=20, choices=Direction.choices)
    note = models.CharField("ملاحظة", max_length=300, blank=True)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="سجّله",
        on_delete=models.PROTECT,
        related_name="treasury_transfers",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "treasury_transfers"
        verbose_name = "تحويل خزينة"
        verbose_name_plural = "تحويلات الخزينة"
        ordering = ("-transfer_date", "-id")

    def save(self, *args, **kwargs):
        if self.pk:
            raise ValidationError("التحويل لا يُعدَّل.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("التحويل لا يُحذف.")


class DayClosing(models.Model):
    """إقفال يوم. الصف ثابت، وإعادة الفتح سجل جديد."""

    day = models.DateField("اليوم")
    expected_cash = models.DecimalField("المتوقع", max_digits=12, decimal_places=3)
    counted_cash = models.DecimalField("المعدود", max_digits=12, decimal_places=3)
    difference = models.DecimalField("الفرق", max_digits=12, decimal_places=3)
    note = models.CharField("ملاحظة", max_length=300, blank=True)
    closed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="أقفل",
        on_delete=models.PROTECT,
        related_name="day_closings",
    )
    closed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "day_closings"
        verbose_name = "إقفال يوم"
        verbose_name_plural = "إقفالات الأيام"
        ordering = ("-day", "-id")

    def save(self, *args, **kwargs):
        if self.pk:
            raise ValidationError("الإقفال لا يُعدَّل.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("الإقفال لا يُحذف.")


class DayReopen(models.Model):
    """إعادة فتح يوم مقفل. لا تمسح الإقفال السابق."""

    day = models.DateField("اليوم")
    reason = models.CharField("السبب", max_length=300)
    reopened_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="أعاد الفتح",
        on_delete=models.PROTECT,
        related_name="day_reopens",
    )
    reopened_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "day_reopens"
        verbose_name = "إعادة فتح يوم"
        verbose_name_plural = "إعادات فتح الأيام"
        ordering = ("-reopened_at", "-id")

    def save(self, *args, **kwargs):
        if self.pk:
            raise ValidationError("إعادة الفتح لا تُعدَّل.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("إعادة الفتح لا تُحذف.")


class RefundCounter(models.Model):
    """عداد سندات الصرف لسنة. منفصل عن عداد الإيصالات."""

    academic_year = models.OneToOneField(
        "academics.AcademicYear",
        on_delete=models.PROTECT,
        related_name="refund_counter",
    )
    last_value = models.PositiveIntegerField(default=0)

    class Meta:
        db_table = "refund_counters"


class Refund(models.Model):
    """سند صرف. لا يُعدَّل. الإلغاء سند عكسي بمبلغ سالب."""

    class Method(models.TextChoices):
        CASH = "cash", "نقدًا"
        TRANSFER = "bank_transfer", "تحويل مصرفي"
        CHEQUE = "cheque", "صك"

    class Status(models.TextChoices):
        PENDING = "pending", "بانتظار الاعتماد"
        POSTED = "posted", "مصروف"

    case = models.ForeignKey(
        "students.WithdrawalCase",
        verbose_name="الملف",
        on_delete=models.PROTECT,
        related_name="refunds",
    )
    student = models.ForeignKey(
        "students.Student",
        verbose_name="الطالب",
        on_delete=models.PROTECT,
        related_name="refunds",
    )
    family = models.ForeignKey(
        "students.Family",
        verbose_name="العائلة",
        on_delete=models.PROTECT,
        related_name="refunds",
    )
    amount = models.DecimalField("المبلغ", max_digits=12, decimal_places=3)
    method = models.CharField("الطريقة", max_length=20, choices=Method.choices)
    reference = models.CharField("المرجع", max_length=120, blank=True)
    payee_name = models.CharField("اسم المستلم", max_length=150)
    payee_relation = models.CharField("صلة المستلم بالطالب", max_length=80)
    refund_date = models.DateField("تاريخ الصرف")
    recorded_at = models.DateTimeField("وقت التسجيل", auto_now_add=True)
    academic_year = models.ForeignKey(
        "academics.AcademicYear",
        verbose_name="سنة السند",
        on_delete=models.PROTECT,
        related_name="refunds",
    )
    number = models.CharField("رقم السند", max_length=40, unique=True, null=True, blank=True)
    sequence = models.PositiveIntegerField(null=True, blank=True)
    status = models.CharField("الحالة", max_length=20, choices=Status.choices, default=Status.PENDING)
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="اعتمد",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="approved_refunds",
    )
    approved_at = models.DateTimeField(null=True, blank=True)
    print_count = models.PositiveIntegerField(default=0)
    is_reversal = models.BooleanField(default=False)
    reverses = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="reversals",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="أنشأ",
        on_delete=models.PROTECT,
        related_name="refunds_created",
    )
    note = models.CharField("ملاحظة", max_length=300, blank=True)

    class Meta:
        db_table = "refunds"
        ordering = ("-recorded_at", "-id")

    def save(self, *args, **kwargs):
        transition = getattr(self, "_transition", None)
        self._transition = None
        if self.pk and transition not in ("approve", "print"):
            raise ValidationError("سند الصرف لا يُعدَّل.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("سند الصرف لا يُحذف.")

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("finance", "0006_payments_and_receipts"),
        ("students", "0005_family_whatsapp_number"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="ReminderTemplate",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("body", models.TextField(verbose_name="نص الرسالة")),
                ("updated_at", models.DateTimeField(auto_now=True)),
            ],
            options={
                "verbose_name": "قالب التذكير",
                "verbose_name_plural": "قوالب التذكير",
                "db_table": "reminder_templates",
            },
        ),
        migrations.CreateModel(
            name="ReminderLog",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("channel", models.CharField(choices=[("whatsapp", "واتساب"), ("email", "بريد")], max_length=20, verbose_name="القناة")),
                ("message", models.TextField(verbose_name="نص الرسالة")),
                ("remaining_amount", models.DecimalField(decimal_places=3, max_digits=12, verbose_name="المتبقي وقت الإرسال")),
                ("status", models.CharField(default="sent", max_length=20, verbose_name="الحالة")),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("contacted_by", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="reminders_sent", to=settings.AUTH_USER_MODEL, verbose_name="أرسلها")),
                ("family", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="reminder_logs", to="students.family", verbose_name="العائلة")),
            ],
            options={
                "verbose_name": "سجل تذكير",
                "verbose_name_plural": "سجل التذكير",
                "db_table": "reminder_log",
                "ordering": ("-created_at", "-id"),
            },
        ),
        migrations.CreateModel(
            name="InstallmentReminder",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("kind", models.CharField(choices=[("before", "قبل الاستحقاق"), ("after", "بعد الاستحقاق")], max_length=20, verbose_name="النوع")),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("installment", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="email_reminders", to="finance.installment", verbose_name="القسط")),
            ],
            options={
                "verbose_name": "تذكير قسط",
                "verbose_name_plural": "تذكيرات الأقساط",
                "db_table": "installment_reminders",
            },
        ),
        migrations.AddConstraint(
            model_name="installmentreminder",
            constraint=models.UniqueConstraint(fields=("installment", "kind"), name="installment_reminder_once"),
        ),
    ]

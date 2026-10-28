"""تصنيفات مصروف افتراضية للبداية. لا تُضاف إذا كانت القائمة غير فارغة."""

from django.db import migrations

CATEGORIES = ("رواتب", "صيانة", "إيجار", "فواتير", "قرطاسية", "ضيافة", "أخرى")


def seed(apps, schema_editor):
    ExpenseCategory = apps.get_model("finance", "ExpenseCategory")
    if ExpenseCategory.objects.exists():
        return
    ExpenseCategory.objects.bulk_create([ExpenseCategory(name=name) for name in CATEGORIES])


def unseed(apps, schema_editor):
    ExpenseCategory = apps.get_model("finance", "ExpenseCategory")
    ExpenseCategory.objects.filter(name__in=CATEGORIES).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("finance", "0011_withdrawal_and_refund"),
    ]

    operations = [
        migrations.RunPython(seed, unseed),
    ]

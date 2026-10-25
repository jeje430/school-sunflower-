from django.db import migrations, models


def fill_missing_emails(apps, schema_editor):
    User = apps.get_model("accounts", "User")
    for user in User.objects.filter(email__isnull=True):
        local = user.username or f"user{user.pk}"
        email = local if "@" in local else f"{local}@school.local"
        number = 1
        candidate = email
        while User.objects.filter(email__iexact=candidate).exclude(pk=user.pk).exists():
            number += 1
            candidate = f"{local}{number}@school.local"
        user.email = candidate
        user.save(update_fields=["email"])


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0002_staff_security"),
    ]

    operations = [
        migrations.RunPython(fill_missing_emails, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="user",
            name="email",
            field=models.EmailField(max_length=254, unique=True, verbose_name="البريد الإلكتروني"),
        ),
        migrations.AlterField(
            model_name="user",
            name="must_change_password",
            field=models.BooleanField(default=False, verbose_name="يلزمه تغيير الرمز عند الدخول"),
        ),
    ]

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0001_initial"),
    ]

    operations = [
        migrations.AddField(
            model_name="user",
            name="must_change_password",
            field=models.BooleanField(default=False, verbose_name="يلزمه تغيير كلمة المرور"),
        ),
        migrations.AddField(
            model_name="user",
            name="phone",
            field=models.CharField(blank=True, default="", max_length=30, verbose_name="الهاتف"),
        ),
        migrations.AlterField(
            model_name="user",
            name="email",
            field=models.EmailField(blank=True, max_length=254, null=True, unique=True, verbose_name="البريد الإلكتروني"),
        ),
        migrations.CreateModel(
            name="LoginLock",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("kind", models.CharField(choices=[("account", "حساب"), ("ip", "عنوان")], max_length=20)),
                ("key", models.CharField(max_length=150)),
                ("failures", models.PositiveIntegerField(default=0)),
                ("locked_until", models.DateTimeField(blank=True, null=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
            ],
            options={
                "verbose_name": "قفل دخول",
                "verbose_name_plural": "أقفال الدخول",
            },
        ),
        migrations.AddConstraint(
            model_name="loginlock",
            constraint=models.UniqueConstraint(fields=("kind", "key"), name="login_lock_kind_key"),
        ),
    ]

"""صف بيانات المدرسة، مع قفل الكتابة على المدير."""

from django.db import migrations, models


def seed_profile(apps, schema_editor):
    SchoolProfile = apps.get_model("academics", "SchoolProfile")
    if SchoolProfile.objects.exists():
        return
    SchoolProfile.objects.create(
        name_ar="مدرسة دوار الشمس",
        name_en="SUNFLOWER SCHOOL",
        timezone="Africa/Tripoli",
        date_format="dmy",
        digits="western",
    )


def policies(enable):
    table = "school_profile"
    if enable:
        statements = [
            f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY",
            f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY",
            f"CREATE POLICY {table}_read ON {table} FOR SELECT USING (true)",
            (
                f"CREATE POLICY {table}_insert ON {table} FOR INSERT "
                "WITH CHECK (current_setting('app.user_role', true) = 'admin')"
            ),
            (
                f"CREATE POLICY {table}_update ON {table} FOR UPDATE "
                "USING (current_setting('app.user_role', true) = 'admin') "
                "WITH CHECK (current_setting('app.user_role', true) = 'admin')"
            ),
            (
                f"CREATE POLICY {table}_delete ON {table} FOR DELETE "
                "USING (current_setting('app.user_role', true) = 'admin')"
            ),
        ]
    else:
        statements = [
            f"DROP POLICY IF EXISTS {table}_{action} ON {table}"
            for action in ("read", "insert", "update", "delete")
        ]
        statements.append(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
        statements.append(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")
    return ";\n".join(statements) + ";"


class Migration(migrations.Migration):

    dependencies = [
        ("academics", "0005_audit_and_normalized_names"),
    ]

    operations = [
        migrations.CreateModel(
            name="SchoolProfile",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("name_ar", models.CharField(default="مدرسة دوار الشمس", max_length=120, verbose_name="الاسم بالعربية")),
                ("name_en", models.CharField(default="SUNFLOWER SCHOOL", max_length=120, verbose_name="الاسم بالإنجليزية")),
                ("logo", models.CharField(blank=True, max_length=80, verbose_name="ملف الشعار")),
                ("stamp", models.CharField(blank=True, max_length=80, verbose_name="ملف الختم")),
                ("address", models.TextField(blank=True, verbose_name="العنوان")),
                ("phones", models.TextField(blank=True, verbose_name="الهواتف")),
                ("email", models.EmailField(blank=True, max_length=254, verbose_name="البريد")),
                ("website", models.CharField(blank=True, max_length=200, verbose_name="الموقع")),
                ("receipt_footer", models.TextField(blank=True, verbose_name="ذيل الإيصال")),
                ("timezone", models.CharField(default="Africa/Tripoli", max_length=64, verbose_name="المنطقة الزمنية")),
                (
                    "date_format",
                    models.CharField(
                        choices=[("dmy", "يوم/شهر/سنة"), ("mdy", "شهر/يوم/سنة")],
                        default="dmy",
                        max_length=8,
                        verbose_name="صيغة التاريخ",
                    ),
                ),
                (
                    "digits",
                    models.CharField(
                        choices=[("western", "أرقام غربية"), ("arabic", "أرقام عربية")],
                        default="western",
                        max_length=8,
                        verbose_name="الأرقام",
                    ),
                ),
            ],
            options={
                "verbose_name": "بيانات المدرسة",
                "verbose_name_plural": "بيانات المدرسة",
                "db_table": "school_profile",
            },
        ),
        migrations.RunPython(seed_profile, migrations.RunPython.noop),
        migrations.RunSQL(policies(True), policies(False)),
    ]

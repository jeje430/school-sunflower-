from decimal import Decimal

import django.db.models.deletion
from django.db import migrations, models
from django.db.models import Q


def migrate_registration_rates(apps, schema_editor):
    schema_editor.execute("SELECT set_config('app.user_role', 'admin', false)")
    AcademicYear = apps.get_model("academics", "AcademicYear")
    FeeType = apps.get_model("finance", "FeeType")
    FeeItem = apps.get_model("finance", "FeeItem")
    RegistrationFeeRate = apps.get_model("finance", "RegistrationFeeRate")

    canonical_type = FeeType.objects.filter(kind="registration").order_by("id").first()
    if canonical_type is not None:
        FeeType.objects.filter(pk=canonical_type.pk).update(pricing_mode="per_class")

    for year in AcademicYear.objects.all().iterator():
        old_items = FeeItem.objects.filter(
            academic_year_id=year.pk,
            fee_type__kind="registration",
        ).order_by("fee_type_id", "id")
        general = old_items.filter(school_class__isnull=True).first()
        RegistrationFeeRate.objects.create(
            academic_year_id=year.pk,
            school_class_id=None,
            amount=general.amount if general is not None else Decimal("50.000"),
        )
        class_ids = old_items.filter(school_class__isnull=False).values_list(
            "school_class_id", flat=True
        ).distinct()
        for class_id in class_ids:
            item = old_items.filter(school_class_id=class_id).first()
            RegistrationFeeRate.objects.create(
                academic_year_id=year.pk,
                school_class_id=class_id,
                amount=item.amount,
            )


def rls(enable):
    table = "finance_registrationfeerate"
    if enable:
        return f"""
            ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;
            ALTER TABLE {table} FORCE ROW LEVEL SECURITY;
            CREATE POLICY {table}_read ON {table} FOR SELECT USING (true);
            CREATE POLICY {table}_insert ON {table} FOR INSERT
                WITH CHECK (current_setting('app.user_role', true) = 'admin');
            CREATE POLICY {table}_update ON {table} FOR UPDATE
                USING (current_setting('app.user_role', true) = 'admin')
                WITH CHECK (current_setting('app.user_role', true) = 'admin');
            CREATE POLICY {table}_delete ON {table} FOR DELETE
                USING (current_setting('app.user_role', true) = 'admin');
        """
    return f"""
        DROP POLICY IF EXISTS {table}_read ON {table};
        DROP POLICY IF EXISTS {table}_insert ON {table};
        DROP POLICY IF EXISTS {table}_update ON {table};
        DROP POLICY IF EXISTS {table}_delete ON {table};
        ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY;
        ALTER TABLE {table} DISABLE ROW LEVEL SECURITY;
    """


class Migration(migrations.Migration):
    dependencies = [
        ("academics", "0015_alter_schoolsetting_value"),
        ("finance", "0013_feetype_kind"),
    ]

    operations = [
        migrations.CreateModel(
            name="RegistrationFeeRate",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                ("amount", models.DecimalField(decimal_places=3, max_digits=12, verbose_name="المبلغ")),
                (
                    "academic_year",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="registration_fee_rates",
                        to="academics.academicyear",
                        verbose_name="السنة الدراسية",
                    ),
                ),
                (
                    "school_class",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="registration_fee_rates",
                        to="academics.schoolclass",
                        verbose_name="الصف",
                    ),
                ),
            ],
            options={
                "verbose_name": "سعر تجديد قيد",
                "verbose_name_plural": "أسعار تجديد القيد",
            },
        ),
        migrations.AddConstraint(
            model_name="registrationfeerate",
            constraint=models.UniqueConstraint(
                condition=Q(school_class__isnull=True),
                fields=("academic_year",),
                name="reg_fee_unique_year_general",
            ),
        ),
        migrations.AddConstraint(
            model_name="registrationfeerate",
            constraint=models.UniqueConstraint(
                condition=Q(school_class__isnull=False),
                fields=("academic_year", "school_class"),
                name="reg_fee_unique_year_class",
            ),
        ),
        migrations.RunPython(migrate_registration_rates, migrations.RunPython.noop),
        migrations.RunSQL(rls(True), rls(False)),
    ]

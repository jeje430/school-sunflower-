from django.db import migrations

# قيم بداية يعدّلها المدير. منطق الدرجات يقرأ الجدول ولا يستعمل هذه الأسماء.
INITIAL_SETTINGS = (
    ("grading_mark_step", "0.5"),
    ("grading_absent_counts_as_zero", "1"),
    ("grading_late_window_days", "7"),
    ("grading_allow_missing_marks", "0"),
    ("grading_decimal_places", "2"),
    ("grading_rounding_mode", "half_up"),
)
INITIAL_TEMPLATE = "تذكير: درجات {section_name} مادة {subject_name} لشهر {month_name} لم تُسلَّم بعد. {teacher_name}"


def seed(apps, schema_editor):
    if schema_editor is not None:
        schema_editor.execute("SELECT set_config('app.user_role', 'admin', false)")
    Setting = apps.get_model("academics", "SchoolSetting")
    Template = apps.get_model("academics", "MarkReminderTemplate")
    for key, value in INITIAL_SETTINGS:
        Setting.objects.get_or_create(key=key, defaults={"value": value})
    if not Template.objects.exists():
        Template.objects.create(body=INITIAL_TEMPLATE)


class Migration(migrations.Migration):
    dependencies = [
        ("academics", "0010_mark_entry"),
    ]

    operations = [
        migrations.RunPython(seed, migrations.RunPython.noop),
    ]

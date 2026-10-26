from django.db import migrations

# بيانات بداية يعدّلها المدير. منطق الصحيفة يقرأ الجدول.
HEADER = "دولة ليبيا\nوزارة التربية والتعليم"
BLOCKS = "programs,evaluation,signoff"
NOTICE = "ولي الأمر {family_name}، صحيفة {student_name} لشهر {month} جاهزة في بوابة المدرسة."
CAP_KEY = "report_batch_row_cap"


def seed(apps, schema_editor):
    if schema_editor is not None:
        schema_editor.execute("SELECT set_config('app.user_role', 'admin', false)")
    Template = apps.get_model("academics", "ReportTemplate")
    Notice = apps.get_model("academics", "ReportNoticeTemplate")
    Setting = apps.get_model("academics", "SchoolSetting")
    if not Template.objects.exists():
        Template.objects.create(
            header_lines=HEADER,
            title="تقرير تقييم شهري",
            subject_heading="المواد الدراسية",
            final_heading="الدرجة النهائية",
            subject_heading_ltr="Subject",
            final_heading_ltr="Final Grade",
            evaluation_title="التقويم",
            show_evaluation=True,
            show_signoff=True,
            signoff_admin="الإدارة المدرسية",
            signoff_exams="منسقة الامتحانات",
            signoff_parent="ولي الامر",
            show_average=False,
            show_rank=False,
            block_order=BLOCKS,
            version=1,
        )
    if not Notice.objects.exists():
        Notice.objects.create(body=NOTICE)
    Setting.objects.get_or_create(key=CAP_KEY, defaults={"value": "40"})


class Migration(migrations.Migration):
    dependencies = [
        ("academics", "0012_report_sheet"),
    ]

    operations = [
        migrations.RunPython(seed, migrations.RunPython.noop),
    ]

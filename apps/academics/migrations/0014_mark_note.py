from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("academics", "0013_seed_report_sheet"),
    ]

    operations = [
        migrations.AddField(
            model_name="mark",
            name="note",
            field=models.TextField(blank=True, default="", verbose_name="ملاحظة"),
        ),
        migrations.AddField(
            model_name="evaluationmark",
            name="note",
            field=models.TextField(blank=True, default="", verbose_name="ملاحظة"),
        ),
    ]

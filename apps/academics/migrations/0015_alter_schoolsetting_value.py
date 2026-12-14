from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("academics", "0014_mark_note"),
    ]

    operations = [
        migrations.AlterField(
            model_name="schoolsetting",
            name="value",
            field=models.CharField(max_length=20000, verbose_name="القيمة"),
        ),
    ]

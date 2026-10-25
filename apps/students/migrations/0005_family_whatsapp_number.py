from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("students", "0004_audit_and_normalized_names"),
    ]

    operations = [
        migrations.AddField(
            model_name="family",
            name="whatsapp_number",
            field=models.CharField(blank=True, default="", max_length=20, verbose_name="واتساب العائلة"),
        ),
    ]

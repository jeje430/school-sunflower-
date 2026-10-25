from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("finance", "0004_remove_payment"),
    ]

    operations = [
        migrations.AlterField(
            model_name="installment",
            name="due_date",
            field=models.DateField(verbose_name="تاريخ الاستحقاق"),
        ),
    ]

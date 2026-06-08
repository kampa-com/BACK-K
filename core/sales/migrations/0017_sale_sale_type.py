from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('sales', '0016_saleitempackage'),
    ]

    operations = [
        migrations.AddField(
            model_name='sale',
            name='sale_type',
            field=models.CharField(
                choices=[('wholesale', 'Оптовая'), ('retail', 'Розничная')],
                default='wholesale',
                max_length=20,
                verbose_name='Тип продажи',
            ),
        ),
    ]

# Generated migration for adding payment_type field to Sale

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('sales', '0003_replace_counterparty_with_customer'),
    ]

    operations = [
        migrations.AddField(
            model_name='sale',
            name='payment_type',
            field=models.CharField(
                choices=[('cash', 'Наличные'), ('credit', 'Кредит')],
                default='cash',
                max_length=10,
                verbose_name='Тип оплаты'
            ),
        ),
    ]

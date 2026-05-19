# Generated migration for adding payment_type field to Purchase

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('purchases', '0005_migrate_confirmed_to_received'),
    ]

    operations = [
        migrations.AddField(
            model_name='purchase',
            name='payment_type',
            field=models.CharField(
                choices=[('cash', 'Наличные'), ('credit', 'Кредит')],
                default='cash',
                max_length=10,
                verbose_name='Тип оплаты'
            ),
        ),
    ]

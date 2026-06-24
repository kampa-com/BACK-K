from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0005_user_token_version'),
    ]

    operations = [
        migrations.AddField(
            model_name='user',
            name='agent_price_type',
            field=models.CharField(
                choices=[('vip', 'VIP цена'), ('regional', 'Региональная цена'), ('standard', 'Стандартная цена')],
                default='standard',
                max_length=20,
                verbose_name='Тип цены агента',
            ),
        ),
    ]

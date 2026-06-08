from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('sales', '0018_alter_sale_sale_type'),
    ]

    operations = [
        migrations.AddField(
            model_name='sale',
            name='retail_customer_name',
            field=models.CharField(blank=True, max_length=255, verbose_name='Имя розничного клиента'),
        ),
        migrations.AddField(
            model_name='sale',
            name='retail_customer_phone',
            field=models.CharField(blank=True, max_length=50, verbose_name='Телефон розничного клиента'),
        ),
    ]

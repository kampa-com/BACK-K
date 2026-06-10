from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('sales', '0020_alter_sale_retail_customer_name_and_more'),
    ]

    operations = [
        migrations.AddField(
            model_name='sale',
            name='payment_marked_amount',
            field=models.DecimalField(blank=True, decimal_places=2, max_digits=12, null=True, verbose_name='Сумма, указанная при отметке оплаты'),
        ),
    ]

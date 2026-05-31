from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('purchases', '0007_purchase_on_credit'),
    ]

    operations = [
        migrations.AddField(
            model_name='purchaseitem',
            name='accepted_quantity',
            field=models.DecimalField(decimal_places=2, default=0, max_digits=12, verbose_name='Принято'),
        ),
        migrations.AddField(
            model_name='purchaseitem',
            name='returned_quantity',
            field=models.DecimalField(decimal_places=2, default=0, max_digits=12, verbose_name='Возврат'),
        ),
    ]

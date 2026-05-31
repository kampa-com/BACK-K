from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('counterparties', '0007_debtentry'),
        ('purchases', '0009_supplierreturn_supplierreturnitem'),
    ]

    operations = [
        migrations.AlterField(
            model_name='debtentry',
            name='source_type',
            field=models.CharField(
                choices=[
                    ('sale', 'Продажа'),
                    ('purchase', 'Закупка'),
                    ('payment', 'Платеж'),
                    ('supplier_return', 'Возврат поставщику'),
                    ('manual', 'Ручная корректировка'),
                ],
                max_length=20,
                verbose_name='Источник',
            ),
        ),
    ]

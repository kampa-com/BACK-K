from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('products', '0004_productpackage'),
        ('sales', '0015_remove_driver_from_sale_delivery_cycle'),
    ]

    operations = [
        migrations.CreateModel(
            name='SaleItemPackage',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('package_quantity', models.DecimalField(decimal_places=2, max_digits=12, verbose_name='Количество упаковок')),
                ('package', models.ForeignKey(on_delete=models.deletion.PROTECT, related_name='sale_item_selections', to='products.productpackage', verbose_name='Упаковка')),
                ('sale_item', models.OneToOneField(on_delete=models.deletion.CASCADE, related_name='package_selection', to='sales.saleitem', verbose_name='Позиция продажи')),
            ],
            options={
                'verbose_name': 'Упаковка позиции продажи',
                'verbose_name_plural': 'Упаковки позиций продажи',
            },
        ),
    ]

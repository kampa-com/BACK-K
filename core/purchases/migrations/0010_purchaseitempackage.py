from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ('products', '0004_productpackage'),
        ('purchases', '0009_supplierreturn_supplierreturnitem'),
    ]

    operations = [
        migrations.CreateModel(
            name='PurchaseItemPackage',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('package_quantity', models.DecimalField(decimal_places=2, max_digits=12, verbose_name='Количество упаковок')),
                ('package', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='purchase_item_selections', to='products.productpackage', verbose_name='Упаковка')),
                ('purchase_item', models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, related_name='package_selection', to='purchases.purchaseitem', verbose_name='Позиция закупки')),
            ],
            options={
                'verbose_name': 'Упаковка позиции закупки',
                'verbose_name_plural': 'Упаковки позиций закупки',
            },
        ),
    ]

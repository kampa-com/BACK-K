from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('products', '0003_product_warehouse'),
    ]

    operations = [
        migrations.CreateModel(
            name='ProductPackage',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('name', models.CharField(max_length=100, verbose_name='Название упаковки')),
                ('code', models.CharField(blank=True, max_length=50, verbose_name='Код упаковки')),
                ('barcode', models.CharField(blank=True, max_length=100, verbose_name='Штрих-код упаковки')),
                ('units_count', models.DecimalField(decimal_places=2, max_digits=12, verbose_name='Количество базовых единиц')),
                ('purchase_price', models.DecimalField(decimal_places=2, default=0, max_digits=12, verbose_name='Цена закупки упаковки')),
                ('selling_price', models.DecimalField(decimal_places=2, default=0, max_digits=12, verbose_name='Цена продажи упаковки')),
                ('vip_price', models.DecimalField(decimal_places=2, default=0, max_digits=12, verbose_name='VIP цена упаковки')),
                ('regional_price', models.DecimalField(decimal_places=2, default=0, max_digits=12, verbose_name='Региональная цена упаковки')),
                ('is_active', models.BooleanField(default=True, verbose_name='Активна')),
                ('created_at', models.DateTimeField(auto_now_add=True, verbose_name='Дата создания')),
                ('updated_at', models.DateTimeField(auto_now=True, verbose_name='Дата обновления')),
                ('product', models.ForeignKey(on_delete=models.deletion.CASCADE, related_name='packages', to='products.product', verbose_name='Товар')),
            ],
            options={
                'verbose_name': 'Упаковка товара',
                'verbose_name_plural': 'Упаковки товаров',
                'ordering': ['name'],
                'unique_together': {('product', 'name')},
            },
        ),
    ]

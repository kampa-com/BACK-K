# Слияние веток миграций: master (weight_barcode_prefix) + nur (image_url).
# Обе ветвятся от 0005_barcodecache и добавляют независимые поля.
from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('products', '0006_add_weight_barcode_prefix'),
        ('products', '0006_product_image_url_barcodecache_image_url'),
    ]

    operations = []

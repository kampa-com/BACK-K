from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('products', '0005_barcodecache'),
    ]

    operations = [
        migrations.AddField(
            model_name='product',
            name='image_url',
            field=models.URLField(blank=True, max_length=500, verbose_name='Ссылка на изображение'),
        ),
        migrations.AddField(
            model_name='barcodecache',
            name='image_url',
            field=models.URLField(blank=True, max_length=500, verbose_name='Ссылка на изображение'),
        ),
    ]

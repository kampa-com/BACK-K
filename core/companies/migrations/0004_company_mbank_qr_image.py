from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('companies', '0003_add_mbank_phone'),
    ]

    operations = [
        migrations.AddField(
            model_name='company',
            name='mbank_qr_image',
            field=models.ImageField(blank=True, help_text='Скриншот QR-кода из приложения банка. Имеет приоритет над генерацией по номеру.', null=True, upload_to='companies/mbank_qr/', verbose_name='Фото QR-кода для оплаты'),
        ),
    ]

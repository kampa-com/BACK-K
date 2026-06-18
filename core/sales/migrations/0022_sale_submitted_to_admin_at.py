from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('sales', '0021_sale_payment_marked_amount'),
    ]

    operations = [
        migrations.AddField(
            model_name='sale',
            name='submitted_to_admin_at',
            field=models.DateTimeField(blank=True, null=True, verbose_name='Дата отправки админу'),
        ),
    ]

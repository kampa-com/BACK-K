from django.db import migrations, models


def migrate_sale_driver_deliveries(apps, schema_editor):
    Sale = apps.get_model('sales', 'Sale')
    Sale.objects.filter(delivery_responsible_type='driver').update(
        delivery_responsible_type='agent',
        assigned_driver=None,
    )


class Migration(migrations.Migration):

    dependencies = [
        ('sales', '0014_sale_payment_marked_at_sale_payment_marked_by_and_more'),
    ]

    operations = [
        migrations.RunPython(migrate_sale_driver_deliveries, migrations.RunPython.noop),
        migrations.AlterField(
            model_name='sale',
            name='delivery_responsible_type',
            field=models.CharField(
                choices=[('agent', 'Агент'), ('pickup', 'Самовывоз клиентом')],
                default='agent',
                max_length=20,
                verbose_name='Ответственный за доставку',
            ),
        ),
    ]

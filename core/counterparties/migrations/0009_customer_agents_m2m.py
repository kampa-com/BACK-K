from django.conf import settings
from django.db import migrations, models


def copy_customer_agent_to_agents(apps, schema_editor):
    Customer = apps.get_model('counterparties', 'Customer')
    through = Customer.agents.through
    rows = []
    for customer in Customer.objects.exclude(agent_id__isnull=True).only('id', 'agent_id'):
        rows.append(through(customer_id=customer.id, user_id=customer.agent_id))
    if rows:
        through.objects.bulk_create(rows, ignore_conflicts=True)


class Migration(migrations.Migration):

    dependencies = [
        ('counterparties', '0008_debtentry_supplier_return'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AlterField(
            model_name='customer',
            name='agent',
            field=models.ForeignKey(blank=True, null=True, on_delete=models.SET_NULL, related_name='primary_assigned_customers', to=settings.AUTH_USER_MODEL, verbose_name='?????'),
        ),
        migrations.AddField(
            model_name='customer',
            name='agents',
            field=models.ManyToManyField(blank=True, related_name='assigned_customers', to=settings.AUTH_USER_MODEL, verbose_name='??????'),
        ),
        migrations.RunPython(copy_customer_agent_to_agents, migrations.RunPython.noop),
    ]

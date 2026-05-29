from decimal import Decimal

from django.conf import settings
from django.db import migrations, models
from django.db.models import Sum


def backfill_debt_entries(apps, schema_editor):
    Customer = apps.get_model('counterparties', 'Customer')
    Supplier = apps.get_model('counterparties', 'Supplier')
    DebtEntry = apps.get_model('counterparties', 'DebtEntry')
    Sale = apps.get_model('sales', 'Sale')
    Purchase = apps.get_model('purchases', 'Purchase')
    Payment = apps.get_model('finance', 'Payment')

    DebtEntry.objects.all().delete()

    for sale in Sale.objects.filter(customer_id__isnull=False, total_amount__gt=0):
        DebtEntry.objects.create(
            date=sale.date,
            company_id=sale.company_id,
            customer_id=sale.customer_id,
            source_type='sale',
            source_id=sale.id,
            direction='increase',
            amount=sale.total_amount,
            note=f'Продажа {sale.number}',
            created_by_id=sale.created_by_id,
        )

    for purchase in Purchase.objects.filter(supplier_id__isnull=False, total_amount__gt=0):
        DebtEntry.objects.create(
            date=purchase.date,
            company_id=purchase.company_id,
            supplier_id=purchase.supplier_id,
            source_type='purchase',
            source_id=purchase.id,
            direction='increase',
            amount=purchase.total_amount,
            note=f'Закупка {purchase.number}',
            created_by_id=purchase.created_by_id,
        )

    for payment in Payment.objects.select_related('sale__customer', 'purchase__supplier'):
        if payment.sale_id and payment.sale and payment.sale.customer_id:
            DebtEntry.objects.create(
                date=payment.date,
                company_id=payment.company_id,
                customer_id=payment.sale.customer_id,
                source_type='payment',
                source_id=payment.id,
                direction='decrease',
                amount=payment.amount,
                note=payment.note or f'Оплата по продаже {payment.sale.number}',
                created_by_id=payment.created_by_id,
            )
        elif payment.purchase_id and payment.purchase and payment.purchase.supplier_id:
            DebtEntry.objects.create(
                date=payment.date,
                company_id=payment.company_id,
                supplier_id=payment.purchase.supplier_id,
                source_type='payment',
                source_id=payment.id,
                direction='decrease',
                amount=payment.amount,
                note=payment.note or f'Оплата по закупке {payment.purchase.number}',
                created_by_id=payment.created_by_id,
            )

    for customer in Customer.objects.all():
        totals = DebtEntry.objects.filter(customer_id=customer.id).values('direction').annotate(total=Sum('amount'))
        amounts = {row['direction']: row['total'] for row in totals}
        customer.balance = (amounts.get('increase') or Decimal('0.00')) - (amounts.get('decrease') or Decimal('0.00'))
        customer.save(update_fields=['balance'])

    for supplier in Supplier.objects.all():
        totals = DebtEntry.objects.filter(supplier_id=supplier.id).values('direction').annotate(total=Sum('amount'))
        amounts = {row['direction']: row['total'] for row in totals}
        supplier.balance = (amounts.get('increase') or Decimal('0.00')) - (amounts.get('decrease') or Decimal('0.00'))
        supplier.save(update_fields=['balance'])


class Migration(migrations.Migration):

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ('companies', '0001_initial'),
        ('counterparties', '0006_customer_price_type'),
        ('finance', '0003_financetransaction_source_id_and_more'),
        ('purchases', '0007_purchase_on_credit'),
        ('sales', '0015_remove_driver_from_sale_delivery_cycle'),
    ]

    operations = [
        migrations.CreateModel(
            name='DebtEntry',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('date', models.DateField(verbose_name='Дата')),
                ('source_type', models.CharField(choices=[('sale', 'Продажа'), ('purchase', 'Закупка'), ('payment', 'Платеж'), ('manual', 'Ручная корректировка')], max_length=20, verbose_name='Источник')),
                ('source_id', models.PositiveIntegerField(blank=True, null=True, verbose_name='ID источника')),
                ('direction', models.CharField(choices=[('increase', 'Увеличение долга'), ('decrease', 'Погашение долга')], max_length=20, verbose_name='Направление')),
                ('amount', models.DecimalField(decimal_places=2, max_digits=12, verbose_name='Сумма')),
                ('note', models.TextField(blank=True, verbose_name='Примечание')),
                ('created_at', models.DateTimeField(auto_now_add=True, verbose_name='Дата создания')),
                ('updated_at', models.DateTimeField(auto_now=True, verbose_name='Дата обновления')),
                ('company', models.ForeignKey(on_delete=models.deletion.CASCADE, related_name='debt_entries', to='companies.company', verbose_name='Компания')),
                ('created_by', models.ForeignKey(null=True, on_delete=models.deletion.SET_NULL, related_name='created_debt_entries', to=settings.AUTH_USER_MODEL, verbose_name='Создатель')),
                ('customer', models.ForeignKey(blank=True, null=True, on_delete=models.deletion.CASCADE, related_name='debt_entries', to='counterparties.customer', verbose_name='Клиент')),
                ('supplier', models.ForeignKey(blank=True, null=True, on_delete=models.deletion.CASCADE, related_name='debt_entries', to='counterparties.supplier', verbose_name='Поставщик')),
            ],
            options={
                'verbose_name': 'История долга',
                'verbose_name_plural': 'История долгов',
                'ordering': ['-date', '-created_at'],
            },
        ),
        migrations.AddConstraint(
            model_name='debtentry',
            constraint=models.CheckConstraint(condition=models.Q(amount__gt=0), name='debt_entry_amount_positive'),
        ),
        migrations.AddConstraint(
            model_name='debtentry',
            constraint=models.CheckConstraint(
                condition=(
                    (models.Q(customer__isnull=False) & models.Q(supplier__isnull=True)) |
                    (models.Q(customer__isnull=True) & models.Q(supplier__isnull=False))
                ),
                name='debt_entry_exactly_one_counterparty',
            ),
        ),
        migrations.RunPython(backfill_debt_entries, migrations.RunPython.noop),
    ]

# Слияние веток миграций: master (alter status) + nur (cash_received, alter payment_type).
# Обе ветвятся от 0023_sale_cashier и меняют независимые поля модели Sale.
from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('sales', '0024_alter_sale_status'),
        ('sales', '0024_sale_cash_received_alter_sale_payment_type'),
    ]

    operations = []

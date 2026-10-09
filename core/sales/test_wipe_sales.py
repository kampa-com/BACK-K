from datetime import date
from decimal import Decimal
from io import StringIO

from django.core.management import call_command

from finance.models import CashShift, FinanceTransaction, Payment
from products.models import Product
from sales.models import Sale
from utils.testing import TenantApiTestCase
from warehouses.models import Stock, StockMovement


class WipeSalesCommandTests(TenantApiTestCase):
    def setUp(self):
        super().setUp()
        Stock.objects.update_or_create(
            product=self.product, warehouse=self.warehouse, defaults={'quantity': Decimal('50.00')},
        )
        shift = CashShift.objects.create(
            cashbox=self.cashbox, company=self.company, cashier=self.cashier, status='open', opening_amount=0,
        )
        self.auth(self.cashier)
        created = self.client.post('/api/v1/sales/', {
            'date': date.today().isoformat(), 'sale_type': 'retail', 'on_credit': True,
            'items': [{'product': self.product.id, 'quantity': '3', 'price': '10.00'}],
        }, format='json')
        self.assertEqual(created.status_code, 201, created.data)
        paid = self.client.post(f'/api/v1/sales/{created.data["id"]}/pay/', {
            'payments': [{'method': 'cash', 'amount': '30.00', 'cashbox': self.cashbox.id}],
            'complete_sale': True, 'shift': shift.id,
        }, format='json')
        self.assertEqual(paid.status_code, 200, paid.data)

    def run_command(self, *args):
        out = StringIO()
        call_command('wipe_sales', *args, stdout=out)
        return out.getvalue()

    def stock(self):
        return Stock.objects.get(product=self.product, warehouse=self.warehouse).quantity

    def test_without_yes_nothing_is_deleted(self):
        output = self.run_command()

        self.assertIn('Продаж: 1', output)
        self.assertEqual(Sale.objects.count(), 1)
        self.assertEqual(Payment.objects.count(), 1)

    def test_yes_removes_sales_payments_and_movements_but_keeps_the_rest(self):
        self.run_command('--yes')

        self.assertEqual(Sale.objects.count(), 0)
        self.assertEqual(Payment.objects.count(), 0)
        self.assertEqual(FinanceTransaction.objects.count(), 0)
        self.assertFalse(StockMovement.objects.filter(reference_type='sale').exists())
        self.assertTrue(Product.objects.filter(id=self.product.id).exists())
        self.assertTrue(CashShift.objects.exists())
        self.assertEqual(self.stock(), Decimal('47.00'))

    def test_restore_stock_returns_sold_items_to_warehouse(self):
        self.run_command('--yes', '--restore-stock')

        self.assertEqual(self.stock(), Decimal('50.00'))
        self.assertEqual(Sale.objects.count(), 0)

    def test_other_company_is_left_alone(self):
        self.run_command('--yes', '--company-id', str(self.company.id + 999))

        self.assertEqual(Sale.objects.count(), 1)

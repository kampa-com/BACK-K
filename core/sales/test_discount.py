"""Скидка на чек: кассир вводит сумму в сомах, она уменьшает итог, видна в чеке и в отчётах."""
from datetime import date
from decimal import Decimal

from finance.models import CashShift
from sales.models import Sale
from sales.printing import format_receipt_text
from utils.testing import TenantApiTestCase
from warehouses.models import Stock


class SaleDiscountTests(TenantApiTestCase):
    def setUp(self):
        super().setUp()
        Stock.objects.update_or_create(
            product=self.product, warehouse=self.warehouse, defaults={'quantity': Decimal('50.00')},
        )
        self.shift = CashShift.objects.create(
            cashbox=self.cashbox, company=self.company, cashier=self.cashier, status='open', opening_amount=0,
        )
        self.auth(self.cashier)

    def create_check(self, discount=None, quantity='4', price='300.00'):
        body = {
            'date': date.today().isoformat(),
            'sale_type': 'retail',
            'on_credit': True,
            'items': [{'product': self.product.id, 'quantity': quantity, 'price': price}],
        }
        if discount is not None:
            body['discount_amount'] = discount
        return self.client.post('/api/v1/sales/', body, format='json')

    def pay(self, sale_id, amount):
        return self.client.post(f'/api/v1/sales/{sale_id}/pay/', {
            'payments': [{'method': 'cash', 'amount': amount, 'cashbox': self.cashbox.id}],
            'complete_sale': True,
            'shift': self.shift.id,
        }, format='json')

    def test_discount_is_subtracted_from_total(self):
        response = self.create_check(discount='200')

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data['subtotal'], '1200.00')
        self.assertEqual(response.data['discount_amount'], '200.00')
        self.assertEqual(response.data['total_amount'], '1000.00')

    def test_without_discount_total_is_unchanged(self):
        response = self.create_check()

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data['discount_amount'], '0.00')
        self.assertEqual(response.data['total_amount'], '1200.00')

    def test_check_is_paid_with_discounted_amount(self):
        sale_id = self.create_check(discount='200').data['id']

        response = self.pay(sale_id, '1000.00')

        self.assertEqual(response.status_code, 200, response.data)
        sale = Sale.objects.get(id=sale_id)
        self.assertEqual(sale.paid_amount, Decimal('1000.00'))
        self.assertEqual(sale.balance, Decimal('0.00'))

    def test_discount_larger_than_check_is_rejected(self):
        response = self.create_check(discount='1500')

        self.assertEqual(response.status_code, 400)
        self.assertIn('Скидка больше суммы чека', str(response.data['errors']['discount_amount']))
        self.assertFalse(Sale.objects.exists())

    def test_negative_discount_is_rejected(self):
        response = self.create_check(discount='-50')

        self.assertEqual(response.status_code, 400)
        self.assertIn('discount_amount', response.data['errors'])

    def test_receipt_shows_sum_discount_and_total(self):
        sale = Sale.objects.get(id=self.create_check(discount='200').data['id'])

        text = format_receipt_text(sale, 42)

        self.assertIn('Сумма:', text)
        self.assertIn('Скидка:', text)
        self.assertIn('-200.00 сом', text)
        self.assertIn('1,000.00 сом', text)

    def test_receipt_without_discount_has_no_discount_line(self):
        sale = Sale.objects.get(id=self.create_check().data['id'])

        self.assertNotIn('Скидка', format_receipt_text(sale, 42))

    def test_pay_response_receipt_contains_discount(self):
        sale_id = self.create_check(discount='200').data['id']

        response = self.pay(sale_id, '1000.00')

        self.assertIn('Скидка:', response.data['receipt_text'])

    def test_shift_report_counts_discounts(self):
        self.pay(self.create_check(discount='200').data['id'], '1000.00')
        self.pay(self.create_check().data['id'], '1200.00')

        report = self.client.get(f'/api/v1/cash-shifts/{self.shift.id}/x_report/').data

        self.assertEqual(Decimal(report['discount_total']), Decimal('200.00'))
        self.assertEqual(report['discount_receipts'], 1)
        self.assertEqual(Decimal(report['total_revenue']), Decimal('2200.00'))

    def test_sales_and_profit_reports_show_discount(self):
        self.pay(self.create_check(discount='200').data['id'], '1000.00')
        self.auth(self.manager)

        sales = self.client.get('/api/v1/reports/sales/').data
        profit = self.client.get('/api/v1/reports/profit/').data

        self.assertEqual(Decimal(sales['summary']['discount_amount']), Decimal('200.00'))
        self.assertEqual(Decimal(sales['summary']['total_amount']), Decimal('1000.00'))
        document = sales['documents']['results'][0]
        self.assertEqual(Decimal(document['discount_amount']), Decimal('200.00'))
        # Выручка по товарам 1200, скидка 200, себестоимость 4 × 10 = 40 → прибыль 960.
        self.assertEqual(Decimal(profit['summary']['discount']), Decimal('200.00'))
        self.assertEqual(Decimal(profit['summary']['profit']), Decimal('960.00'))

    def test_return_from_discounted_check_refunds_what_was_paid(self):
        sale_id = self.create_check(discount='200').data['id']
        self.pay(sale_id, '1000.00')
        self.auth(self.manager)

        response = self.client.post('/api/v1/sale-returns/', {
            'sale': sale_id,
            'date': date.today().isoformat(),
            'resolution': 'restock',
            'items': [{'product': self.product.id, 'quantity': '1'}],
        }, format='json')

        self.assertEqual(response.status_code, 201, response.data)
        # 300 × (1000 / 1200) = 250
        self.assertEqual(Decimal(response.data['total_amount']), Decimal('250.00'))

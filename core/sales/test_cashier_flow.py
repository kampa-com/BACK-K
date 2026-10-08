"""Кассовый поток: создать розничный чек, затем оплатить его через /pay/ (как делает касса)."""
from datetime import date
from decimal import Decimal

from finance.models import CashShift, Payment
from sales.models import Sale
from utils.testing import TenantApiTestCase
from warehouses.models import Stock


class CashierCheckoutFlowTests(TenantApiTestCase):
    def setUp(self):
        super().setUp()
        Stock.objects.update_or_create(
            product=self.product, warehouse=self.warehouse, defaults={'quantity': Decimal('50.00')},
        )
        self.shift = CashShift.objects.create(
            cashbox=self.cashbox, company=self.company, cashier=self.cashier, status='open', opening_amount=0,
        )
        self.auth(self.cashier)

    def create_check(self, price='12.00', quantity='1'):
        response = self.client.post('/api/v1/sales/', {
            'date': date.today().isoformat(),
            'sale_type': 'retail',
            'on_credit': True,
            'items': [{'product': self.product.id, 'quantity': quantity, 'price': price}],
        }, format='json')
        self.assertEqual(response.status_code, 201, response.data)
        return response.data['id']

    def pay(self, sale_id, lines, **extra):
        body = {'payments': lines, 'complete_sale': True, 'shift': self.shift.id, **extra}
        return self.client.post(f'/api/v1/sales/{sale_id}/pay/', body, format='json')

    def cash(self, amount):
        return {'method': 'cash', 'amount': amount, 'cashbox': self.cashbox.id}

    def test_check_is_created_and_then_paid_through_pay(self):
        sale_id = self.create_check()

        response = self.pay(sale_id, [self.cash('12.00')])

        self.assertEqual(response.status_code, 200, response.data)
        payment = Payment.objects.get(sale_id=sale_id)
        self.assertEqual((payment.amount, payment.method, payment.shift_id), (Decimal('12.00'), 'cash', self.shift.id))
        sale = Sale.objects.get(pk=sale_id)
        self.assertEqual((sale.status, sale.paid_amount), ('completed', Decimal('12.00')))

    def test_stock_is_written_off_once(self):
        sale_id = self.create_check(quantity='3')

        self.pay(sale_id, [self.cash('36.00')])

        self.assertEqual(Stock.objects.get(product=self.product, warehouse=self.warehouse).quantity, Decimal('47.00'))

    def test_second_payment_for_same_check_is_rejected(self):
        sale_id = self.create_check()
        self.assertEqual(self.pay(sale_id, [self.cash('12.00')]).status_code, 200)

        response = self.pay(sale_id, [self.cash('12.00')])

        self.assertEqual(response.status_code, 400)
        self.assertEqual(Payment.objects.filter(sale_id=sale_id).count(), 1)

    def test_overpayment_is_rejected_and_records_nothing(self):
        sale_id = self.create_check()

        response = self.pay(sale_id, [self.cash('12.01')])

        self.assertEqual(response.status_code, 400)
        self.assertFalse(Payment.objects.filter(sale_id=sale_id).exists())

    def test_mixed_payment_splits_between_methods(self):
        sale_id = self.create_check(price='100.00')

        response = self.pay(sale_id, [
            self.cash('40.00'),
            {'method': 'qr_mbank', 'amount': '60.00', 'cashbox': self.cashbox.id},
        ])

        self.assertEqual(response.status_code, 200, response.data)
        methods = dict(Payment.objects.filter(sale_id=sale_id).values_list('method', 'amount'))
        self.assertEqual(methods, {'cash': Decimal('40.00'), 'qr_mbank': Decimal('60.00')})

    def test_partial_payments_add_up_and_cannot_exceed_total(self):
        sale_id = self.create_check(price='100.00')

        self.assertEqual(self.pay(sale_id, [self.cash('30.00')], complete_sale=False).status_code, 200)
        self.assertEqual(self.pay(sale_id, [self.cash('80.00')]).status_code, 400)
        self.assertEqual(self.pay(sale_id, [self.cash('70.00')]).status_code, 200)

        self.assertEqual(Sale.objects.get(pk=sale_id).paid_amount, Decimal('100.00'))

    def test_shift_cash_total_includes_the_payment(self):
        sale_id = self.create_check(price='250.00')

        self.pay(sale_id, [self.cash('250.00')])

        total = sum(Payment.objects.filter(shift=self.shift).values_list('amount', flat=True))
        self.assertEqual(total, Decimal('250.00'))

    def test_paying_unknown_or_foreign_check_is_not_found(self):
        self.assertEqual(self.pay(999999, [self.cash('1.00')]).status_code, 404)

    def test_garbage_payment_bodies_never_500(self):
        sale_id = self.create_check()
        bad_lines = [
            [], [{}], [{'method': 'cash'}], [{'method': 'nope', 'amount': '1', 'cashbox': self.cashbox.id}],
            [{'method': 'cash', 'amount': '-5', 'cashbox': self.cashbox.id}],
            [{'method': 'cash', 'amount': 'NaN', 'cashbox': self.cashbox.id}],
            [{'method': 'cash', 'amount': '1', 'cashbox': 999999}],
            'text', None,
        ]
        for lines in bad_lines:
            response = self.pay(sale_id, lines)
            self.assertLess(response.status_code, 500, (lines, response.status_code))
            self.assertGreaterEqual(response.status_code, 400, lines)
        self.assertFalse(Payment.objects.filter(sale_id=sale_id).exists())

    def test_cancelled_check_cannot_be_paid(self):
        sale_id = self.create_check()
        Sale.objects.filter(pk=sale_id).update(status='cancelled')

        self.assertEqual(self.pay(sale_id, [self.cash('12.00')]).status_code, 400)

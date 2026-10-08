"""Текст чека для печати на кассе: в ответе оплаты и отдельным адресом для повторной печати."""
from datetime import date, datetime, timezone as dt_timezone
from decimal import Decimal

from django.test import override_settings

from companies.models import Company
from finance.models import CashShift
from sales.models import Sale
from sales.printing import format_receipt_text, parse_receipt_width
from utils.testing import TenantApiTestCase
from warehouses.models import Stock


class ReceiptTextTests(TenantApiTestCase):
    def setUp(self):
        super().setUp()
        Stock.objects.update_or_create(
            product=self.product, warehouse=self.warehouse, defaults={'quantity': Decimal('50.00')},
        )
        self.shift = CashShift.objects.create(
            cashbox=self.cashbox, company=self.company, cashier=self.cashier, status='open', opening_amount=0,
        )
        self.auth(self.cashier)

    def checkout(self, **extra):
        created = self.client.post('/api/v1/sales/', {
            'date': date.today().isoformat(), 'sale_type': 'retail', 'on_credit': True,
            'items': [{'product': self.product.id, 'quantity': '2', 'price': '150.00'}],
        }, format='json')
        self.assertEqual(created.status_code, 201, created.data)
        sale_id = created.data['id']
        response = self.client.post(f'/api/v1/sales/{sale_id}/pay/', {
            'payments': [{'method': 'cash', 'amount': '300.00', 'cashbox': self.cashbox.id}],
            'complete_sale': True, 'shift': self.shift.id, **extra,
        }, format='json')
        return sale_id, response

    def test_pay_response_contains_ready_receipt(self):
        sale_id, response = self.checkout()

        self.assertEqual(response.status_code, 200, response.data)
        text = response.data['receipt_text']
        self.assertIn(Sale.objects.get(pk=sale_id).number, text)
        self.assertIn(self.product.name[:20], text)
        self.assertIn('300.00', text)
        self.assertIn(self.company.name.upper(), text)
        self.assertIn('ИТОГО', text)

    def test_default_width_is_32_chars_and_width_option_is_respected(self):
        _, default = self.checkout()
        self.assertLessEqual(max(len(line) for line in default.data['receipt_text'].splitlines()), 32)

        sale_id, wide = self.checkout(receipt_width=48)
        lines = wide.data['receipt_text'].splitlines()
        self.assertLessEqual(max(len(line) for line in lines), 48)
        self.assertTrue(any(len(line) > 32 for line in lines))

    def test_garbage_width_falls_back_to_default(self):
        for bad in ('abc', -5, 0, 5, 9999, None, [], {}, '1e3'):
            self.assertEqual(parse_receipt_width(bad), 32, bad)
        self.assertEqual(parse_receipt_width('48'), 48)
        self.assertEqual(parse_receipt_width(24), 24)
        self.assertEqual(parse_receipt_width(64), 64)

    def test_garbage_width_in_request_never_breaks_payment(self):
        for bad in ('abc', -1, 10 ** 9, None, [1]):
            sale_id, response = self.checkout(receipt_width=bad)
            self.assertEqual(response.status_code, 200, (bad, response.data))
            self.assertTrue(response.data['receipt_text'])

    def test_partial_payment_without_completion_has_no_receipt(self):
        created = self.client.post('/api/v1/sales/', {
            'date': date.today().isoformat(), 'sale_type': 'retail', 'on_credit': True,
            'items': [{'product': self.product.id, 'quantity': '1', 'price': '100.00'}],
        }, format='json')
        Sale.objects.filter(pk=created.data['id']).update(status='draft')

        response = self.client.post(f"/api/v1/sales/{created.data['id']}/pay/", {
            'payments': [{'method': 'cash', 'amount': '40.00', 'cashbox': self.cashbox.id}],
            'complete_sale': False, 'shift': self.shift.id,
        }, format='json')

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['receipt_text'], '')

    def test_receipt_endpoint_returns_same_text_for_reprint(self):
        sale_id, paid = self.checkout()

        response = self.client.get(f'/api/v1/sales/{sale_id}/receipt/')

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['receipt_text'], paid.data['receipt_text'])
        self.assertEqual(response.data['number'], Sale.objects.get(pk=sale_id).number)

    def test_receipt_endpoint_width_and_garbage_width(self):
        sale_id, _ = self.checkout()

        wide = self.client.get(f'/api/v1/sales/{sale_id}/receipt/', {'width': '48'})
        junk = self.client.get(f'/api/v1/sales/{sale_id}/receipt/', {'width': 'zzz'})

        self.assertTrue(any(len(line) > 32 for line in wide.data['receipt_text'].splitlines()))
        self.assertLessEqual(max(len(line) for line in junk.data['receipt_text'].splitlines()), 32)

    def test_cancelled_sale_has_no_receipt(self):
        sale_id, _ = self.checkout()
        Sale.objects.filter(pk=sale_id).update(status='cancelled')

        self.assertEqual(self.client.get(f'/api/v1/sales/{sale_id}/receipt/').status_code, 400)

    def test_foreign_company_receipt_is_not_found(self):
        other = Company.objects.create(name='Чужая')
        foreign = Sale.objects.create(
            number='X-1', date=date.today(), company=other, created_by=self.manager,
            warehouse=self.warehouse, status='completed',
        )

        self.assertEqual(self.client.get(f'/api/v1/sales/{foreign.id}/receipt/').status_code, 404)

    def test_anonymous_and_garbage_ids(self):
        self.client.force_authenticate(None)
        self.assertEqual(self.client.get('/api/v1/sales/1/receipt/').status_code, 401)
        self.auth(self.cashier)
        for value in ('abc', '-1', '0', '99999999999999999999'):
            self.assertLess(self.client.get(f'/api/v1/sales/{value}/receipt/').status_code, 500, value)

    @override_settings(TIME_ZONE='Asia/Bishkek', USE_TZ=True)
    def test_receipt_time_is_local_not_utc(self):
        sale_id, _ = self.checkout()
        # 10:00 UTC = 16:00 в Бишкеке (UTC+6).
        Sale.objects.filter(pk=sale_id).update(created_at=datetime(2026, 10, 8, 10, 0, tzinfo=dt_timezone.utc))

        text = format_receipt_text(Sale.objects.get(pk=sale_id))

        self.assertIn('08.10.2026 16:00', text)
        self.assertNotIn('08.10.2026 10:00', text)

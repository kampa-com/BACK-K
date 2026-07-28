"""
Тесты для кассовых смен (POS Shift) и составной оплаты чека (Mixed Payment).
"""
from datetime import date
from decimal import Decimal

from rest_framework import status
from rest_framework.test import APITestCase

from accounts.models import User
from companies.models import Company
from finance.models import Cashbox, CashShift, CashOperation, Payment
from finance.shift_report import build_shift_report
from sales.models import Sale, SaleItem
from products.models import Product
from warehouses.models import Warehouse, Stock


class CashShiftAPITests(APITestCase):
    """Тесты открытия/закрытия кассовой смены и X/Z отчётов."""

    def setUp(self):
        self.company = Company.objects.create(name='Тест Шифт')
        self.cashier = User.objects.create_user(
            email='cashier@test.kg', password='Pass1234!',
            first_name='Айгуль', last_name='Кассир',
            role='cashier', company=self.company,
        )
        self.manager = User.objects.create_user(
            email='manager@test.kg', password='Pass1234!',
            first_name='Asan', last_name='Manager',
            role='manager', company=self.company,
        )
        self.cashbox = Cashbox.objects.create(
            name='Касса 1', company=self.company, type='cash', created_by=self.cashier
        )

    def test_open_shift(self):
        """Кассир может открыть смену с начальным фондом."""
        self.client.force_authenticate(user=self.cashier)
        response = self.client.post('/api/v1/cash-shifts/open/', {
            'cashbox': self.cashbox.id,
            'opening_amount': '5000.00',
            'opening_note': 'Утренняя смена',
        })
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(response.data['status'], 'open')
        self.assertEqual(Decimal(response.data['opening_amount']), Decimal('5000.00'))

    def test_cannot_open_two_shifts_same_cashbox(self):
        """Нельзя открыть вторую смену на той же кассе."""
        CashShift.objects.create(
            cashbox=self.cashbox, company=self.company, cashier=self.cashier, status='open', opening_amount=1000
        )
        self.client.force_authenticate(user=self.cashier)
        response = self.client.post('/api/v1/cash-shifts/open/', {
            'cashbox': self.cashbox.id,
            'opening_amount': '2000.00',
        })
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_get_current_shift(self):
        """Кассир получает свою текущую смену."""
        shift = CashShift.objects.create(
            cashbox=self.cashbox, company=self.company, cashier=self.cashier, status='open', opening_amount=3000
        )
        self.client.force_authenticate(user=self.cashier)
        response = self.client.get('/api/v1/cash-shifts/current/')
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['id'], shift.id)

    def test_x_report(self):
        """X-отчёт возвращает данные текущей смены."""
        shift = CashShift.objects.create(
            cashbox=self.cashbox, company=self.company, cashier=self.cashier, status='open', opening_amount=3000
        )
        self.client.force_authenticate(user=self.cashier)
        response = self.client.get(f'/api/v1/cash-shifts/{shift.id}/x_report/')
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertIn('total_revenue', response.data)
        self.assertIn('expected_in_drawer', response.data)

    def test_close_shift_with_discrepancy(self):
        """Закрытие смены с расхождением (недостача)."""
        shift = CashShift.objects.create(
            cashbox=self.cashbox, company=self.company, cashier=self.cashier, status='open', opening_amount=5000
        )
        self.client.force_authenticate(user=self.cashier)
        response = self.client.post(f'/api/v1/cash-shifts/{shift.id}/close/', {
            'closing_amount_actual': '4800.00',
            'closing_note': 'Размен был, немного не хватает.',
        })
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['shift']['status'], 'closed')
        # Недостача: 4800 - 5000 = -200
        self.assertEqual(Decimal(response.data['shift']['discrepancy']), Decimal('-200.00'))
        self.assertEqual(response.data['shift']['discrepancy_type'], 'shortage')

    def test_cashier_cannot_close_others_shift(self):
        """Кассир не может закрыть чужую смену."""
        other_cashier = User.objects.create_user(
            email='other@test.kg', password='Pass1234!',
            first_name='Другой', last_name='Кассир',
            role='cashier', company=self.company,
        )
        shift = CashShift.objects.create(
            cashbox=self.cashbox, company=self.company, cashier=other_cashier, status='open', opening_amount=1000
        )
        self.client.force_authenticate(user=self.cashier)
        response = self.client.post(f'/api/v1/cash-shifts/{shift.id}/close/', {
            'closing_amount_actual': '1000.00',
        })
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)


class CashOperationAPITests(APITestCase):
    """Тесты операций внесения и выемки наличных."""

    def setUp(self):
        self.company = Company.objects.create(name='Тест Операции')
        self.cashier = User.objects.create_user(
            email='cashier2@test.kg', password='Pass1234!',
            first_name='Кассир', last_name='Тест',
            role='cashier', company=self.company,
        )
        self.cashbox = Cashbox.objects.create(
            name='Касса 2', company=self.company, type='cash', created_by=self.cashier
        )
        self.shift = CashShift.objects.create(
            cashbox=self.cashbox, company=self.company, cashier=self.cashier, status='open', opening_amount=1000
        )

    def test_deposit_increases_expected(self):
        """Внесение денег учитывается в X-отчёте."""
        self.client.force_authenticate(user=self.cashier)
        response = self.client.post('/api/v1/cash-operations/', {
            'shift': self.shift.id,
            'cashbox': self.cashbox.id,
            'operation_type': 'deposit',
            'amount': '500.00',
            'note': 'Размен от директора',
        })
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)

        report = build_shift_report(self.shift)
        # 1000 (opening) + 500 (deposit) = 1500 expected
        self.assertEqual(Decimal(report['expected_in_drawer']), Decimal('1500.00'))

    def test_withdrawal_decreases_expected(self):
        """Выемка денег уменьшает ожидаемый остаток."""
        self.client.force_authenticate(user=self.cashier)
        self.client.post('/api/v1/cash-operations/', {
            'shift': self.shift.id,
            'cashbox': self.cashbox.id,
            'operation_type': 'withdrawal',
            'amount': '300.00',
            'note': 'Инкассация директором',
        })
        report = build_shift_report(self.shift)
        # 1000 - 300 = 700
        self.assertEqual(Decimal(report['expected_in_drawer']), Decimal('700.00'))

    def test_cannot_add_operation_to_closed_shift(self):
        """Нельзя добавлять операции в закрытую смену."""
        self.shift.status = 'closed'
        self.shift.save()
        self.client.force_authenticate(user=self.cashier)
        response = self.client.post('/api/v1/cash-operations/', {
            'shift': self.shift.id,
            'cashbox': self.cashbox.id,
            'operation_type': 'deposit',
            'amount': '100.00',
        })
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)


class MixedPaymentAPITests(APITestCase):
    """Тесты составной оплаты чека (Mixed Payment)."""

    def setUp(self):
        self.company = Company.objects.create(name='Тест Касса')
        self.cashier = User.objects.create_user(
            email='cashier3@test.kg', password='Pass1234!',
            first_name='Кассир', last_name='Смешанный',
            role='cashier', company=self.company,
        )
        self.cashbox_cash = Cashbox.objects.create(
            name='Наличные', company=self.company, type='cash', created_by=self.cashier
        )
        self.cashbox_card = Cashbox.objects.create(
            name='Терминал', company=self.company, type='bank', created_by=self.cashier
        )
        self.warehouse = Warehouse.objects.create(
            name='Склад', company=self.company, created_by=self.cashier
        )
        self.product = Product.objects.create(
            name='Товар', sku='SKU-001', company=self.company,
            selling_price=Decimal('1500.00'), created_by=self.cashier,
        )
        Stock.objects.create(
            product=self.product, warehouse=self.warehouse, quantity=10
        )
        self.sale = Sale.objects.create(
            date=date.today(),
            company=self.company,
            warehouse=self.warehouse,
            cashier=self.cashier,
            sale_type='retail',
            payment_type='cash',
            delivery_responsible_type='pickup',
            status='confirmed',
            created_by=self.cashier,
        )
        SaleItem.objects.create(
            sale=self.sale,
            product=self.product,
            quantity=1,
            price=Decimal('1500.00'),
        )
        self.sale.calculate_total()

    def test_single_payment_closes_sale(self):
        """Полная оплата наличными закрывает чек."""
        self.client.force_authenticate(user=self.cashier)
        response = self.client.post(f'/api/v1/sales/{self.sale.id}/pay/', {
            'payments': [
                {'method': 'cash', 'cashbox': self.cashbox_cash.id, 'amount': '1500.00'}
            ],
            'complete_sale': True,
        }, format='json')
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.sale.refresh_from_db()
        self.assertEqual(self.sale.status, 'completed')

    def test_mixed_payment_500_cash_1000_card(self):
        """Оплата 500 наличными + 1000 картой закрывает чек."""
        self.client.force_authenticate(user=self.cashier)
        response = self.client.post(f'/api/v1/sales/{self.sale.id}/pay/', {
            'payments': [
                {'method': 'cash',     'cashbox': self.cashbox_cash.id, 'amount': '500.00'},
                {'method': 'qr_kaspi', 'cashbox': self.cashbox_card.id, 'amount': '1000.00'},
            ],
            'complete_sale': True,
        }, format='json')
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.sale.refresh_from_db()
        self.assertEqual(self.sale.status, 'completed')
        # Должно быть два платежа
        self.assertEqual(self.sale.payments.count(), 2)

    def test_overpay_is_rejected(self):
        """Нельзя заплатить больше суммы чека."""
        self.client.force_authenticate(user=self.cashier)
        response = self.client.post(f'/api/v1/sales/{self.sale.id}/pay/', {
            'payments': [
                {'method': 'cash', 'cashbox': self.cashbox_cash.id, 'amount': '2000.00'}
            ],
            'complete_sale': True,
        }, format='json')
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_partial_payment_does_not_close(self):
        """Частичная оплата (с complete_sale=False) не закрывает чек."""
        self.client.force_authenticate(user=self.cashier)
        response = self.client.post(f'/api/v1/sales/{self.sale.id}/pay/', {
            'payments': [
                {'method': 'cash', 'cashbox': self.cashbox_cash.id, 'amount': '700.00'}
            ],
            'complete_sale': False,
        }, format='json')
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.sale.refresh_from_db()
        self.assertNotEqual(self.sale.status, 'completed')
        self.assertEqual(self.sale.paid_amount, Decimal('700.00'))

    def test_three_payment_methods(self):
        """Оплата тремя способами: cash + qr_kaspi + elcart."""
        self.client.force_authenticate(user=self.cashier)
        response = self.client.post(f'/api/v1/sales/{self.sale.id}/pay/', {
            'payments': [
                {'method': 'cash',     'cashbox': self.cashbox_cash.id, 'amount': '500.00'},
                {'method': 'qr_kaspi', 'cashbox': self.cashbox_card.id, 'amount': '500.00'},
                {'method': 'elcart',   'cashbox': self.cashbox_card.id, 'amount': '500.00'},
            ],
            'complete_sale': True,
        }, format='json')
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.sale.refresh_from_db()
        self.assertEqual(self.sale.status, 'completed')
        self.assertEqual(self.sale.payments.count(), 3)

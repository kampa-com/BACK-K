from datetime import date
from decimal import Decimal

from rest_framework.test import APITestCase

from accounts.models import User
from companies.models import Company
from counterparties.models import Customer, DebtEntry
from finance.models import Cashbox, EmployeeSalary, FinanceTransaction, Payment
from sales.models import Sale
from warehouses.models import Warehouse
from utils.testing import assign_company


class AgentFinanceReadAccessTests(APITestCase):
    def setUp(self):
        self.manager = User.objects.create_user(
            email='cashbox-admin@example.com',
            password='testpass123',
            first_name='Cashbox',
            last_name='Admin',
            role='manager',
        )
        self.agent = User.objects.create_user(
            email='cashbox-agent@example.com',
            password='testpass123',
            first_name='Cashbox',
            last_name='Agent',
            role='agent',
        )
        self.company = Company.objects.create(
            name='Kampa Finance Access',
            legal_name='Kampa Finance Access LLC',
            inn='333444555',
            address='Bishkek',
            phone='+996555343434',
            created_by=self.manager,
        )
        # Сотрудник работает в компании — иначе изоляция данных его к ним не пустит.
        assign_company(self.company, self)
        self.cashbox = Cashbox.objects.create(
            name='Agent Visible Cashbox',
            type='cash',
            currency='KGS',
            company=self.company,
            created_by=self.manager,
        )
        self.customer = Customer.objects.create(
            name='Finance Customer',
            company=self.company,
            phone='+996555101010',
            agent=self.agent,
            created_by=self.manager,
        )
        self.warehouse = Warehouse.objects.create(
            name='Finance Warehouse',
            company=self.company,
            created_by=self.manager,
        )
        self.sale = Sale.objects.create(
            date=date(2026, 5, 30),
            company=self.company,
            customer=self.customer,
            warehouse=self.warehouse,
            created_by=self.manager,
        )
        self.payment = Payment.objects.create(
            date=date(2026, 5, 30),
            company=self.company,
            cashbox=self.cashbox,
            direction='in',
            amount=Decimal('100.00'),
            sale=self.sale,
            created_by=self.manager,
        )
        self.client.force_authenticate(self.agent)

    def test_agent_can_view_cashboxes(self):
        response = self.client.get('/api/v1/cashboxes/')

        self.assertEqual(response.status_code, 200)
        rows = response.data['results'] if isinstance(response.data, dict) else response.data
        self.assertEqual(rows[0]['id'], self.cashbox.id)

    def test_agent_cannot_create_cashbox(self):
        response = self.client.post(
            '/api/v1/cashboxes/',
            {
                'name': 'Blocked Cashbox',
                'type': 'cash',
                'currency': 'KGS',
                'company': self.company.id,
            },
            format='json',
        )

        self.assertEqual(response.status_code, 403)

    def test_agent_can_view_payments(self):
        response = self.client.get('/api/v1/payments/')

        self.assertEqual(response.status_code, 200)
        rows = response.data['results'] if isinstance(response.data, dict) else response.data
        self.assertEqual(rows[0]['id'], self.payment.id)

    def test_agent_cannot_create_payment_for_foreign_sale_or_wrong_direction(self):
        outsider = User.objects.create_user(
            email='outsider-manager@example.com',
            password='testpass123',
            first_name='Outside',
            last_name='Manager',
            role='manager',
        )
        outside_company = Company.objects.create(
            name='Outside Finance Company',
            legal_name='Outside Finance Company LLC',
            inn='777333111',
            address='Bishkek',
            phone='+996555565656',
            created_by=outsider,
        )
        outside_customer = Customer.objects.create(
            name='Outside Finance Customer',
            company=outside_company,
            phone='+996555787878',
            created_by=outsider,
        )
        outside_warehouse = Warehouse.objects.create(
            name='Outside Warehouse',
            company=outside_company,
            created_by=outsider,
        )
        outside_sale = Sale.objects.create(
            number='S-OUT-001',
            date=date(2026, 5, 30),
            company=outside_company,
            customer=outside_customer,
            warehouse=outside_warehouse,
            created_by=outsider,
        )

        response = self.client.post(
            '/api/v1/payments/',
            {
                'date': '2026-05-30',
                'cashbox': self.cashbox.id,
                'direction': 'out',
                'method': 'cash',
                'amount': '50.00',
                'sale': self.sale.id,
            },
            format='json',
        )

        self.assertEqual(response.status_code, 403)

        outside_response = self.client.post(
            '/api/v1/payments/',
            {
                'date': '2026-05-30',
                'cashbox': self.cashbox.id,
                'direction': 'in',
                'method': 'cash',
                'amount': '50.00',
                'sale': outside_sale.id,
            },
            format='json',
        )

        self.assertEqual(outside_response.status_code, 403)

    def test_agent_can_create_payment_for_own_sale(self):
        response = self.client.post(
            '/api/v1/payments/',
            {
                'date': '2026-05-30',
                'cashbox': self.cashbox.id,
                'direction': 'in',
                'method': 'cash',
                'amount': '50.00',
                'sale': self.sale.id,
            },
            format='json',
        )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['sale'], self.sale.id)


class FinanceFilteringAndPaginationTests(APITestCase):
    def setUp(self):
        self.accountant = User.objects.create_user(
            email='finance-accountant@example.com',
            password='testpass123',
            first_name='Finance',
            last_name='Accountant',
            role='accountant',
        )
        self.employee = User.objects.create_user(
            email='finance-employee@example.com',
            password='testpass123',
            first_name='Staff',
            last_name='Member',
            role='manager',
        )
        self.company = Company.objects.create(
            name='Finance Filters Company',
            legal_name='Finance Filters Company LLC',
            inn='555666777',
            address='Bishkek',
            phone='+996555121212',
            created_by=self.accountant,
        )
        # Сотрудник работает в компании — иначе изоляция данных его к ним не пустит.
        assign_company(self.company, self)
        self.cashbox = Cashbox.objects.create(
            name='Main Cashbox',
            type='cash',
            currency='KGS',
            company=self.company,
            created_by=self.accountant,
        )
        self.warehouse = Warehouse.objects.create(
            name='Finance Filters Warehouse',
            company=self.company,
            created_by=self.accountant,
        )
        self.customer = Customer.objects.create(
            name='Finance Filters Customer',
            company=self.company,
            phone='+996555343535',
            created_by=self.accountant,
        )
        self.sale = Sale.objects.create(
            number='S-FLT-001',
            date=date(2026, 5, 20),
            company=self.company,
            customer=self.customer,
            warehouse=self.warehouse,
            created_by=self.accountant,
        )
        self.payment_older = Payment.objects.create(
            date=date(2026, 5, 20),
            company=self.company,
            cashbox=self.cashbox,
            direction='in',
            method='cash',
            amount=Decimal('100.00'),
            sale=self.sale,
            note='older payment',
            created_by=self.accountant,
        )
        self.payment_newer = Payment.objects.create(
            date=date(2026, 6, 1),
            company=self.company,
            cashbox=self.cashbox,
            direction='in',
            method='card',
            amount=Decimal('250.00'),
            sale=self.sale,
            note='newer payment',
            created_by=self.accountant,
        )
        self.salary_pending = EmployeeSalary.objects.create(
            date=date(2026, 5, 15),
            company=self.company,
            employee=self.employee,
            amount=Decimal('800.00'),
            status='pending',
            created_by=self.accountant,
        )
        self.salary_paid = EmployeeSalary.objects.create(
            date=date(2026, 6, 2),
            company=self.company,
            employee=self.employee,
            cashbox=self.cashbox,
            amount=Decimal('1200.00'),
            status='paid',
            created_by=self.accountant,
        )
        self.client.force_authenticate(self.accountant)

    def test_payments_support_range_filters(self):
        response = self.client.get('/api/v1/payments/?date_from=2026-05-25&amount_min=200')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['count'], 1)
        self.assertEqual(response.data['results'][0]['id'], self.payment_newer.id)

    def test_payments_support_pagination(self):
        response = self.client.get('/api/v1/payments/?page_size=1')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['count'], 2)
        self.assertEqual(len(response.data['results']), 1)
        self.assertIsNotNone(response.data['next'])

    def test_transactions_support_source_and_amount_filters(self):
        response = self.client.get('/api/v1/transactions/?source_type=employee_salary&amount_min=1000')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['count'], 1)
        self.assertEqual(response.data['results'][0]['source_type'], 'employee_salary')

    def test_employee_salaries_support_status_and_amount_filters(self):
        response = self.client.get('/api/v1/employee-salaries/?status=paid&amount_min=1000')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['count'], 1)
        self.assertEqual(response.data['results'][0]['id'], self.salary_paid.id)
        self.assertIsNotNone(self.salary_paid.paid_at)

    def test_accountant_can_create_manual_expense_payment(self):
        response = self.client.post(
            '/api/v1/payments/',
            {
                'date': '2026-06-03',
                'cashbox': self.cashbox.id,
                'direction': 'out',
                'method': 'cash',
                'amount': '300.00',
                'note': 'Office rent',
            },
            format='json',
        )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['payment_scope'], 'manual')
        payment = Payment.objects.get(id=response.data['id'])
        self.assertIsNone(payment.sale_id)
        self.assertIsNone(payment.purchase_id)

        transaction = FinanceTransaction.objects.get(payment=payment)
        self.assertEqual(transaction.source_type, 'payment')
        self.assertEqual(transaction.source_id, payment.id)
        self.assertEqual(transaction.direction, 'out')
        self.assertFalse(DebtEntry.objects.filter(source_type='payment', source_id=payment.id).exists())

    def test_manual_payments_support_scope_filter(self):
        Payment.objects.create(
            date=date(2026, 6, 4),
            company=self.company,
            cashbox=self.cashbox,
            direction='out',
            method='cash',
            amount=Decimal('500.00'),
            note='Warehouse utilities',
            created_by=self.accountant,
        )

        response = self.client.get('/api/v1/payments/?scope=manual')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['count'], 1)
        self.assertEqual(response.data['results'][0]['payment_scope'], 'manual')

    def test_manual_payment_requires_note(self):
        response = self.client.post(
            '/api/v1/payments/',
            {
                'date': '2026-06-03',
                'cashbox': self.cashbox.id,
                'direction': 'in',
                'method': 'cash',
                'amount': '100.00',
                'note': '   ',
            },
            format='json',
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn('note', response.data)

    def test_manager_can_create_manual_expense_via_dedicated_endpoint(self):
        manager = User.objects.create_user(
            email='expense-manager@example.com',
            password='testpass123',
            first_name='Expense',
            last_name='Manager',
            role='manager',
            company=self.company,
        )
        self.client.force_authenticate(manager)

        response = self.client.post(
            '/api/v1/expenses/',
            {
                'date': '2026-06-03',
                'cashbox': self.cashbox.id,
                'method': 'cash',
                'amount': '180.00',
                'note': 'Обед для команды',
            },
            format='json',
        )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['payment_scope'], 'manual')
        self.assertEqual(response.data['direction'], 'out')

        payment = Payment.objects.get(id=response.data['id'])
        self.assertEqual(payment.direction, 'out')
        self.assertIsNone(payment.sale_id)
        self.assertIsNone(payment.purchase_id)

    def test_expenses_endpoint_lists_only_manual_outgoing_expenses(self):
        Payment.objects.create(
            date=date(2026, 6, 4),
            company=self.company,
            cashbox=self.cashbox,
            direction='out',
            method='cash',
            amount=Decimal('500.00'),
            note='Warehouse utilities',
            created_by=self.accountant,
        )
        Payment.objects.create(
            date=date(2026, 6, 4),
            company=self.company,
            cashbox=self.cashbox,
            direction='in',
            method='cash',
            amount=Decimal('220.00'),
            sale=self.sale,
            note='Sale payment',
            created_by=self.accountant,
        )

        response = self.client.get('/api/v1/expenses/')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['count'], 1)
        self.assertEqual(response.data['results'][0]['payment_scope'], 'manual')
        self.assertEqual(response.data['results'][0]['direction'], 'out')

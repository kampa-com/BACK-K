from datetime import date
from decimal import Decimal

from rest_framework.test import APITestCase

from accounts.models import User
from companies.models import Company
from counterparties.models import Customer
from finance.models import Cashbox, Payment
from sales.models import Sale
from warehouses.models import Warehouse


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

from datetime import date
from decimal import Decimal

from rest_framework.test import APITestCase

from accounts.models import User
from companies.models import Company
from companies.models import CompanyMember
from counterparties.models import Customer, DebtEntry, Supplier
from finance.models import Cashbox, Payment
from products.models import Product
from purchases.models import Purchase, PurchaseItem
from sales.models import Sale, SaleItem
from warehouses.models import Warehouse
from utils.testing import assign_company


class CounterpartyDebtHistoryTests(APITestCase):
    def setUp(self):
        self.manager = User.objects.create_user(
            email='manager-debt@example.com',
            password='testpass123',
            first_name='Debt',
            last_name='Manager',
            role='manager',
        )
        self.agent = User.objects.create_user(
            email='agent-debt@example.com',
            password='testpass123',
            first_name='Debt',
            last_name='Agent',
            role='agent',
        )
        self.company = Company.objects.create(
            name='Kampa Debts',
            legal_name='Kampa Debts LLC',
            inn='111222333',
            address='Bishkek',
            phone='+996555000111',
            created_by=self.manager,
        )
        # Сотрудник работает в компании — иначе изоляция данных его к ним не пустит.
        assign_company(self.company, self)
        self.customer = Customer.objects.create(
            name='Debt Customer',
            company=self.company,
            phone='+996555100100',
            agent=self.agent,
            created_by=self.manager,
        )
        CompanyMember.objects.create(company=self.company, user=self.agent, role='employee')
        self.supplier = Supplier.objects.create(
            name='Debt Supplier',
            company=self.company,
            phone='+996555200200',
            created_by=self.manager,
        )
        self.warehouse = Warehouse.objects.create(
            name='Debt Warehouse',
            company=self.company,
            created_by=self.manager,
        )
        self.product = Product.objects.create(
            name='Debt Product',
            sku='DEBT-1',
            unit='pcs',
            company=self.company,
            purchase_price=Decimal('50.00'),
            selling_price=Decimal('100.00'),
            created_by=self.manager,
        )
        self.cashbox = Cashbox.objects.create(
            name='Main Cashbox',
            type='cash',
            company=self.company,
            created_by=self.manager,
        )
        self.client.force_authenticate(self.manager)

    def test_debt_entries_are_synced_from_sales_purchases_and_payments(self):
        sale = Sale.objects.create(
            date=date(2026, 5, 25),
            company=self.company,
            customer=self.customer,
            warehouse=self.warehouse,
            created_by=self.manager,
        )
        SaleItem.objects.create(
            sale=sale,
            product=self.product,
            quantity=Decimal('2.00'),
            price=Decimal('100.00'),
        )
        sale.calculate_total()

        purchase = Purchase.objects.create(
            date=date(2026, 5, 25),
            company=self.company,
            supplier=self.supplier,
            warehouse=self.warehouse,
            created_by=self.manager,
        )
        PurchaseItem.objects.create(
            purchase=purchase,
            product=self.product,
            quantity=Decimal('3.00'),
            price=Decimal('40.00'),
        )
        purchase.calculate_total()

        Payment.objects.create(
            date=date(2026, 5, 26),
            company=self.company,
            cashbox=self.cashbox,
            direction='in',
            amount=Decimal('70.00'),
            sale=sale,
            created_by=self.manager,
        )
        Payment.objects.create(
            date=date(2026, 5, 26),
            company=self.company,
            cashbox=self.cashbox,
            direction='out',
            amount=Decimal('30.00'),
            purchase=purchase,
            created_by=self.manager,
        )

        self.customer.refresh_from_db()
        self.supplier.refresh_from_db()
        sale.refresh_from_db()
        purchase.refresh_from_db()

        self.assertEqual(sale.paid_amount, Decimal('70.00'))
        self.assertEqual(purchase.paid_amount, Decimal('30.00'))
        self.assertEqual(self.customer.balance, Decimal('130.00'))
        self.assertEqual(self.supplier.balance, Decimal('90.00'))
        self.assertEqual(DebtEntry.objects.filter(customer=self.customer).count(), 2)
        self.assertEqual(DebtEntry.objects.filter(supplier=self.supplier).count(), 2)

    def test_manager_can_add_manual_customer_debt_and_view_history(self):
        response = self.client.post(
            f'/api/v1/customers/{self.customer.id}/add_manual_debt/',
            {
                'date': '2026-05-27',
                'amount': '250.00',
                'note': 'Manual opening balance',
            },
            format='json',
        )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['source_type'], 'manual')
        self.assertEqual(response.data['direction'], 'increase')
        self.assertEqual(response.data['amount'], '250.00')

        self.customer.refresh_from_db()
        self.assertEqual(self.customer.balance, Decimal('250.00'))

        history_response = self.client.get(f'/api/v1/customers/{self.customer.id}/debt_history/')
        self.assertEqual(history_response.status_code, 200)
        rows = history_response.data['results'] if isinstance(history_response.data, dict) else history_response.data
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['note'], 'Manual opening balance')

    def test_manager_can_settle_customer_debt_without_sale(self):
        DebtEntry.objects.create(
            date=date(2026, 5, 27),
            company=self.company,
            customer=self.customer,
            source_type='manual',
            direction='increase',
            amount=Decimal('250.00'),
            note='Opening balance',
            created_by=self.manager,
        )

        response = self.client.post(
            f'/api/v1/customers/{self.customer.id}/settle_manual_debt/',
            {
                'date': '2026-05-28',
                'amount': '100.00',
                'note': 'Manual write-off',
            },
            format='json',
        )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['source_type'], 'manual')
        self.assertEqual(response.data['direction'], 'decrease')
        self.assertEqual(response.data['amount'], '100.00')

        self.customer.refresh_from_db()
        self.assertEqual(self.customer.balance, Decimal('150.00'))

    def test_customer_manual_settlement_cannot_exceed_balance(self):
        DebtEntry.objects.create(
            date=date(2026, 5, 27),
            company=self.company,
            customer=self.customer,
            source_type='manual',
            direction='increase',
            amount=Decimal('80.00'),
            note='Opening balance',
            created_by=self.manager,
        )

        response = self.client.post(
            f'/api/v1/customers/{self.customer.id}/settle_manual_debt/',
            {
                'date': '2026-05-28',
                'amount': '100.00',
            },
            format='json',
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn('amount', response.data)

    def test_manager_can_add_and_settle_supplier_debt_without_purchase(self):
        add_response = self.client.post(
            f'/api/v1/suppliers/{self.supplier.id}/add_manual_debt/',
            {
                'date': '2026-05-27',
                'amount': '180.00',
                'note': 'Supplier carryover',
            },
            format='json',
        )

        self.assertEqual(add_response.status_code, 201)
        self.assertEqual(add_response.data['direction'], 'increase')

        settle_response = self.client.post(
            f'/api/v1/suppliers/{self.supplier.id}/settle_manual_debt/',
            {
                'date': '2026-05-28',
                'amount': '50.00',
                'note': 'Manual settlement',
            },
            format='json',
        )

        self.assertEqual(settle_response.status_code, 201)
        self.assertEqual(settle_response.data['direction'], 'decrease')

        self.supplier.refresh_from_db()
        self.assertEqual(self.supplier.balance, Decimal('130.00'))

    def test_agent_sees_only_assigned_company_customers(self):
        other_agent = User.objects.create_user(
            email='other-company-agent@example.com',
            password='testpass123',
            first_name='Other',
            last_name='Agent',
            role='agent',
        )
        CompanyMember.objects.create(company=self.company, user=other_agent, role='employee')
        shared_customer = Customer.objects.create(
            name='Shared Company Customer',
            company=self.company,
            phone='+996555777111',
            agent=other_agent,
            created_by=self.manager,
        )
        unassigned_customer = Customer.objects.create(
            name='Unassigned Company Customer',
            company=self.company,
            phone='+996555777222',
            agent=None,
            created_by=self.manager,
        )
        self.client.force_authenticate(self.agent)

        response = self.client.get('/api/v1/customers/')

        self.assertEqual(response.status_code, 200)
        rows = response.data['results'] if isinstance(response.data, dict) else response.data
        self.assertEqual(len(rows), 1)
        returned_ids = {row['id'] for row in rows}
        self.assertEqual(returned_ids, {self.customer.id})
        self.assertNotIn(shared_customer.id, returned_ids)
        self.assertNotIn(unassigned_customer.id, returned_ids)

    def test_customer_can_be_visible_to_multiple_agents(self):
        other_agent = User.objects.create_user(
            email='shared-agent@example.com',
            password='testpass123',
            first_name='Shared',
            last_name='Agent',
            role='agent',
        )
        CompanyMember.objects.create(company=self.company, user=other_agent, role='employee')
        self.customer.agents.add(other_agent)

        self.client.force_authenticate(self.agent)
        first_response = self.client.get('/api/v1/customers/')
        first_rows = first_response.data['results'] if isinstance(first_response.data, dict) else first_response.data
        self.assertEqual({row['id'] for row in first_rows}, {self.customer.id})

        self.client.force_authenticate(other_agent)
        second_response = self.client.get('/api/v1/customers/')
        second_rows = second_response.data['results'] if isinstance(second_response.data, dict) else second_response.data
        self.assertEqual({row['id'] for row in second_rows}, {self.customer.id})

    def test_agent_without_company_membership_still_sees_default_company_customers(self):
        CompanyMember.objects.filter(company=self.company, user=self.agent).delete()
        self.client.force_authenticate(self.agent)

        response = self.client.get('/api/v1/customers/')

        self.assertEqual(response.status_code, 200)
        rows = response.data['results'] if isinstance(response.data, dict) else response.data
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['id'], self.customer.id)

    def test_manager_can_create_customer_without_agent(self):
        response = self.client.post(
            '/api/v1/customers/',
            {
                'name': 'No Agent Customer',
                'phone': '+996555808080',
                'email': 'no-agent@example.com',
                'price_type': 'standard',
            },
            format='json',
        )

        self.assertEqual(response.status_code, 201)
        self.assertIsNone(response.data['agent'])
        customer = Customer.objects.get(id=response.data['id'])
        self.assertIsNone(customer.agent)

    def test_agent_can_create_customer_and_is_auto_assigned(self):
        self.client.force_authenticate(self.agent)

        response = self.client.post(
            '/api/v1/customers/',
            {
                'name': 'Agent Created Customer',
                'phone': '+996555818181',
                'email': 'agent-created@example.com',
                'price_type': 'regional',
            },
            format='json',
        )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['agent'], self.agent.id)
        customer = Customer.objects.get(id=response.data['id'])
        self.assertEqual(customer.agent_id, self.agent.id)
        self.assertEqual(customer.created_by_id, self.agent.id)
        self.assertEqual(customer.price_type, 'regional')

    def test_agent_cannot_assign_customer_to_another_agent_on_create(self):
        other_agent = User.objects.create_user(
            email='agent-create-other@example.com',
            password='testpass123',
            first_name='Another',
            last_name='Agent',
            role='agent',
        )
        self.client.force_authenticate(self.agent)

        response = self.client.post(
            '/api/v1/customers/',
            {
                'name': 'Wrong Agent Customer',
                'phone': '+996555828282',
                'agent': other_agent.id,
            },
            format='json',
        )

        self.assertEqual(response.status_code, 201)
        customer = Customer.objects.get(id=response.data['id'])
        self.assertEqual(customer.agent_id, self.agent.id)

    def test_customer_select_supports_search_and_returns_select_shape(self):
        other_customer = Customer.objects.create(
            name='Select Target Customer',
            company=self.company,
            phone='+996555909090',
            email='select@example.com',
            agent=self.agent,
            created_by=self.manager,
        )
        self.client.force_authenticate(self.agent)

        response = self.client.get('/api/v1/customers/select/?search=Target&page_size=1')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['count'], 1)
        self.assertIsNone(response.data['previous'])
        rows = response.data['results']
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['id'], other_customer.id)
        self.assertEqual(rows[0]['value'], other_customer.id)
        self.assertEqual(rows[0]['label'], 'Select Target Customer')
        self.assertEqual(rows[0]['phone'], '+996555909090')

    def test_customer_select_supports_pagination(self):
        Customer.objects.create(
            name='Alpha Customer',
            company=self.company,
            phone='+996555909091',
            agent=self.agent,
            created_by=self.manager,
        )
        Customer.objects.create(
            name='Beta Customer',
            company=self.company,
            phone='+996555909092',
            agent=self.agent,
            created_by=self.manager,
        )
        self.client.force_authenticate(self.agent)

        response = self.client.get('/api/v1/customers/select/?page=2&page_size=1')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['count'], 3)
        self.assertIsNotNone(response.data['next'])
        self.assertIsNotNone(response.data['previous'])
        rows = response.data['results']
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['label'], 'Beta Customer')

    def test_supplier_select_supports_pagination_and_search(self):
        Supplier.objects.create(
            name='Alpha Supplier',
            company=self.company,
            phone='+996555333111',
            created_by=self.manager,
        )
        target_supplier = Supplier.objects.create(
            name='Beta Supplier',
            company=self.company,
            phone='+996555333222',
            created_by=self.manager,
        )

        response = self.client.get('/api/v1/suppliers/select/?search=Beta&page_size=1')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['count'], 1)
        rows = response.data['results']
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['id'], target_supplier.id)
        self.assertEqual(rows[0]['value'], target_supplier.id)
        self.assertEqual(rows[0]['label'], 'Beta Supplier')
        self.assertEqual(rows[0]['phone'], '+996555333222')

    def test_debts_report_uses_counterparty_balances_and_recent_entries(self):
        DebtEntry.objects.create(
            date=date(2026, 5, 20),
            company=self.company,
            customer=self.customer,
            source_type='manual',
            direction='increase',
            amount=Decimal('300.00'),
            note='Customer manual debt',
            created_by=self.manager,
        )
        DebtEntry.objects.create(
            date=date(2026, 5, 21),
            company=self.company,
            supplier=self.supplier,
            source_type='manual',
            direction='increase',
            amount=Decimal('180.00'),
            note='Supplier carryover',
            created_by=self.manager,
        )

        report_response = self.client.get('/api/v1/reports/debts/')

        self.assertEqual(report_response.status_code, 200)
        self.assertEqual(report_response.data['summary']['receivables_total'], '300.00')
        self.assertEqual(report_response.data['summary']['payables_total'], '180.00')
        self.assertEqual(report_response.data['summary']['net_position'], '120.00')
        receivables = report_response.data['receivables']['results'] if isinstance(report_response.data['receivables'], dict) else report_response.data['receivables']
        payables = report_response.data['payables']['results'] if isinstance(report_response.data['payables'], dict) else report_response.data['payables']
        recent_entries = report_response.data['recent_entries']['results'] if isinstance(report_response.data['recent_entries'], dict) else report_response.data['recent_entries']
        self.assertEqual(receivables[0]['customer_id'], self.customer.id)
        self.assertEqual(payables[0]['supplier_id'], self.supplier.id)
        self.assertEqual(recent_entries[0]['counterparty_type'], 'supplier')

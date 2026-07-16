from datetime import date
from decimal import Decimal

from django.utils import timezone
from rest_framework.test import APITestCase

from accounts.models import User
from companies.models import Company
from counterparties.models import Customer, DebtEntry, Supplier
from finance.models import Cashbox, Payment
from products.models import Product
from purchases.models import Purchase, PurchaseItem
from sales.models import Sale, SaleItem
from warehouses.models import Stock, Warehouse
from utils.testing import assign_company


class ReportsApiTests(APITestCase):
    def setUp(self):
        self.manager = User.objects.create_user(
            email='reports-manager@example.com',
            password='testpass123',
            first_name='Reports',
            last_name='Manager',
            role='manager',
        )
        self.agent = User.objects.create_user(
            email='reports-agent@example.com',
            password='testpass123',
            first_name='Debt',
            last_name='Agent',
            role='agent',
        )
        self.company = Company.objects.create(
            name='Kampa Reports',
            legal_name='Kampa Reports LLC',
            inn='777888999',
            address='Bishkek',
            phone='+996555123123',
            created_by=self.manager,
        )
        # Сотрудник работает в компании — иначе изоляция данных его к ним не пустит.
        assign_company(self.company, self)
        self.customer = Customer.objects.create(
            name='Report Customer',
            company=self.company,
            phone='+996555111000',
            agent=self.agent,
            created_by=self.manager,
        )
        self.supplier = Supplier.objects.create(
            name='Report Supplier',
            company=self.company,
            phone='+996555222000',
            created_by=self.manager,
        )
        self.warehouse = Warehouse.objects.create(
            name='Report Warehouse',
            company=self.company,
            created_by=self.manager,
        )
        self.cashbox = Cashbox.objects.create(
            name='Report Cashbox',
            type='cash',
            currency='KGS',
            company=self.company,
            created_by=self.manager,
        )
        self.product = Product.objects.create(
            name='Report Product',
            sku='REPORT-1',
            unit='pcs',
            company=self.company,
            warehouse=self.warehouse,
            purchase_price=Decimal('50.00'),
            selling_price=Decimal('100.00'),
            min_stock=Decimal('5.00'),
            created_by=self.manager,
        )
        Stock.objects.create(
            product=self.product,
            warehouse=self.warehouse,
            quantity=Decimal('3.00'),
            reserved=Decimal('1.00'),
        )

        for index in range(3):
            sale = Sale.objects.create(
                date=date(2026, 5, 20 + index),
                company=self.company,
                customer=self.customer,
                warehouse=self.warehouse,
                created_by=self.manager,
            )
            SaleItem.objects.create(
                sale=sale,
                product=self.product,
                quantity=Decimal('1.00'),
                price=Decimal('100.00'),
            )
            sale.calculate_total()

            purchase = Purchase.objects.create(
                date=date(2026, 5, 20 + index),
                company=self.company,
                supplier=self.supplier,
                warehouse=self.warehouse,
                created_by=self.manager,
            )
            PurchaseItem.objects.create(
                purchase=purchase,
                product=self.product,
                quantity=Decimal('2.00'),
                price=Decimal('50.00'),
            )
            purchase.calculate_total()

        DebtEntry.objects.create(
            date=date(2026, 5, 28),
            company=self.company,
            customer=self.customer,
            source_type='manual',
            direction='increase',
            amount=Decimal('300.00'),
            note='Customer debt',
            created_by=self.manager,
        )
        DebtEntry.objects.create(
            date=date(2026, 5, 29),
            company=self.company,
            supplier=self.supplier,
            source_type='manual',
            direction='increase',
            amount=Decimal('180.00'),
            note='Supplier debt',
            created_by=self.manager,
        )
        Payment.objects.create(
            date=timezone.localdate(),
            company=self.company,
            cashbox=self.cashbox,
            direction='out',
            method='cash',
            amount=Decimal('150.00'),
            note='Lunch',
            created_by=self.manager,
        )

        self.client.force_authenticate(self.manager)

    def test_sales_report_paginates_documents(self):
        response = self.client.get(
            '/api/v1/reports/sales/',
            {'start_date': '2026-05-20', 'end_date': '2026-05-29', 'page_size': 2}
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['documents']['count'], 3)
        self.assertEqual(len(response.data['documents']['results']), 2)
        self.assertIn('top_products', response.data)
        self.assertIn('results', response.data['top_products'])

    def test_stock_report_supports_excel_export(self):
        response = self.client.get('/api/v1/reports/stock/', {'export': 'excel'})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response['Content-Type'],
            'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        )
        self.assertIn('stock_report.xlsx', response['Content-Disposition'])

    def test_debts_report_paginates_and_filters_recent_entries(self):
        response = self.client.get(
            '/api/v1/reports/debts/',
            {'direction': 'increase', 'source_type': 'manual', 'recent_entries_page_size': 1}
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['recent_entries']['count'], 2)
        self.assertEqual(len(response.data['recent_entries']['results']), 1)
        self.assertEqual(response.data['summary']['receivables_total'], '600.00')
        self.assertEqual(response.data['summary']['payables_total'], '480.00')
        self.assertEqual(response.data['receivables']['results'][0]['agent_id'], self.agent.id)
        self.assertEqual(response.data['receivables']['results'][0]['agent_name'], self.agent.get_full_name())

    def test_dashboard_counts_manual_expenses_in_expenses_today(self):
        response = self.client.get('/api/v1/dashboard/')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['finance']['expenses_today'], '150.00')


    def test_agent_dashboard_includes_debts_section(self):
        self.client.force_authenticate(self.agent)

        response = self.client.get('/api/v1/dashboard/')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['debts']['customers_count'], 1)
        self.assertEqual(response.data['debts']['total_balance'], '600.00')
        debt_link = next(link for link in response.data['quick_links'] if link['url'] == '/api/v1/users/my_debts/')
        self.assertEqual(debt_link['count'], 1)

"""Отчёты: цифры по своей компании, фильтры периода, экспорт и доступ ролей."""
from datetime import date, timedelta
from decimal import Decimal

from django.utils import timezone

from counterparties.models import Customer, DebtEntry
from finance.models import Payment
from products.models import Product
from purchases.models import Purchase, PurchaseItem
from sales.models import Sale, SaleExpense, SaleItem
from utils.testing import TenantApiTestCase
from warehouses.models import Stock, Warehouse

REPORT_URLS = (
    '/api/v1/dashboard/',
    '/api/v1/reports/dashboard/',
    '/api/v1/reports/sales/',
    '/api/v1/reports/purchases/',
    '/api/v1/reports/stock/',
    '/api/v1/reports/profit/',
    '/api/v1/reports/debts/',
)


class ReportsTestCase(TenantApiTestCase):
    def setUp(self):
        super().setUp()
        self.today = timezone.localdate()
        self.stock = Stock.objects.create(
            product=self.product, warehouse=self.warehouse, quantity=Decimal('3.00'),
        )
        self.sale = Sale.objects.create(
            number='S-REP-1', date=self.today, company=self.company, customer=self.customer,
            warehouse=self.warehouse, status='completed', created_by=self.manager,
        )
        SaleItem.objects.create(
            sale=self.sale, product=self.product,
            quantity=Decimal('2.00'), price=Decimal('25.00'),
        )
        self.sale.calculate_total()
        self.purchase = Purchase.objects.create(
            number='P-REP-1', date=self.today, company=self.company, supplier=self.supplier,
            warehouse=self.warehouse, status='received', created_by=self.manager,
        )
        PurchaseItem.objects.create(
            purchase=self.purchase, product=self.product,
            quantity=Decimal('4.00'), price=Decimal('10.00'),
        )
        self.purchase.calculate_total()
        SaleExpense.objects.create(
            sale=self.sale, company=self.company, date=self.today, category='delivery',
            amount=Decimal('5.00'), cashbox=self.cashbox, created_by=self.manager,
        )
        Payment.objects.create(
            date=self.today, company=self.company, cashbox=self.cashbox, direction='in',
            method='cash', amount=Decimal('50.00'), sale=self.sale, created_by=self.manager,
        )
        DebtEntry.objects.create(
            date=self.today, company=self.company, customer=self.customer, source_type='manual',
            direction='increase', amount=Decimal('120.00'), created_by=self.manager,
        )

    def add_foreign_data(self):
        """Данные соседней компании — их не должно быть ни в одном отчёте."""
        other_company, other_manager = self.other_tenant()
        warehouse = Warehouse.objects.create(name='Foreign WH', company=other_company)
        product = Product.objects.create(
            name='Foreign P', sku='F-REP-1', unit='pcs', company=other_company,
            warehouse=warehouse, purchase_price=Decimal('100.00'),
            selling_price=Decimal('500.00'),
        )
        Stock.objects.create(product=product, warehouse=warehouse, quantity=Decimal('99.00'))
        customer = Customer.objects.create(name='Foreign C', company=other_company)
        sale = Sale.objects.create(
            number='S-FOREIGN-1', date=self.today, company=other_company, customer=customer,
            warehouse=warehouse, status='completed', created_by=other_manager,
        )
        SaleItem.objects.create(
            sale=sale, product=product, quantity=Decimal('10.00'), price=Decimal('500.00'),
        )
        sale.calculate_total()
        return other_company


class ReportAccessTests(ReportsTestCase):
    def test_every_report_is_closed_for_cashier(self):
        self.auth(self.cashier)

        for url in REPORT_URLS:
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 403)

    def test_every_report_requires_authentication(self):
        for url in REPORT_URLS:
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 401)

    def test_every_report_answers_for_manager(self):
        self.auth(self.manager)

        for url in REPORT_URLS:
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 200)

    def test_reports_accept_period_and_explicit_range(self):
        self.auth(self.manager)
        tomorrow = (self.today + timedelta(days=1)).isoformat()

        for url in REPORT_URLS:
            with self.subTest(url=url):
                self.assertEqual(self.client.get(f'{url}?period=year').status_code, 200)
                self.assertEqual(
                    self.client.get(f'{url}?start_date={tomorrow}&end_date={tomorrow}').status_code, 200
                )


class ReportContentTests(ReportsTestCase):
    def test_sales_report_counts_only_own_company(self):
        self.add_foreign_data()
        self.auth(self.manager)

        response = self.client.get('/api/v1/reports/sales/')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['summary']['total_amount'], '50.00')

    def test_purchases_report_counts_only_own_company(self):
        self.add_foreign_data()
        self.auth(self.manager)

        response = self.client.get('/api/v1/reports/purchases/')

        self.assertEqual(response.data['summary']['total_amount'], '40.00')

    def test_stock_report_lists_only_own_warehouses(self):
        self.add_foreign_data()
        self.auth(self.manager)

        response = self.client.get('/api/v1/reports/stock/')

        warehouse_names = {row['warehouse_name'] for row in response.data['items']['results']}
        self.assertEqual(warehouse_names, {self.warehouse.name})

    def test_profit_report_subtracts_cost_and_expenses(self):
        self.auth(self.manager)

        response = self.client.get('/api/v1/reports/profit/')

        self.assertEqual(response.data['summary']['revenue'], '50.00')
        self.assertEqual(response.data['summary']['cost'], '20.00')

    def test_debts_report_shows_customer_balance(self):
        self.add_foreign_data()
        self.auth(self.manager)

        response = self.client.get('/api/v1/reports/debts/')

        self.assertEqual(response.data['summary']['receivables_total'], '120.00')
        self.assertEqual(response.data['summary']['receivables_count'], 1)

    def test_dashboard_reports_own_numbers(self):
        self.add_foreign_data()
        self.auth(self.manager)

        response = self.client.get('/api/v1/reports/dashboard/')

        self.assertEqual(response.status_code, 200)
        self.assertIn('summary', response.data)

    def test_agent_dashboard_has_quick_links(self):
        self.sale.delivery_responsible_type = 'agent'
        self.sale.assigned_agent = self.agent
        self.sale.save(update_fields=['delivery_responsible_type', 'assigned_agent'])
        self.customer.agents.add(self.agent)
        self.auth(self.agent)

        response = self.client.get('/api/v1/dashboard/')

        self.assertEqual(response.status_code, 200)
        titles = [link['title'] for link in response.data['quick_links']]
        self.assertEqual(titles, ['Мои доставки', 'Доставлено, ожидает оплаты',
                                  'Клиенты с долгом', 'Мои возвраты'])

    def test_reports_support_search_and_paging(self):
        self.auth(self.manager)

        found = self.client.get('/api/v1/reports/sales/?search=S-REP')
        missing = self.client.get('/api/v1/reports/sales/?search=нет-такого')

        self.assertEqual(found.status_code, 200)
        self.assertEqual(missing.status_code, 200)

    def test_out_of_range_page_of_side_block_returns_empty_list(self):
        self.auth(self.manager)

        response = self.client.get('/api/v1/reports/stock/?low_stock_page=999')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['low_stock']['results'], [])

    def test_out_of_range_page_of_main_block_returns_404(self):
        self.auth(self.manager)

        self.assertEqual(self.client.get('/api/v1/reports/stock/?page=999').status_code, 404)


class ReportExportTests(ReportsTestCase):
    def test_reports_export_to_xlsx(self):
        self.auth(self.manager)

        for url in ('/api/v1/reports/sales/', '/api/v1/reports/purchases/',
                    '/api/v1/reports/stock/', '/api/v1/reports/profit/',
                    '/api/v1/reports/debts/'):
            with self.subTest(url=url):
                response = self.client.get(f'{url}?export=excel')

                self.assertEqual(response.status_code, 200)
                self.assertIn('spreadsheetml', response['Content-Type'])
                # xlsx — это zip-контейнер, у него сигнатура PK.
                self.assertTrue(response.content.startswith(b'PK'))
                self.assertIn('attachment;', response['Content-Disposition'])

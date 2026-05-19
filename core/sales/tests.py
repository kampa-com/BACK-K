from datetime import date
from decimal import Decimal

from rest_framework.test import APITestCase

from accounts.models import User
from companies.models import Company
from counterparties.models import Customer
from products.models import Product
from sales.models import Sale, SaleItem
from warehouses.models import Warehouse, Stock


class SaleInvoiceApiTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            email='manager@example.com',
            password='testpass123',
            first_name='Test',
            last_name='Manager',
            role='manager',
        )
        self.company = Company.objects.create(
            name='Kampa',
            legal_name='Kampa LLC',
            inn='123456789',
            address='Bishkek',
            phone='+996555000000',
            created_by=self.user,
        )
        self.customer = Customer.objects.create(
            name='Test Customer',
            company=self.company,
            phone='+996555111111',
            created_by=self.user,
        )
        self.warehouse = Warehouse.objects.create(
            name='Main Warehouse',
            company=self.company,
            created_by=self.user,
        )
        self.product = Product.objects.create(
            name='Test Product',
            sku='SKU-1',
            unit='pcs',
            company=self.company,
            selling_price=Decimal('25.00'),
            created_by=self.user,
        )
        self.sale = Sale.objects.create(
            number='S-INV-001',
            date=date(2026, 5, 14),
            company=self.company,
            customer=self.customer,
            warehouse=self.warehouse,
            status='shipped',
            delivery_responsible_type='pickup',
            created_by=self.user,
        )
        SaleItem.objects.create(
            sale=self.sale,
            product=self.product,
            quantity=Decimal('2.00'),
            price=Decimal('25.00'),
        )
        self.sale.calculate_total()
        self.client.force_authenticate(self.user)

    def test_sale_invoice_endpoint_returns_printable_data(self):
        response = self.client.get(f'/api/v1/sales/{self.sale.id}/invoice/')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['document_type'], 'sale_delivery')
        self.assertEqual(response.data['title'], 'РќР°РєР»Р°РґРЅР°СЏ РЅР° РґРѕСЃС‚Р°РІРєСѓ')
        self.assertEqual(response.data['counterparty']['name'], self.customer.name)
        self.assertEqual(response.data['warehouse']['name'], self.warehouse.name)
        self.assertEqual(response.data['total_amount'], '50.00')
        self.assertEqual(len(response.data['items']), 1)
        self.assertEqual(response.data['items'][0]['product_name'], self.product.name)

    def test_sale_can_be_marked_on_credit(self):
        sale = Sale.objects.create(
            number='S-INV-002',
            date=date(2026, 5, 15),
            company=self.company,
            customer=self.customer,
            warehouse=self.warehouse,
            created_by=self.user,
            on_credit=True,
        )
        self.assertTrue(sale.on_credit)

    def test_sales_my_deliveries_endpoint_returns_sales_list(self):
        response = self.client.get('/api/v1/sales/my_deliveries/')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data), 1)
        self.assertEqual(response.data[0]['id'], self.sale.id)
        self.assertEqual(response.data[0]['number'], self.sale.number)


class RetailBarcodeSaleApiTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            email='retail@example.com',
            password='testpass123',
            first_name='Retail',
            last_name='Manager',
            role='manager',
        )
        self.company = Company.objects.create(
            name='Kampa Retail',
            legal_name='Kampa Retail LLC',
            inn='987654321',
            address='Bishkek',
            phone='+996555222222',
            created_by=self.user,
        )
        self.customer = Customer.objects.create(
            name='Walk-in Customer',
            company=self.company,
            phone='+996555333333',
            created_by=self.user,
        )
        self.warehouse = Warehouse.objects.create(
            name='Retail Warehouse',
            company=self.company,
            created_by=self.user,
        )
        self.product = Product.objects.create(
            name='РљРѕРЅС„РµС‚С‹',
            sku='CANDY-1',
            barcode='1234567890123',
            unit='kg',
            company=self.company,
            selling_price=Decimal('480.00'),
            created_by=self.user,
        )
        Stock.objects.create(
            product=self.product,
            warehouse=self.warehouse,
            quantity=Decimal('12.50'),
        )
        self.client.force_authenticate(self.user)

    def test_product_can_be_found_by_barcode(self):
        response = self.client.get('/api/v1/products/by-barcode/', {'barcode': self.product.barcode})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['id'], self.product.id)
        self.assertEqual(response.data['barcode'], self.product.barcode)
        self.assertEqual(response.data['total_stock'], Decimal('12.50'))

    def test_sale_item_can_be_created_by_barcode_with_fractional_quantity(self):
        payload = {
            'date': '2026-05-16',
            'customer': self.customer.id,
            'warehouse': self.warehouse.id,
            'payment_type': 'cash',
            'delivery_responsible_type': 'pickup',
            'items': [
                {
                    'product_barcode': self.product.barcode,
                    'quantity': '0.35',
                }
            ]
        }

        response = self.client.post('/api/v1/sales/', payload, format='json')

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['items'][0]['product'], self.product.id)
        self.assertEqual(response.data['items'][0]['barcode'], self.product.barcode)
        self.assertEqual(response.data['items'][0]['quantity'], '0.35')
        self.assertEqual(response.data['items'][0]['price'], '480.00')
        self.assertEqual(response.data['total_amount'], '168.00')

    def test_retail_sale_can_be_created_without_customer(self):
        payload = {
            'date': '2026-05-16',
            'warehouse': self.warehouse.id,
            'payment_type': 'cash',
            'delivery_responsible_type': 'pickup',
            'items': [
                {
                    'product_barcode': self.product.barcode,
                    'quantity': '0.20',
                }
            ]
        }

        response = self.client.post('/api/v1/sales/', payload, format='json')

        self.assertEqual(response.status_code, 201)
        self.assertIsNone(response.data['customer'])
        self.assertEqual(response.data['customer_name'], '')
        self.assertEqual(response.data['total_amount'], '96.00')

    def test_sale_creation_blocks_when_stock_is_insufficient(self):
        payload = {
            'date': '2026-05-16',
            'customer': self.customer.id,
            'warehouse': self.warehouse.id,
            'payment_type': 'cash',
            'delivery_responsible_type': 'pickup',
            'items': [
                {
                    'product': self.product.id,
                    'quantity': '13.00',
                }
            ]
        }

        response = self.client.post('/api/v1/sales/', payload, format='json')

        self.assertEqual(response.status_code, 400)
        self.assertIn('items', response.data)
        self.assertIn('13.00', str(response.data['items']))
        self.assertIn('12.50', str(response.data['items']))

    def test_confirm_blocks_sale_when_fractional_stock_is_insufficient(self):
        sale = Sale.objects.create(
            date=date(2026, 5, 16),
            company=self.company,
            customer=self.customer,
            warehouse=self.warehouse,
            created_by=self.user,
        )
        SaleItem.objects.create(
            sale=sale,
            product=self.product,
            quantity=Decimal('13.00'),
            price=Decimal('480.00'),
        )
        sale.calculate_total()

        response = self.client.post(f'/api/v1/sales/{sale.id}/confirm/')

        self.assertEqual(response.status_code, 400)
        self.assertIn('items', response.data)
        self.assertIn('12.50', str(response.data['items']))
        self.assertIn('13.00', str(response.data['items']))

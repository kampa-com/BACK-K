from decimal import Decimal

from rest_framework.test import APITestCase

from accounts.models import User
from companies.models import Company
from products.models import Product
from warehouses.models import Stock, Warehouse


class ProductPackageApiTests(APITestCase):
    def setUp(self):
        self.manager = User.objects.create_user(
            email='products-manager@example.com',
            password='testpass123',
            first_name='Products',
            last_name='Manager',
            role='manager',
        )
        self.company = Company.objects.create(
            name='Kampa Products',
            legal_name='Kampa Products LLC',
            inn='121212121',
            address='Bishkek',
            phone='+996555101010',
            created_by=self.manager,
        )
        self.warehouse = Warehouse.objects.create(
            name='Products Warehouse',
            company=self.company,
            created_by=self.manager,
        )
        self.client.force_authenticate(self.manager)

    def test_product_can_be_created_with_packages(self):
        response = self.client.post(
            '/api/v1/products/',
            {
                'name': 'Boxed Product',
                'sku': 'BOX-1',
                'warehouse': self.warehouse.id,
                'unit': 'pcs',
                'purchase_price': '10.00',
                'selling_price': '15.00',
                'packages': [
                    {
                        'name': 'РљРѕСЂРѕР±РєР°',
                        'code': 'box',
                        'units_count': '12.00',
                        'purchase_price': '100.00',
                        'selling_price': '150.00',
                    }
                ]
            },
            format='json',
        )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(len(response.data['packages']), 1)
        self.assertEqual(response.data['packages'][0]['name'], 'РљРѕСЂРѕР±РєР°')
        self.assertEqual(Decimal(response.data['packages'][0]['units_count']), Decimal('12.00'))

    def test_product_creation_creates_stock_row_for_selected_warehouse(self):
        response = self.client.post(
            '/api/v1/products/',
            {
                'name': 'Warehouse Bound Product',
                'sku': 'WH-1',
                'warehouse': self.warehouse.id,
                'unit': 'pcs',
                'purchase_price': '11.00',
                'selling_price': '17.00',
            },
            format='json',
        )

        self.assertEqual(response.status_code, 201)
        product = Product.objects.get(id=response.data['id'])
        stock = Stock.objects.get(product=product, warehouse=self.warehouse)

        self.assertEqual(product.warehouse_id, self.warehouse.id)
        self.assertEqual(stock.quantity, Decimal('0.00'))
        self.assertEqual(stock.reserved, Decimal('0.00'))

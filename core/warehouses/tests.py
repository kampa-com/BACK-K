from decimal import Decimal
from io import StringIO

from django.core.management import call_command

from rest_framework.test import APITestCase

from accounts.models import User
from companies.models import Company
from products.models import Product, ProductPackage
from warehouses.models import Warehouse, Stock, StockMovement


class StockManualAdjustmentApiTests(APITestCase):
    def setUp(self):
        self.manager = User.objects.create_user(
            email='stock-manager@example.com',
            password='testpass123',
            first_name='Stock',
            last_name='Manager',
            role='manager',
        )
        self.company = Company.objects.create(
            name='Kampa Stock',
            legal_name='Kampa Stock LLC',
            inn='777888999',
            address='Bishkek',
            phone='+996555909090',
            created_by=self.manager,
        )
        self.warehouse = Warehouse.objects.create(
            name='Manual Warehouse',
            company=self.company,
            created_by=self.manager,
        )
        self.product = Product.objects.create(
            name='Manual Product',
            sku='MANUAL-1',
            unit='pcs',
            company=self.company,
            warehouse=self.warehouse,
            selling_price=Decimal('10.00'),
            created_by=self.manager,
        )
        self.stock = Stock.objects.create(
            product=self.product,
            warehouse=self.warehouse,
            quantity=Decimal('20.00'),
            reserved=Decimal('3.00'),
        )
        self.client.force_authenticate(self.manager)

    def test_stock_can_be_adjusted_without_sale_or_purchase(self):
        response = self.client.post(
            f'/api/v1/stocks/{self.stock.id}/adjust/',
            {
                'quantity': '25.00',
                'reserved': '4.00',
                'note': 'Inventory review',
            },
            format='json',
        )

        self.assertEqual(response.status_code, 200)
        self.stock.refresh_from_db()
        movement = StockMovement.objects.get(reference_type='manual_adjustment', reference_id=self.stock.id)

        self.assertEqual(self.stock.quantity, Decimal('25.00'))
        self.assertEqual(self.stock.reserved, Decimal('4.00'))
        self.assertEqual(response.data['stock']['quantity'], '25.00')
        self.assertEqual(response.data['stock']['reserved'], '4.00')
        self.assertEqual(movement.movement_type, 'adjustment')
        self.assertEqual(movement.quantity, Decimal('5.00'))
        self.assertIn('Inventory review', movement.note)

    def test_patch_stock_logs_manual_adjustment_movement(self):
        response = self.client.patch(
            f'/api/v1/stocks/{self.stock.id}/',
            {
                'quantity': '18.00',
                'note': 'Fix stock quantity',
            },
            format='json',
        )

        self.assertEqual(response.status_code, 200)
        self.stock.refresh_from_db()
        movement = StockMovement.objects.filter(
            reference_type='manual_adjustment',
            reference_id=self.stock.id,
        ).latest('created_at')

        self.assertEqual(self.stock.quantity, Decimal('18.00'))
        self.assertEqual(self.stock.reserved, Decimal('3.00'))
        self.assertEqual(movement.quantity, Decimal('2.00'))
        self.assertIn('Fix stock quantity', movement.note)

    def test_stock_adjustment_rejects_reserved_above_quantity(self):
        response = self.client.post(
            f'/api/v1/stocks/{self.stock.id}/adjust/',
            {
                'quantity': '5.00',
                'reserved': '6.00',
            },
            format='json',
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn('reserved', response.data)

    def test_recalculate_stock_packages_converts_current_stock(self):
        ProductPackage.objects.create(
            product=self.product,
            name='Box',
            units_count=Decimal('2.00'),
        )
        self.stock.reserved = Decimal('0.00')
        self.stock.save(update_fields=['reserved'])

        preview = StringIO()
        call_command(
            'recalculate_stock_packages',
            since='2026-06-08',
            stdout=preview,
        )
        self.stock.refresh_from_db()
        self.assertEqual(self.stock.quantity, Decimal('20.00'))
        self.assertIn('20.00 package(s) x 2.00 = 40.0000', preview.getvalue())

        call_command(
            'recalculate_stock_packages',
            since='2026-06-08',
            apply=True,
            stdout=StringIO(),
        )
        self.stock.refresh_from_db()
        self.assertEqual(self.stock.quantity, Decimal('40.00'))
        self.assertTrue(
            StockMovement.objects.filter(
                reference_type='stock_package_recalculation',
                reference_id=self.stock.id,
                quantity=Decimal('20.00'),
            ).exists()
        )

        call_command(
            'recalculate_stock_packages',
            since='2026-06-08',
            apply=True,
            stdout=StringIO(),
        )
        self.stock.refresh_from_db()
        self.assertEqual(self.stock.quantity, Decimal('40.00'))

    def test_new_product_stock_can_be_created_via_collection_adjust_endpoint(self):
        new_product = Product.objects.create(
            name='Brand New Product',
            sku='NEW-1',
            unit='pcs',
            company=self.company,
            warehouse=self.warehouse,
            selling_price=Decimal('12.00'),
            created_by=self.manager,
        )

        response = self.client.post(
            '/api/v1/stocks/adjust/',
            {
                'product_id': new_product.id,
                'warehouse': self.warehouse.id,
                'quantity': '7.00',
                'reserved': '1.00',
                'note': 'Initial stock setup',
            },
            format='json',
        )

        self.assertEqual(response.status_code, 200)
        stock = Stock.objects.get(product=new_product, warehouse=self.warehouse)
        movement = StockMovement.objects.get(reference_type='manual_adjustment', reference_id=stock.id)

        self.assertEqual(stock.quantity, Decimal('7.00'))
        self.assertEqual(stock.reserved, Decimal('1.00'))
        self.assertEqual(response.data['stock']['quantity'], '7.00')
        self.assertEqual(movement.quantity, Decimal('7.00'))
        self.assertIn('Initial stock setup', movement.note)

    def test_creating_stock_with_initial_quantity_creates_adjustment_movement(self):
        new_product = Product.objects.create(
            name='Direct Stock Product',
            sku='DIRECT-1',
            unit='pcs',
            company=self.company,
            warehouse=self.warehouse,
            selling_price=Decimal('15.00'),
            created_by=self.manager,
        )

        response = self.client.post(
            '/api/v1/stocks/',
            {
                'product_id': new_product.id,
                'warehouse': self.warehouse.id,
                'quantity': '9.00',
                'reserved': '2.00',
                'note': 'Created manually',
            },
            format='json',
        )

        self.assertEqual(response.status_code, 201)
        stock = Stock.objects.get(product=new_product, warehouse=self.warehouse)
        movement = StockMovement.objects.get(reference_type='manual_adjustment', reference_id=stock.id)

        self.assertEqual(stock.quantity, Decimal('9.00'))
        self.assertEqual(stock.reserved, Decimal('2.00'))
        self.assertEqual(movement.quantity, Decimal('9.00'))
        self.assertIn('Created manually', movement.note)


class AgentWarehouseReadAccessTests(APITestCase):
    def setUp(self):
        self.manager = User.objects.create_user(
            email='warehouse-admin@example.com',
            password='testpass123',
            first_name='Warehouse',
            last_name='Admin',
            role='manager',
        )
        self.agent = User.objects.create_user(
            email='warehouse-agent@example.com',
            password='testpass123',
            first_name='Warehouse',
            last_name='Agent',
            role='agent',
        )
        self.company = Company.objects.create(
            name='Kampa Warehouse Access',
            legal_name='Kampa Warehouse Access LLC',
            inn='111000222',
            address='Bishkek',
            phone='+996555121212',
            created_by=self.manager,
        )
        self.warehouse = Warehouse.objects.create(
            name='Agent Visible Warehouse',
            company=self.company,
            created_by=self.manager,
        )
        self.product = Product.objects.create(
            name='Agent Visible Product',
            sku='AG-STOCK-1',
            unit='pcs',
            company=self.company,
            warehouse=self.warehouse,
            selling_price=Decimal('20.00'),
            created_by=self.manager,
        )
        self.stock = Stock.objects.create(
            product=self.product,
            warehouse=self.warehouse,
            quantity=Decimal('11.00'),
            reserved=Decimal('1.00'),
        )
        self.client.force_authenticate(self.agent)

    def test_agent_can_view_warehouses_and_stocks(self):
        warehouses_response = self.client.get('/api/v1/warehouses/')
        stocks_response = self.client.get('/api/v1/stocks/')

        self.assertEqual(warehouses_response.status_code, 200)
        self.assertEqual(stocks_response.status_code, 200)

        warehouse_rows = warehouses_response.data['results'] if isinstance(warehouses_response.data, dict) else warehouses_response.data
        stock_rows = stocks_response.data['results'] if isinstance(stocks_response.data, dict) else stocks_response.data

        self.assertEqual(warehouse_rows[0]['id'], self.warehouse.id)
        self.assertEqual(stock_rows[0]['id'], self.stock.id)

    def test_agent_cannot_adjust_stock(self):
        response = self.client.post(
            f'/api/v1/stocks/{self.stock.id}/adjust/',
            {
                'quantity': '13.00',
            },
            format='json',
        )

        self.assertEqual(response.status_code, 403)

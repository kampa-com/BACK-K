from datetime import date
from decimal import Decimal

from rest_framework.test import APITestCase
from django.utils import timezone

from accounts.models import User
from companies.models import Company
from counterparties.models import Supplier
from products.models import Product
from purchases.models import Purchase, PurchaseItem
from warehouses.models import Warehouse, Stock


class PurchaseInvoiceApiTests(APITestCase):
    def setUp(self):
        self.manager = User.objects.create_user(
            email='manager@example.com',
            password='testpass123',
            first_name='Test',
            last_name='Manager',
            role='manager',
        )
        self.warehouse_worker = User.objects.create_user(
            email='warehouse@example.com',
            password='testpass123',
            first_name='Main',
            last_name='Warehouse',
            role='warehouse_worker',
        )
        self.driver = User.objects.create_user(
            email='driver@example.com',
            password='testpass123',
            first_name='Test',
            last_name='Driver',
            role='driver',
        )
        self.company = Company.objects.create(
            name='Kampa',
            legal_name='Kampa LLC',
            inn='123456789',
            address='Bishkek',
            phone='+996555000000',
            created_by=self.manager,
        )
        self.supplier = Supplier.objects.create(
            name='Test Supplier',
            company=self.company,
            phone='+996555222222',
            created_by=self.manager,
        )
        self.warehouse = Warehouse.objects.create(
            name='Main Warehouse',
            company=self.company,
            created_by=self.manager,
        )
        self.product = Product.objects.create(
            name='Test Product',
            sku='SKU-1',
            unit='pcs',
            company=self.company,
            purchase_price=Decimal('10.00'),
            created_by=self.manager,
        )
        self.purchase = Purchase.objects.create(
            number='P-INV-001',
            date=date(2026, 5, 14),
            company=self.company,
            supplier=self.supplier,
            warehouse=self.warehouse,
            created_by=self.manager,
        )
        PurchaseItem.objects.create(
            purchase=self.purchase,
            product=self.product,
            quantity=Decimal('3.00'),
            price=Decimal('10.00'),
        )
        self.purchase.calculate_total()
        self.client.force_authenticate(self.manager)

    def test_purchase_invoice_endpoint_returns_printable_data(self):
        response = self.client.get(f'/api/v1/purchases/{self.purchase.id}/invoice/')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['document_type'], 'purchase_supply')
        self.assertEqual(response.data['counterparty']['name'], self.supplier.name)
        self.assertIn(response.data.get('assigned_driver_name'), ['', None])
        self.assertEqual(response.data['warehouse']['name'], self.warehouse.name)
        self.assertEqual(response.data['total_amount'], '30.00')
        self.assertEqual(len(response.data['items']), 1)
        self.assertEqual(response.data['items'][0]['product_name'], self.product.name)

    def test_driver_cannot_open_purchase_invoice_anymore(self):
        self.client.force_authenticate(self.driver)

        response = self.client.get(f'/api/v1/purchases/{self.purchase.id}/invoice/')

        self.assertEqual(response.status_code, 404)

    def test_purchase_can_be_marked_on_credit(self):
        purchase = Purchase.objects.create(
            number='P-INV-002',
            date=date(2026, 5, 15),
            company=self.company,
            supplier=self.supplier,
            warehouse=self.warehouse,
            created_by=self.manager,
            on_credit=True,
        )
        self.assertTrue(purchase.on_credit)

    def test_ready_for_receiving_shows_confirmed_purchases(self):
        self.purchase.status = 'arrived'
        self.purchase.save(update_fields=['status'])

        response = self.client.get('/api/v1/purchases/ready_for_receiving/')

        self.assertEqual(response.status_code, 200)
        rows = response.data['results'] if isinstance(response.data, dict) and 'results' in response.data else response.data
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['id'], self.purchase.id)

    def test_driver_sees_assigned_purchase_in_my_deliveries(self):
        self.purchase.status = 'confirmed'
        self.purchase.assigned_driver = self.driver
        self.purchase.assigned_at = timezone.now()
        self.purchase.status = 'assigned'
        self.purchase.save(update_fields=['assigned_driver', 'assigned_at', 'status'])
        self.client.force_authenticate(self.driver)

        response = self.client.get('/api/v1/purchases/my_deliveries/')

        self.assertEqual(response.status_code, 200)
        rows = response.data['results'] if isinstance(response.data, dict) and 'results' in response.data else response.data
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['id'], self.purchase.id)

    def test_manager_can_assign_supplier_driver_and_see_delivery_list(self):
        self.purchase.status = 'confirmed'
        self.purchase.save(update_fields=['status'])

        assign_response = self.client.post(
            f'/api/v1/purchases/{self.purchase.id}/assign_driver/',
            {
                'supplier_driver_name': 'Supplier Driver',
                'supplier_driver_phone': '+996700000001',
                'note': 'Pickup from supplier',
            },
            format='json'
        )

        self.assertEqual(assign_response.status_code, 200)
        self.assertEqual(assign_response.data['supplier_driver_name'], 'Supplier Driver')
        self.assertEqual(assign_response.data['supplier_driver_phone'], '+996700000001')
        self.assertEqual(assign_response.data['assigned_driver'], None)

        response = self.client.get('/api/v1/purchases/my_deliveries/?delivery_type=supplier')

        self.assertEqual(response.status_code, 200)
        rows = response.data['results'] if isinstance(response.data, dict) and 'results' in response.data else response.data
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['id'], self.purchase.id)
        self.assertEqual(rows[0]['supplier_driver_name'], 'Supplier Driver')

    def test_manager_can_update_purchase_delivery_status_manually(self):
        self.purchase.status = 'confirmed'
        self.purchase.save(update_fields=['status'])

        assign_response = self.client.post(
            f'/api/v1/purchases/{self.purchase.id}/assign_driver/',
            {
                'supplier_driver_name': 'Supplier Driver',
                'supplier_driver_phone': '+996700000001',
                'note': 'Pickup from supplier',
            },
            format='json'
        )
        self.assertEqual(assign_response.status_code, 200)

        start_response = self.client.post(
            f'/api/v1/purchases/{self.purchase.id}/start_delivery/',
            {'note': 'Left supplier warehouse'},
            format='json'
        )
        self.assertEqual(start_response.status_code, 200)
        self.assertEqual(start_response.data['status'], 'in_transit')
        self.assertEqual(start_response.data['supplier_driver_name'], 'Supplier Driver')

        arrive_response = self.client.post(
            f'/api/v1/purchases/{self.purchase.id}/arrive/',
            {'note': 'Arrived to our warehouse'},
            format='json'
        )
        self.assertEqual(arrive_response.status_code, 200)
        self.assertEqual(arrive_response.data['status'], 'arrived')
        self.assertEqual(arrive_response.data['supplier_driver_name'], 'Supplier Driver')

    def test_warehouse_worker_can_receive_arrived_purchase(self):
        self.purchase.status = 'arrived'
        self.purchase.arrived_at = timezone.now()
        self.purchase.save(update_fields=['status', 'arrived_at'])
        self.client.force_authenticate(self.warehouse_worker)

        response = self.client.post(
            f'/api/v1/purchases/{self.purchase.id}/receive/',
            {'note': 'Accepted on warehouse'},
            format='json'
        )

        self.assertEqual(response.status_code, 200)
        self.purchase.refresh_from_db()
        stock = Stock.objects.get(product=self.product, warehouse=self.warehouse)
        self.assertEqual(self.purchase.status, 'received')
        self.assertEqual(stock.quantity, Decimal('3.00'))
        self.assertEqual(self.purchase.received_by, self.warehouse_worker)

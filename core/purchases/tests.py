from datetime import date
from decimal import Decimal
from io import StringIO

from django.core.management import call_command
from django.utils import timezone
from rest_framework.test import APITestCase

from accounts.models import User
from companies.models import Company
from counterparties.models import Supplier
from finance.models import Cashbox, Payment
from products.models import Product, ProductPackage
from purchases.models import (
    Purchase,
    PurchaseItem,
    PurchaseItemPackage,
    SupplierReturn,
)
from warehouses.models import Warehouse, Stock, StockMovement
from utils.testing import assign_company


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
        # Сотрудник работает в компании — иначе изоляция данных его к ним не пустит.
        assign_company(self.company, self)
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
        self.cashbox = Cashbox.objects.create(
            name='Main Cashbox',
            type='cash',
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
        self.purchase_item = PurchaseItem.objects.create(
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

    def test_purchase_can_be_created_with_package_quantity(self):
        package = ProductPackage.objects.create(
            product=self.product,
            name='Коробка',
            code='box',
            units_count=Decimal('12.00'),
            purchase_price=Decimal('960.00'),
        )
        response = self.client.post(
            '/api/v1/purchases/',
            {
                'date': '2026-05-16',
                'supplier': self.supplier.id,
                'warehouse': self.warehouse.id,
                'payment_type': 'cash',
                'items': [
                    {
                        'product': self.product.id,
                        'package': package.id,
                        'package_quantity': '2.00',
                    }
                ],
            },
            format='json',
        )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['items'][0]['package_id'], package.id)
        self.assertEqual(response.data['items'][0]['package_name'], 'Коробка')
        self.assertEqual(response.data['items'][0]['package_quantity'], '2.00')
        self.assertEqual(response.data['items'][0]['quantity'], '24.00')
        self.assertEqual(response.data['total_amount'], '1920.00')

    def test_purchase_invoice_returns_package_fields(self):
        package = ProductPackage.objects.create(
            product=self.product,
            name='Паллета',
            code='pallet',
            units_count=Decimal('8.00'),
            purchase_price=Decimal('560.00'),
        )
        purchase_item = self.purchase.items.first()
        purchase_item.quantity = Decimal('8.00')
        purchase_item.price = Decimal('70.00')
        purchase_item.save(update_fields=['quantity', 'price'])
        PurchaseItemPackage.objects.create(
            purchase_item=purchase_item,
            package=package,
            package_quantity=Decimal('1.00'),
        )
        self.purchase.calculate_total()

        response = self.client.get(f'/api/v1/purchases/{self.purchase.id}/invoice/')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['items'][0]['package_name'], 'Паллета')
        self.assertEqual(response.data['items'][0]['package_quantity'], '1.00')
        self.assertEqual(Decimal(response.data['items'][0]['package_units_count']), Decimal('8.00'))
        self.assertEqual(Decimal(response.data['items'][0]['package_price']), Decimal('560.00'))

    def test_reset_purchases_to_draft_rolls_back_received_stock(self):
        self.purchase_item.accepted_quantity = Decimal('3.00')
        self.purchase_item.save(update_fields=['accepted_quantity'])
        self.purchase.status = 'received'
        self.purchase.received_by = self.warehouse_worker
        self.purchase.received_at = timezone.now()
        self.purchase.save(update_fields=['status', 'received_by', 'received_at'])
        stock = Stock.objects.create(
            product=self.product,
            warehouse=self.warehouse,
            quantity=Decimal('10.00'),
        )

        preview = StringIO()
        call_command('reset_purchases_to_draft', since='2026-06-08', stdout=preview)
        stock.refresh_from_db()
        self.purchase.refresh_from_db()
        self.assertEqual(stock.quantity, Decimal('10.00'))
        self.assertEqual(self.purchase.status, 'received')
        self.assertIn('DRY RUN', preview.getvalue())

        call_command(
            'reset_purchases_to_draft',
            since='2026-06-08',
            apply=True,
            stdout=StringIO(),
        )

        stock.refresh_from_db()
        self.purchase_item.refresh_from_db()
        self.purchase.refresh_from_db()
        self.assertEqual(stock.quantity, Decimal('7.00'))
        self.assertEqual(self.purchase.status, 'draft')
        self.assertIsNone(self.purchase.received_by)
        self.assertIsNone(self.purchase.received_at)
        self.assertEqual(self.purchase_item.accepted_quantity, Decimal('0.00'))
        self.assertEqual(self.purchase_item.returned_quantity, Decimal('0.00'))
        self.assertTrue(
            StockMovement.objects.filter(
                reference_type='purchase_receipt_reversal',
                reference_id=self.purchase.id,
                quantity=Decimal('3.00'),
            ).exists()
        )

    def test_recalculate_draft_purchase_packages_converts_box_count(self):
        package = ProductPackage.objects.create(
            product=self.product,
            name='Box',
            units_count=Decimal('12.00'),
            purchase_price=Decimal('120.00'),
        )
        self.purchase_item.quantity = Decimal('20.00')
        self.purchase_item.price = Decimal('120.00')
        self.purchase_item.save(update_fields=['quantity', 'price'])
        self.purchase.calculate_total()

        preview = StringIO()
        call_command(
            'recalculate_draft_purchase_packages',
            since='2026-06-08',
            stdout=preview,
        )
        self.purchase_item.refresh_from_db()
        self.assertEqual(self.purchase_item.quantity, Decimal('20.00'))
        self.assertIn('20.00 package(s) x 12.00 = 240.0000', preview.getvalue())

        call_command(
            'recalculate_draft_purchase_packages',
            since='2026-06-08',
            apply=True,
            stdout=StringIO(),
        )

        self.purchase_item.refresh_from_db()
        self.purchase.refresh_from_db()
        selection = self.purchase_item.package_selection
        self.assertEqual(self.purchase_item.quantity, Decimal('240.00'))
        self.assertEqual(self.purchase_item.price, Decimal('10.00'))
        self.assertEqual(self.purchase.total_amount, Decimal('2400.00'))
        self.assertEqual(selection.package, package)
        self.assertEqual(selection.package_quantity, Decimal('20.00'))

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

    def test_manager_can_change_received_purchase_status_and_rollback_stock(self):
        self.purchase_item.accepted_quantity = Decimal('3.00')
        self.purchase_item.save(update_fields=['accepted_quantity'])
        self.purchase.status = 'received'
        self.purchase.received_by = self.warehouse_worker
        self.purchase.received_at = timezone.now()
        self.purchase.save(update_fields=['status', 'received_by', 'received_at'])
        stock = Stock.objects.create(
            product=self.product,
            warehouse=self.warehouse,
            quantity=Decimal('10.00'),
        )

        response = self.client.post(
            f'/api/v1/purchases/{self.purchase.id}/set_status/',
            {'status': 'draft'},
            format='json',
        )

        self.assertEqual(response.status_code, 200)
        stock.refresh_from_db()
        self.purchase.refresh_from_db()
        self.purchase_item.refresh_from_db()
        self.assertEqual(stock.quantity, Decimal('7.00'))
        self.assertEqual(self.purchase.status, 'draft')
        self.assertEqual(self.purchase_item.accepted_quantity, Decimal('0.00'))

    def test_manager_can_delete_received_purchase_and_rollback_stock(self):
        self.purchase_item.accepted_quantity = Decimal('3.00')
        self.purchase_item.save(update_fields=['accepted_quantity'])
        self.purchase.status = 'received'
        self.purchase.received_by = self.warehouse_worker
        self.purchase.received_at = timezone.now()
        self.purchase.save(update_fields=['status', 'received_by', 'received_at'])
        stock = Stock.objects.create(
            product=self.product,
            warehouse=self.warehouse,
            quantity=Decimal('10.00'),
        )

        response = self.client.delete(f'/api/v1/purchases/{self.purchase.id}/')

        self.assertEqual(response.status_code, 204)
        stock.refresh_from_db()
        self.assertEqual(stock.quantity, Decimal('7.00'))
        self.assertFalse(Purchase.objects.filter(pk=self.purchase.pk).exists())

    def test_purchase_model_delete_rolls_back_received_stock_and_payments(self):
        self.purchase.status = 'confirmed'
        self.purchase.save(update_fields=['status'])
        self.client.force_authenticate(self.warehouse_worker)
        self.client.post(
            f'/api/v1/purchases/{self.purchase.id}/receive/',
            {'note': 'Accepted on warehouse'},
            format='json'
        )

        payment = Payment.objects.create(
            date=date(2026, 5, 14),
            company=self.company,
            cashbox=self.cashbox,
            direction='out',
            method='cash',
            amount=Decimal('30.00'),
            purchase=self.purchase,
            created_by=self.manager,
        )

        self.purchase.refresh_from_db()
        stock = Stock.objects.get(product=self.product, warehouse=self.warehouse)
        self.assertEqual(stock.quantity, Decimal('3.00'))
        self.assertEqual(self.purchase.paid_amount, Decimal('30.00'))

        self.purchase.delete()

        self.cashbox.refresh_from_db()
        stock.refresh_from_db()
        self.supplier.refresh_from_db()
        self.assertEqual(stock.quantity, Decimal('0.00'))
        self.assertEqual(self.cashbox.balance, Decimal('0.00'))
        self.assertEqual(self.supplier.balance, Decimal('0.00'))
        self.assertFalse(Payment.objects.filter(id=payment.id).exists())
        self.assertFalse(Purchase.objects.filter(pk=self.purchase.pk).exists())

    def test_final_purchase_status_cannot_be_changed_or_deleted(self):
        self.purchase.status = 'completed'
        self.purchase.save(update_fields=['status'])

        status_response = self.client.post(
            f'/api/v1/purchases/{self.purchase.id}/set_status/',
            {'status': 'draft'},
            format='json',
        )
        delete_response = self.client.delete(f'/api/v1/purchases/{self.purchase.id}/')

        self.assertEqual(status_response.status_code, 400)
        self.assertEqual(delete_response.status_code, 400)

    def test_ready_for_receiving_shows_confirmed_purchases(self):
        self.purchase.status = 'confirmed'
        self.purchase.save(update_fields=['status'])

        response = self.client.get('/api/v1/purchases/ready_for_receiving/')

        self.assertEqual(response.status_code, 200)
        rows = response.data['results'] if isinstance(response.data, dict) and 'results' in response.data else response.data
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['id'], self.purchase.id)
        self.assertEqual(rows[0]['warehouse_name'], self.warehouse.name)
        self.assertEqual(rows[0]['items'][0]['product_name'], self.product.name)
        self.assertEqual(rows[0]['items'][0]['quantity'], '3.00')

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

    def test_warehouse_worker_can_edit_purchase_before_receiving(self):
        self.purchase.status = 'confirmed'
        self.purchase.save(update_fields=['status'])
        self.client.force_authenticate(self.warehouse_worker)

        response = self.client.patch(
            f'/api/v1/purchases/{self.purchase.id}/',
            {
                'items': [
                    {
                        'product': self.product.id,
                        'quantity': '4.00',
                        'price': '11.00',
                    }
                ],
            },
            format='json'
        )

        self.assertEqual(response.status_code, 200)
        self.purchase.refresh_from_db()
        item = self.purchase.items.get()
        self.assertEqual(self.purchase.status, 'confirmed')
        self.assertEqual(item.quantity, Decimal('4.00'))
        self.assertEqual(item.price, Decimal('11.00'))
        self.assertEqual(self.purchase.total_amount, Decimal('44.00'))

    def test_warehouse_worker_can_receive_confirmed_purchase(self):
        self.purchase.status = 'confirmed'
        self.purchase.save(update_fields=['status'])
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
        self.assertIsNotNone(self.purchase.arrived_at)

    def test_warehouse_worker_can_partially_receive_purchase_and_return_rest(self):
        self.purchase.status = 'confirmed'
        self.purchase.save(update_fields=['status'])
        self.client.force_authenticate(self.warehouse_worker)

        response = self.client.post(
            f'/api/v1/purchases/{self.purchase.id}/receive/',
            {
                'note': 'One item accepted, rest returned',
                'items': [
                    {'item_id': self.purchase_item.id, 'accepted_quantity': '1.00'}
                ],
            },
            format='json'
        )

        self.assertEqual(response.status_code, 200)
        self.purchase.refresh_from_db()
        self.purchase_item.refresh_from_db()
        stock = Stock.objects.get(product=self.product, warehouse=self.warehouse)

        self.assertEqual(self.purchase.status, 'received')
        self.assertEqual(self.purchase.total_amount, Decimal('10.00'))
        self.assertEqual(stock.quantity, Decimal('1.00'))
        self.assertEqual(self.purchase_item.accepted_quantity, Decimal('1.00'))
        self.assertEqual(self.purchase_item.returned_quantity, Decimal('2.00'))
        self.assertEqual(response.data['items'][0]['accepted_quantity'], '1.00')
        self.assertEqual(response.data['items'][0]['returned_quantity'], '2.00')
        supplier_return = SupplierReturn.objects.get(supplier=self.supplier, warehouse=self.warehouse)
        self.assertEqual(supplier_return.status, 'draft')
        self.assertEqual(supplier_return.total_amount, Decimal('20.00'))
        self.assertEqual(supplier_return.items.count(), 1)
        self.assertEqual(supplier_return.items.first().quantity, Decimal('2.00'))

    def test_manager_can_edit_received_purchase_quantity_by_stock_delta(self):
        self.purchase.status = 'confirmed'
        self.purchase.save(update_fields=['status'])
        self.client.force_authenticate(self.warehouse_worker)
        self.client.post(
            f'/api/v1/purchases/{self.purchase.id}/receive/',
            {
                'note': 'One item accepted, rest returned',
                'items': [
                    {'item_id': self.purchase_item.id, 'accepted_quantity': '1.00'}
                ],
            },
            format='json'
        )

        self.client.force_authenticate(self.manager)
        update_response = self.client.patch(
            f'/api/v1/purchases/{self.purchase.id}/',
            {
                'items': [
                    {
                        'product': self.product.id,
                        'quantity': '5.00',
                        'price': '10.00',
                    }
                ],
            },
            format='json'
        )

        self.assertEqual(update_response.status_code, 200)
        self.purchase.refresh_from_db()
        self.supplier.refresh_from_db()
        stock = Stock.objects.get(product=self.product, warehouse=self.warehouse)

        self.assertEqual(self.purchase.status, 'received')
        self.assertEqual(self.purchase.total_amount, Decimal('50.00'))
        self.assertEqual(stock.quantity, Decimal('5.00'))
        self.assertEqual(self.supplier.balance, Decimal('50.00'))
        self.assertEqual(self.purchase.items.count(), 1)
        self.assertFalse(SupplierReturn.objects.filter(
            supplier=self.supplier,
            warehouse=self.warehouse,
            status='draft',
            note__startswith='[auto_purchase_return]',
        ).exists())

    def test_manager_can_reduce_received_purchase_without_full_rollback(self):
        self.purchase.status = 'confirmed'
        self.purchase.save(update_fields=['status'])
        self.client.force_authenticate(self.warehouse_worker)
        self.client.post(
            f'/api/v1/purchases/{self.purchase.id}/receive/',
            {'note': 'Accepted on warehouse'},
            format='json'
        )

        stock = Stock.objects.get(product=self.product, warehouse=self.warehouse)
        stock.quantity = Decimal('1.00')
        stock.save(update_fields=['quantity', 'updated_at'])

        self.client.force_authenticate(self.manager)
        response = self.client.patch(
            f'/api/v1/purchases/{self.purchase.id}/',
            {
                'items': [
                    {
                        'product': self.product.id,
                        'quantity': '2.00',
                        'price': '10.00',
                    }
                ],
            },
            format='json'
        )

        self.assertEqual(response.status_code, 200)
        self.purchase.refresh_from_db()
        stock.refresh_from_db()
        item = self.purchase.items.get()

        self.assertEqual(self.purchase.status, 'received')
        self.assertEqual(self.purchase.total_amount, Decimal('20.00'))
        self.assertEqual(item.accepted_quantity, Decimal('2.00'))
        self.assertEqual(stock.quantity, Decimal('0.00'))
        self.assertTrue(
            StockMovement.objects.filter(
                reference_type='purchase_receipt_adjustment',
                reference_id=self.purchase.id,
                movement_type='out',
                quantity=Decimal('1.00'),
            ).exists()
        )

    def test_manager_can_edit_received_purchase_price_without_stock_rollback(self):
        self.purchase.status = 'confirmed'
        self.purchase.save(update_fields=['status'])
        self.client.force_authenticate(self.warehouse_worker)
        self.client.post(
            f'/api/v1/purchases/{self.purchase.id}/receive/',
            {'note': 'Accepted on warehouse'},
            format='json'
        )

        stock = Stock.objects.get(product=self.product, warehouse=self.warehouse)
        stock.quantity = Decimal('0.00')
        stock.save(update_fields=['quantity', 'updated_at'])

        self.client.force_authenticate(self.manager)
        response = self.client.patch(
            f'/api/v1/purchases/{self.purchase.id}/',
            {
                'items': [
                    {
                        'product': self.product.id,
                        'quantity': '3.00',
                        'price': '12.00',
                    }
                ],
            },
            format='json'
        )

        self.assertEqual(response.status_code, 200)
        self.purchase.refresh_from_db()
        self.purchase_item.refresh_from_db()
        stock.refresh_from_db()

        self.assertEqual(self.purchase.status, 'received')
        self.assertEqual(self.purchase.total_amount, Decimal('36.00'))
        self.assertEqual(self.purchase_item.price, Decimal('12.00'))
        self.assertEqual(self.purchase_item.accepted_quantity, Decimal('3.00'))
        self.assertEqual(stock.quantity, Decimal('0.00'))
        self.assertFalse(
            StockMovement.objects.filter(
                reference_type='purchase_receipt_reversal',
                reference_id=self.purchase.id,
            ).exists()
        )
        self.supplier.refresh_from_db()
        self.assertEqual(self.supplier.balance, Decimal('36.00'))

    def test_manager_can_replace_received_purchase_product_by_delta(self):
        second_product = Product.objects.create(
            name='Replacement Purchase Product',
            sku='SKU-REPL',
            unit='pcs',
            company=self.company,
            purchase_price=Decimal('15.00'),
            created_by=self.manager,
        )
        self.purchase.status = 'confirmed'
        self.purchase.save(update_fields=['status'])
        self.client.force_authenticate(self.warehouse_worker)
        self.client.post(
            f'/api/v1/purchases/{self.purchase.id}/receive/',
            {'note': 'Accepted on warehouse'},
            format='json'
        )

        self.client.force_authenticate(self.manager)
        response = self.client.patch(
            f'/api/v1/purchases/{self.purchase.id}/',
            {
                'items': [
                    {
                        'product': second_product.id,
                        'quantity': '3.00',
                        'price': '15.00',
                    }
                ],
            },
            format='json'
        )

        self.assertEqual(response.status_code, 200)
        self.purchase.refresh_from_db()
        old_stock = Stock.objects.get(product=self.product, warehouse=self.warehouse)
        new_stock = Stock.objects.get(product=second_product, warehouse=self.warehouse)
        item = self.purchase.items.get()

        self.assertEqual(self.purchase.status, 'received')
        self.assertEqual(item.product, second_product)
        self.assertEqual(item.accepted_quantity, Decimal('3.00'))
        self.assertEqual(old_stock.quantity, Decimal('0.00'))
        self.assertEqual(new_stock.quantity, Decimal('3.00'))
        self.assertEqual(self.purchase.total_amount, Decimal('45.00'))
    def test_manager_can_move_received_purchase_to_another_warehouse_by_delta(self):
        second_warehouse = Warehouse.objects.create(
            name='Second Purchase Warehouse',
            company=self.company,
            created_by=self.manager,
        )
        self.purchase.status = 'confirmed'
        self.purchase.save(update_fields=['status'])
        self.client.force_authenticate(self.warehouse_worker)
        self.client.post(
            f'/api/v1/purchases/{self.purchase.id}/receive/',
            {'note': 'Accepted on warehouse'},
            format='json'
        )

        self.client.force_authenticate(self.manager)
        response = self.client.patch(
            f'/api/v1/purchases/{self.purchase.id}/',
            {'warehouse': second_warehouse.id},
            format='json'
        )

        self.assertEqual(response.status_code, 200)
        self.purchase.refresh_from_db()
        old_stock = Stock.objects.get(product=self.product, warehouse=self.warehouse)
        new_stock = Stock.objects.get(product=self.product, warehouse=second_warehouse)

        self.assertEqual(self.purchase.status, 'received')
        self.assertEqual(self.purchase.warehouse, second_warehouse)
        self.assertEqual(old_stock.quantity, Decimal('0.00'))
        self.assertEqual(new_stock.quantity, Decimal('3.00'))
        self.assertEqual(
            StockMovement.objects.filter(
                reference_type='purchase_receipt_adjustment',
                reference_id=self.purchase.id,
            ).count(),
            2,
        )
    def test_edit_received_purchase_with_insufficient_free_stock_returns_400(self):
        self.purchase.status = 'confirmed'
        self.purchase.save(update_fields=['status'])
        self.client.force_authenticate(self.warehouse_worker)
        self.client.post(
            f'/api/v1/purchases/{self.purchase.id}/receive/',
            {'note': 'Accepted on warehouse'},
            format='json'
        )

        stock = Stock.objects.get(product=self.product, warehouse=self.warehouse)
        stock.quantity = Decimal('1.00')
        stock.save(update_fields=['quantity', 'updated_at'])

        self.client.force_authenticate(self.manager)
        response = self.client.patch(
            f'/api/v1/purchases/{self.purchase.id}/',
            {
                'items': [
                    {
                        'product': self.product.id,
                        'quantity': '1.00',
                        'price': '10.00',
                    }
                ],
            },
            format='json'
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn('items', response.data)

    def test_manager_can_delete_received_purchase_with_safe_stock_rollback(self):
        self.purchase.status = 'confirmed'
        self.purchase.save(update_fields=['status'])
        self.client.force_authenticate(self.warehouse_worker)
        self.client.post(
            f'/api/v1/purchases/{self.purchase.id}/receive/',
            {'note': 'Accepted on warehouse'},
            format='json'
        )

        self.client.force_authenticate(self.manager)
        delete_response = self.client.delete(f'/api/v1/purchases/{self.purchase.id}/')

        self.assertEqual(delete_response.status_code, 204)
        self.supplier.refresh_from_db()
        stock = Stock.objects.get(product=self.product, warehouse=self.warehouse)
        self.assertEqual(stock.quantity, Decimal('0.00'))
        self.assertEqual(self.supplier.balance, Decimal('0.00'))
        self.assertFalse(Purchase.objects.filter(id=self.purchase.id).exists())

    def test_cancelling_purchase_clears_supplier_debt(self):
        self.purchase.status = 'confirmed'
        self.purchase.save(update_fields=['status'])
        self.supplier.refresh_from_db()
        self.assertEqual(self.supplier.balance, Decimal('30.00'))

        response = self.client.post(f'/api/v1/purchases/{self.purchase.id}/cancel/')

        self.assertEqual(response.status_code, 200)
        self.purchase.refresh_from_db()
        self.supplier.refresh_from_db()
        self.assertEqual(self.purchase.status, 'cancelled')
        self.assertEqual(self.supplier.balance, Decimal('0.00'))

    def test_cancelling_purchase_removes_payments_and_resets_paid_amount(self):
        self.purchase.status = 'confirmed'
        self.purchase.save(update_fields=['status'])
        payment = Payment.objects.create(
            date=date(2026, 5, 14),
            company=self.company,
            cashbox=self.cashbox,
            direction='out',
            method='cash',
            amount=Decimal('15.00'),
            purchase=self.purchase,
            created_by=self.manager,
        )

        self.purchase.refresh_from_db()
        self.cashbox.refresh_from_db()
        self.assertEqual(self.purchase.paid_amount, Decimal('15.00'))
        self.assertEqual(self.cashbox.balance, Decimal('-15.00'))

        response = self.client.post(f'/api/v1/purchases/{self.purchase.id}/cancel/')

        self.assertEqual(response.status_code, 200)
        self.purchase.refresh_from_db()
        self.cashbox.refresh_from_db()
        self.supplier.refresh_from_db()
        self.assertEqual(self.purchase.status, 'cancelled')
        self.assertEqual(self.purchase.paid_amount, Decimal('0.00'))
        self.assertEqual(self.cashbox.balance, Decimal('0.00'))
        self.assertEqual(self.supplier.balance, Decimal('0.00'))
        self.assertFalse(Payment.objects.filter(id=payment.id).exists())

    def test_receive_rejects_quantity_above_purchase_item_quantity(self):
        self.purchase.status = 'confirmed'
        self.purchase.save(update_fields=['status'])
        self.client.force_authenticate(self.warehouse_worker)

        response = self.client.post(
            f'/api/v1/purchases/{self.purchase.id}/receive/',
            {
                'items': [
                    {'item_id': self.purchase_item.id, 'accepted_quantity': '4.00'}
                ],
            },
            format='json'
        )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(Stock.objects.filter(product=self.product, warehouse=self.warehouse).exists())

    def test_manager_can_return_existing_stock_to_supplier(self):
        Stock.objects.create(
            product=self.product,
            warehouse=self.warehouse,
            quantity=Decimal('5.00'),
        )
        self.purchase.status = 'received'
        self.purchase.save(update_fields=['status'])
        self.supplier.refresh_from_db()
        self.assertEqual(self.supplier.balance, Decimal('30.00'))

        create_response = self.client.post(
            '/api/v1/supplier-returns/',
            {
                'date': '2026-05-30',
                'supplier': self.supplier.id,
                'warehouse': self.warehouse.id,
                'note': 'Damaged batch',
                'items': [
                    {
                        'product': self.product.id,
                        'quantity': '2.00',
                    }
                ],
            },
            format='json',
        )

        self.assertEqual(create_response.status_code, 201)
        self.assertEqual(create_response.data['status'], 'draft')
        self.assertEqual(create_response.data['total_amount'], '20.00')

        confirm_response = self.client.post(
            f"/api/v1/supplier-returns/{create_response.data['id']}/confirm/",
            format='json',
        )

        self.assertEqual(confirm_response.status_code, 200)
        self.assertEqual(confirm_response.data['status'], 'confirmed')

        stock = Stock.objects.get(product=self.product, warehouse=self.warehouse)
        self.supplier.refresh_from_db()
        self.assertEqual(stock.quantity, Decimal('3.00'))
        self.assertEqual(self.supplier.balance, Decimal('10.00'))

    def test_supplier_return_blocks_when_stock_is_insufficient(self):
        Stock.objects.create(
            product=self.product,
            warehouse=self.warehouse,
            quantity=Decimal('1.00'),
        )

        create_response = self.client.post(
            '/api/v1/supplier-returns/',
            {
                'date': '2026-05-30',
                'supplier': self.supplier.id,
                'warehouse': self.warehouse.id,
                'items': [
                    {
                        'product': self.product.id,
                        'quantity': '2.00',
                    }
                ],
            },
            format='json',
        )

        self.assertEqual(create_response.status_code, 201)

        confirm_response = self.client.post(
            f"/api/v1/supplier-returns/{create_response.data['id']}/confirm/",
            format='json',
        )

        self.assertEqual(confirm_response.status_code, 400)

    def test_manager_can_set_driver_during_purchase_creation(self):
        response = self.client.post(
            '/api/v1/purchases/',
            {
                'date': '2026-05-31',
                'supplier': self.supplier.id,
                'warehouse': self.warehouse.id,
                'assigned_driver': self.driver.id,
                'use_driver': True,
                'items': [
                    {
                        'product': self.product.id,
                        'quantity': '2.00',
                        'price': '10.00',
                    }
                ],
            },
            format='json',
        )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['assigned_driver'], self.driver.id)


class PurchaseListSearchTests(APITestCase):
    def setUp(self):
        self.manager = User.objects.create_user(
            email='purchase-search-manager@example.com',
            password='testpass123',
            first_name='Search',
            last_name='Manager',
            role='manager',
            phone='+996555101010',
        )
        self.driver = User.objects.create_user(
            email='purchase-driver@example.com',
            password='testpass123',
            first_name='Azamat',
            last_name='Driverov',
            role='driver',
            phone='+996555202020',
        )
        self.company = Company.objects.create(
            name='Search Purchases Co',
            legal_name='Search Purchases Co LLC',
            inn='444222111',
            address='Bishkek',
            phone='+996555303030',
            created_by=self.manager,
        )
        # Сотрудник работает в компании — иначе изоляция данных его к ним не пустит.
        assign_company(self.company, self)
        self.supplier = Supplier.objects.create(
            name='Target Supplier',
            company=self.company,
            phone='+996700123123',
            email='target-supplier@example.com',
            created_by=self.manager,
        )
        other_supplier = Supplier.objects.create(
            name='Other Supplier',
            company=self.company,
            phone='+996700456456',
            email='other-supplier@example.com',
            created_by=self.manager,
        )
        self.warehouse = Warehouse.objects.create(
            name='Purchase Search Warehouse',
            company=self.company,
            created_by=self.manager,
        )
        self.product = Product.objects.create(
            name='Purchase Search Product',
            sku='PSEARCH-1',
            unit='pcs',
            company=self.company,
            purchase_price=Decimal('20.00'),
            created_by=self.manager,
        )
        self.purchase = Purchase.objects.create(
            number='P-SEARCH-001',
            date=date(2026, 6, 10),
            company=self.company,
            supplier=self.supplier,
            warehouse=self.warehouse,
            created_by=self.manager,
            assigned_driver=self.driver,
        )
        PurchaseItem.objects.create(
            purchase=self.purchase,
            product=self.product,
            quantity=Decimal('2.00'),
            price=Decimal('20.00'),
        )
        self.purchase.calculate_total()

        other_purchase = Purchase.objects.create(
            number='P-SEARCH-002',
            date=date(2026, 6, 11),
            company=self.company,
            supplier=other_supplier,
            warehouse=self.warehouse,
            created_by=self.manager,
        )
        PurchaseItem.objects.create(
            purchase=other_purchase,
            product=self.product,
            quantity=Decimal('1.00'),
            price=Decimal('20.00'),
        )
        other_purchase.calculate_total()
        self.client.force_authenticate(self.manager)

    def test_purchases_list_supports_number_supplier_agent_and_date_filters(self):
        response = self.client.get(
            '/api/v1/purchases/',
            {
                'number': 'SEARCH-001',
                'supplier_name': 'Target Supplier',
                'agent': 'Azamat',
                'date': '2026-06-10',
            },
        )

        self.assertEqual(response.status_code, 200)
        rows = response.data['results'] if isinstance(response.data, dict) and 'results' in response.data else response.data
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['id'], self.purchase.id)

    def test_purchases_list_supports_product_search(self):
        response = self.client.get(
            '/api/v1/purchases/',
            {
                'product_name': 'Purchase Search Product',
            },
        )

        self.assertEqual(response.status_code, 200)
        rows = response.data['results'] if isinstance(response.data, dict) and 'results' in response.data else response.data
        self.assertEqual(len(rows), 2)
        returned_ids = {row['id'] for row in rows}
        self.assertEqual(returned_ids, {self.purchase.id, Purchase.objects.get(number='P-SEARCH-002').id})

from datetime import date
from decimal import Decimal

from django.utils import timezone
from rest_framework.test import APITestCase

from accounts.models import User
from companies.models import Company
from companies.models import CompanyMember
from counterparties.models import Customer, DebtEntry
from finance.models import Cashbox, Payment
from products.models import ProductPackage
from products.models import Product
from sales.models import Sale, SaleItem
from warehouses.models import Warehouse, Stock, StockMovement
from utils.testing import assign_company


class SaleInvoiceApiTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            email='manager@example.com',
            password='testpass123',
            first_name='Test',
            last_name='Manager',
            role='manager',
        )
        self.warehouse_worker = User.objects.create_user(
            email='warehouse-sale@example.com',
            password='testpass123',
            first_name='Sale',
            last_name='Warehouse',
            role='warehouse_worker',
        )
        self.agent = User.objects.create_user(
            email='agent-invoice@example.com',
            password='testpass123',
            first_name='Invoice',
            last_name='Agent',
            phone='+996555222333',
            role='agent',
        )
        self.company = Company.objects.create(
            name='Kampa',
            legal_name='Kampa LLC',
            inn='123456789',
            address='Bishkek',
            phone='+996555000000',
            created_by=self.user,
        )
        # Сотрудник работает в компании — иначе изоляция данных его к ним не пустит.
        assign_company(self.company, self)
        self.customer = Customer.objects.create(
            name='Test Customer',
            company=self.company,
            inn='987654321',
            contact_person='Customer Contact',
            phone='+996555111111',
            email='customer@example.com',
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
            delivery_responsible_type='agent',
            assigned_agent=self.agent,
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
        self.assertTrue(response.data['title'])
        self.assertEqual(response.data['counterparty']['name'], self.customer.name)
        self.assertEqual(response.data['counterparty']['inn'], self.customer.inn)
        self.assertEqual(response.data['counterparty']['contact_person'], self.customer.contact_person)
        self.assertEqual(response.data['counterparty']['phone'], self.customer.phone)
        self.assertEqual(response.data['counterparty']['email'], self.customer.email)
        self.assertEqual(response.data['agent']['full_name'], self.agent.get_full_name())
        self.assertEqual(response.data['agent']['phone'], self.agent.phone)
        self.assertEqual(response.data['agent']['email'], self.agent.email)
        self.assertEqual(response.data['agent']['inn'], '')
        self.assertEqual(response.data['warehouse']['name'], self.warehouse.name)
        self.assertEqual(response.data['total_amount'], '50.00')
        self.assertEqual(len(response.data['items']), 1)
        self.assertEqual(response.data['items'][0]['product_name'], self.product.name)

    def test_warehouse_worker_can_edit_confirmed_sale_before_unload(self):
        self.sale.status = 'confirmed'
        self.sale.unloaded_at = None
        self.sale.unloaded_by = None
        self.sale.save(update_fields=['status', 'unloaded_at', 'unloaded_by'])
        Stock.objects.create(
            product=self.product,
            warehouse=self.warehouse,
            quantity=Decimal('10.00'),
        )
        self.client.force_authenticate(self.warehouse_worker)

        response = self.client.patch(
            f'/api/v1/sales/{self.sale.id}/',
            {
                'items': [
                    {
                        'product': self.product.id,
                        'quantity': '3.00',
                        'price': '25.00',
                    }
                ],
            },
            format='json'
        )

        self.assertEqual(response.status_code, 200)
        self.sale.refresh_from_db()
        item = self.sale.items.get()
        self.assertEqual(self.sale.status, 'confirmed')
        self.assertIsNone(self.sale.unloaded_at)
        self.assertEqual(item.quantity, Decimal('3.00'))
        self.assertEqual(self.sale.total_amount, Decimal('75.00'))
        stock = Stock.objects.get(product=self.product, warehouse=self.warehouse)
        self.assertEqual(stock.quantity, Decimal('10.00'))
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

    def test_manager_can_change_non_final_sale_status_with_stock_rollback(self):
        stock = Stock.objects.create(
            product=self.product,
            warehouse=self.warehouse,
            quantity=Decimal('8.00'),
        )
        self.sale.unloaded_at = timezone.now()
        self.sale.unloaded_by = self.user
        self.sale.save(update_fields=['unloaded_at', 'unloaded_by'])

        response = self.client.post(
            f'/api/v1/sales/{self.sale.id}/set_status/',
            {'status': 'draft'},
            format='json',
        )

        self.assertEqual(response.status_code, 200)
        stock.refresh_from_db()
        self.sale.refresh_from_db()
        self.assertEqual(stock.quantity, Decimal('10.00'))
        self.assertEqual(self.sale.status, 'draft')
        self.assertIsNone(self.sale.unloaded_at)

    def test_manager_can_delete_non_final_shipped_sale_and_restore_stock(self):
        stock = Stock.objects.create(
            product=self.product,
            warehouse=self.warehouse,
            quantity=Decimal('8.00'),
        )
        self.sale.unloaded_at = timezone.now()
        self.sale.unloaded_by = self.user
        self.sale.save(update_fields=['unloaded_at', 'unloaded_by'])

        response = self.client.delete(f'/api/v1/sales/{self.sale.id}/')

        self.assertEqual(response.status_code, 204)
        stock.refresh_from_db()
        self.assertEqual(stock.quantity, Decimal('10.00'))
        self.assertFalse(Sale.objects.filter(pk=self.sale.pk).exists())

    def test_final_sale_status_cannot_be_changed_or_deleted(self):
        self.sale.status = 'completed'
        self.sale.save(update_fields=['status'])

        status_response = self.client.post(
            f'/api/v1/sales/{self.sale.id}/set_status/',
            {'status': 'draft'},
            format='json',
        )
        delete_response = self.client.delete(f'/api/v1/sales/{self.sale.id}/')

        self.assertEqual(status_response.status_code, 400)
        self.assertEqual(delete_response.status_code, 400)

    def test_sales_my_deliveries_endpoint_returns_sales_list(self):
        response = self.client.get('/api/v1/sales/my_deliveries/')

        self.assertEqual(response.status_code, 200)
        rows = response.data['results'] if isinstance(response.data, dict) and 'results' in response.data else response.data
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['id'], self.sale.id)
        self.assertEqual(rows[0]['number'], self.sale.number)
        self.assertEqual(rows[0]['warehouse_name'], self.warehouse.name)
        self.assertEqual(rows[0]['items'][0]['product_name'], self.product.name)
        self.assertEqual(rows[0]['items'][0]['quantity'], '2.00')

    def test_warehouse_queue_includes_sale_items_for_unloading(self):
        self.sale.status = 'confirmed'
        self.sale.save(update_fields=['status'])

        response = self.client.get('/api/v1/sales/warehouse_queue/')

        self.assertEqual(response.status_code, 200)
        rows = response.data['results'] if isinstance(response.data, dict) and 'results' in response.data else response.data
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['id'], self.sale.id)
        self.assertEqual(rows[0]['warehouse_name'], self.warehouse.name)
        self.assertEqual(rows[0]['items'][0]['product_name'], self.product.name)
        self.assertEqual(rows[0]['items'][0]['quantity'], '2.00')

    def test_unload_does_not_partially_write_off_stock_when_any_item_is_short(self):
        second_product = Product.objects.create(
            name='Second Product',
            sku='SKU-2',
            unit='pcs',
            company=self.company,
            selling_price=Decimal('30.00'),
            created_by=self.user,
        )
        Stock.objects.create(
            product=self.product,
            warehouse=self.warehouse,
            quantity=Decimal('8.00'),
        )
        Stock.objects.create(
            product=second_product,
            warehouse=self.warehouse,
            quantity=Decimal('1.00'),
        )
        sale = Sale.objects.create(
            number='S-INV-003',
            date=date(2026, 5, 16),
            company=self.company,
            customer=self.customer,
            warehouse=self.warehouse,
            status='confirmed',
            delivery_responsible_type='pickup',
            created_by=self.user,
        )
        SaleItem.objects.create(
            sale=sale,
            product=self.product,
            quantity=Decimal('2.00'),
            price=Decimal('25.00'),
        )
        SaleItem.objects.create(
            sale=sale,
            product=second_product,
            quantity=Decimal('2.00'),
            price=Decimal('30.00'),
        )

        response = self.client.post(f'/api/v1/sales/{sale.id}/unload/', format='json')

        self.assertEqual(response.status_code, 400)
        self.assertIn('Недостаточно остатка', response.data['detail'])
        self.assertEqual(
            Stock.objects.get(product=self.product, warehouse=self.warehouse).quantity,
            Decimal('8.00'),
        )
        self.assertEqual(
            Stock.objects.get(product=second_product, warehouse=self.warehouse).quantity,
            Decimal('1.00'),
        )
        sale.refresh_from_db()
        self.assertEqual(sale.status, 'confirmed')
        self.assertEqual(
            StockMovement.objects.filter(reference_type='sale', reference_id=sale.id).count(),
            0,
        )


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
        # Сотрудник работает в компании — иначе изоляция данных его к ним не пустит.
        assign_company(self.company, self)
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
            name='Р С™Р С•Р Р…РЎвЂћР ВµРЎвЂљРЎвЂ№',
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
            'sale_type': 'retail',
            'retail_customer_name': 'Жылдыз',
            'retail_customer_phone': '+996700112233',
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
        self.assertEqual(response.data['customer_name'], 'Жылдыз')
        self.assertEqual(response.data['customer_phone'], '+996700112233')
        self.assertEqual(response.data['sale_type'], 'retail')
        self.assertEqual(response.data['delivery_responsible_type'], 'pickup')
        self.assertFalse(response.data['on_credit'])
        self.assertEqual(response.data['total_amount'], '96.00')

    def test_retail_sale_requires_manual_customer_name(self):
        payload = {
            'date': '2026-05-16',
            'sale_type': 'retail',
            'retail_customer_phone': '+996700112233',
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

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data['code'], 'validation_error')
        self.assertEqual(response.data['detail'], 'Для розничной продажи укажите имя клиента.')
        self.assertIn('retail_customer_name', response.data['errors'])

    def test_wholesale_sale_requires_customer(self):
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

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data['code'], 'validation_error')
        self.assertEqual(response.data['detail'], 'Для оптовой продажи выберите клиента или укажите sale_type=retail.')
        self.assertIn('customer', response.data['errors'])

    def test_retail_sale_forces_pickup_and_clears_credit(self):
        payload = {
            'date': '2026-05-16',
            'sale_type': 'retail',
            'retail_customer_name': 'Айбек',
            'retail_customer_phone': '+996555101010',
            'customer': self.customer.id,
            'warehouse': self.warehouse.id,
            'payment_type': 'cash',
            'delivery_responsible_type': 'agent',
            'on_credit': True,
            'items': [
                {
                    'product': self.product.id,
                    'quantity': '1.00',
                }
            ]
        }

        response = self.client.post('/api/v1/sales/', payload, format='json')

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['sale_type'], 'retail')
        self.assertEqual(response.data['delivery_responsible_type'], 'pickup')
        self.assertIsNone(response.data['customer'])
        self.assertEqual(response.data['customer_name'], 'Айбек')
        self.assertEqual(response.data['customer_phone'], '+996555101010')
        self.assertFalse(response.data['on_credit'])

    def test_sales_list_can_filter_by_sale_type(self):
        Sale.objects.create(
            date=date(2026, 5, 16),
            company=self.company,
            customer=self.customer,
            warehouse=self.warehouse,
            created_by=self.user,
            sale_type='wholesale',
        )
        Sale.objects.create(
            date=date(2026, 5, 17),
            company=self.company,
            warehouse=self.warehouse,
            created_by=self.user,
            sale_type='retail',
            retail_customer_name='Розница',
            delivery_responsible_type='pickup',
        )

        response = self.client.get('/api/v1/sales/?sale_type=retail')

        self.assertEqual(response.status_code, 200)
        rows = response.data['results'] if isinstance(response.data, dict) else response.data
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['sale_type'], 'retail')
        self.assertEqual(rows[0]['customer_name'], 'Розница')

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
        self.assertEqual(response.data['code'], 'insufficient_stock')
        self.assertEqual(response.data['detail'], 'Недостаточно товара на складе.')
        self.assertEqual(response.data['items'][0]['product_id'], self.product.id)
        self.assertEqual(response.data['items'][0]['available'], '12.50')
        self.assertEqual(response.data['items'][0]['required'], '13.00')
        self.assertEqual(response.data['items'][0]['missing'], '0.50')

    def test_sale_creation_returns_normalized_error_for_inactive_product(self):
        self.product.is_active = False
        self.product.save(update_fields=['is_active'])
        payload = {
            'date': '2026-05-16',
            'customer': self.customer.id,
            'warehouse': self.warehouse.id,
            'payment_type': 'cash',
            'delivery_responsible_type': 'pickup',
            'items': [
                {
                    'product': self.product.id,
                    'quantity': '1.00',
                }
            ]
        }

        response = self.client.post('/api/v1/sales/', payload, format='json')

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data['code'], 'product_inactive')
        self.assertEqual(response.data['detail'], 'Нельзя продавать неактивный товар.')
        self.assertIn('errors', response.data)
        self.assertEqual(response.data['errors']['items'][0]['product'][0], 'Нельзя продавать неактивный товар.')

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
        self.assertEqual(response.data['code'], 'insufficient_stock')
        self.assertEqual(response.data['items'][0]['available'], '12.50')
        self.assertEqual(response.data['items'][0]['required'], '13.00')
        self.assertEqual(response.data['items'][0]['missing'], '0.50')

    def test_set_status_returns_normalized_insufficient_stock_error(self):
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

        response = self.client.post(
            f'/api/v1/sales/{sale.id}/set_status/',
            {'status': 'shipped'},
            format='json',
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data['code'], 'insufficient_stock')
        self.assertEqual(response.data['items'][0]['product_name'], self.product.name)
        self.assertEqual(response.data['items'][0]['unit'], self.product.unit)
        self.assertEqual(response.data['items'][0]['missing'], '0.50')

    def test_manager_can_run_full_sale_cycle_without_assigned_agent(self):
        create_payload = {
            'date': '2026-05-16',
            'customer': self.customer.id,
            'warehouse': self.warehouse.id,
            'payment_type': 'cash',
            'delivery_responsible_type': 'agent',
            'items': [
                {
                    'product': self.product.id,
                    'quantity': '1.00',
                }
            ]
        }

        create_response = self.client.post('/api/v1/sales/', create_payload, format='json')

        self.assertEqual(create_response.status_code, 201)
        self.assertIsNone(create_response.data['assigned_agent'])
        sale_id = create_response.data['id']

        confirm_response = self.client.post(f'/api/v1/sales/{sale_id}/confirm/')
        self.assertEqual(confirm_response.status_code, 200)
        self.assertEqual(confirm_response.data['status'], 'confirmed')

        unload_response = self.client.post(f'/api/v1/sales/{sale_id}/unload/')
        self.assertEqual(unload_response.status_code, 200)
        self.assertEqual(unload_response.data['status'], 'shipped')

        delivery_response = self.client.post(
            f'/api/v1/sales/{sale_id}/update_delivery_status/',
            {'delivery_status': 'delivered', 'note': 'Delivered by manager'},
            format='json',
        )
        self.assertEqual(delivery_response.status_code, 200)
        self.assertEqual(delivery_response.data['status'], 'delivered')

        payment_mark_response = self.client.post(f'/api/v1/sales/{sale_id}/mark_paid/')
        self.assertEqual(payment_mark_response.status_code, 200)
        self.assertEqual(payment_mark_response.data['status'], 'payment_pending')
        self.assertEqual(payment_mark_response.data['payment_marked_amount'], '480.00')

        approve_response = self.client.post(f'/api/v1/sales/{sale_id}/approve_payment/')
        self.assertEqual(approve_response.status_code, 200)
        self.assertEqual(approve_response.data['status'], 'completed')
        self.assertEqual(approve_response.data['paid_amount'], '480.00')

    def test_sale_can_be_created_with_package_quantity(self):
        package = ProductPackage.objects.create(
            product=self.product,
            name='РљРѕСЂРѕР±РєР°',
            code='box',
            units_count=Decimal('10.00'),
            selling_price=Decimal('4500.00'),
        )
        payload = {
            'date': '2026-05-16',
            'customer': self.customer.id,
            'warehouse': self.warehouse.id,
            'payment_type': 'cash',
            'delivery_responsible_type': 'pickup',
            'items': [
                {
                    'product': self.product.id,
                    'package': package.id,
                    'package_quantity': '1.00',
                }
            ]
        }

        response = self.client.post('/api/v1/sales/', payload, format='json')

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['items'][0]['package_id'], package.id)
        self.assertEqual(response.data['items'][0]['package_name'], 'РљРѕСЂРѕР±РєР°')
        self.assertEqual(response.data['items'][0]['package_quantity'], '1.00')
        self.assertEqual(response.data['items'][0]['quantity'], '10.00')
        self.assertEqual(response.data['total_amount'], '4500.00')

    def test_sale_can_be_created_with_manual_package_price(self):
        package = ProductPackage.objects.create(
            product=self.product,
            name='РљРѕСЂРѕР±РєР°',
            code='box',
            units_count=Decimal('10.00'),
            selling_price=Decimal('0.00'),
        )
        payload = {
            'date': '2026-05-16',
            'customer': self.customer.id,
            'warehouse': self.warehouse.id,
            'payment_type': 'cash',
            'delivery_responsible_type': 'pickup',
            'items': [
                {
                    'product': self.product.id,
                    'package': package.id,
                    'package_quantity': '1.00',
                    'package_price': '5200.00',
                }
            ]
        }

        response = self.client.post('/api/v1/sales/', payload, format='json')

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['items'][0]['package_price'], '5200.00')
        self.assertEqual(response.data['items'][0]['quantity'], '10.00')
        self.assertEqual(response.data['items'][0]['price'], '520.00')
        self.assertEqual(response.data['total_amount'], '5200.00')

    def test_sale_update_keeps_existing_item_price_when_adding_new_item(self):
        second_product = Product.objects.create(
            name='Second Product',
            sku='SKU-2',
            unit='pcs',
            company=self.company,
            selling_price=Decimal('70.00'),
            created_by=self.user,
        )
        Stock.objects.create(
            product=second_product,
            warehouse=self.warehouse,
            quantity=Decimal('10.00'),
        )
        sale = Sale.objects.create(
            date=date(2026, 5, 16),
            company=self.company,
            customer=self.customer,
            warehouse=self.warehouse,
            created_by=self.user,
            delivery_responsible_type='pickup',
        )
        existing_item = SaleItem.objects.create(
            sale=sale,
            product=self.product,
            quantity=Decimal('2.00'),
            price=Decimal('123.00'),
        )
        sale.calculate_total()

        response = self.client.patch(
            f'/api/v1/sales/{sale.id}/',
            {
                'items': [
                    {
                        'id': existing_item.id,
                        'product': self.product.id,
                        'quantity': '2.00',
                    },
                    {
                        'product': second_product.id,
                        'quantity': '1.00',
                    },
                ]
            },
            format='json',
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data['items']), 2)
        updated_existing_item = next(item for item in response.data['items'] if item['product'] == self.product.id)
        new_item = next(item for item in response.data['items'] if item['product'] == second_product.id)
        self.assertEqual(updated_existing_item['price'], '123.00')
        self.assertEqual(new_item['price'], '70.00')

    def test_draft_sale_does_not_reserve_stock(self):
        response = self.client.post(
            '/api/v1/sales/',
            {
                'date': '2026-05-16',
                'customer': self.customer.id,
                'warehouse': self.warehouse.id,
                'payment_type': 'cash',
                'delivery_responsible_type': 'pickup',
                'items': [
                    {
                        'product': self.product.id,
                        'quantity': '2.00',
                    }
                ]
            },
            format='json',
        )

        self.assertEqual(response.status_code, 201)
        stock = Stock.objects.get(product=self.product, warehouse=self.warehouse)
        self.assertEqual(stock.quantity, Decimal('12.50'))
        self.assertEqual(stock.reserved, Decimal('0.00'))

        sale_id = response.data['id']
        patch_response = self.client.patch(
            f'/api/v1/sales/{sale_id}/',
            {
                'items': [],
            },
            format='json',
        )

        self.assertEqual(patch_response.status_code, 200)
        stock.refresh_from_db()
        self.assertEqual(stock.quantity, Decimal('12.50'))
        self.assertEqual(stock.reserved, Decimal('0.00'))

    def test_sale_update_restores_stock_when_item_removed_from_shipped_sale(self):
        stock = Stock.objects.get(product=self.product, warehouse=self.warehouse)
        stock.quantity = Decimal('8.00')
        stock.save(update_fields=['quantity', 'updated_at'])

        sale = Sale.objects.create(
            date=date(2026, 5, 16),
            company=self.company,
            customer=self.customer,
            warehouse=self.warehouse,
            created_by=self.user,
            delivery_responsible_type='pickup',
            status='shipped',
            unloaded_at=timezone.now(),
            unloaded_by=self.user,
        )
        sale_item = SaleItem.objects.create(
            sale=sale,
            product=self.product,
            quantity=Decimal('2.00'),
            price=Decimal('123.00'),
        )
        sale.calculate_total()

        response = self.client.patch(
            f'/api/v1/sales/{sale.id}/',
            {
                'items': [],
            },
            format='json',
        )

        self.assertEqual(response.status_code, 200)
        stock.refresh_from_db()
        sale.refresh_from_db()
        self.assertEqual(stock.quantity, Decimal('10.00'))
        self.assertEqual(sale.items.count(), 0)
        self.assertEqual(sale.total_amount, Decimal('0.00'))

    def test_invoice_returns_package_fields_for_sale_item(self):
        package = ProductPackage.objects.create(
            product=self.product,
            name='Р С™Р С•РЎР‚Р С•Р В±Р С”Р В°',
            code='box',
            units_count=Decimal('10.00'),
            selling_price=Decimal('4500.00'),
        )
        sale = Sale.objects.create(
            date=date(2026, 5, 16),
            company=self.company,
            customer=self.customer,
            warehouse=self.warehouse,
            created_by=self.user,
            delivery_responsible_type='pickup',
        )
        sale_item = SaleItem.objects.create(
            sale=sale,
            product=self.product,
            quantity=Decimal('10.00'),
            price=Decimal('450.00'),
        )
        from sales.models import SaleItemPackage
        SaleItemPackage.objects.create(
            sale_item=sale_item,
            package=package,
            package_quantity=Decimal('1.00'),
        )
        sale.calculate_total()

        response = self.client.get(f'/api/v1/sales/{sale.id}/invoice/')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['items'][0]['package_name'], 'Р С™Р С•РЎР‚Р С•Р В±Р С”Р В°')
        self.assertEqual(response.data['items'][0]['package_quantity'], '1.00')
        self.assertEqual(Decimal(response.data['items'][0]['package_units_count']), Decimal('10.00'))
        self.assertEqual(Decimal(response.data['items'][0]['package_price']), Decimal('4500.00'))


class AgentSaleRequestApiTests(APITestCase):
    def setUp(self):
        self.manager = User.objects.create_user(
            email='manager2@example.com',
            password='testpass123',
            first_name='Main',
            last_name='Manager',
            role='manager',
        )
        self.agent = User.objects.create_user(
            email='agent@example.com',
            password='testpass123',
            first_name='Field',
            last_name='Agent',
            role='agent',
            agent_price_type='regional',
        )
        self.other_agent = User.objects.create_user(
            email='other-agent@example.com',
            password='testpass123',
            first_name='Other',
            last_name='Agent',
            role='agent',
        )
        self.company = Company.objects.create(
            name='Kampa Agent Sales',
            legal_name='Kampa Agent Sales LLC',
            inn='456123789',
            address='Bishkek',
            phone='+996555444444',
            created_by=self.manager,
        )
        # Сотрудник работает в компании — иначе изоляция данных его к ним не пустит.
        assign_company(self.company, self)
        CompanyMember.objects.create(company=self.company, user=self.agent, role='employee')
        CompanyMember.objects.create(company=self.company, user=self.other_agent, role='employee')
        self.customer = Customer.objects.create(
            name='Agent Customer',
            company=self.company,
            phone='+996555555555',
            agent=self.agent,
            created_by=self.manager,
        )
        self.foreign_customer = Customer.objects.create(
            name='Foreign Customer',
            company=self.company,
            phone='+996555666666',
            agent=self.other_agent,
            created_by=self.manager,
        )
        self.warehouse = Warehouse.objects.create(
            name='Agent Warehouse',
            company=self.company,
            created_by=self.manager,
        )
        self.product = Product.objects.create(
            name='Agent Product',
            sku='AGENT-1',
            unit='pcs',
            company=self.company,
            warehouse=self.warehouse,
            selling_price=Decimal('100.00'),
            vip_price=Decimal('90.00'),
            regional_price=Decimal('80.00'),
            created_by=self.manager,
        )
        Stock.objects.create(
            product=self.product,
            warehouse=self.warehouse,
            quantity=Decimal('15.00'),
        )
        self.unassigned_customer = Customer.objects.create(
            name='Unassigned Customer',
            company=self.company,
            phone='+996555777000',
            agent=None,
            created_by=self.manager,
        )
        self.client.force_authenticate(self.agent)

    def test_agent_sees_only_own_effective_product_price(self):
        response = self.client.get('/api/v1/products/?page_size=100')

        self.assertEqual(response.status_code, 200)
        rows = response.data['results'] if isinstance(response.data, dict) else response.data
        self.assertEqual(rows[0]['effective_price_type'], 'regional')
        self.assertEqual(rows[0]['effective_price'], '80.00')
        self.assertEqual(rows[0]['selling_price'], '80.00')

    def test_agent_can_load_products_and_warehouses_for_sale_request_form(self):
        products_response = self.client.get('/api/v1/products/?page_size=100')
        warehouses_response = self.client.get('/api/v1/warehouses/')

        self.assertEqual(products_response.status_code, 200)
        self.assertEqual(warehouses_response.status_code, 200)

    def test_agent_can_create_and_edit_own_draft_sale_request(self):
        payload = {
            'date': '2026-05-21',
            'customer': self.customer.id,
            'warehouse': self.warehouse.id,
            'payment_type': 'cash',
            'delivery_responsible_type': 'agent',
            'items': [
                {
                    'product': self.product.id,
                    'quantity': '2.00',
                }
            ]
        }

        create_response = self.client.post('/api/v1/sales/', payload, format='json')

        self.assertEqual(create_response.status_code, 201)
        self.assertEqual(create_response.data['status'], 'draft')
        self.assertEqual(create_response.data['assigned_agent'], self.agent.id)

        sale_id = create_response.data['id']

        list_response = self.client.get('/api/v1/sales/')
        self.assertEqual(list_response.status_code, 200)
        rows = list_response.data['results'] if isinstance(list_response.data, dict) and 'results' in list_response.data else list_response.data
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['id'], sale_id)

        patch_response = self.client.patch(
            f'/api/v1/sales/{sale_id}/',
            {'note': 'Updated by agent'},
            format='json',
        )
        self.assertEqual(patch_response.status_code, 200)
        self.assertEqual(patch_response.data['note'], 'Updated by agent')

    def test_agent_confirm_submits_draft_to_manager_without_stock_confirmation(self):
        payload = {
            'date': '2026-05-21',
            'customer': self.customer.id,
            'warehouse': self.warehouse.id,
            'payment_type': 'cash',
            'delivery_responsible_type': 'agent',
            'items': [
                {
                    'product': self.product.id,
                    'quantity': '2.00',
                }
            ]
        }

        create_response = self.client.post('/api/v1/sales/', payload, format='json')
        self.assertEqual(create_response.status_code, 201)
        sale_id = create_response.data['id']

        self.client.force_authenticate(self.manager)
        manager_list_before = self.client.get('/api/v1/sales/')
        rows_before = manager_list_before.data['results'] if isinstance(manager_list_before.data, dict) and 'results' in manager_list_before.data else manager_list_before.data
        self.assertEqual(len(rows_before), 0)

        self.client.force_authenticate(self.agent)
        submit_response = self.client.post(f'/api/v1/sales/{sale_id}/confirm/')
        self.assertEqual(submit_response.status_code, 200)
        self.assertEqual(submit_response.data['status'], 'draft')
        self.assertIsNotNone(submit_response.data['submitted_to_admin_at'])

        sale = Sale.objects.get(id=sale_id)
        self.assertEqual(sale.status, 'draft')
        self.assertIsNotNone(sale.submitted_to_admin_at)

        patch_response = self.client.patch(
            f'/api/v1/sales/{sale_id}/',
            {'note': 'Agent cannot edit after submit'},
            format='json',
        )
        self.assertEqual(patch_response.status_code, 403)

        self.client.force_authenticate(self.manager)
        manager_list_after = self.client.get('/api/v1/sales/')
        rows_after = manager_list_after.data['results'] if isinstance(manager_list_after.data, dict) and 'results' in manager_list_after.data else manager_list_after.data
        self.assertEqual(len(rows_after), 1)
        self.assertEqual(rows_after[0]['id'], sale_id)
        self.assertEqual(rows_after[0]['status'], 'draft')

        confirm_response = self.client.post(f'/api/v1/sales/{sale_id}/confirm/')
        self.assertEqual(confirm_response.status_code, 200)
        self.assertEqual(confirm_response.data['status'], 'confirmed')

    def test_agent_can_submit_admin_created_draft_assigned_to_agent(self):
        self.client.force_authenticate(self.manager)
        create_response = self.client.post(
            '/api/v1/sales/',
            {
                'date': '2026-05-21',
                'customer': self.customer.id,
                'warehouse': self.warehouse.id,
                'payment_type': 'cash',
                'delivery_responsible_type': 'agent',
                'assigned_agent': self.agent.id,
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
        sale_id = create_response.data['id']

        self.client.force_authenticate(self.agent)
        submit_response = self.client.post(f'/api/v1/sales/{sale_id}/confirm/')

        self.assertEqual(submit_response.status_code, 200)
        self.assertEqual(submit_response.data['status'], 'draft')
        self.assertIsNotNone(submit_response.data['submitted_to_admin_at'])

        sale = Sale.objects.get(id=sale_id)
        self.assertEqual(sale.assigned_agent_id, self.agent.id)
        self.assertIsNotNone(sale.submitted_to_admin_at)

    def test_agent_can_create_sale_request_for_shared_customer(self):
        self.foreign_customer.agents.add(self.agent)

        response = self.client.post(
            '/api/v1/sales/',
            {
                'date': '2026-05-21',
                'customer': self.foreign_customer.id,
                'warehouse': self.warehouse.id,
                'payment_type': 'cash',
                'delivery_responsible_type': 'agent',
                'items': [
                    {
                        'product': self.product.id,
                        'quantity': '1.00',
                    }
                ]
            },
            format='json'
        )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['assigned_agent'], self.agent.id)

    def test_agent_cannot_create_sale_request_for_unassigned_customer(self):
        payload = {
            'date': '2026-05-21',
            'customer': self.unassigned_customer.id,
            'warehouse': self.warehouse.id,
            'payment_type': 'cash',
            'delivery_responsible_type': 'agent',
            'items': [
                {
                    'product': self.product.id,
                    'quantity': '1.00',
                }
            ]
        }

        response = self.client.post('/api/v1/sales/', payload, format='json')

        self.assertEqual(response.status_code, 400)
        self.assertIn('customer', response.data['errors'])

    def test_agent_cannot_create_sale_request_for_another_agents_customer_in_same_company(self):
        payload = {
            'date': '2026-05-21',
            'customer': self.foreign_customer.id,
            'warehouse': self.warehouse.id,
            'payment_type': 'cash',
            'delivery_responsible_type': 'agent',
            'items': [
                {
                    'product': self.product.id,
                    'quantity': '1.00',
                }
            ]
        }

        response = self.client.post('/api/v1/sales/', payload, format='json')

        self.assertEqual(response.status_code, 400)
        self.assertIn('customer', response.data['errors'])

    def test_agent_sale_request_uses_agent_price_type_automatically(self):
        payload = {
            'date': '2026-05-21',
            'customer': self.customer.id,
            'warehouse': self.warehouse.id,
            'payment_type': 'cash',
            'delivery_responsible_type': 'agent',
            'items': [
                {
                    'product': self.product.id,
                    'quantity': '2.00',
                }
            ]
        }

        response = self.client.post('/api/v1/sales/', payload, format='json')

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['price_type'], 'regional')
        self.assertEqual(response.data['items'][0]['price'], '80.00')

    def test_agent_cannot_create_sale_request_for_customer_from_another_company(self):
        foreign_company = Company.objects.create(
            name='Outside Company',
            legal_name='Outside Company LLC',
            inn='999000111',
            address='Bishkek',
            phone='+996555000999',
            created_by=self.manager,
        )
        outside_customer = Customer.objects.create(
            name='Outside Customer',
            company=foreign_company,
            phone='+996555999888',
            agent=self.other_agent,
            created_by=self.manager,
        )

        payload = {
            'date': '2026-05-21',
            'customer': outside_customer.id,
            'warehouse': self.warehouse.id,
            'payment_type': 'cash',
            'delivery_responsible_type': 'agent',
            'items': [
                {
                    'product': self.product.id,
                    'quantity': '1.00',
                }
            ]
        }

        response = self.client.post('/api/v1/sales/', payload, format='json')

        self.assertEqual(response.status_code, 400)
        self.assertIn('customer', response.data['errors'])

    def test_assigned_agent_can_continue_delivery_flow_in_my_deliveries(self):
        self.client.force_authenticate(self.manager)
        sale = Sale.objects.create(
            date=date(2026, 5, 21),
            company=self.company,
            customer=self.customer,
            warehouse=self.warehouse,
            created_by=self.manager,
            delivery_responsible_type='agent',
            assigned_agent=self.agent,
        )
        SaleItem.objects.create(
            sale=sale,
            product=self.product,
            quantity=Decimal('2.00'),
            price=Decimal('100.00'),
        )
        sale.calculate_total()

        confirm_response = self.client.post(f'/api/v1/sales/{sale.id}/confirm/')
        self.assertEqual(confirm_response.status_code, 200)

        unload_response = self.client.post(f'/api/v1/sales/{sale.id}/unload/')
        self.assertEqual(unload_response.status_code, 200)

        self.client.force_authenticate(self.agent)

        shipped_list_response = self.client.get('/api/v1/sales/my_deliveries/')
        self.assertEqual(shipped_list_response.status_code, 200)
        shipped_rows = shipped_list_response.data['results'] if isinstance(shipped_list_response.data, dict) else shipped_list_response.data
        self.assertEqual(len(shipped_rows), 1)
        self.assertEqual(shipped_rows[0]['id'], sale.id)
        self.assertEqual(shipped_rows[0]['status'], 'shipped')

        delivered_response = self.client.post(
            f'/api/v1/sales/{sale.id}/update_delivery_status/',
            {'delivery_status': 'delivered', 'note': 'Delivered by assigned agent'},
            format='json',
        )
        self.assertEqual(delivered_response.status_code, 200)
        self.assertEqual(delivered_response.data['status'], 'delivered')

        delivered_list_response = self.client.get('/api/v1/sales/my_deliveries/')
        self.assertEqual(delivered_list_response.status_code, 200)
        delivered_rows = delivered_list_response.data['results'] if isinstance(delivered_list_response.data, dict) else delivered_list_response.data
        self.assertEqual(len(delivered_rows), 1)
        self.assertEqual(delivered_rows[0]['id'], sale.id)
        self.assertEqual(delivered_rows[0]['status'], 'delivered')

        paid_response = self.client.post(f'/api/v1/sales/{sale.id}/mark_paid/')
        self.assertEqual(paid_response.status_code, 200)
        self.assertEqual(paid_response.data['status'], 'payment_pending')
        self.assertEqual(paid_response.data['payment_marked_amount'], '200.00')

    def test_agent_marked_payment_amount_is_visible_in_review_queue_and_used_on_approval(self):
        sale = Sale.objects.create(
            date=date(2026, 5, 18),
            company=self.company,
            customer=self.customer,
            warehouse=self.warehouse,
            created_by=self.manager,
            assigned_agent=self.agent,
            delivery_responsible_type='agent',
        )
        SaleItem.objects.create(
            sale=sale,
            product=self.product,
            quantity=Decimal('4.00'),
            price=Decimal('25.00'),
        )
        sale.calculate_total()

        self.client.force_authenticate(self.manager)
        self.client.post(f'/api/v1/sales/{sale.id}/confirm/')
        self.client.post(f'/api/v1/sales/{sale.id}/unload/')

        self.client.force_authenticate(self.agent)
        self.client.post(
            f'/api/v1/sales/{sale.id}/update_delivery_status/',
            {'delivery_status': 'delivered', 'note': 'Delivered by assigned agent'},
            format='json',
        )
        paid_response = self.client.post(
            f'/api/v1/sales/{sale.id}/mark_paid/',
            {'amount': '70.00'},
            format='json',
        )
        self.assertEqual(paid_response.status_code, 200)
        self.assertEqual(paid_response.data['payment_marked_amount'], '70.00')

        self.client.force_authenticate(self.manager)
        queue_response = self.client.get('/api/v1/sales/payment_review_queue/')
        self.assertEqual(queue_response.status_code, 200)
        rows = queue_response.data['results'] if isinstance(queue_response.data, dict) else queue_response.data
        queue_sale = next(row for row in rows if row['id'] == sale.id)
        self.assertEqual(queue_sale['payment_marked_amount'], '70.00')

        approve_response = self.client.post(f'/api/v1/sales/{sale.id}/approve_payment/')
        self.assertEqual(approve_response.status_code, 200)
        self.assertEqual(approve_response.data['paid_amount'], '70.00')


class SaleCancellationApiTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            email='cancel-manager@example.com',
            password='testpass123',
            first_name='Cancel',
            last_name='Manager',
            role='manager',
        )
        self.company = Company.objects.create(
            name='Kampa Cancel',
            legal_name='Kampa Cancel LLC',
            inn='555666777',
            address='Bishkek',
            phone='+996555777777',
            created_by=self.user,
        )
        # Сотрудник работает в компании — иначе изоляция данных его к ним не пустит.
        assign_company(self.company, self)
        self.customer = Customer.objects.create(
            name='Cancel Customer',
            company=self.company,
            phone='+996555888888',
            created_by=self.user,
        )
        self.warehouse = Warehouse.objects.create(
            name='Cancel Warehouse',
            company=self.company,
            created_by=self.user,
        )
        self.cashbox = Cashbox.objects.create(
            name='Main Cashbox',
            type='cash',
            company=self.company,
            created_by=self.user,
        )
        self.product = Product.objects.create(
            name='Cancel Product',
            sku='CANCEL-1',
            unit='pcs',
            company=self.company,
            warehouse=self.warehouse,
            selling_price=Decimal('100.00'),
            created_by=self.user,
        )
        Stock.objects.create(
            product=self.product,
            warehouse=self.warehouse,
            quantity=Decimal('10.00'),
        )
        self.client.force_authenticate(self.user)

    def test_cancel_restores_stock_and_removes_debt_and_payments(self):
        sale = Sale.objects.create(
            date=date(2026, 5, 21),
            company=self.company,
            customer=self.customer,
            warehouse=self.warehouse,
            created_by=self.user,
            delivery_responsible_type='pickup',
        )
        SaleItem.objects.create(
            sale=sale,
            product=self.product,
            quantity=Decimal('2.00'),
            price=Decimal('100.00'),
        )
        sale.calculate_total()

        confirm_response = self.client.post(f'/api/v1/sales/{sale.id}/confirm/')
        self.assertEqual(confirm_response.status_code, 200)

        unload_response = self.client.post(f'/api/v1/sales/{sale.id}/unload/')
        self.assertEqual(unload_response.status_code, 200)

        payment = Payment.objects.create(
            date=date(2026, 5, 21),
            company=self.company,
            cashbox=self.cashbox,
            direction='in',
            method='cash',
            amount=Decimal('200.00'),
            sale=sale,
            created_by=self.user,
        )

        sale.refresh_from_db()
        stock_before_cancel = Stock.objects.get(product=self.product, warehouse=self.warehouse)
        self.assertEqual(stock_before_cancel.quantity, Decimal('8.00'))
        self.assertEqual(sale.paid_amount, Decimal('200.00'))
        self.assertTrue(DebtEntry.objects.filter(source_type='sale', source_id=sale.id).exists())
        self.assertTrue(DebtEntry.objects.filter(source_type='payment', source_id=payment.id).exists())

        cancel_response = self.client.post(f'/api/v1/sales/{sale.id}/cancel/')

        self.assertEqual(cancel_response.status_code, 200)
        sale.refresh_from_db()
        stock_after_cancel = Stock.objects.get(product=self.product, warehouse=self.warehouse)

        self.assertEqual(sale.status, 'cancelled')
        self.assertEqual(sale.paid_amount, Decimal('0.00'))
        self.assertEqual(stock_after_cancel.quantity, Decimal('10.00'))
        self.assertFalse(Payment.objects.filter(id=payment.id).exists())
        self.assertFalse(DebtEntry.objects.filter(source_type='sale', source_id=sale.id).exists())
        self.assertFalse(DebtEntry.objects.filter(source_type='payment', source_id=payment.id).exists())

    def test_cancel_confirmed_sale_without_unload_does_not_change_stock(self):
        sale = Sale.objects.create(
            date=date(2026, 5, 21),
            company=self.company,
            customer=self.customer,
            warehouse=self.warehouse,
            created_by=self.user,
            delivery_responsible_type='agent',
        )
        SaleItem.objects.create(
            sale=sale,
            product=self.product,
            quantity=Decimal('3.00'),
            price=Decimal('100.00'),
        )
        sale.calculate_total()

        confirm_response = self.client.post(f'/api/v1/sales/{sale.id}/confirm/')
        self.assertEqual(confirm_response.status_code, 200)

        cancel_response = self.client.post(f'/api/v1/sales/{sale.id}/cancel/')
        self.assertEqual(cancel_response.status_code, 200)

        sale.refresh_from_db()
        stock = Stock.objects.get(product=self.product, warehouse=self.warehouse)
        self.assertEqual(sale.status, 'cancelled')
        self.assertEqual(stock.quantity, Decimal('10.00'))

    def test_sale_model_delete_rolls_back_written_off_stock_and_payments(self):
        sale = Sale.objects.create(
            date=date(2026, 5, 21),
            company=self.company,
            customer=self.customer,
            warehouse=self.warehouse,
            created_by=self.user,
            delivery_responsible_type='pickup',
        )
        SaleItem.objects.create(
            sale=sale,
            product=self.product,
            quantity=Decimal('2.00'),
            price=Decimal('100.00'),
        )
        sale.calculate_total()

        self.client.post(f'/api/v1/sales/{sale.id}/confirm/')
        self.client.post(f'/api/v1/sales/{sale.id}/unload/')

        payment = Payment.objects.create(
            date=date(2026, 5, 21),
            company=self.company,
            cashbox=self.cashbox,
            direction='in',
            method='cash',
            amount=Decimal('200.00'),
            sale=sale,
            created_by=self.user,
        )

        stock_before_delete = Stock.objects.get(product=self.product, warehouse=self.warehouse)
        self.assertEqual(stock_before_delete.quantity, Decimal('8.00'))

        sale.delete()

        self.cashbox.refresh_from_db()
        stock_after_delete = Stock.objects.get(product=self.product, warehouse=self.warehouse)
        self.customer.refresh_from_db()
        self.assertEqual(stock_after_delete.quantity, Decimal('10.00'))
        self.assertEqual(self.cashbox.balance, Decimal('0.00'))
        self.assertEqual(self.customer.balance, Decimal('0.00'))
        self.assertFalse(Payment.objects.filter(id=payment.id).exists())
        self.assertFalse(Sale.objects.filter(pk=sale.pk).exists())


class SaleListSearchTests(APITestCase):
    def setUp(self):
        self.manager = User.objects.create_user(
            email='sales-search-manager@example.com',
            password='testpass123',
            first_name='Search',
            last_name='Manager',
            role='manager',
        )
        self.agent = User.objects.create_user(
            email='sales-agent@example.com',
            password='testpass123',
            first_name='Aibek',
            last_name='Agentov',
            role='agent',
            phone='+996555123456',
        )
        self.company = Company.objects.create(
            name='Search Sales Co',
            legal_name='Search Sales Co LLC',
            inn='555111333',
            address='Bishkek',
            phone='+996555100100',
            created_by=self.manager,
        )
        # Сотрудник работает в компании — иначе изоляция данных его к ним не пустит.
        assign_company(self.company, self)
        self.customer = Customer.objects.create(
            name='Target Customer',
            company=self.company,
            phone='+996700000111',
            created_by=self.manager,
        )
        other_customer = Customer.objects.create(
            name='Other Customer',
            company=self.company,
            phone='+996700000222',
            created_by=self.manager,
        )
        self.warehouse = Warehouse.objects.create(
            name='Search Warehouse',
            company=self.company,
            created_by=self.manager,
        )
        product = Product.objects.create(
            name='Search Product',
            sku='SEARCH-1',
            unit='pcs',
            company=self.company,
            warehouse=self.warehouse,
            selling_price=Decimal('50.00'),
            created_by=self.manager,
        )
        Stock.objects.create(
            product=product,
            warehouse=self.warehouse,
            quantity=Decimal('20.00'),
        )

        self.sale = Sale.objects.create(
            number='S-SEARCH-001',
            date=date(2026, 6, 10),
            company=self.company,
            customer=self.customer,
            warehouse=self.warehouse,
            assigned_agent=self.agent,
            created_by=self.manager,
            delivery_responsible_type='agent',
        )
        SaleItem.objects.create(
            sale=self.sale,
            product=product,
            quantity=Decimal('1.00'),
            price=Decimal('50.00'),
        )
        self.sale.calculate_total()

        other_sale = Sale.objects.create(
            number='S-SEARCH-002',
            date=date(2026, 6, 11),
            company=self.company,
            customer=other_customer,
            warehouse=self.warehouse,
            created_by=self.manager,
            delivery_responsible_type='pickup',
        )
        SaleItem.objects.create(
            sale=other_sale,
            product=product,
            quantity=Decimal('1.00'),
            price=Decimal('50.00'),
        )
        other_sale.calculate_total()
        self.client.force_authenticate(self.manager)

    def test_sales_list_supports_number_customer_agent_and_date_filters(self):
        response = self.client.get(
            '/api/v1/sales/',
            {
                'number': 'SEARCH-001',
                'customer_name': 'Target Customer',
                'agent': 'Aibek',
                'date': '2026-06-10',
            },
        )

        self.assertEqual(response.status_code, 200)
        rows = response.data['results'] if isinstance(response.data, dict) and 'results' in response.data else response.data
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['id'], self.sale.id)

    def test_sales_list_supports_product_search(self):
        response = self.client.get(
            '/api/v1/sales/',
            {
                'product_name': 'Search Product',
            },
        )

        self.assertEqual(response.status_code, 200)
        rows = response.data['results'] if isinstance(response.data, dict) and 'results' in response.data else response.data
        self.assertEqual(len(rows), 2)
        returned_ids = {row['id'] for row in rows}
        self.assertEqual(returned_ids, {self.sale.id, Sale.objects.get(number='S-SEARCH-002').id})



class CashierSaleApiTests(APITestCase):
    """Чек, пробитый кассиром, привязывается к нему, и чужие чеки он не видит."""

    def setUp(self):
        self.manager = User.objects.create_user(
            email='manager-cashier@example.com',
            password='testpass123',
            first_name='Shop',
            last_name='Manager',
            role='manager',
        )
        self.cashier = User.objects.create_user(
            email='cashier@example.com',
            password='testpass123',
            first_name='Kassa',
            last_name='Cashier',
            role='cashier',
        )
        self.other_cashier = User.objects.create_user(
            email='cashier2@example.com',
            password='testpass123',
            first_name='Other',
            last_name='Cashier',
            role='cashier',
        )
        self.company = Company.objects.create(
            name='Kampa Cash',
            legal_name='Kampa LLC',
            inn='123456789',
            address='Bishkek',
            phone='+996555000000',
            created_by=self.manager,
        )
        # Сотрудник работает в компании — иначе изоляция данных его к ним не пустит.
        assign_company(self.company, self)
        self.warehouse = Warehouse.objects.create(
            name='Shop Warehouse',
            company=self.company,
            created_by=self.manager,
        )
        self.product = Product.objects.create(
            name='Cola',
            sku='SKU-COLA',
            unit='pcs',
            company=self.company,
            selling_price=Decimal('50.00'),
            created_by=self.manager,
        )
        Stock.objects.create(
            product=self.product,
            warehouse=self.warehouse,
            quantity=Decimal('100.00'),
        )

    def _sale_payload(self):
        return {
            'date': str(date(2026, 7, 14)),
            'warehouse': self.warehouse.id,
            'sale_type': 'retail',
            'payment_type': 'cash',
            'retail_customer_name': 'Покупатель',
            'items': [
                {'product': self.product.id, 'quantity': '2.00', 'price': '50.00'},
            ],
        }

    def test_sale_created_by_cashier_is_bound_to_him(self):
        self.client.force_authenticate(self.cashier)

        response = self.client.post('/api/v1/sales/', self._sale_payload(), format='json')

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data['cashier'], self.cashier.id)
        self.assertEqual(response.data['cashier_name'], self.cashier.get_full_name())
        self.assertEqual(Sale.objects.get(id=response.data['id']).cashier, self.cashier)

    def test_cashier_sale_is_completed_paid_and_writes_off_stock(self):
        """Чек кассы завершается сразу: оплачен и списывает остаток."""
        self.client.force_authenticate(self.cashier)

        response = self.client.post('/api/v1/sales/', self._sale_payload(), format='json')

        self.assertEqual(response.status_code, 201, response.data)
        sale = Sale.objects.get(id=response.data['id'])
        self.assertEqual(sale.status, 'completed')
        self.assertEqual(sale.paid_amount, Decimal('100.00'))
        self.assertEqual(sale.total_amount, Decimal('100.00'))
        stock = Stock.objects.get(product=self.product, warehouse=self.warehouse)
        self.assertEqual(stock.quantity, Decimal('98.00'))

    def test_cash_sale_returns_change_for_customer(self):
        """Вода за 100, покупатель дал 150 — сдача 50."""
        self.client.force_authenticate(self.cashier)
        payload = {**self._sale_payload(), 'payment_type': 'cash', 'cash_received': '150.00'}

        response = self.client.post('/api/v1/sales/', payload, format='json')

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data['total_amount'], '100.00')
        self.assertEqual(response.data['cash_received'], '150.00')
        self.assertEqual(response.data['change_due'], Decimal('50.00'))

    def test_change_is_zero_when_cash_is_exact(self):
        self.client.force_authenticate(self.cashier)
        payload = {**self._sale_payload(), 'payment_type': 'cash', 'cash_received': '100.00'}

        response = self.client.post('/api/v1/sales/', payload, format='json')

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data['change_due'], Decimal('0.00'))

    def test_cash_below_total_is_rejected(self):
        """Дали меньше суммы чека — чек не проходит, склад не трогаем."""
        self.client.force_authenticate(self.cashier)
        payload = {**self._sale_payload(), 'payment_type': 'cash', 'cash_received': '50.00'}

        response = self.client.post('/api/v1/sales/', payload, format='json')

        self.assertEqual(response.status_code, 400, response.data)
        self.assertEqual(Sale.objects.filter(cashier=self.cashier).count(), 0)
        stock = Stock.objects.get(product=self.product, warehouse=self.warehouse)
        self.assertEqual(stock.quantity, Decimal('100.00'))

    def test_card_payment_needs_no_cash_received(self):
        self.client.force_authenticate(self.cashier)
        payload = {**self._sale_payload(), 'payment_type': 'card'}

        response = self.client.post('/api/v1/sales/', payload, format='json')

        self.assertEqual(response.status_code, 201, response.data)
        sale = Sale.objects.get(id=response.data['id'])
        self.assertEqual(sale.payment_type, 'card')
        self.assertIsNone(sale.cash_received)
        self.assertEqual(sale.paid_amount, Decimal('100.00'))

    def test_transfer_payment_is_accepted(self):
        self.client.force_authenticate(self.cashier)
        payload = {**self._sale_payload(), 'payment_type': 'transfer'}

        response = self.client.post('/api/v1/sales/', payload, format='json')

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(Sale.objects.get(id=response.data['id']).payment_type, 'transfer')

    def test_cash_received_is_rejected_for_card(self):
        """Сдача с карты не бывает — значит это ошибка кассира, а не молчаливый ноль."""
        self.client.force_authenticate(self.cashier)
        payload = {**self._sale_payload(), 'payment_type': 'card', 'cash_received': '150.00'}

        response = self.client.post('/api/v1/sales/', payload, format='json')

        self.assertEqual(response.status_code, 400, response.data)
        self.assertIn('cash_received', response.data.get('errors', response.data))

    def test_cashier_cannot_sell_on_credit(self):
        """За прилавком долг вешать не на кого — покупатель анонимный."""
        self.client.force_authenticate(self.cashier)
        payload = {**self._sale_payload(), 'payment_type': 'credit'}

        response = self.client.post('/api/v1/sales/', payload, format='json')

        self.assertEqual(response.status_code, 400, response.data)

    def test_cashier_sale_allows_anonymous_customer(self):
        """У прилавка покупатель анонимный — имя не обязательно."""
        self.client.force_authenticate(self.cashier)
        payload = {**self._sale_payload(), 'retail_customer_name': ''}

        response = self.client.post('/api/v1/sales/', payload, format='json')

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(Sale.objects.get(id=response.data['id']).retail_customer_name, 'Розничный покупатель')

    def test_cashier_sale_rejected_when_stock_is_insufficient(self):
        """Нет остатка — чек не проходит, склад не уходит в минус."""
        Stock.objects.filter(product=self.product, warehouse=self.warehouse).update(
            quantity=Decimal('1.00')
        )
        self.client.force_authenticate(self.cashier)

        response = self.client.post('/api/v1/sales/', self._sale_payload(), format='json')

        self.assertEqual(response.status_code, 400, response.data)
        self.assertEqual(Sale.objects.filter(cashier=self.cashier).count(), 0)
        stock = Stock.objects.get(product=self.product, warehouse=self.warehouse)
        self.assertEqual(stock.quantity, Decimal('1.00'))

    def test_sale_created_by_manager_has_no_cashier(self):
        self.client.force_authenticate(self.manager)

        response = self.client.post('/api/v1/sales/', self._sale_payload(), format='json')

        self.assertEqual(response.status_code, 201, response.data)
        self.assertIsNone(response.data['cashier'])

    def test_cashier_cannot_assign_another_cashier(self):
        """Поле read-only: подделать автора чека через API нельзя."""
        self.client.force_authenticate(self.cashier)
        payload = {**self._sale_payload(), 'cashier': self.other_cashier.id}

        response = self.client.post('/api/v1/sales/', payload, format='json')

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(Sale.objects.get(id=response.data['id']).cashier, self.cashier)

    def test_cashier_sees_only_his_own_sales(self):
        own = Sale.objects.create(
            number='S-CASH-001',
            date=date(2026, 7, 14),
            company=self.company,
            warehouse=self.warehouse,
            sale_type='retail',
            created_by=self.cashier,
            cashier=self.cashier,
        )
        Sale.objects.create(
            number='S-CASH-002',
            date=date(2026, 7, 14),
            company=self.company,
            warehouse=self.warehouse,
            sale_type='retail',
            created_by=self.other_cashier,
            cashier=self.other_cashier,
        )
        self.client.force_authenticate(self.cashier)

        response = self.client.get('/api/v1/sales/')

        self.assertEqual(response.status_code, 200)
        rows = response.data['results'] if isinstance(response.data, dict) and 'results' in response.data else response.data
        self.assertEqual([row['id'] for row in rows], [own.id])

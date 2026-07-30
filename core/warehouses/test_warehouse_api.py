"""Склады: рабочее место кладовщика, движения, сканирование, изоляция арендаторов."""
from datetime import date, timedelta
from decimal import Decimal

from django.utils import timezone

from products.models import Product, ProductPackage
from purchases.models import Purchase
from sales.models import Sale
from utils.testing import TenantApiTestCase
from warehouses.models import Stock, StockMovement, Warehouse


class WarehouseCrudApiTests(TenantApiTestCase):
    def test_manager_creates_warehouse_in_own_company(self):
        self.auth(self.manager)

        response = self.client.post('/api/v1/warehouses/', {'name': 'Second'}, format='json')

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(Warehouse.objects.get(id=response.data['id']).company_id, self.company.id)

    def test_user_without_company_cannot_create_warehouse(self):
        self.manager.company = None
        self.manager.save(update_fields=['company'])
        self.auth(self.manager)

        response = self.client.post('/api/v1/warehouses/', {'name': 'Orphan'}, format='json')

        self.assertEqual(response.status_code, 400)

    def test_agent_gets_read_only_access(self):
        self.auth(self.agent)

        self.assertEqual(self.client.get('/api/v1/warehouses/').status_code, 200)
        self.assertEqual(
            self.client.post('/api/v1/warehouses/', {'name': 'Nope'}, format='json').status_code, 403
        )

    def test_foreign_warehouse_is_invisible(self):
        other_company, other_manager = self.other_tenant()
        foreign = Warehouse.objects.create(name='Foreign', company=other_company)
        self.auth(self.manager)

        self.assertEqual(self.client.get(f'/api/v1/warehouses/{foreign.id}/').status_code, 404)
        self.assertNotIn(
            foreign.id, [row['id'] for row in self.client.get('/api/v1/warehouses/').data['results']]
        )

    def test_warehouse_stocks_and_movements_actions(self):
        stock = Stock.objects.create(
            product=self.product, warehouse=self.warehouse, quantity=Decimal('12.00'),
        )
        StockMovement.objects.create(
            product=self.product, warehouse=self.warehouse, movement_type='in',
            quantity=Decimal('12.00'), reference_type='manual_adjustment',
            reference_id=stock.id, created_by=self.manager,
        )
        self.auth(self.manager)

        stocks = self.client.get(f'/api/v1/warehouses/{self.warehouse.id}/stocks/')
        self.assertEqual(stocks.status_code, 200)
        self.assertEqual(stocks.data['count'], 1)

        filtered = self.client.get(
            f'/api/v1/warehouses/{self.warehouse.id}/stocks/?product={self.product.id}&search=Test'
        )
        self.assertEqual(filtered.status_code, 200, filtered.data)
        self.assertEqual(filtered.data['count'], 1)

        movements = self.client.get(f'/api/v1/warehouses/{self.warehouse.id}/movements/')
        self.assertEqual(movements.status_code, 200)
        self.assertEqual(movements.data['count'], 1)
        self.assertEqual(movements.data['results'][0]['quantity_after'], '12.00')

    def test_stocks_snapshot_accepts_as_of_date(self):
        Stock.objects.create(product=self.product, warehouse=self.warehouse, quantity=Decimal('5.00'))
        self.auth(self.manager)

        response = self.client.get(
            f'/api/v1/warehouses/{self.warehouse.id}/stocks/?date={date.today().isoformat()}'
        )

        self.assertEqual(response.status_code, 200)


class StockAdjustApiTests(TenantApiTestCase):
    def setUp(self):
        super().setUp()
        self.stock = Stock.objects.create(
            product=self.product, warehouse=self.warehouse,
            quantity=Decimal('10.00'), reserved=Decimal('2.00'),
        )

    def test_bulk_adjust_creates_missing_stock_row(self):
        fresh_product = Product.objects.create(
            name='Fresh', sku='FRESH-1', unit='pcs', company=self.company,
            warehouse=self.warehouse, selling_price=Decimal('5.00'), created_by=self.manager,
        )
        self.auth(self.manager)

        response = self.client.post('/api/v1/stocks/adjust/', {
            'product_id': fresh_product.id,
            'warehouse': self.warehouse.id,
            'quantity': '7.00',
        }, format='json')

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(Stock.objects.get(product=fresh_product).quantity, Decimal('7.00'))

    def test_bulk_adjust_validates_input(self):
        self.auth(self.manager)

        cases = [
            ({'product_id': self.product.id, 'warehouse': self.warehouse.id}, 'quantity или reserved'),
            ({'product_id': 10 ** 6, 'warehouse': self.warehouse.id, 'quantity': '1'}, 'товар'),
            ({'product_id': self.product.id, 'warehouse': 10 ** 6, 'quantity': '1'}, 'склад'),
            ({'product_id': self.product.id, 'warehouse': self.warehouse.id, 'quantity': '-1'}, 'отрицательное'),
            ({
                'product_id': self.product.id, 'warehouse': self.warehouse.id,
                'quantity': '1', 'reserved': '5',
            }, 'резерв больше количества'),
        ]
        for payload, label in cases:
            with self.subTest(case=label):
                response = self.client.post('/api/v1/stocks/adjust/', payload, format='json')
                self.assertEqual(response.status_code, 400)

    def test_detail_adjust_writes_movement(self):
        self.auth(self.manager)

        response = self.client.post(f'/api/v1/stocks/{self.stock.id}/adjust/', {
            'quantity': '15.00', 'note': 'пересчёт',
        }, format='json')

        self.assertEqual(response.status_code, 200)
        self.stock.refresh_from_db()
        self.assertEqual(self.stock.quantity, Decimal('15.00'))
        movement = StockMovement.objects.get(reference_type='manual_adjustment')
        self.assertEqual(movement.movement_type, 'adjustment')
        self.assertIn('пересчёт', movement.note)

    def test_detail_adjust_requires_a_field(self):
        self.auth(self.manager)

        response = self.client.post(f'/api/v1/stocks/{self.stock.id}/adjust/', {}, format='json')

        self.assertEqual(response.status_code, 400)

    def test_agent_cannot_adjust_stock(self):
        self.auth(self.agent)

        response = self.client.post(
            f'/api/v1/stocks/{self.stock.id}/adjust/', {'quantity': '1.00'}, format='json'
        )

        self.assertEqual(response.status_code, 403)

    def test_update_and_retrieve_stock(self):
        self.auth(self.manager)

        updated = self.client.patch(
            f'/api/v1/stocks/{self.stock.id}/', {'quantity': '20.00'}, format='json'
        )
        self.assertEqual(updated.status_code, 200)
        self.assertEqual(Decimal(updated.data['quantity']), Decimal('20.00'))

        retrieved = self.client.get(f'/api/v1/stocks/{self.stock.id}/')
        self.assertEqual(retrieved.status_code, 200)
        self.assertEqual(Decimal(retrieved.data['available']), Decimal('20.00'))

    def test_create_stock_records_initial_movement(self):
        product = Product.objects.create(
            name='Init', sku='INIT-1', unit='pcs', company=self.company,
            warehouse=self.warehouse, selling_price=Decimal('1.00'), created_by=self.manager,
        )
        self.auth(self.manager)

        response = self.client.post('/api/v1/stocks/', {
            'product_id': product.id, 'warehouse': self.warehouse.id, 'quantity': '3.00',
        }, format='json')

        self.assertEqual(response.status_code, 201, response.data)
        self.assertTrue(
            StockMovement.objects.filter(product=product, reference_type='manual_adjustment').exists()
        )

    def test_create_stock_refuses_foreign_warehouse(self):
        other_company, _ = self.other_tenant()
        foreign_warehouse = Warehouse.objects.create(name='Foreign WH', company=other_company)
        self.auth(self.manager)

        response = self.client.post('/api/v1/stocks/', {
            'product_id': self.product.id, 'warehouse': foreign_warehouse.id, 'quantity': '3.00',
        }, format='json')

        self.assertEqual(response.status_code, 400)

    def test_foreign_stock_is_not_reachable(self):
        other_company, _ = self.other_tenant()
        foreign_warehouse = Warehouse.objects.create(name='Foreign WH', company=other_company)
        foreign_product = Product.objects.create(
            name='Foreign P', sku='F-1', unit='pcs', company=other_company,
            warehouse=foreign_warehouse, selling_price=Decimal('1.00'),
        )
        foreign_stock = Stock.objects.create(
            product=foreign_product, warehouse=foreign_warehouse, quantity=Decimal('9.00'),
        )
        self.auth(self.manager)

        self.assertEqual(self.client.get(f'/api/v1/stocks/{foreign_stock.id}/').status_code, 404)
        self.assertEqual(
            self.client.post(
                f'/api/v1/stocks/{foreign_stock.id}/adjust/', {'quantity': '0'}, format='json'
            ).status_code,
            404,
        )

    def test_bulk_adjust_refuses_foreign_warehouse(self):
        other_company, _ = self.other_tenant()
        foreign_warehouse = Warehouse.objects.create(name='Foreign WH', company=other_company)
        self.auth(self.manager)

        response = self.client.post('/api/v1/stocks/adjust/', {
            'product_id': self.product.id,
            'warehouse': foreign_warehouse.id,
            'quantity': '5.00',
        }, format='json')

        self.assertEqual(response.status_code, 400)
        self.assertFalse(Stock.objects.filter(warehouse=foreign_warehouse).exists())


class StockScanApiTests(TenantApiTestCase):
    def setUp(self):
        super().setUp()
        self.stock = Stock.objects.create(
            product=self.product, warehouse=self.warehouse, quantity=Decimal('10.00'),
        )
        self.package = ProductPackage.objects.create(
            product=self.product, name='Коробка', barcode='4600000000024',
            units_count=Decimal('6.00'),
        )
        self.auth(self.manager)

    def _scan(self, **overrides):
        payload = {'barcode': self.product.barcode, 'warehouse': self.warehouse.id, 'quantity': '2.00'}
        payload.update(overrides)
        return self.client.post('/api/v1/stocks/scan/', payload, format='json')

    def test_scan_writes_goods_off_by_default(self):
        response = self._scan()

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['operation'], 'out')
        self.stock.refresh_from_db()
        self.assertEqual(self.stock.quantity, Decimal('8.00'))
        self.assertEqual(StockMovement.objects.get(reference_type='barcode_scan').movement_type, 'out')

    def test_scan_can_receive_goods(self):
        response = self._scan(operation='in', note='приёмка')

        self.assertEqual(response.status_code, 200)
        self.stock.refresh_from_db()
        self.assertEqual(self.stock.quantity, Decimal('12.00'))
        self.assertIn('приёмка', StockMovement.objects.get(reference_type='barcode_scan').note)

    def test_package_barcode_is_converted_to_base_units(self):
        response = self._scan(barcode=self.package.barcode, quantity='1.00', operation='in')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['base_quantity'], '6.00')
        self.stock.refresh_from_db()
        self.assertEqual(self.stock.quantity, Decimal('16.00'))

    def test_scan_rejects_unknown_barcode_and_warehouse(self):
        self.assertEqual(self._scan(barcode='0000000000000').status_code, 400)
        self.assertEqual(self._scan(warehouse=10 ** 6).status_code, 400)

    def test_scan_rejects_non_positive_quantity(self):
        self.assertEqual(self._scan(quantity='0').status_code, 400)

    def test_scan_refuses_to_go_negative(self):
        response = self._scan(quantity='99.00')

        self.assertEqual(response.status_code, 400)
        self.assertIn('Недостаточно остатка', response.data['detail'])
        self.stock.refresh_from_db()
        self.assertEqual(self.stock.quantity, Decimal('10.00'))

    def test_scan_refuses_foreign_warehouse(self):
        other_company, _ = self.other_tenant()
        foreign_warehouse = Warehouse.objects.create(name='Foreign WH', company=other_company)

        response = self._scan(warehouse=foreign_warehouse.id, operation='in')

        self.assertEqual(response.status_code, 400)
        self.assertFalse(Stock.objects.filter(warehouse=foreign_warehouse).exists())


class StockMovementListApiTests(TenantApiTestCase):
    def setUp(self):
        super().setUp()
        self.stock = Stock.objects.create(
            product=self.product, warehouse=self.warehouse, quantity=Decimal('10.00'),
        )
        self.movement = StockMovement.objects.create(
            product=self.product, warehouse=self.warehouse, movement_type='in',
            quantity=Decimal('10.00'), reference_type='purchase', reference_id=1,
            note='приход', created_by=self.manager,
        )
        other_company, other_manager = self.other_tenant()
        foreign_warehouse = Warehouse.objects.create(name='Foreign WH', company=other_company)
        foreign_product = Product.objects.create(
            name='Foreign P', sku='F-1', unit='pcs', company=other_company,
            warehouse=foreign_warehouse, selling_price=Decimal('1.00'),
        )
        self.foreign_movement = StockMovement.objects.create(
            product=foreign_product, warehouse=foreign_warehouse, movement_type='in',
            quantity=Decimal('4.00'), reference_type='purchase', reference_id=2,
            created_by=other_manager,
        )

    def test_list_hides_movements_of_other_companies(self):
        self.auth(self.manager)

        response = self.client.get('/api/v1/stock-movements/')

        self.assertEqual(response.status_code, 200)
        self.assertEqual([row['id'] for row in response.data['results']], [self.movement.id])

    def test_list_supports_filters_and_running_balance(self):
        self.auth(self.manager)

        response = self.client.get(
            f'/api/v1/stock-movements/?warehouse={self.warehouse.id}'
            f'&product={self.product.id}&movement_type=in&reference_type=purchase'
            f'&created_by={self.manager.id}&product_name=Test&note=приход'
        )

        self.assertEqual(response.data['count'], 1)
        self.assertEqual(response.data['results'][0]['quantity_after'], '10.00')

    def test_retrieve_foreign_movement_returns_404(self):
        self.auth(self.manager)

        self.assertEqual(
            self.client.get(f'/api/v1/stock-movements/{self.foreign_movement.id}/').status_code, 404
        )

    def test_movements_are_read_only_and_manager_gated(self):
        self.auth(self.manager)
        self.assertEqual(self.client.post('/api/v1/stock-movements/', {}, format='json').status_code, 405)

        self.auth(self.agent)
        self.assertEqual(self.client.get('/api/v1/stock-movements/').status_code, 403)


class WarehouseWorkerDashboardApiTests(TenantApiTestCase):
    def setUp(self):
        super().setUp()
        today = timezone.localdate()
        self.stock = Stock.objects.create(
            product=self.product, warehouse=self.warehouse, quantity=Decimal('1.00'),
        )
        self.movement = StockMovement.objects.create(
            product=self.product, warehouse=self.warehouse, movement_type='in',
            quantity=Decimal('3.00'), reference_type='purchase', reference_id=1,
            created_by=self.warehouse_worker,
        )
        self.purchase = Purchase.objects.create(
            number='P-WH-1', date=today, company=self.company, supplier=self.supplier,
            warehouse=self.warehouse, status='arrived', created_by=self.manager,
        )
        self.sale = Sale.objects.create(
            number='S-WH-1', date=today, company=self.company, customer=self.customer,
            warehouse=self.warehouse, status='draft', created_by=self.manager,
        )

        other_company, other_manager = self.other_tenant()
        self.foreign_warehouse = Warehouse.objects.create(name='Foreign WH', company=other_company)
        foreign_product = Product.objects.create(
            name='Foreign P', sku='F-1', unit='pcs', company=other_company,
            warehouse=self.foreign_warehouse, selling_price=Decimal('1.00'),
            min_stock=Decimal('100.00'),
        )
        Stock.objects.create(
            product=foreign_product, warehouse=self.foreign_warehouse, quantity=Decimal('0.00'),
        )
        StockMovement.objects.create(
            product=foreign_product, warehouse=self.foreign_warehouse, movement_type='in',
            quantity=Decimal('50.00'), reference_type='purchase', reference_id=9,
            created_by=other_manager,
        )

    def test_dashboard_reports_own_company_only(self):
        self.auth(self.warehouse_worker)

        response = self.client.get('/api/v1/warehouse-worker/dashboard/')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['summary']['incoming_quantity'], '3.00')
        self.assertEqual(response.data['purchases']['ready_for_receiving'], 1)
        self.assertEqual(len(response.data['pending_receipts']), 1)
        self.assertEqual(len(response.data['pending_shipments']), 1)
        self.assertEqual(
            {row['warehouse_id'] for row in response.data['recent_receipts']}, {self.warehouse.id}
        )
        self.assertNotIn(
            self.foreign_warehouse.id, {row['warehouse_id'] for row in response.data['low_stock']}
        )

    def test_dashboard_filters_by_warehouse_and_period(self):
        self.auth(self.warehouse_worker)

        response = self.client.get(
            f'/api/v1/warehouse-worker/dashboard/?warehouse={self.warehouse.id}&period=month'
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['summary']['incoming_quantity'], '3.00')

        empty = self.client.get(
            f'/api/v1/warehouse-worker/dashboard/?warehouse={self.foreign_warehouse.id}'
        )
        self.assertEqual(empty.data['summary']['incoming_quantity'], '0.00')

    def test_dashboard_accepts_explicit_date_range(self):
        self.auth(self.warehouse_worker)
        tomorrow = (timezone.localdate() + timedelta(days=1)).isoformat()

        response = self.client.get(
            f'/api/v1/warehouse-worker/dashboard/?start_date={tomorrow}&end_date={tomorrow}'
        )

        self.assertEqual(response.data['summary']['incoming_quantity'], '0.00')

    def test_dashboard_is_closed_for_cashier_and_anonymous(self):
        self.auth(self.cashier)
        self.assertEqual(self.client.get('/api/v1/warehouse-worker/dashboard/').status_code, 403)

        self.client.force_authenticate(None)
        self.assertEqual(self.client.get('/api/v1/warehouse-worker/dashboard/').status_code, 401)

    def test_receipts_group_by_product_within_company(self):
        self.auth(self.warehouse_worker)

        response = self.client.get('/api/v1/warehouse-worker/receipts/')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['summary']['total_quantity'], '3.00')
        self.assertEqual(response.data['summary']['movements_count'], 1)
        self.assertEqual([row['product_id'] for row in response.data['by_product']], [self.product.id])
        self.assertEqual(
            response.data['movements'][0]['created_by_name'], self.warehouse_worker.get_full_name()
        )

    def test_receipts_filter_by_warehouse(self):
        self.auth(self.warehouse_worker)

        response = self.client.get(
            f'/api/v1/warehouse-worker/receipts/?warehouse={self.foreign_warehouse.id}'
        )

        self.assertEqual(response.data['summary']['movements_count'], 0)

    def test_receipts_are_closed_for_cashier(self):
        self.auth(self.cashier)

        self.assertEqual(self.client.get('/api/v1/warehouse-worker/receipts/').status_code, 403)

"""Закупки: маршрут документа от черновика до приёмки и возврат поставщику."""
from datetime import date
from decimal import Decimal

from finance.models import Payment
from purchases.models import Purchase, PurchaseItem, SupplierReturn
from utils.testing import TenantApiTestCase
from warehouses.models import Stock


class PurchaseWorkflowTestCase(TenantApiTestCase):
    def setUp(self):
        super().setUp()
        self.stock = Stock.objects.create(
            product=self.product, warehouse=self.warehouse, quantity=Decimal('50.00'),
        )
        self.purchase = self.make_purchase()

    def make_purchase(self, number=None, status='draft', **kwargs):
        purchase = Purchase.objects.create(
            number=number, date=date(2026, 5, 10), company=self.company,
            supplier=self.supplier, warehouse=self.warehouse, status=status,
            created_by=self.manager, **kwargs,
        )
        PurchaseItem.objects.create(
            purchase=purchase, product=self.product,
            quantity=Decimal('4.00'), price=Decimal('10.00'),
        )
        purchase.calculate_total()
        return purchase


class PurchaseCrudApiTests(PurchaseWorkflowTestCase):
    def _payload(self, **overrides):
        payload = {
            'date': '2026-05-11',
            'supplier': self.supplier.id,
            'warehouse': self.warehouse.id,
            'items': [{'product': self.product.id, 'quantity': '5.00', 'price': '10.00'}],
        }
        payload.update(overrides)
        return payload

    def test_manager_creates_purchase(self):
        self.auth(self.manager)

        response = self.client.post('/api/v1/purchases/', self._payload(), format='json')

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(Purchase.objects.get(id=response.data['id']).company_id, self.company.id)

    def test_warehouse_worker_cannot_create_purchase(self):
        self.auth(self.warehouse_worker)

        response = self.client.post('/api/v1/purchases/', self._payload(), format='json')

        self.assertEqual(response.status_code, 403)

    def test_cashier_has_no_access_to_purchases(self):
        self.auth(self.cashier)

        self.assertEqual(self.client.get('/api/v1/purchases/').status_code, 403)

    def test_create_rejects_unknown_supplier(self):
        self.auth(self.manager)

        response = self.client.post(
            '/api/v1/purchases/', self._payload(supplier=10 ** 6), format='json'
        )

        self.assertEqual(response.status_code, 400)

    def test_driver_sees_only_assigned_purchases(self):
        assigned = self.make_purchase(status='assigned', assigned_driver=self.driver)
        self.auth(self.driver)

        response = self.client.get('/api/v1/purchases/')

        self.assertEqual([row['id'] for row in response.data['results']], [assigned.id])

    def test_list_search_params(self):
        self.auth(self.manager)

        self.assertEqual(
            self.client.get(f'/api/v1/purchases/?number={self.purchase.number}').data['count'], 1
        )
        self.assertEqual(self.client.get('/api/v1/purchases/?supplier_name=Test').data['count'], 1)
        self.assertEqual(self.client.get('/api/v1/purchases/?product_name=Test Product').data['count'], 1)
        self.assertEqual(self.client.get('/api/v1/purchases/?date_to=2020-01-01').data['count'], 0)

    def test_foreign_purchase_is_invisible(self):
        other_company, other_manager = self.other_tenant()
        foreign = Purchase.objects.create(
            date=date(2026, 5, 10), company=other_company, supplier=self.supplier,
            warehouse=self.warehouse, created_by=other_manager,
        )
        self.auth(self.manager)

        self.assertEqual(self.client.get(f'/api/v1/purchases/{foreign.id}/').status_code, 404)

    def test_warehouse_worker_edits_only_before_receiving(self):
        self.auth(self.warehouse_worker)
        allowed = self.client.patch(
            f'/api/v1/purchases/{self.purchase.id}/', {'warehouse_note': 'проверил'}, format='json'
        )
        self.assertEqual(allowed.status_code, 200, allowed.data)

        self.purchase.status = 'received'
        self.purchase.save(update_fields=['status'])
        denied = self.client.patch(
            f'/api/v1/purchases/{self.purchase.id}/', {'warehouse_note': 'поздно'}, format='json'
        )
        self.assertEqual(denied.status_code, 403)

    def test_destroy_is_manager_only_and_blocks_final_status(self):
        self.auth(self.driver)
        self.assertEqual(self.client.delete(f'/api/v1/purchases/{self.purchase.id}/').status_code, 403)

        self.purchase.status = 'cancelled'
        self.purchase.save(update_fields=['status'])
        self.auth(self.manager)
        self.assertEqual(self.client.delete(f'/api/v1/purchases/{self.purchase.id}/').status_code, 400)

    def test_manager_deletes_draft_purchase(self):
        self.auth(self.manager)

        response = self.client.delete(f'/api/v1/purchases/{self.purchase.id}/')

        self.assertEqual(response.status_code, 204)
        self.assertFalse(Purchase.objects.filter(id=self.purchase.id).exists())

    def test_invoice_endpoint(self):
        self.auth(self.manager)

        response = self.client.get(f'/api/v1/purchases/{self.purchase.id}/invoice/')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['number'], self.purchase.number)

    def test_payments_endpoint_filters(self):
        Payment.objects.create(
            date=date(2026, 5, 10), company=self.company, cashbox=self.cashbox,
            direction='out', method='cash', amount=Decimal('40.00'),
            purchase=self.purchase, created_by=self.manager,
        )
        self.auth(self.manager)

        response = self.client.get(
            f'/api/v1/purchases/{self.purchase.id}/payments/?direction=out&method=cash'
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['count'], 1)


class PurchaseDeliveryApiTests(PurchaseWorkflowTestCase):
    def test_full_route_from_confirm_to_receive(self):
        self.auth(self.manager)

        confirmed = self.client.post(f'/api/v1/purchases/{self.purchase.id}/confirm/', {}, format='json')
        self.assertEqual(confirmed.status_code, 200)
        self.assertEqual(confirmed.data['status'], 'confirmed')

        assigned = self.client.post(f'/api/v1/purchases/{self.purchase.id}/assign_driver/', {
            'driver_id': self.driver.id, 'note': 'забрать до обеда',
        }, format='json')
        self.assertEqual(assigned.status_code, 200, assigned.data)
        self.assertEqual(assigned.data['status'], 'assigned')

        self.auth(self.driver)
        started = self.client.post(
            f'/api/v1/purchases/{self.purchase.id}/start_delivery/', {'note': 'выехал'}, format='json'
        )
        self.assertEqual(started.data['status'], 'in_transit')

        arrived = self.client.post(
            f'/api/v1/purchases/{self.purchase.id}/arrive/', {'note': 'на месте'}, format='json'
        )
        self.assertEqual(arrived.data['status'], 'arrived')

        self.auth(self.warehouse_worker)
        received = self.client.post(
            f'/api/v1/purchases/{self.purchase.id}/receive/', {'note': 'принял'}, format='json'
        )
        self.assertEqual(received.status_code, 200, received.data)
        self.assertEqual(received.data['status'], 'received')
        self.stock.refresh_from_db()
        self.assertEqual(self.stock.quantity, Decimal('54.00'))

    def test_confirm_requires_draft_and_manager(self):
        self.auth(self.warehouse_worker)
        self.assertEqual(
            self.client.post(f'/api/v1/purchases/{self.purchase.id}/confirm/', {}, format='json').status_code, 403
        )

        self.purchase.status = 'confirmed'
        self.purchase.save(update_fields=['status'])
        self.auth(self.manager)
        self.assertEqual(
            self.client.post(f'/api/v1/purchases/{self.purchase.id}/confirm/', {}, format='json').status_code, 400
        )

    def test_assign_driver_supports_supplier_driver(self):
        self.purchase.status = 'confirmed'
        self.purchase.save(update_fields=['status'])
        self.auth(self.manager)

        response = self.client.post(f'/api/v1/purchases/{self.purchase.id}/assign_driver/', {
            'supplier_driver_name': 'Азамат',
            'supplier_driver_phone': '+996700000000',
        }, format='json')

        self.assertEqual(response.status_code, 200, response.data)
        self.purchase.refresh_from_db()
        self.assertIsNone(self.purchase.assigned_driver_id)
        self.assertIn('[supplier_driver]', self.purchase.driver_note)

    def test_assign_driver_rejects_unknown_driver(self):
        self.purchase.status = 'confirmed'
        self.purchase.save(update_fields=['status'])
        self.auth(self.manager)

        response = self.client.post(
            f'/api/v1/purchases/{self.purchase.id}/assign_driver/',
            {'driver_id': self.manager.id}, format='json',
        )

        self.assertEqual(response.status_code, 400)

    def test_assign_driver_requires_confirmed_purchase(self):
        self.auth(self.manager)

        response = self.client.post(
            f'/api/v1/purchases/{self.purchase.id}/assign_driver/',
            {'driver_id': self.driver.id}, format='json',
        )

        self.assertEqual(response.status_code, 400)

    def test_assign_driver_is_manager_only(self):
        self.auth(self.driver)

        response = self.client.post(
            f'/api/v1/purchases/{self.purchase.id}/assign_driver/',
            {'driver_id': self.driver.id}, format='json',
        )

        self.assertEqual(response.status_code, 403)

    def test_driver_does_not_see_someone_elses_delivery(self):
        purchase = self.make_purchase(status='assigned', assigned_driver=self.manager)
        self.auth(self.driver)

        response = self.client.post(
            f'/api/v1/purchases/{purchase.id}/start_delivery/', {}, format='json'
        )

        self.assertEqual(response.status_code, 404)

    def test_start_delivery_requires_assigned_status(self):
        self.auth(self.manager)

        response = self.client.post(
            f'/api/v1/purchases/{self.purchase.id}/start_delivery/', {}, format='json'
        )

        self.assertEqual(response.status_code, 400)

    def test_arrive_requires_in_transit_status(self):
        self.auth(self.manager)

        response = self.client.post(f'/api/v1/purchases/{self.purchase.id}/arrive/', {}, format='json')

        self.assertEqual(response.status_code, 400)

    def test_delivery_actions_are_closed_for_accountant(self):
        self.auth(self.accountant)

        self.assertEqual(
            self.client.post(f'/api/v1/purchases/{self.purchase.id}/arrive/', {}, format='json').status_code, 403
        )

    def test_ready_for_receiving_queue(self):
        ready = self.make_purchase(status='arrived')
        self.auth(self.warehouse_worker)

        response = self.client.get('/api/v1/purchases/ready_for_receiving/')

        self.assertEqual(response.status_code, 200)
        self.assertEqual([row['id'] for row in response.data['results']], [ready.id])

    def test_ready_for_receiving_filters(self):
        self.make_purchase(status='arrived')
        self.auth(self.warehouse_worker)

        by_supplier = self.client.get(
            f'/api/v1/purchases/ready_for_receiving/?supplier={self.supplier.id}'
            f'&warehouse={self.warehouse.id}&search=Test'
        )

        self.assertEqual(by_supplier.status_code, 200)
        self.assertEqual(by_supplier.data['count'], 1)

    def test_ready_for_receiving_is_closed_for_driver(self):
        self.auth(self.driver)

        self.assertEqual(self.client.get('/api/v1/purchases/ready_for_receiving/').status_code, 403)

    def test_my_deliveries_for_driver_and_manager(self):
        assigned = self.make_purchase(status='assigned', assigned_driver=self.driver)
        arrived = self.make_purchase(status='arrived')

        self.auth(self.driver)
        driver_queue = self.client.get('/api/v1/purchases/my_deliveries/')
        self.assertEqual([row['id'] for row in driver_queue.data['results']], [assigned.id])

        self.auth(self.manager)
        manager_queue = self.client.get('/api/v1/purchases/my_deliveries/')
        self.assertEqual(
            {row['id'] for row in manager_queue.data['results']}, {assigned.id, arrived.id}
        )

    def test_my_deliveries_filters(self):
        self.make_purchase(status='assigned', assigned_driver=self.driver)
        self.auth(self.manager)

        self.assertEqual(
            self.client.get('/api/v1/purchases/my_deliveries/?delivery_type=internal').data['count'], 1
        )
        self.assertEqual(
            self.client.get('/api/v1/purchases/my_deliveries/?delivery_type=supplier').data['count'], 0
        )
        self.assertEqual(
            self.client.get('/api/v1/purchases/my_deliveries/?status=in_transit').data['count'], 0
        )
        self.assertEqual(
            self.client.get(f'/api/v1/purchases/my_deliveries/?supplier={self.supplier.id}').data['count'], 1
        )

    def test_my_deliveries_is_closed_for_agent(self):
        self.auth(self.agent)

        self.assertEqual(self.client.get('/api/v1/purchases/my_deliveries/').status_code, 403)

    def test_receive_requires_ready_status_and_runs_once(self):
        self.auth(self.warehouse_worker)
        self.assertEqual(
            self.client.post(f'/api/v1/purchases/{self.purchase.id}/receive/', {}, format='json').status_code, 400
        )

        self.purchase.status = 'arrived'
        self.purchase.save(update_fields=['status'])
        self.assertEqual(
            self.client.post(f'/api/v1/purchases/{self.purchase.id}/receive/', {}, format='json').status_code, 200
        )
        self.assertEqual(
            self.client.post(f'/api/v1/purchases/{self.purchase.id}/receive/', {}, format='json').status_code, 400
        )

    def test_receive_is_closed_for_driver(self):
        self.auth(self.driver)

        self.assertEqual(
            self.client.post(f'/api/v1/purchases/{self.purchase.id}/receive/', {}, format='json').status_code, 403
        )

    def test_set_status_is_manager_only(self):
        self.auth(self.warehouse_worker)

        response = self.client.post(
            f'/api/v1/purchases/{self.purchase.id}/set_status/', {'status': 'confirmed'}, format='json'
        )

        self.assertEqual(response.status_code, 403)

    def test_set_status_validates_value(self):
        self.auth(self.manager)

        response = self.client.post(
            f'/api/v1/purchases/{self.purchase.id}/set_status/', {'status': 'teleported'}, format='json'
        )

        self.assertEqual(response.status_code, 400)

    def test_cancel_purchase(self):
        self.auth(self.manager)

        first = self.client.post(f'/api/v1/purchases/{self.purchase.id}/cancel/', {}, format='json')
        second = self.client.post(f'/api/v1/purchases/{self.purchase.id}/cancel/', {}, format='json')

        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.data['status'], 'cancelled')
        self.assertEqual(second.status_code, 400)

    def test_received_purchase_cannot_be_cancelled(self):
        self.purchase.status = 'received'
        self.purchase.save(update_fields=['status'])
        self.auth(self.manager)

        response = self.client.post(f'/api/v1/purchases/{self.purchase.id}/cancel/', {}, format='json')

        self.assertEqual(response.status_code, 400)

    def test_cancel_is_manager_only(self):
        self.auth(self.driver)

        self.assertEqual(
            self.client.post(f'/api/v1/purchases/{self.purchase.id}/cancel/', {}, format='json').status_code, 403
        )


class SupplierReturnApiTests(PurchaseWorkflowTestCase):
    def _payload(self, **overrides):
        payload = {
            'date': '2026-05-12',
            'supplier': self.supplier.id,
            'warehouse': self.warehouse.id,
            'items': [{'product': self.product.id, 'quantity': '2.00', 'price': '10.00'}],
        }
        payload.update(overrides)
        return payload

    def test_manager_creates_and_confirms_return(self):
        self.auth(self.manager)
        created = self.client.post('/api/v1/supplier-returns/', self._payload(), format='json')
        self.assertEqual(created.status_code, 201, created.data)

        confirmed = self.client.post(
            f'/api/v1/supplier-returns/{created.data["id"]}/confirm/', {}, format='json'
        )

        self.assertEqual(confirmed.status_code, 200, confirmed.data)
        self.assertEqual(confirmed.data['status'], 'confirmed')
        self.stock.refresh_from_db()
        self.assertEqual(self.stock.quantity, Decimal('48.00'))

    def test_return_over_stock_is_rejected(self):
        self.auth(self.manager)
        created = self.client.post('/api/v1/supplier-returns/', self._payload(items=[
            {'product': self.product.id, 'quantity': '999.00', 'price': '10.00'},
        ]), format='json')

        if created.status_code == 201:
            response = self.client.post(
                f'/api/v1/supplier-returns/{created.data["id"]}/confirm/', {}, format='json'
            )
            self.assertEqual(response.status_code, 400)
        else:
            self.assertEqual(created.status_code, 400)

    def test_return_write_actions_are_manager_only(self):
        supplier_return = SupplierReturn.objects.create(
            date=date(2026, 5, 12), company=self.company, supplier=self.supplier,
            warehouse=self.warehouse, created_by=self.manager,
        )
        self.auth(self.warehouse_worker)

        self.assertEqual(
            self.client.post('/api/v1/supplier-returns/', self._payload(), format='json').status_code, 403
        )
        self.assertEqual(
            self.client.patch(
                f'/api/v1/supplier-returns/{supplier_return.id}/', {'note': 'x'}, format='json'
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(
                f'/api/v1/supplier-returns/{supplier_return.id}/confirm/', {}, format='json'
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(
                f'/api/v1/supplier-returns/{supplier_return.id}/cancel/', {}, format='json'
            ).status_code,
            403,
        )

    def test_cancel_draft_return_once(self):
        supplier_return = SupplierReturn.objects.create(
            date=date(2026, 5, 12), company=self.company, supplier=self.supplier,
            warehouse=self.warehouse, created_by=self.manager,
        )
        self.auth(self.manager)

        first = self.client.post(
            f'/api/v1/supplier-returns/{supplier_return.id}/cancel/', {}, format='json'
        )
        second = self.client.post(
            f'/api/v1/supplier-returns/{supplier_return.id}/cancel/', {}, format='json'
        )

        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 400)

    def test_confirmed_return_cannot_be_cancelled(self):
        self.auth(self.manager)
        created = self.client.post('/api/v1/supplier-returns/', self._payload(), format='json')
        return_id = created.data['id']
        self.client.post(f'/api/v1/supplier-returns/{return_id}/confirm/', {}, format='json')

        response = self.client.post(
            f'/api/v1/supplier-returns/{return_id}/cancel/', {}, format='json'
        )

        self.assertEqual(response.status_code, 400)

    def test_foreign_return_is_invisible(self):
        other_company, other_manager = self.other_tenant()
        foreign = SupplierReturn.objects.create(
            date=date(2026, 5, 12), company=other_company, supplier=self.supplier,
            warehouse=self.warehouse, created_by=other_manager,
        )
        self.auth(self.manager)

        self.assertEqual(self.client.get(f'/api/v1/supplier-returns/{foreign.id}/').status_code, 404)


class DocumentNumberTests(PurchaseWorkflowTestCase):
    def test_sale_number_generator_survives_imported_numbers(self):
        from sales.models import Sale

        Sale.objects.create(
            number='S-2026/07', date=date(2026, 5, 10), company=self.company,
            customer=self.customer, warehouse=self.warehouse, created_by=self.manager,
        )

        generated = Sale.objects.create(
            date=date(2026, 5, 11), company=self.company, customer=self.customer,
            warehouse=self.warehouse, created_by=self.manager,
        )

        self.assertEqual(generated.number, 'S-000001')

    def test_sale_number_continues_existing_sequence(self):
        from sales.models import Sale

        Sale.objects.create(
            number='S-000041', date=date(2026, 5, 10), company=self.company,
            customer=self.customer, warehouse=self.warehouse, created_by=self.manager,
        )

        generated = Sale.objects.create(
            date=date(2026, 5, 11), company=self.company, customer=self.customer,
            warehouse=self.warehouse, created_by=self.manager,
        )

        self.assertEqual(generated.number, 'S-000042')

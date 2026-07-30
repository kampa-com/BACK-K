"""Жизненный цикл продажи: статусы, доставка, оплата, отмена, права ролей."""
from datetime import date
from decimal import Decimal

from finance.models import Payment
from sales.models import Sale, SaleExpense, SaleItem, SaleReturn
from utils.testing import TenantApiTestCase
from warehouses.models import Stock, StockMovement


class SaleWorkflowTestCase(TenantApiTestCase):
    """Общая продажа-черновик с одной позицией и остатком на складе."""

    def setUp(self):
        super().setUp()
        self.stock = Stock.objects.create(
            product=self.product, warehouse=self.warehouse, quantity=Decimal('100.00'),
        )
        self.sale = self.make_sale()

    def make_sale(self, number='S-WF-1', status='draft', **kwargs):
        sale = Sale.objects.create(
            number=number, date=date(2026, 5, 10), company=self.company,
            customer=self.customer, warehouse=self.warehouse, status=status,
            created_by=self.manager, **kwargs,
        )
        SaleItem.objects.create(
            sale=sale, product=self.product, quantity=Decimal('2.00'), price=Decimal('25.00'),
        )
        sale.calculate_total()
        return sale


class SaleCrudApiTests(SaleWorkflowTestCase):
    def _payload(self, **overrides):
        payload = {
            'date': '2026-05-11',
            'customer': self.customer.id,
            'warehouse': self.warehouse.id,
            'items': [{'product': self.product.id, 'quantity': '3.00', 'price': '25.00'}],
        }
        payload.update(overrides)
        return payload

    def test_manager_creates_sale_and_stock_is_written_off(self):
        self.auth(self.manager)

        response = self.client.post('/api/v1/sales/', self._payload(), format='json')

        self.assertEqual(response.status_code, 201, response.data)
        self.stock.refresh_from_db()
        self.assertEqual(self.stock.quantity, Decimal('97.00'))

    def test_employee_cannot_touch_sales_at_all(self):
        self.auth(self.employee)

        self.assertEqual(self.client.get('/api/v1/sales/').status_code, 403)

    def test_accountant_cannot_create_sale(self):
        self.auth(self.accountant)

        response = self.client.post('/api/v1/sales/', self._payload(), format='json')

        self.assertEqual(response.status_code, 403)

    def test_create_rejects_quantity_over_stock(self):
        self.auth(self.manager)

        response = self.client.post(
            '/api/v1/sales/', self._payload(items=[
                {'product': self.product.id, 'quantity': '9999.00', 'price': '25.00'},
            ]), format='json',
        )

        self.assertEqual(response.status_code, 400)

    def test_create_rejects_inactive_product(self):
        self.product.is_active = False
        self.product.save(update_fields=['is_active'])
        self.auth(self.manager)

        response = self.client.post('/api/v1/sales/', self._payload(), format='json')

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data['code'], 'product_inactive')

    def test_create_rejects_empty_items(self):
        self.auth(self.manager)

        response = self.client.post('/api/v1/sales/', self._payload(items=[]), format='json')

        self.assertEqual(response.status_code, 400)

    def test_agent_sees_only_own_sales(self):
        agent_sale = self.make_sale(
            number='S-WF-AGENT', delivery_responsible_type='agent', assigned_agent=self.agent,
        )
        self.auth(self.agent)

        response = self.client.get('/api/v1/sales/')

        self.assertEqual([row['id'] for row in response.data['results']], [agent_sale.id])

    def test_cashier_sees_only_own_receipts(self):
        cashier_sale = self.make_sale(number='S-WF-CASH', cashier=self.cashier)
        self.auth(self.cashier)

        response = self.client.get('/api/v1/sales/')

        self.assertEqual([row['id'] for row in response.data['results']], [cashier_sale.id])

    def test_list_supports_named_search_params(self):
        self.auth(self.manager)

        self.assertEqual(self.client.get('/api/v1/sales/?number=S-WF-1').data['count'], 1)
        self.assertEqual(self.client.get('/api/v1/sales/?customer_name=Test').data['count'], 1)
        self.assertEqual(self.client.get('/api/v1/sales/?product_name=Test Product').data['count'], 1)
        self.assertEqual(self.client.get('/api/v1/sales/?date_from=2027-01-01').data['count'], 0)
        self.assertEqual(self.client.get('/api/v1/sales/?agent=нет').data['count'], 0)

    def test_foreign_sale_is_invisible(self):
        other_company, other_manager = self.other_tenant()
        foreign_sale = Sale.objects.create(
            number='S-FOREIGN', date=date(2026, 5, 10), company=other_company,
            customer=self.customer, warehouse=self.warehouse, created_by=other_manager,
        )
        self.auth(self.manager)

        self.assertEqual(self.client.get(f'/api/v1/sales/{foreign_sale.id}/').status_code, 404)

    def test_only_manager_or_author_may_edit(self):
        self.auth(self.agent)

        response = self.client.patch(
            f'/api/v1/sales/{self.sale.id}/', {'note': 'взлом'}, format='json'
        )

        self.assertIn(response.status_code, (403, 404))

    def test_author_can_patch_own_sale(self):
        self.auth(self.manager)

        response = self.client.patch(
            f'/api/v1/sales/{self.sale.id}/', {'note': 'уточнение'}, format='json'
        )

        self.assertEqual(response.status_code, 200, response.data)
        self.sale.refresh_from_db()
        self.assertEqual(self.sale.note, 'уточнение')

    def test_destroy_cancels_and_deletes_draft(self):
        self.auth(self.manager)

        response = self.client.delete(f'/api/v1/sales/{self.sale.id}/')

        self.assertEqual(response.status_code, 204)
        self.assertFalse(Sale.objects.filter(id=self.sale.id).exists())

    def test_invoice_endpoint_is_available(self):
        self.auth(self.manager)

        response = self.client.get(f'/api/v1/sales/{self.sale.id}/invoice/')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['number'], self.sale.number)


class SaleStatusApiTests(SaleWorkflowTestCase):
    def test_only_manager_changes_status(self):
        self.auth(self.warehouse_worker)

        response = self.client.post(
            f'/api/v1/sales/{self.sale.id}/set_status/', {'status': 'confirmed'}, format='json'
        )

        self.assertEqual(response.status_code, 403)

    def test_status_change_writes_stock_off_and_back(self):
        self.auth(self.manager)

        shipped = self.client.post(
            f'/api/v1/sales/{self.sale.id}/set_status/', {'status': 'shipped'}, format='json'
        )
        self.assertEqual(shipped.status_code, 200, shipped.data)
        self.stock.refresh_from_db()
        self.assertEqual(self.stock.quantity, Decimal('98.00'))
        self.assertTrue(
            StockMovement.objects.filter(reference_type='sale_status_change').exists()
        )

        back = self.client.post(
            f'/api/v1/sales/{self.sale.id}/set_status/', {'status': 'draft'}, format='json'
        )
        self.assertEqual(back.status_code, 200)
        self.stock.refresh_from_db()
        self.assertEqual(self.stock.quantity, Decimal('100.00'))
        self.assertTrue(
            StockMovement.objects.filter(reference_type='sale_status_rollback').exists()
        )

    def test_delivered_status_fills_delivery_fields(self):
        self.auth(self.manager)

        response = self.client.post(
            f'/api/v1/sales/{self.sale.id}/set_status/', {'status': 'delivered'}, format='json'
        )

        self.assertEqual(response.status_code, 200)
        self.sale.refresh_from_db()
        self.assertEqual(self.sale.delivery_status, 'delivered')
        self.assertIsNotNone(self.sale.delivered_at)

    def test_unknown_status_is_rejected(self):
        self.auth(self.manager)

        response = self.client.post(
            f'/api/v1/sales/{self.sale.id}/set_status/', {'status': 'teleported'}, format='json'
        )

        self.assertEqual(response.status_code, 400)

    def test_status_change_of_cancelled_sale_is_rejected(self):
        self.sale.cancel(self.manager)
        self.auth(self.manager)

        response = self.client.post(
            f'/api/v1/sales/{self.sale.id}/set_status/', {'status': 'confirmed'}, format='json'
        )

        self.assertEqual(response.status_code, 400)

    def test_status_change_without_stock_returns_400(self):
        self.stock.quantity = Decimal('0.00')
        self.stock.save(update_fields=['quantity'])
        self.auth(self.manager)

        response = self.client.post(
            f'/api/v1/sales/{self.sale.id}/set_status/', {'status': 'shipped'}, format='json'
        )

        self.assertEqual(response.status_code, 400)

    def test_cancel_endpoint_returns_stock(self):
        self.sale.change_status('shipped', self.manager)
        self.auth(self.manager)

        response = self.client.post(f'/api/v1/sales/{self.sale.id}/cancel/', {}, format='json')

        self.assertEqual(response.status_code, 200)
        self.sale.refresh_from_db()
        self.assertEqual(self.sale.status, 'cancelled')
        self.stock.refresh_from_db()
        self.assertEqual(self.stock.quantity, Decimal('100.00'))

    def test_cancel_twice_returns_400(self):
        self.auth(self.manager)
        self.client.post(f'/api/v1/sales/{self.sale.id}/cancel/', {}, format='json')

        response = self.client.post(f'/api/v1/sales/{self.sale.id}/cancel/', {}, format='json')

        self.assertEqual(response.status_code, 400)

    def test_cancel_is_manager_only(self):
        self.auth(self.cashier)

        response = self.client.post(f'/api/v1/sales/{self.sale.id}/cancel/', {}, format='json')

        self.assertEqual(response.status_code, 403)

    def test_legacy_confirm_and_unload_are_noops(self):
        self.auth(self.manager)

        confirm = self.client.post(f'/api/v1/sales/{self.sale.id}/confirm/', {}, format='json')
        unload = self.client.post(f'/api/v1/sales/{self.sale.id}/unload/', {}, format='json')

        self.assertEqual(confirm.status_code, 200)
        self.assertEqual(unload.status_code, 200)
        self.assertEqual(confirm.data['status'], 'draft')


class SaleDeliveryApiTests(SaleWorkflowTestCase):
    def setUp(self):
        super().setUp()
        self.sale = self.make_sale(
            number='S-DELIV-1', status='completed',
            delivery_responsible_type='agent', assigned_agent=self.agent,
        )

    def test_assigned_agent_marks_delivery(self):
        self.auth(self.agent)

        response = self.client.post(
            f'/api/v1/sales/{self.sale.id}/update_delivery_status/',
            {'delivery_status': 'delivered', 'note': 'отдал лично'}, format='json',
        )

        self.assertEqual(response.status_code, 200, response.data)
        self.sale.refresh_from_db()
        self.assertEqual(self.sale.delivery_status, 'delivered')
        self.assertEqual(self.sale.delivery_confirmed_by_id, self.agent.id)

    def test_not_delivered_clears_delivery_date(self):
        self.auth(self.manager)

        response = self.client.post(
            f'/api/v1/sales/{self.sale.id}/update_delivery_status/',
            {'delivery_status': 'not_delivered'}, format='json',
        )

        self.assertEqual(response.status_code, 200)
        self.sale.refresh_from_db()
        self.assertIsNone(self.sale.delivered_at)

    def test_foreign_agent_is_rejected(self):
        self.sale.assigned_agent = self.manager
        self.sale.save(update_fields=['assigned_agent'])
        self.auth(self.agent)

        response = self.client.post(
            f'/api/v1/sales/{self.sale.id}/update_delivery_status/',
            {'delivery_status': 'delivered'}, format='json',
        )

        self.assertIn(response.status_code, (403, 404))

    def test_draft_sale_cannot_be_marked_delivered(self):
        draft = self.make_sale(number='S-DELIV-DRAFT')
        self.auth(self.manager)

        response = self.client.post(
            f'/api/v1/sales/{draft.id}/update_delivery_status/',
            {'delivery_status': 'delivered'}, format='json',
        )

        self.assertEqual(response.status_code, 400)

    def test_warehouse_worker_cannot_mark_delivery(self):
        self.auth(self.warehouse_worker)

        response = self.client.post(
            f'/api/v1/sales/{self.sale.id}/update_delivery_status/',
            {'delivery_status': 'delivered'}, format='json',
        )

        self.assertEqual(response.status_code, 403)

    def test_delivery_status_value_is_validated(self):
        self.auth(self.manager)

        response = self.client.post(
            f'/api/v1/sales/{self.sale.id}/update_delivery_status/',
            {'delivery_status': 'lost-in-space'}, format='json',
        )

        self.assertEqual(response.status_code, 400)

    def test_my_deliveries_queue(self):
        self.auth(self.agent)

        response = self.client.get('/api/v1/sales/my_deliveries/')

        self.assertEqual(response.status_code, 200)
        self.assertEqual([row['id'] for row in response.data['results']], [self.sale.id])

    def test_my_deliveries_is_closed_for_accountant(self):
        self.auth(self.accountant)

        self.assertEqual(self.client.get('/api/v1/sales/my_deliveries/').status_code, 403)

    def test_warehouse_queue_lists_confirmed_sales(self):
        confirmed = self.make_sale(number='S-QUEUE-1', status='confirmed')
        self.auth(self.warehouse_worker)

        response = self.client.get('/api/v1/sales/warehouse_queue/')

        self.assertEqual(response.status_code, 200)
        self.assertEqual([row['id'] for row in response.data['results']], [confirmed.id])

    def test_warehouse_queue_is_closed_for_agent(self):
        self.auth(self.agent)

        self.assertEqual(self.client.get('/api/v1/sales/warehouse_queue/').status_code, 403)


class SalePaymentReviewApiTests(SaleWorkflowTestCase):
    def setUp(self):
        super().setUp()
        self.sale = self.make_sale(
            number='S-PAY-1', status='delivered',
            delivery_responsible_type='agent', assigned_agent=self.agent,
        )

    def test_agent_marks_sale_paid(self):
        self.auth(self.agent)

        response = self.client.post(
            f'/api/v1/sales/{self.sale.id}/mark_paid/', {'amount': '50.00'}, format='json'
        )

        self.assertEqual(response.status_code, 200, response.data)
        self.sale.refresh_from_db()
        self.assertEqual(self.sale.status, 'completed')
        self.assertEqual(self.sale.payment_marked_amount, Decimal('50.00'))

    def test_mark_paid_rejects_amount_above_total(self):
        self.auth(self.agent)

        response = self.client.post(
            f'/api/v1/sales/{self.sale.id}/mark_paid/', {'amount': '9999.00'}, format='json'
        )

        self.assertEqual(response.status_code, 400)

    def test_mark_paid_rejects_draft_sale(self):
        draft = self.make_sale(number='S-PAY-DRAFT')
        self.auth(self.manager)

        response = self.client.post(f'/api/v1/sales/{draft.id}/mark_paid/', {}, format='json')

        self.assertEqual(response.status_code, 400)

    def test_mark_paid_rejects_foreign_agent(self):
        self.sale.assigned_agent = self.manager
        self.sale.save(update_fields=['assigned_agent'])
        self.auth(self.agent)

        response = self.client.post(f'/api/v1/sales/{self.sale.id}/mark_paid/', {}, format='json')

        self.assertIn(response.status_code, (403, 404))

    def test_admin_approves_pending_payment(self):
        self.sale.status = 'payment_pending'
        self.sale.payment_marked_amount = Decimal('50.00')
        self.sale.save(update_fields=['status', 'payment_marked_amount'])
        self.auth(self.company_admin)

        response = self.client.post(
            f'/api/v1/sales/{self.sale.id}/approve_payment/', {}, format='json'
        )

        self.assertEqual(response.status_code, 200)
        self.sale.refresh_from_db()
        self.assertEqual(self.sale.status, 'completed')
        self.assertEqual(self.sale.paid_amount, Decimal('50.00'))

    def test_admin_rejects_pending_payment(self):
        self.sale.status = 'payment_pending'
        self.sale.save(update_fields=['status'])
        self.auth(self.company_admin)

        response = self.client.post(
            f'/api/v1/sales/{self.sale.id}/reject_payment/', {'note': 'нет денег'}, format='json'
        )

        self.assertEqual(response.status_code, 200)
        self.sale.refresh_from_db()
        self.assertEqual(self.sale.status, 'payment_rejected')
        self.assertEqual(self.sale.payment_rejection_note, 'нет денег')

    def test_payment_review_requires_pending_status(self):
        self.auth(self.company_admin)

        self.assertEqual(
            self.client.post(f'/api/v1/sales/{self.sale.id}/approve_payment/', {}, format='json').status_code, 400
        )
        self.assertEqual(
            self.client.post(f'/api/v1/sales/{self.sale.id}/reject_payment/', {}, format='json').status_code, 400
        )

    def test_payment_review_is_admin_only(self):
        self.auth(self.agent)

        self.assertEqual(
            self.client.post(f'/api/v1/sales/{self.sale.id}/approve_payment/', {}, format='json').status_code, 403
        )
        self.assertEqual(
            self.client.post(f'/api/v1/sales/{self.sale.id}/reject_payment/', {}, format='json').status_code, 403
        )

    def test_payment_review_queue(self):
        self.sale.status = 'payment_pending'
        self.sale.save(update_fields=['status'])
        self.auth(self.manager)

        response = self.client.get('/api/v1/sales/payment_review_queue/')

        self.assertEqual([row['id'] for row in response.data['results']], [self.sale.id])

    def test_payment_review_queue_is_admin_only(self):
        self.auth(self.cashier)

        self.assertEqual(self.client.get('/api/v1/sales/payment_review_queue/').status_code, 403)


class SaleMixedPayApiTests(SaleWorkflowTestCase):
    def setUp(self):
        super().setUp()
        # Кассир видит только свои чеки, поэтому продажу заводим на него.
        self.sale.cashier = self.cashier
        self.sale.save(update_fields=['cashier'])

    def test_cashier_registers_mixed_payment_and_completes_sale(self):
        self.auth(self.cashier)

        response = self.client.post(f'/api/v1/sales/{self.sale.id}/pay/', {
            'payments': [
                {'method': 'cash', 'cashbox': self.cashbox.id, 'amount': '20.00'},
                {'method': 'card', 'cashbox': self.cashbox.id, 'amount': '30.00'},
            ],
            'complete_sale': True,
        }, format='json')

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(Payment.objects.filter(sale=self.sale).count(), 2)
        self.sale.refresh_from_db()
        self.assertEqual(self.sale.status, 'completed')
        self.assertEqual(self.sale.paid_amount, Decimal('50.00'))

    def test_payment_above_remaining_debt_is_rejected(self):
        self.auth(self.cashier)

        response = self.client.post(f'/api/v1/sales/{self.sale.id}/pay/', {
            'payments': [{'method': 'cash', 'cashbox': self.cashbox.id, 'amount': '999.00'}],
        }, format='json')

        self.assertEqual(response.status_code, 400)
        self.assertFalse(Payment.objects.filter(sale=self.sale).exists())

    def test_partial_payment_leaves_sale_open(self):
        self.auth(self.cashier)

        response = self.client.post(f'/api/v1/sales/{self.sale.id}/pay/', {
            'payments': [{'method': 'cash', 'cashbox': self.cashbox.id, 'amount': '10.00'}],
        }, format='json')

        self.assertEqual(response.status_code, 200)
        self.sale.refresh_from_db()
        self.assertEqual(self.sale.status, 'draft')

    def test_cancelled_sale_cannot_be_paid(self):
        self.sale.cancel(self.manager)
        self.auth(self.cashier)

        response = self.client.post(f'/api/v1/sales/{self.sale.id}/pay/', {
            'payments': [{'method': 'cash', 'cashbox': self.cashbox.id, 'amount': '10.00'}],
        }, format='json')

        self.assertEqual(response.status_code, 400)

    def test_pay_is_closed_for_warehouse_worker(self):
        self.auth(self.warehouse_worker)

        response = self.client.post(f'/api/v1/sales/{self.sale.id}/pay/', {
            'payments': [{'method': 'cash', 'cashbox': self.cashbox.id, 'amount': '10.00'}],
        }, format='json')

        self.assertEqual(response.status_code, 403)

    def test_pay_validates_payload(self):
        self.auth(self.cashier)

        response = self.client.post(
            f'/api/v1/sales/{self.sale.id}/pay/', {'payments': []}, format='json'
        )

        self.assertEqual(response.status_code, 400)

    def test_sale_payments_and_expenses_endpoints(self):
        SaleExpense.objects.create(
            sale=self.sale, company=self.company, date=date(2026, 5, 10),
            category='delivery', amount=Decimal('5.00'), cashbox=self.cashbox,
            created_by=self.manager,
        )
        Payment.objects.create(
            date=date(2026, 5, 10), company=self.company, cashbox=self.cashbox,
            direction='in', method='cash', amount=Decimal('10.00'), sale=self.sale,
            created_by=self.manager,
        )
        self.auth(self.manager)

        payments = self.client.get(f'/api/v1/sales/{self.sale.id}/payments/?direction=in&method=cash')
        self.assertEqual(payments.status_code, 200)
        self.assertEqual(payments.data['count'], 1)

        expenses = self.client.get(f'/api/v1/sales/{self.sale.id}/expenses/?category=delivery')
        self.assertEqual(expenses.status_code, 200)
        self.assertEqual(expenses.data['count'], 1)


class SaleExpenseApiTests(SaleWorkflowTestCase):
    def _payload(self):
        return {
            'sale': self.sale.id, 'date': '2026-05-10',
            'category': 'delivery', 'amount': '15.00', 'cashbox': self.cashbox.id,
        }

    def test_manager_creates_expense(self):
        self.auth(self.manager)

        response = self.client.post('/api/v1/sale-expenses/', self._payload(), format='json')

        self.assertEqual(response.status_code, 201, response.data)

    def test_agent_cannot_create_or_edit_expense(self):
        expense = SaleExpense.objects.create(
            sale=self.sale, company=self.company, date=date(2026, 5, 10),
            category='delivery', amount=Decimal('5.00'), cashbox=self.cashbox,
            created_by=self.manager,
        )
        self.auth(self.agent)

        self.assertEqual(
            self.client.post('/api/v1/sale-expenses/', self._payload(), format='json').status_code, 403
        )
        self.assertEqual(
            self.client.patch(
                f'/api/v1/sale-expenses/{expense.id}/', {'amount': '1.00'}, format='json'
            ).status_code,
            403,
        )

    def test_cashier_has_no_access_to_sale_expenses(self):
        self.auth(self.cashier)

        self.assertEqual(self.client.get('/api/v1/sale-expenses/').status_code, 403)

    def test_agent_sees_only_expenses_of_own_sales(self):
        agent_sale = self.make_sale(
            number='S-EXP-AGENT', delivery_responsible_type='agent', assigned_agent=self.agent,
        )
        mine = SaleExpense.objects.create(
            sale=agent_sale, company=self.company, date=date(2026, 5, 10),
            category='delivery', amount=Decimal('5.00'), cashbox=self.cashbox,
            created_by=self.manager,
        )
        SaleExpense.objects.create(
            sale=self.sale, company=self.company, date=date(2026, 5, 10),
            category='delivery', amount=Decimal('7.00'), cashbox=self.cashbox,
            created_by=self.manager,
        )
        self.auth(self.agent)

        response = self.client.get('/api/v1/sale-expenses/')

        self.assertEqual([row['id'] for row in response.data['results']], [mine.id])


class SaleReturnApiTests(SaleWorkflowTestCase):
    def setUp(self):
        super().setUp()
        self.sale = self.make_sale(number='S-RET-1', status='completed')

    def _payload(self, **overrides):
        payload = {
            'sale': self.sale.id,
            'date': '2026-05-12',
            'resolution': 'restock',
            'items': [{'product': self.product.id, 'quantity': '1.00', 'price': '25.00'}],
        }
        payload.update(overrides)
        return payload

    def test_manager_creates_and_confirms_return(self):
        self.auth(self.manager)
        created = self.client.post('/api/v1/sale-returns/', self._payload(), format='json')
        self.assertEqual(created.status_code, 201, created.data)

        confirmed = self.client.post(
            f'/api/v1/sale-returns/{created.data["id"]}/confirm/', {}, format='json'
        )

        self.assertEqual(confirmed.status_code, 200, confirmed.data)
        self.assertEqual(confirmed.data['status'], 'confirmed')
        self.stock.refresh_from_db()
        self.assertEqual(self.stock.quantity, Decimal('101.00'))

    def test_return_cannot_exceed_sold_quantity(self):
        self.auth(self.manager)

        response = self.client.post('/api/v1/sale-returns/', self._payload(items=[
            {'product': self.product.id, 'quantity': '99.00', 'price': '25.00'},
        ]), format='json')

        self.assertEqual(response.status_code, 400)

    def test_return_requires_completed_sale(self):
        draft = self.make_sale(number='S-RET-DRAFT')
        self.auth(self.manager)

        response = self.client.post('/api/v1/sale-returns/', self._payload(sale=draft.id), format='json')

        self.assertEqual(response.status_code, 400)

    def test_return_requires_items(self):
        self.auth(self.manager)

        response = self.client.post('/api/v1/sale-returns/', self._payload(items=[]), format='json')

        self.assertEqual(response.status_code, 400)

    def test_supplier_resolution_requires_supplier(self):
        self.auth(self.manager)

        response = self.client.post(
            '/api/v1/sale-returns/', self._payload(resolution='return_to_supplier'), format='json'
        )

        self.assertEqual(response.status_code, 400)

    def test_draft_return_can_be_cancelled_once(self):
        sale_return = SaleReturn.objects.create(
            number='SR-1', date=date(2026, 5, 12), company=self.company, sale=self.sale,
            customer=self.customer, warehouse=self.warehouse, resolution='restock',
            created_by=self.manager,
        )
        self.auth(self.manager)

        first = self.client.post(f'/api/v1/sale-returns/{sale_return.id}/cancel/', {}, format='json')
        second = self.client.post(f'/api/v1/sale-returns/{sale_return.id}/cancel/', {}, format='json')

        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 400)

    def test_confirmed_return_cannot_be_cancelled_or_deleted(self):
        self.auth(self.manager)
        created = self.client.post('/api/v1/sale-returns/', self._payload(), format='json')
        return_id = created.data['id']
        self.client.post(f'/api/v1/sale-returns/{return_id}/confirm/', {}, format='json')

        self.assertEqual(
            self.client.post(f'/api/v1/sale-returns/{return_id}/cancel/', {}, format='json').status_code, 400
        )
        self.assertEqual(self.client.delete(f'/api/v1/sale-returns/{return_id}/').status_code, 400)

    def test_double_confirm_is_rejected(self):
        self.auth(self.manager)
        created = self.client.post('/api/v1/sale-returns/', self._payload(), format='json')
        return_id = created.data['id']
        self.client.post(f'/api/v1/sale-returns/{return_id}/confirm/', {}, format='json')

        response = self.client.post(f'/api/v1/sale-returns/{return_id}/confirm/', {}, format='json')

        self.assertEqual(response.status_code, 400)

    def test_draft_return_can_be_deleted(self):
        sale_return = SaleReturn.objects.create(
            number='SR-DEL', date=date(2026, 5, 12), company=self.company, sale=self.sale,
            customer=self.customer, warehouse=self.warehouse, resolution='restock',
            created_by=self.manager,
        )
        self.auth(self.manager)

        response = self.client.delete(f'/api/v1/sale-returns/{sale_return.id}/')

        self.assertEqual(response.status_code, 204)

    def test_cashier_has_no_access_to_returns(self):
        self.auth(self.cashier)

        self.assertEqual(self.client.get('/api/v1/sale-returns/').status_code, 403)

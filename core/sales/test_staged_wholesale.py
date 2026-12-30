"""Опт по шагам (SALES_STAGED_WHOLESALE): черновик → склад → доставка → проверка оплаты."""
from decimal import Decimal

from django.test import override_settings

from finance.models import Cashbox, Payment
from sales.models import Sale
from sales.test_sale_workflow import SaleWorkflowTestCase


@override_settings(SALES_STAGED_WHOLESALE=True)
class StagedWholesaleTests(SaleWorkflowTestCase):
    def create(self, user=None, **extra):
        self.auth(user or self.manager)
        body = {
            'date': '2026-12-31', 'customer': self.customer.id, 'warehouse': self.warehouse.id,
            'items': [{'product': self.product.id, 'quantity': '4.00', 'price': '25.00'}], **extra,
        }
        response = self.client.post('/api/v1/sales/', body, format='json')
        self.assertEqual(response.status_code, 201, response.data)
        return Sale.objects.get(pk=response.data['id'])

    def act(self, user, sale, action, code=200, **body):
        self.auth(user)
        response = self.client.post(f'/api/v1/sales/{sale.id}/{action}/', body, format='json')
        self.assertEqual(response.status_code, code, response.data)
        sale.refresh_from_db()
        self.stock.refresh_from_db()
        return response

    def test_full_cycle(self):
        sale = self.create(delivery_responsible_type='pickup')
        self.stock.refresh_from_db()
        self.assertEqual((sale.status, sale.paid_amount, self.stock.quantity), ('draft', 0, Decimal('100.00')))

        self.act(self.manager, sale, 'confirm')
        self.assertEqual((sale.status, self.stock.quantity), ('confirmed', Decimal('100.00')))

        self.act(self.warehouse_worker, sale, 'unload')
        self.assertEqual((sale.status, self.stock.quantity), ('delivered', Decimal('96.00')))
        self.act(self.manager, sale, 'unload', code=400)
        self.assertEqual(self.stock.quantity, Decimal('96.00'))

        self.act(self.manager, sale, 'mark_paid', amount='60.00')
        self.assertEqual((sale.status, sale.paid_amount), ('payment_pending', 0))
        self.act(self.manager, sale, 'approve_payment')
        self.assertEqual((sale.status, sale.paid_amount), ('completed', Decimal('60.00')))
        self.act(self.manager, sale, 'set_status', code=400, status='draft')

    def test_agent_delivery_goes_through_shipped(self):
        sale = self.create(delivery_responsible_type='agent', assigned_agent=self.agent.id)
        self.act(self.manager, sale, 'confirm')
        self.act(self.warehouse_worker, sale, 'unload')
        self.assertEqual(sale.status, 'shipped')

    def test_agent_draft_is_hidden_until_sent(self):
        self.customer.agents.add(self.agent)
        sale = self.create(user=self.agent)
        self.auth(self.manager)
        self.assertEqual(self.client.get(f'/api/v1/sales/{sale.id}/').status_code, 404)

        self.act(self.agent, sale, 'confirm')
        self.assertEqual(sale.status, 'draft')
        self.auth(self.manager)
        self.assertEqual(self.client.get(f'/api/v1/sales/{sale.id}/').status_code, 200)

        self.auth(self.agent)
        self.assertEqual(self.client.patch(f'/api/v1/sales/{sale.id}/', {'note': 'x'}, format='json').status_code, 403)
        self.assertEqual(self.client.delete(f'/api/v1/sales/{sale.id}/').status_code, 403)

    def test_warehouse_worker_sees_only_queue(self):
        self.create()
        self.auth(self.warehouse_worker)
        self.assertEqual(self.client.get('/api/v1/sales/').data['count'], 0)

    def test_payment_does_not_write_off_stock(self):
        sale = self.create()
        cashbox = Cashbox.objects.filter(company=self.company).first()
        self.act(self.manager, sale, 'pay', payments=[{'method': 'cash', 'cashbox': cashbox.id, 'amount': '100.00'}])
        self.assertEqual((sale.status, sale.paid_amount, self.stock.quantity), ('draft', Decimal('100.00'), Decimal('100.00')))
        self.assertEqual(Payment.objects.filter(sale=sale).count(), 1)

    def test_retail_is_still_immediate(self):
        sale = self.create(customer=None, sale_type='retail', retail_customer_name='Покупатель')
        self.stock.refresh_from_db()
        self.assertEqual((sale.status, self.stock.quantity), ('completed', Decimal('96.00')))

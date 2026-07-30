"""Контрагенты: доступ по ролям, ручной долг, история, изоляция арендаторов."""
from datetime import date
from decimal import Decimal

from counterparties.models import Customer, DebtEntry, Supplier
from purchases.models import Purchase
from sales.models import Sale
from utils.testing import TenantApiTestCase


class CustomerApiTests(TenantApiTestCase):
    def test_cashier_can_find_and_add_customers(self):
        self.auth(self.cashier)

        self.assertEqual(self.client.get('/api/v1/customers/').status_code, 200)
        forbidden = self.client.post('/api/v1/customers/', {'name': 'Из кассы'}, format='json')
        self.assertEqual(forbidden.status_code, 403)

    def test_warehouse_worker_has_no_access(self):
        self.auth(self.warehouse_worker)

        self.assertEqual(self.client.get('/api/v1/customers/').status_code, 403)

    def test_manager_creates_customer_in_own_company(self):
        self.auth(self.manager)

        response = self.client.post('/api/v1/customers/', {'name': 'Новый'}, format='json')

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(Customer.objects.get(id=response.data['id']).company_id, self.company.id)

    def test_agent_sees_only_assigned_customers(self):
        Customer.objects.create(name='Чужой', company=self.company, created_by=self.manager)
        self.customer.agents.add(self.agent)
        self.auth(self.agent)

        response = self.client.get('/api/v1/customers/')

        self.assertEqual([row['id'] for row in response.data['results']], [self.customer.id])

    def test_only_manager_edits_customer(self):
        self.customer.agents.add(self.agent)
        self.auth(self.agent)

        response = self.client.patch(
            f'/api/v1/customers/{self.customer.id}/', {'name': 'Правка'}, format='json'
        )

        self.assertEqual(response.status_code, 403)

    def test_manager_updates_customer(self):
        self.auth(self.manager)

        response = self.client.put(f'/api/v1/customers/{self.customer.id}/', {
            'name': 'Обновлённый', 'phone': '+996555999999',
        }, format='json')

        self.assertEqual(response.status_code, 200, response.data)

    def test_select_endpoint_is_searchable(self):
        self.auth(self.manager)

        found = self.client.get('/api/v1/customers/select/?search=Test Customer')
        missing = self.client.get('/api/v1/customers/select/?search=неведомый')

        self.assertEqual(found.data['count'], 1)
        self.assertEqual(missing.data['count'], 0)

    def test_customer_sales_action_filters(self):
        Sale.objects.create(
            number='S-CP-1', date=date(2026, 5, 10), company=self.company,
            customer=self.customer, warehouse=self.warehouse, status='completed',
            created_by=self.manager,
        )
        self.auth(self.manager)

        base = self.client.get(f'/api/v1/customers/{self.customer.id}/sales/')
        self.assertEqual(base.data['count'], 1)
        self.assertEqual(
            self.client.get(f'/api/v1/customers/{self.customer.id}/sales/?status=draft').data['count'], 0
        )
        self.assertEqual(
            self.client.get(
                f'/api/v1/customers/{self.customer.id}/sales/?delivery_status=delivered'
            ).data['count'],
            0,
        )
        self.assertEqual(
            self.client.get(f'/api/v1/customers/{self.customer.id}/sales/?search=S-CP').data['count'], 1
        )

    def test_manual_debt_is_added_and_settled(self):
        self.auth(self.manager)

        added = self.client.post(f'/api/v1/customers/{self.customer.id}/add_manual_debt/', {
            'date': '2026-05-10', 'amount': '100.00', 'note': 'аванс',
        }, format='json')
        self.assertEqual(added.status_code, 201, added.data)
        self.customer.refresh_from_db()
        self.assertEqual(self.customer.balance, Decimal('100.00'))

        settled = self.client.post(f'/api/v1/customers/{self.customer.id}/settle_manual_debt/', {
            'date': '2026-05-11', 'amount': '40.00',
        }, format='json')
        self.assertEqual(settled.status_code, 201, settled.data)
        self.customer.refresh_from_db()
        self.assertEqual(self.customer.balance, Decimal('60.00'))

    def test_settlement_above_balance_is_rejected(self):
        self.auth(self.manager)

        response = self.client.post(f'/api/v1/customers/{self.customer.id}/settle_manual_debt/', {
            'date': '2026-05-11', 'amount': '10.00',
        }, format='json')

        self.assertEqual(response.status_code, 400)
        self.assertIn('amount', response.data)

    def test_manual_debt_amount_must_be_positive(self):
        self.auth(self.manager)

        for endpoint in ('add_manual_debt', 'settle_manual_debt'):
            with self.subTest(endpoint=endpoint):
                response = self.client.post(
                    f'/api/v1/customers/{self.customer.id}/{endpoint}/',
                    {'date': '2026-05-10', 'amount': '0.00'}, format='json',
                )
                self.assertEqual(response.status_code, 400)

    def test_manual_debt_is_closed_for_cashier(self):
        self.auth(self.cashier)

        response = self.client.post(f'/api/v1/customers/{self.customer.id}/add_manual_debt/', {
            'date': '2026-05-10', 'amount': '100.00',
        }, format='json')

        self.assertEqual(response.status_code, 403)

    def test_debt_history_filters(self):
        DebtEntry.objects.create(
            date=date(2026, 5, 10), company=self.company, customer=self.customer,
            source_type='manual', direction='increase', amount=Decimal('100.00'),
            note='начисление', created_by=self.manager,
        )
        self.auth(self.manager)

        base = self.client.get(f'/api/v1/customers/{self.customer.id}/debt_history/')
        self.assertEqual(base.data['count'], 1)
        self.assertEqual(
            self.client.get(
                f'/api/v1/customers/{self.customer.id}/debt_history/?source_type=sale'
            ).data['count'],
            0,
        )
        self.assertEqual(
            self.client.get(
                f'/api/v1/customers/{self.customer.id}/debt_history/?direction=increase&search=начисление'
            ).data['count'],
            1,
        )

    def test_foreign_customer_is_invisible(self):
        other_company, _ = self.other_tenant()
        foreign = Customer.objects.create(name='Чужой клиент', company=other_company)
        self.auth(self.manager)

        self.assertEqual(self.client.get(f'/api/v1/customers/{foreign.id}/').status_code, 404)
        self.assertEqual(
            self.client.post(
                f'/api/v1/customers/{foreign.id}/add_manual_debt/',
                {'date': '2026-05-10', 'amount': '1.00'}, format='json',
            ).status_code,
            404,
        )


class SupplierApiTests(TenantApiTestCase):
    def test_suppliers_are_manager_only(self):
        for role in ('agent', 'cashier', 'warehouse_worker'):
            with self.subTest(role=role):
                self.auth(getattr(self, role))
                self.assertEqual(self.client.get('/api/v1/suppliers/').status_code, 403)

    def test_manager_creates_supplier(self):
        self.auth(self.manager)

        response = self.client.post('/api/v1/suppliers/', {'name': 'Новый поставщик'}, format='json')

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(Supplier.objects.get(id=response.data['id']).company_id, self.company.id)

    def test_select_endpoint(self):
        self.auth(self.manager)

        response = self.client.get('/api/v1/suppliers/select/?search=Test Supplier')

        self.assertEqual(response.data['count'], 1)

    def test_supplier_purchases_action(self):
        Purchase.objects.create(
            number='P-CP-1', date=date(2026, 5, 10), company=self.company,
            supplier=self.supplier, warehouse=self.warehouse, status='draft',
            created_by=self.manager,
        )
        self.auth(self.manager)

        base = self.client.get(f'/api/v1/suppliers/{self.supplier.id}/purchases/')
        self.assertEqual(base.data['count'], 1)
        self.assertEqual(
            self.client.get(
                f'/api/v1/suppliers/{self.supplier.id}/purchases/?status=received'
            ).data['count'],
            0,
        )
        self.assertEqual(
            self.client.get(
                f'/api/v1/suppliers/{self.supplier.id}/purchases/?search=P-CP'
            ).data['count'],
            1,
        )

    def test_supplier_manual_debt_flow(self):
        self.auth(self.manager)

        added = self.client.post(f'/api/v1/suppliers/{self.supplier.id}/add_manual_debt/', {
            'date': '2026-05-10', 'amount': '80.00',
        }, format='json')
        self.assertEqual(added.status_code, 201, added.data)

        over = self.client.post(f'/api/v1/suppliers/{self.supplier.id}/settle_manual_debt/', {
            'date': '2026-05-11', 'amount': '500.00',
        }, format='json')
        self.assertEqual(over.status_code, 400)

        settled = self.client.post(f'/api/v1/suppliers/{self.supplier.id}/settle_manual_debt/', {
            'date': '2026-05-11', 'amount': '30.00',
        }, format='json')
        self.assertEqual(settled.status_code, 201)
        self.supplier.refresh_from_db()
        self.assertEqual(self.supplier.balance, Decimal('50.00'))

    def test_supplier_debt_history_filters(self):
        DebtEntry.objects.create(
            date=date(2026, 5, 10), company=self.company, supplier=self.supplier,
            source_type='manual', direction='increase', amount=Decimal('80.00'),
            note='поставка', created_by=self.manager,
        )
        self.auth(self.manager)

        self.assertEqual(
            self.client.get(f'/api/v1/suppliers/{self.supplier.id}/debt_history/').data['count'], 1
        )
        self.assertEqual(
            self.client.get(
                f'/api/v1/suppliers/{self.supplier.id}/debt_history/?direction=decrease'
            ).data['count'],
            0,
        )
        self.assertEqual(
            self.client.get(
                f'/api/v1/suppliers/{self.supplier.id}/debt_history/?source_type=manual&search=поставка'
            ).data['count'],
            1,
        )

    def test_foreign_supplier_is_invisible(self):
        other_company, _ = self.other_tenant()
        foreign = Supplier.objects.create(name='Чужой поставщик', company=other_company)
        self.auth(self.manager)

        self.assertEqual(self.client.get(f'/api/v1/suppliers/{foreign.id}/').status_code, 404)

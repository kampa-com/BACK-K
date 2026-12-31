"""Финансы: кто и что может делать с кассами, платежами, расходами и зарплатами."""
from datetime import date
from decimal import Decimal

from finance.models import Cashbox, EmployeeSalary, FinanceTransaction, Payment
from sales.models import Sale
from utils.testing import TenantApiTestCase


class CashboxPermissionTests(TenantApiTestCase):
    def test_agent_and_cashier_read_but_do_not_write(self):
        for role in ('agent', 'cashier', 'manager'):
            with self.subTest(role=role):
                self.auth(getattr(self, role))
                self.assertEqual(self.client.get('/api/v1/cashboxes/').status_code, 200)
                self.assertEqual(
                    self.client.post('/api/v1/cashboxes/', {'name': 'Нельзя'}, format='json').status_code,
                    403,
                )

    def test_accountant_manages_cashboxes(self):
        self.auth(self.accountant)

        created = self.client.post('/api/v1/cashboxes/', {'name': 'Вторая касса'}, format='json')
        self.assertEqual(created.status_code, 201, created.data)
        self.assertEqual(Cashbox.objects.get(id=created.data['id']).company_id, self.company.id)

        updated = self.client.patch(
            f'/api/v1/cashboxes/{created.data["id"]}/', {'name': 'Переименована'}, format='json'
        )
        self.assertEqual(updated.status_code, 200)

    def test_warehouse_worker_has_no_access(self):
        self.auth(self.warehouse_worker)

        self.assertEqual(self.client.get('/api/v1/cashboxes/').status_code, 403)

    def test_foreign_cashbox_is_invisible(self):
        other_company, _ = self.other_tenant()
        foreign = Cashbox.objects.create(name='Чужая касса', company=other_company)
        self.auth(self.accountant)

        self.assertEqual(self.client.get(f'/api/v1/cashboxes/{foreign.id}/').status_code, 404)


class PaymentPermissionTests(TenantApiTestCase):
    def setUp(self):
        super().setUp()
        self.sale = Sale.objects.create(
            number='S-FIN-1', date=date(2026, 5, 10), company=self.company,
            customer=self.customer, warehouse=self.warehouse, status='completed',
            delivery_responsible_type='agent', assigned_agent=self.agent,
            created_by=self.agent,
        )
        self.payment = Payment.objects.create(
            date=date(2026, 5, 10), company=self.company, cashbox=self.cashbox,
            direction='in', method='cash', amount=Decimal('10.00'),
            sale=self.sale, created_by=self.manager,
        )

    def _payload(self, **overrides):
        payload = {
            'date': '2026-05-11', 'cashbox': self.cashbox.id, 'direction': 'in',
            'method': 'cash', 'amount': '20.00', 'sale': self.sale.id,
        }
        payload.update(overrides)
        return payload

    def test_accountant_creates_payment(self):
        self.auth(self.accountant)

        response = self.client.post('/api/v1/payments/', self._payload(), format='json')

        self.assertEqual(response.status_code, 201, response.data)

    def test_manager_cannot_create_payment(self):
        self.auth(self.manager)

        response = self.client.post('/api/v1/payments/', self._payload(), format='json')

        self.assertEqual(response.status_code, 403)

    def test_agent_may_only_register_incoming_payment_for_own_sale(self):
        self.auth(self.agent)

        allowed = self.client.post('/api/v1/payments/', self._payload(), format='json')
        self.assertEqual(allowed.status_code, 201, allowed.data)

    def test_agent_payment_restrictions(self):
        foreign_sale = Sale.objects.create(
            number='S-FIN-2', date=date(2026, 5, 10), company=self.company,
            customer=self.customer, warehouse=self.warehouse, created_by=self.manager,
        )
        from purchases.models import Purchase

        purchase = Purchase.objects.create(
            number='P-FIN-1', date=date(2026, 5, 10), company=self.company,
            supplier=self.supplier, warehouse=self.warehouse, created_by=self.manager,
        )
        self.auth(self.agent)

        cases = {
            'по закупке': self._payload(purchase=purchase.id, sale=None, direction='out'),
            'без продажи': self._payload(sale=None),
            'исходящий': self._payload(direction='out'),
            'по чужой продаже': self._payload(sale=foreign_sale.id),
        }
        for label, payload in cases.items():
            with self.subTest(case=label):
                response = self.client.post('/api/v1/payments/', payload, format='json')
                self.assertEqual(response.status_code, 403)

    def test_only_accountant_edits_and_deletes_payments(self):
        self.auth(self.agent)
        self.assertEqual(
            self.client.patch(
                f'/api/v1/payments/{self.payment.id}/', {'amount': '1.00'}, format='json'
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.put(
                f'/api/v1/payments/{self.payment.id}/', self._payload(), format='json'
            ).status_code,
            403,
        )
        self.assertEqual(self.client.delete(f'/api/v1/payments/{self.payment.id}/').status_code, 403)

        self.auth(self.accountant)
        self.assertEqual(self.client.delete(f'/api/v1/payments/{self.payment.id}/').status_code, 204)

    def test_transactions_are_read_only_for_accountant(self):
        self.auth(self.accountant)

        listed = self.client.get('/api/v1/transactions/')
        self.assertEqual(listed.status_code, 200)
        self.assertTrue(FinanceTransaction.objects.filter(company=self.company).exists())
        self.assertEqual(self.client.post('/api/v1/transactions/', {}, format='json').status_code, 405)

    def test_transactions_are_closed_for_agent(self):
        self.auth(self.agent)

        self.assertEqual(self.client.get('/api/v1/transactions/').status_code, 403)


class ManualExpensePermissionTests(TenantApiTestCase):
    def _payload(self):
        return {
            'date': '2026-05-11', 'cashbox': self.cashbox.id,
            'amount': '15.00', 'note': 'обед',
        }

    def test_manager_and_accountant_may_write(self):
        for role in ('manager', 'accountant'):
            with self.subTest(role=role):
                self.auth(getattr(self, role))
                response = self.client.post('/api/v1/expenses/', self._payload(), format='json')
                self.assertEqual(response.status_code, 201, response.data)

    def test_agent_reads_but_does_not_write(self):
        self.auth(self.accountant)
        created = self.client.post('/api/v1/expenses/', self._payload(), format='json')
        expense_id = created.data['id']

        self.auth(self.agent)
        self.assertEqual(self.client.get('/api/v1/expenses/').status_code, 200)
        self.assertEqual(
            self.client.post('/api/v1/expenses/', self._payload(), format='json').status_code, 403
        )
        self.assertEqual(
            self.client.patch(
                f'/api/v1/expenses/{expense_id}/', {'amount': '1.00'}, format='json'
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.put(
                f'/api/v1/expenses/{expense_id}/', self._payload(), format='json'
            ).status_code,
            403,
        )
        self.assertEqual(self.client.delete(f'/api/v1/expenses/{expense_id}/').status_code, 403)

    def test_cashier_has_no_access_to_expenses(self):
        self.auth(self.cashier)

        self.assertEqual(self.client.get('/api/v1/expenses/').status_code, 403)

    def test_list_shows_only_standalone_expenses(self):
        sale = Sale.objects.create(
            number='S-EXP-1', date=date(2026, 5, 10), company=self.company,
            customer=self.customer, warehouse=self.warehouse, created_by=self.manager,
        )
        Payment.objects.create(
            date=date(2026, 5, 10), company=self.company, cashbox=self.cashbox,
            direction='in', method='cash', amount=Decimal('9.00'), sale=sale,
            created_by=self.manager,
        )
        self.auth(self.accountant)
        self.client.post('/api/v1/expenses/', self._payload(), format='json')

        response = self.client.get('/api/v1/expenses/')

        self.assertEqual(response.data['count'], 1)


class EmployeeSalaryPermissionTests(TenantApiTestCase):
    def _payload(self):
        return {
            'date': '2026-05-11', 'employee': self.manager.id,
            'cashbox': self.cashbox.id, 'amount': '500.00',
        }

    def test_accountant_manages_salaries(self):
        self.auth(self.accountant)

        response = self.client.post('/api/v1/employee-salaries/', self._payload(), format='json')

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(
            EmployeeSalary.objects.get(id=response.data['id']).company_id, self.company.id
        )

    def test_salary_is_accrued_without_cashbox_and_paid_later(self):
        self.auth(self.accountant)
        url = '/api/v1/employee-salaries/'
        payload = {key: value for key, value in self._payload().items() if key != 'cashbox'}

        accrued = self.client.post(url, {**payload, 'status': 'pending'}, format='json')
        self.assertEqual(accrued.status_code, 201, accrued.data)
        self.assertEqual(self.client.get(url).status_code, 200)

        # Выплатить без кассы нельзя ни сразу, ни потом.
        self.assertEqual(self.client.post(url, {**payload, 'status': 'paid'}, format='json').status_code, 400)
        detail = f'{url}{accrued.data["id"]}/'
        self.assertEqual(self.client.patch(detail, {'status': 'paid'}, format='json').status_code, 400)

        paid = self.client.patch(detail, {'status': 'paid', 'cashbox': self.cashbox.id}, format='json')
        self.assertEqual(paid.status_code, 200, paid.data)

    def test_salaries_are_closed_for_manager_and_agent(self):
        for role in ('manager', 'agent', 'cashier'):
            with self.subTest(role=role):
                self.auth(getattr(self, role))
                self.assertEqual(self.client.get('/api/v1/employee-salaries/').status_code, 403)

    def test_foreign_salary_is_invisible(self):
        other_company, other_manager = self.other_tenant()
        foreign_cashbox = Cashbox.objects.create(name='Foreign', company=other_company)
        foreign = EmployeeSalary.objects.create(
            date=date(2026, 5, 11), company=other_company, employee=other_manager,
            cashbox=foreign_cashbox, amount=Decimal('100.00'),
            created_by=other_manager,
        )
        self.auth(self.accountant)

        self.assertEqual(
            self.client.get(f'/api/v1/employee-salaries/{foreign.id}/').status_code, 404
        )

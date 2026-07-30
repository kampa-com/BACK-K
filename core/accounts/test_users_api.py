"""API пользователей: права, изоляция, личные разделы агента, permission-классы."""
from datetime import date
from decimal import Decimal

from django.contrib.auth.models import AnonymousUser
from rest_framework.test import APIRequestFactory

from accounts import permissions as perms
from accounts.models import User
from counterparties.models import DebtEntry
from sales.models import Sale, SaleReturn
from utils.testing import TenantApiTestCase


class UserViewSetPermissionTests(TenantApiTestCase):
    """Кто кого видит и кто кого правит через /api/v1/users/."""

    def test_cashier_cannot_list_employees(self):
        self.auth(self.cashier)

        self.assertEqual(self.client.get('/api/v1/users/').status_code, 403)

    def test_cashier_still_reads_own_profile(self):
        self.auth(self.cashier)

        response = self.client.get('/api/v1/users/me/')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['email'], self.cashier.email)

    def test_company_admin_lists_only_own_company(self):
        _, foreign_manager = self.other_tenant()
        self.auth(self.company_admin)

        response = self.client.get('/api/v1/users/')

        emails = [row['email'] for row in response.data['results']]
        self.assertIn(self.manager.email, emails)
        self.assertNotIn(foreign_manager.email, emails)

    def test_super_admin_lists_everyone(self):
        _, foreign_manager = self.other_tenant()
        self.auth(self.super_admin)

        response = self.client.get('/api/v1/users/')

        self.assertIn(foreign_manager.email, [row['email'] for row in response.data['results']])

    def test_plain_employee_sees_only_himself(self):
        self.auth(self.employee)

        response = self.client.get('/api/v1/users/')

        self.assertEqual([row['email'] for row in response.data['results']], [self.employee.email])

    def test_company_admin_without_company_sees_only_himself(self):
        self.company_admin.company = None
        self.company_admin.save(update_fields=['company'])
        self.auth(self.company_admin)

        response = self.client.get('/api/v1/users/')

        self.assertEqual([row['email'] for row in response.data['results']], [self.company_admin.email])

    def test_anonymous_list_is_rejected(self):
        self.assertEqual(self.client.get('/api/v1/users/').status_code, 401)

    def test_only_admins_create_users(self):
        self.auth(self.manager)

        forbidden = self.client.post('/api/v1/users/', {
            'email': 'nope@example.com', 'password': 'StrongPass123!',
            'first_name': 'No', 'last_name': 'Pe', 'role': 'employee',
        }, format='json')
        self.assertEqual(forbidden.status_code, 403)

        self.auth(self.company_admin)
        created = self.client.post('/api/v1/users/', {
            'email': 'fresh@example.com', 'password': 'StrongPass123!',
            'first_name': 'Fresh', 'last_name': 'User', 'role': 'employee',
            'company': self.company.id,
        }, format='json')
        self.assertEqual(created.status_code, 201, created.data)

    def test_create_validates_payload(self):
        self.auth(self.company_admin)

        response = self.client.post('/api/v1/users/', {
            'email': 'not-an-email', 'password': '1', 'role': 'employee',
        }, format='json')

        self.assertEqual(response.status_code, 400)
        self.assertIn('email', response.data)

    def test_employee_may_edit_only_own_profile(self):
        self.auth(self.employee)

        foreign = self.client.patch(
            f'/api/v1/users/{self.manager.id}/', {'first_name': 'Hacked'}, format='json'
        )
        self.assertEqual(foreign.status_code, 404)

        own = self.client.patch(
            f'/api/v1/users/{self.employee.id}/', {'first_name': 'Свой'}, format='json'
        )
        self.assertEqual(own.status_code, 200)
        self.employee.refresh_from_db()
        self.assertEqual(self.employee.first_name, 'Свой')

    def test_admin_can_put_over_another_user(self):
        self.auth(self.company_admin)

        response = self.client.put(f'/api/v1/users/{self.manager.id}/', {
            'email': self.manager.email, 'first_name': 'Boss',
            'last_name': 'User', 'role': 'manager',
        }, format='json')

        self.assertEqual(response.status_code, 200, response.data)

    def test_update_profile_endpoint(self):
        self.auth(self.manager)

        response = self.client.patch('/api/v1/users/update_profile/', {
            'phone': '+996700111222',
            # Профиль правит сам сотрудник, поэтому смена логина и роли через
            # него недоступна — поля просто игнорируются.
            'email': 'hijack@example.com',
            'role': 'super_admin',
        }, format='json')

        self.assertEqual(response.status_code, 200)
        self.manager.refresh_from_db()
        self.assertEqual(self.manager.phone, '+996700111222')
        self.assertNotEqual(self.manager.email, 'hijack@example.com')
        self.assertEqual(self.manager.role, 'manager')

    def test_change_password_rejects_wrong_old_password(self):
        self.auth(self.manager)

        response = self.client.post('/api/v1/users/change_password/', {
            'old_password': 'WrongOne123!',
            'new_password': 'BrandNew123!',
            'new_password_confirm': 'BrandNew123!',
        }, format='json')

        self.assertEqual(response.status_code, 400)
        self.assertIn('old_password', response.data)

    def test_set_password_requires_admin_and_valid_payload(self):
        self.auth(self.manager)
        forbidden = self.client.post(
            f'/api/v1/users/{self.employee.id}/set_password/',
            {'new_password': 'BrandNew123!', 'new_password_confirm': 'BrandNew123!'},
            format='json',
        )
        self.assertEqual(forbidden.status_code, 403)

        self.auth(self.company_admin)
        mismatched = self.client.post(
            f'/api/v1/users/{self.employee.id}/set_password/',
            {'new_password': 'BrandNew123!', 'new_password_confirm': 'Different123!'},
            format='json',
        )
        self.assertEqual(mismatched.status_code, 400)

    def test_destroy_user(self):
        self.auth(self.company_admin)

        response = self.client.delete(f'/api/v1/users/{self.employee.id}/')

        self.assertEqual(response.status_code, 204)
        self.assertFalse(User.objects.filter(id=self.employee.id).exists())


class AgentWorkspaceApiTests(TenantApiTestCase):
    """Личные разделы агента: клиенты, долги, продажи, возвраты."""

    endpoints = ('my_customers', 'my_debts', 'my_sales', 'my_returns')

    def setUp(self):
        super().setUp()
        self.customer.agents.add(self.agent)
        DebtEntry.objects.create(
            company=self.company, customer=self.customer, source_type='manual',
            direction='increase', amount=Decimal('300.00'), date=date(2026, 5, 1),
            created_by=self.manager,
        )
        self.sale = Sale.objects.create(
            number='S-AGENT-1', date=date(2026, 5, 1), company=self.company,
            customer=self.customer, warehouse=self.warehouse, status='completed',
            delivery_responsible_type='agent', assigned_agent=self.agent,
            created_by=self.agent,
        )
        self.sale_return = SaleReturn.objects.create(
            number='SR-AGENT-1', date=date(2026, 5, 2), company=self.company,
            sale=self.sale, customer=self.customer, warehouse=self.warehouse,
            resolution='to_stock', created_by=self.agent,
        )

    def test_all_agent_endpoints_are_closed_for_other_roles(self):
        self.auth(self.manager)

        for endpoint in self.endpoints:
            with self.subTest(endpoint=endpoint):
                response = self.client.get(f'/api/v1/users/{endpoint}/')
                self.assertEqual(response.status_code, 403)
                self.assertEqual(response.data['detail'], 'Доступно только агенту')

    def test_my_customers_returns_assigned_customers_only(self):
        self.auth(self.agent)

        response = self.client.get('/api/v1/users/my_customers/')

        self.assertEqual(response.status_code, 200)
        self.assertEqual([row['id'] for row in response.data['results']], [self.customer.id])

    def test_my_customers_supports_search_and_is_active_filter(self):
        self.auth(self.agent)

        self.assertEqual(self.client.get('/api/v1/users/my_customers/?search=Test Customer').data['count'], 1)
        self.assertEqual(self.client.get('/api/v1/users/my_customers/?search=нет-такого').data['count'], 0)
        self.assertEqual(self.client.get('/api/v1/users/my_customers/?is_active=false').data['count'], 0)

    def test_my_debts_returns_summary(self):
        self.auth(self.agent)

        response = self.client.get('/api/v1/users/my_debts/')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['summary']['customers_count'], 1)
        self.assertEqual(response.data['summary']['total_balance'], '300.00')

    def test_my_sales_returns_assigned_sales_and_filters(self):
        self.auth(self.agent)

        response = self.client.get('/api/v1/users/my_sales/')
        self.assertEqual([row['id'] for row in response.data['results']], [self.sale.id])

        self.assertEqual(self.client.get('/api/v1/users/my_sales/?status=draft').data['count'], 0)
        self.assertEqual(self.client.get('/api/v1/users/my_sales/?status=completed').data['count'], 1)
        self.assertEqual(self.client.get('/api/v1/users/my_sales/?delivery_status=delivered').data['count'], 0)
        self.assertEqual(self.client.get('/api/v1/users/my_sales/?search=S-AGENT').data['count'], 1)
        self.assertEqual(self.client.get('/api/v1/users/my_sales/?date_from=2026-06-01').data['count'], 0)

    def test_my_returns_returns_own_returns_and_filters(self):
        self.auth(self.agent)

        response = self.client.get('/api/v1/users/my_returns/')
        self.assertEqual([row['id'] for row in response.data['results']], [self.sale_return.id])

        self.assertEqual(self.client.get('/api/v1/users/my_returns/?status=confirmed').data['count'], 0)
        self.assertEqual(self.client.get('/api/v1/users/my_returns/?resolution=to_stock').data['count'], 1)
        self.assertEqual(self.client.get('/api/v1/users/my_returns/?search=SR-AGENT').data['count'], 1)


class PermissionClassTests(TenantApiTestCase):
    """Табличная проверка permission-классов — они решают доступ во всех вьюсетах."""

    all_classes = (
        perms.IsSuperAdmin, perms.IsCompanyAdmin, perms.IsManager, perms.IsWarehouseWorker,
        perms.IsDriver, perms.IsAgent, perms.IsCashier, perms.IsAccountant, perms.IsNotCashier,
        perms.IsSalesStaff, perms.IsLogisticsStaff, perms.IsManagerOrAgent,
        perms.IsManagerAgentOrDriver, perms.IsManagerAgentOrCashier,
        perms.IsManagerOrCashierReadOnly, perms.IsManagerOrLogisticsReadOnly,
        perms.IsManagerWarehouseAgentReadOnly, perms.IsAccountantOrAgentReadOnly,
    )

    def _allowed_roles(self, permission_class, method='GET'):
        factory = APIRequestFactory()
        request = getattr(factory, method.lower())('/')
        allowed = set()
        for user in [self.super_admin] + [getattr(self, role) for role in self.roles]:
            request.user = user
            if permission_class().has_permission(request, None):
                allowed.add(user.role)
        return allowed

    def test_role_gates(self):
        cases = [
            (perms.IsSuperAdmin, 'GET', {'super_admin'}),
            (perms.IsCompanyAdmin, 'GET', {'super_admin', 'company_admin'}),
            (perms.IsManager, 'GET', {'super_admin', 'company_admin', 'manager'}),
            (perms.IsWarehouseWorker, 'GET', {'super_admin', 'company_admin', 'manager', 'warehouse_worker'}),
            (perms.IsDriver, 'GET', {'driver'}),
            (perms.IsAgent, 'GET', {'agent'}),
            (perms.IsCashier, 'GET', {'cashier'}),
            (perms.IsAccountant, 'GET', {'super_admin', 'company_admin', 'accountant'}),
            (perms.IsManagerOrAgent, 'GET', {'super_admin', 'company_admin', 'manager', 'agent'}),
            (perms.IsManagerAgentOrDriver, 'GET', {'super_admin', 'company_admin', 'manager', 'agent', 'driver'}),
            (perms.IsManagerAgentOrCashier, 'GET', {'super_admin', 'company_admin', 'manager', 'agent', 'cashier'}),
            (perms.IsNotCashier, 'GET', {
                'super_admin', 'company_admin', 'manager', 'accountant',
                'warehouse_worker', 'driver', 'agent', 'employee',
            }),
            (perms.IsSalesStaff, 'GET', {
                'super_admin', 'company_admin', 'manager', 'warehouse_worker',
                'driver', 'agent', 'cashier',
            }),
            (perms.IsLogisticsStaff, 'GET', {
                'super_admin', 'company_admin', 'manager', 'warehouse_worker', 'driver', 'agent',
            }),
            (perms.IsManagerOrCashierReadOnly, 'GET', {'super_admin', 'company_admin', 'manager', 'cashier'}),
            (perms.IsManagerOrCashierReadOnly, 'POST', {'super_admin', 'company_admin', 'manager'}),
            (perms.IsManagerOrLogisticsReadOnly, 'POST', {'super_admin', 'company_admin', 'manager'}),
            (perms.IsManagerWarehouseAgentReadOnly, 'POST', {'super_admin', 'company_admin', 'manager'}),
            (perms.IsAccountantOrAgentReadOnly, 'POST', {'super_admin', 'company_admin', 'accountant'}),
            (perms.IsAccountantOrAgentReadOnly, 'GET', {
                'super_admin', 'company_admin', 'manager', 'accountant', 'agent', 'cashier',
            }),
        ]
        for permission_class, method, expected in cases:
            with self.subTest(permission=permission_class.__name__, method=method):
                self.assertEqual(self._allowed_roles(permission_class, method), expected)

    def test_anonymous_is_denied_everywhere(self):
        request = APIRequestFactory().get('/')
        request.user = AnonymousUser()

        for permission_class in self.all_classes:
            with self.subTest(permission=permission_class.__name__):
                self.assertFalse(permission_class().has_permission(request, None))

    def test_super_admin_passes_every_role_gate_he_is_meant_to(self):
        """Владелец сервиса не должен упираться в роли при поддержке арендатора."""
        factory = APIRequestFactory()
        request = factory.post('/')
        request.user = self.super_admin

        for permission_class in self.all_classes:
            if permission_class in {perms.IsDriver, perms.IsAgent, perms.IsCashier}:
                continue  # намеренно узкие: только своя роль
            with self.subTest(permission=permission_class.__name__):
                self.assertTrue(permission_class().has_permission(request, None))

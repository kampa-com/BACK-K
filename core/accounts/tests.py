from decimal import Decimal
from rest_framework import status
from rest_framework.test import APITestCase

from accounts.models import User
from companies.models import Company, CompanyMember
from counterparties.models import Customer, DebtEntry
from utils.testing import assign_company


class ChangePasswordApiTests(APITestCase):
    def setUp(self):
        # Сотрудник обязан состоять в компании — без неё вход не даётся,
        # потому что изоляция данных всё равно не показала бы ему ничего.
        self.company = Company.objects.create(name='Kampa Passwords')
        self.user = User.objects.create_user(
            email='user@example.com',
            password='OldPass123!',
            first_name='Test',
            last_name='User',
            role='manager',
            company=self.company,
        )

    def _login(self, password):
        return self.client.post('/api/v1/auth/jwt/create/', {
            'email': self.user.email,
            'password': password,
        }, format='json')

    def test_change_password_invalidates_existing_jwt_tokens(self):
        login_response = self._login('OldPass123!')
        self.assertEqual(login_response.status_code, status.HTTP_200_OK)
        access_token = login_response.data['access']
        refresh_token = login_response.data['refresh']

        self.client.credentials(HTTP_AUTHORIZATION=f'Bearer {access_token}')
        change_response = self.client.post('/api/v1/users/change_password/', {
            'old_password': 'OldPass123!',
            'new_password': 'NewPass123!',
            'new_password_confirm': 'NewPass123!',
        }, format='json')

        self.assertEqual(change_response.status_code, status.HTTP_200_OK)
        self.assertTrue(change_response.data['reauth_required'])

        stale_token_response = self.client.get('/api/v1/users/me/')
        self.assertEqual(stale_token_response.status_code, status.HTTP_401_UNAUTHORIZED)

        refresh_response = self.client.post('/api/v1/auth/jwt/refresh/', {
            'refresh': refresh_token,
        }, format='json')
        self.assertEqual(refresh_response.status_code, status.HTTP_401_UNAUTHORIZED)

        old_password_login = self._login('OldPass123!')
        self.assertEqual(old_password_login.status_code, status.HTTP_401_UNAUTHORIZED)

        new_password_login = self._login('NewPass123!')
        self.assertEqual(new_password_login.status_code, status.HTTP_200_OK)

    def test_change_password_rejects_same_password(self):
        login_response = self._login('OldPass123!')
        self.assertEqual(login_response.status_code, status.HTTP_200_OK)
        access_token = login_response.data['access']
        self.client.credentials(HTTP_AUTHORIZATION=f'Bearer {access_token}')

        response = self.client.post('/api/v1/users/change_password/', {
            'old_password': 'OldPass123!',
            'new_password': 'OldPass123!',
            'new_password_confirm': 'OldPass123!',
        }, format='json')

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('new_password', response.data)

    def test_company_admin_can_change_other_user_password_without_old_password(self):
        admin = User.objects.create_user(
            email='admin@example.com',
            password='AdminPass123!',
            first_name='Admin',
            last_name='User',
            role='company_admin',
        )
        target_user = User.objects.create_user(
            email='worker@example.com',
            password='WorkerPass123!',
            first_name='Worker',
            last_name='User',
            role='employee',
        )
        company = Company.objects.create(
            name='Kampa',
            legal_name='Kampa LLC',
            inn='123456789',
            address='Bishkek',
            phone='+996555000000',
            created_by=admin,
        )
        CompanyMember.objects.create(company=company, user=admin, role='admin')
        CompanyMember.objects.create(company=company, user=target_user, role='employee')

        target_login = self.client.post('/api/v1/auth/jwt/create/', {
            'email': target_user.email,
            'password': 'WorkerPass123!',
        }, format='json')
        self.assertEqual(target_login.status_code, status.HTTP_200_OK)
        stale_access_token = target_login.data['access']

        self.client.force_authenticate(user=admin)
        response = self.client.post(f'/api/v1/users/{target_user.id}/set_password/', {
            'new_password': 'WorkerNewPass123!',
            'new_password_confirm': 'WorkerNewPass123!',
        }, format='json')
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertTrue(response.data['reauth_required'])

        self.client.force_authenticate(user=None)
        self.client.credentials(HTTP_AUTHORIZATION=f'Bearer {stale_access_token}')
        stale_token_response = self.client.get('/api/v1/users/me/')
        self.assertEqual(stale_token_response.status_code, status.HTTP_401_UNAUTHORIZED)

        self.client.credentials()
        old_password_login = self.client.post('/api/v1/auth/jwt/create/', {
            'email': target_user.email,
            'password': 'WorkerPass123!',
        }, format='json')
        self.assertEqual(old_password_login.status_code, status.HTTP_401_UNAUTHORIZED)

        new_password_login = self.client.post('/api/v1/auth/jwt/create/', {
            'email': target_user.email,
            'password': 'WorkerNewPass123!',
        }, format='json')
        self.assertEqual(new_password_login.status_code, status.HTTP_200_OK)



    def test_company_admin_can_assign_customers_to_agent_from_user_side(self):
        admin = User.objects.create_user(
            email='admin-assign@example.com',
            password='AdminPass123!',
            first_name='Admin',
            last_name='Assign',
            role='company_admin',
        )
        agent = User.objects.create_user(
            email='agent-assign@example.com',
            password='AgentPass123!',
            first_name='Agent',
            last_name='Assign',
            role='agent',
        )
        other_agent = User.objects.create_user(
            email='other-agent-assign@example.com',
            password='OtherPass123!',
            first_name='Other',
            last_name='Assign',
            role='agent',
        )
        company = Company.objects.create(
            name='Assign Co',
            legal_name='Assign Co LLC',
            inn='777777777',
            address='Bishkek',
            phone='+996555303030',
            created_by=admin,
        )
        CompanyMember.objects.create(company=company, user=admin, role='admin')
        CompanyMember.objects.create(company=company, user=agent, role='employee')
        CompanyMember.objects.create(company=company, user=other_agent, role='employee')
        customer_a = Customer.objects.create(
            name='Customer A',
            company=company,
            phone='+996555111111',
            created_by=admin,
        )
        customer_b = Customer.objects.create(
            name='Customer B',
            company=company,
            phone='+996555222222',
            agent=other_agent,
            created_by=admin,
        )

        self.client.force_authenticate(user=admin)
        response = self.client.patch(
            f'/api/v1/users/{agent.id}/',
            {
                'role': 'agent',
                'assigned_customer_ids': [customer_a.id, customer_b.id],
            },
            format='json',
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        customer_a.refresh_from_db()
        customer_b.refresh_from_db()
        self.assertEqual(customer_a.agent_id, agent.id)
        self.assertEqual(customer_b.agent_id, agent.id)

    def test_company_admin_can_assign_one_customer_to_multiple_agents(self):
        admin = User.objects.create_user(
            email='admin-shared@example.com',
            password='AdminPass123!',
            first_name='Admin',
            last_name='Shared',
            role='company_admin',
        )
        first_agent = User.objects.create_user(
            email='first-shared-agent@example.com',
            password='AgentPass123!',
            first_name='First',
            last_name='Agent',
            role='agent',
        )
        second_agent = User.objects.create_user(
            email='second-shared-agent@example.com',
            password='AgentPass123!',
            first_name='Second',
            last_name='Agent',
            role='agent',
        )
        company = Company.objects.create(
            name='Shared Assign Co',
            legal_name='Shared Assign Co LLC',
            inn='888888888',
            address='Bishkek',
            phone='+996555404040',
            created_by=admin,
        )
        CompanyMember.objects.create(company=company, user=admin, role='admin')
        CompanyMember.objects.create(company=company, user=first_agent, role='employee')
        CompanyMember.objects.create(company=company, user=second_agent, role='employee')
        customer = Customer.objects.create(
            name='Shared Customer',
            company=company,
            phone='+996555333333',
            created_by=admin,
        )

        self.client.force_authenticate(user=admin)
        self.client.patch(
            f'/api/v1/users/{first_agent.id}/',
            {'role': 'agent', 'assigned_customer_ids': [customer.id]},
            format='json',
        )
        response = self.client.patch(
            f'/api/v1/users/{second_agent.id}/',
            {'role': 'agent', 'assigned_customer_ids': [customer.id]},
            format='json',
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        customer.refresh_from_db()
        self.assertTrue(customer.agents.filter(id=first_agent.id).exists())
        self.assertTrue(customer.agents.filter(id=second_agent.id).exists())

    def test_company_admin_get_user_detail_includes_assigned_customers(self):
        admin = User.objects.create_user(
            email='admin-detail@example.com',
            password='AdminPass123!',
            first_name='Admin',
            last_name='Detail',
            role='company_admin',
        )
        agent = User.objects.create_user(
            email='agent-detail@example.com',
            password='AgentPass123!',
            first_name='Agent',
            last_name='Detail',
            role='agent',
        )
        company = Company.objects.create(
            name='Detail Co',
            legal_name='Detail Co LLC',
            inn='999999999',
            address='Bishkek',
            phone='+996555505050',
            created_by=admin,
        )
        CompanyMember.objects.create(company=company, user=admin, role='admin')
        CompanyMember.objects.create(company=company, user=agent, role='employee')
        customer_a = Customer.objects.create(
            name='Detail Customer A',
            company=company,
            phone='+996555414141',
            email='detail-a@example.com',
            created_by=admin,
        )
        customer_b = Customer.objects.create(
            name='Detail Customer B',
            company=company,
            phone='+996555424242',
            email='detail-b@example.com',
            created_by=admin,
        )
        customer_a.agents.add(agent)
        customer_b.agents.add(agent)
        Customer.objects.filter(pk=customer_a.pk).update(agent_id=agent.id)

        self.client.force_authenticate(user=admin)
        response = self.client.get(f'/api/v1/users/{agent.id}/')

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['assigned_customers_count'], 2)
        self.assertEqual(response.data['assigned_customer_ids'], [customer_a.id, customer_b.id])
        self.assertEqual(len(response.data['assigned_customers']), 2)
        self.assertEqual(response.data['assigned_customers'][0]['name'], 'Detail Customer A')
        self.assertTrue(response.data['assigned_customers'][0]['is_primary'])
        self.assertFalse(response.data['assigned_customers'][1]['is_primary'])

    def test_non_admin_cannot_change_other_user_password(self):
        manager = User.objects.create_user(
            email='manager2@example.com',
            password='ManagerPass123!',
            first_name='Manager',
            last_name='User',
            role='manager',
        )
        target_user = User.objects.create_user(
            email='employee2@example.com',
            password='EmployeePass123!',
            first_name='Employee',
            last_name='User',
            role='employee',
        )

        self.client.force_authenticate(user=manager)
        response = self.client.post(f'/api/v1/users/{target_user.id}/set_password/', {
            'new_password': 'EmployeeNewPass123!',
            'new_password_confirm': 'EmployeeNewPass123!',
        }, format='json')

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)



class UserPriceTypeDisplayTests(APITestCase):
    def test_agent_price_type_display_returns_readable_russian_label(self):
        user = User.objects.create_user(
            email='agent-price@example.com',
            password='testpass123',
            first_name='Price',
            last_name='Agent',
            role='agent',
            agent_price_type='standard',
        )

        self.assertEqual(user.get_agent_price_type_display(), 'Стандартная цена')


class AgentDebtsApiTests(APITestCase):
    def setUp(self):
        self.manager = User.objects.create_user(
            email='agent-debts-manager@example.com',
            password='testpass123',
            first_name='Manager',
            last_name='Debts',
            role='manager',
        )
        self.agent = User.objects.create_user(
            email='agent-debts@example.com',
            password='testpass123',
            first_name='Agent',
            last_name='Debts',
            role='agent',
        )
        self.other_agent = User.objects.create_user(
            email='agent-debts-other@example.com',
            password='testpass123',
            first_name='Other',
            last_name='Agent',
            role='agent',
        )
        self.company = Company.objects.create(
            name='Agent Debts Co',
            legal_name='Agent Debts Co LLC',
            inn='123123123',
            address='Bishkek',
            phone='+996555100000',
            created_by=self.manager,
        )
        # Сотрудник работает в компании — иначе изоляция данных его к ним не пустит.
        assign_company(self.company, self)
        CompanyMember.objects.create(company=self.company, user=self.agent, role='employee')
        CompanyMember.objects.create(company=self.company, user=self.other_agent, role='employee')
        self.customer = Customer.objects.create(
            name='Debt Customer',
            company=self.company,
            phone='+996555101010',
            agent=self.agent,
            created_by=self.manager,
        )
        Customer.objects.create(
            name='Other Debt Customer',
            company=self.company,
            phone='+996555202020',
            agent=self.other_agent,
            created_by=self.manager,
            balance=Decimal('50.00'),
        )
        DebtEntry.objects.create(
            date='2026-06-20',
            company=self.company,
            customer=self.customer,
            source_type='manual',
            direction='increase',
            amount=Decimal('125.00'),
            note='Agent customer debt',
            created_by=self.manager,
        )
        self.client.force_authenticate(self.agent)

    def test_agent_can_view_only_own_customer_debts(self):
        response = self.client.get('/api/v1/users/my_debts/')

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['summary']['customers_count'], 1)
        self.assertEqual(response.data['summary']['total_balance'], '125.00')
        rows = response.data['customers']['results'] if isinstance(response.data['customers'], dict) else response.data['customers']
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['id'], self.customer.id)
        self.assertEqual(rows[0]['balance'], '125.00')

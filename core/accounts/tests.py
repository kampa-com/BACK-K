from rest_framework import status
from rest_framework.test import APITestCase

from accounts.models import User
from companies.models import Company, CompanyMember


class ChangePasswordApiTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            email='user@example.com',
            password='OldPass123!',
            first_name='Test',
            last_name='User',
            role='manager',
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

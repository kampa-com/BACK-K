from rest_framework.test import APITestCase
from rest_framework import status
from accounts.models import User
from companies.models import Company, CompanyMember
from logs.models import SystemErrorLog


class SuperAdminOwnerFeaturesTests(APITestCase):

    def setUp(self):
        self.super_admin = User.objects.create_user(
            email='superadmin@kampa.kg',
            password='Password123!',
            first_name='Super',
            last_name='Admin',
            role='super_admin'
        )

        self.company = Company.objects.create(
            name='Тестовая Компания',
            legal_name='ОсОО Тест',
            inn='1234567890',
            phone='+996555112233',
            email='info@testcompany.kg'
        )

        self.company_user = User.objects.create_user(
            email='client@testcompany.kg',
            password='OldPassword123!',
            first_name='Иван',
            last_name='Клиентов',
            role='company_admin',
            company=self.company
        )
        CompanyMember.objects.create(company=self.company, user=self.company_user, role='owner')

    def test_owner_list_company_users(self):
        self.client.force_authenticate(user=self.super_admin)
        response = self.client.get(f'/api/v1/tenants/{self.company.id}/users/')
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(len(response.data), 1)
        self.assertEqual(response.data[0]['email'], 'client@testcompany.kg')

    def test_owner_reset_password(self):
        self.client.force_authenticate(user=self.super_admin)
        response = self.client.post(
            f'/api/v1/tenants/{self.company.id}/reset_user_password/',
            {'user_id': self.company_user.id, 'new_password': 'NewSecurePassword123!'},
            format='json'
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)

        # Проверяем венефит нового пароля
        self.company_user.refresh_from_db()
        self.assertTrue(self.company_user.check_password('NewSecurePassword123!'))

    def test_owner_impersonate(self):
        self.client.force_authenticate(user=self.super_admin)
        response = self.client.post(
            f'/api/v1/tenants/{self.company.id}/impersonate/',
            {'user_id': self.company_user.id},
            format='json'
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertIn('access', response.data)
        self.assertIn('refresh', response.data)

    def test_owner_update_support_notes(self):
        self.client.force_authenticate(user=self.super_admin)
        response = self.client.post(
            f'/api/v1/tenants/{self.company.id}/update_support_notes/',
            {'support_notes': 'Клиент просит помочь с настройкой принтера чеков.'},
            format='json'
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.company.refresh_from_db()
        self.assertEqual(self.company.support_notes, 'Клиент просит помочь с настройкой принтера чеков.')

    def test_owner_analytics(self):
        self.client.force_authenticate(user=self.super_admin)
        response = self.client.get(f'/api/v1/tenants/{self.company.id}/analytics/')
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertIn('revenue_total', response.data)
        self.assertEqual(response.data['company_name'], 'Тестовая Компания')

    def test_system_error_log_api(self):
        # Создаем тестовую ошибку
        error_log = SystemErrorLog.objects.create(
            company=self.company,
            user=self.company_user,
            endpoint='/api/v1/sales/',
            method='POST',
            message='Division by zero',
            traceback='Traceback (most recent call last)...'
        )

        self.client.force_authenticate(user=self.super_admin)
        response = self.client.get('/api/v1/system-errors/')
        self.assertEqual(response.status_code, status.HTTP_200_OK)

        # Отметка как решенная
        res_response = self.client.post(
            f'/api/v1/system-errors/{error_log.id}/resolve/',
            {'resolution_note': 'Исправлена проверка деления в коде'},
            format='json'
        )
        self.assertEqual(res_response.status_code, status.HTTP_200_OK)
        error_log.refresh_from_db()
        self.assertTrue(error_log.is_resolved)

    def test_tenant_counters_do_not_multiply(self):
        """Товары, продажи и сотрудники считаются отдельно: выручка не умножается на их число."""
        from datetime import date

        from products.models import Product
        from sales.models import Sale
        from warehouses.models import Warehouse

        warehouse = Warehouse.objects.create(name='Склад', company=self.company)
        for index in range(3):
            Product.objects.create(name=f'Товар {index}', sku=f'OWN-{index}', company=self.company)
        for number, sale_status in (('S-1', 'completed'), ('S-2', 'shipped'), ('S-3', 'draft')):
            Sale.objects.create(
                number=number, date=date(2026, 12, 30), company=self.company, warehouse=warehouse,
                sale_type='retail', status=sale_status, total_amount=100,
            )

        self.client.force_authenticate(user=self.super_admin)
        row = self.client.get(f'/api/v1/tenants/{self.company.id}/').data

        self.assertEqual((row['staff_count'], row['products_count'], row['sales_count']), (1, 3, 3))
        self.assertEqual(row['revenue'], '200.00')
        self.assertIsNotNone(row['last_sale_at'])

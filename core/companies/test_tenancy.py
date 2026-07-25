"""Изоляция данных между компаниями и панель владельца сервиса.

Главное, что здесь проверяется: сотрудник одной компании не может ни увидеть, ни
достать по прямому id, ни изменить данные другой — ни через список, ни через
отчёты, ни подсунув чужой company в теле запроса.
"""
from datetime import date
from decimal import Decimal

from rest_framework.test import APITestCase

from accounts.models import User
from companies.models import Company, CompanyMember
from counterparties.models import Customer
from finance.models import Cashbox
from products.models import Product
from sales.models import Sale, SaleItem
from warehouses.models import Stock, Warehouse


class TenantIsolationTests(APITestCase):
    """Две компании в одной базе не видят данные друг друга."""

    def setUp(self):
        self.owner = User.objects.create_user(
            email='owner@kampa.kg', password='pass12345',
            first_name='Сервис', last_name='Владелец', role='super_admin',
        )

        self.company_a, self.manager_a = self._make_company('Альфа', 'a')
        self.company_b, self.manager_b = self._make_company('Бета', 'b')

        self.product_a = self._make_product(self.company_a, 'Товар А', 'SKU-A', '4600000000001')
        self.product_b = self._make_product(self.company_b, 'Товар Б', 'SKU-B', '4600000000002')

        self.warehouse_a = Warehouse.objects.get(company=self.company_a)
        self.warehouse_b = Warehouse.objects.get(company=self.company_b)

        self.customer_a = Customer.objects.create(
            name='Клиент А', company=self.company_a, created_by=self.manager_a,
        )
        Customer.objects.create(
            name='Клиент Б', company=self.company_b, created_by=self.manager_b,
        )

    def _make_company(self, name, tag):
        manager = User.objects.create_user(
            email=f'manager-{tag}@example.com', password='pass12345',
            first_name=name, last_name='Менеджер', role='manager',
        )
        company = Company.objects.create(
            name=name, legal_name=f'{name} LLC', created_by=manager,
        )
        manager.company = company
        manager.save(update_fields=['company'])
        Warehouse.objects.create(name=f'Склад {name}', company=company, created_by=manager)
        Cashbox.objects.create(name=f'Касса {name}', company=company, created_by=manager)
        return company, manager

    def _make_product(self, company, name, sku, barcode):
        product = Product.objects.create(
            name=name, sku=sku, barcode=barcode, unit='pcs', company=company,
            purchase_price=Decimal('50.00'), selling_price=Decimal('100.00'),
            created_by=company.created_by,
        )
        warehouse = Warehouse.objects.get(company=company)
        Stock.objects.create(product=product, warehouse=warehouse, quantity=Decimal('10.00'))
        return product

    # --- списки ---

    def test_products_list_shows_only_own_company(self):
        self.client.force_authenticate(self.manager_a)

        response = self.client.get('/api/v1/products/')

        self.assertEqual(response.status_code, 200)
        names = {row['name'] for row in response.data['results']}
        self.assertEqual(names, {'Товар А'})

    def test_customers_list_shows_only_own_company(self):
        self.client.force_authenticate(self.manager_a)

        response = self.client.get('/api/v1/customers/')

        self.assertEqual(response.status_code, 200)
        names = {row['name'] for row in response.data['results']}
        self.assertEqual(names, {'Клиент А'})

    def test_warehouses_list_shows_only_own_company(self):
        self.client.force_authenticate(self.manager_a)

        response = self.client.get('/api/v1/warehouses/')

        self.assertEqual(response.status_code, 200)
        names = {row['name'] for row in response.data['results']}
        self.assertEqual(names, {'Склад Альфа'})

    def test_stocks_list_shows_only_own_company(self):
        """У остатка нет своей компании — изоляция идёт через склад."""
        self.client.force_authenticate(self.manager_a)

        response = self.client.get('/api/v1/stocks/')

        self.assertEqual(response.status_code, 200)
        rows = response.data['results']
        self.assertTrue(rows)
        for row in rows:
            self.assertEqual(row['warehouse_name'], 'Склад Альфа')

    # --- доступ по прямому id ---

    def test_foreign_product_is_not_reachable_by_id(self):
        self.client.force_authenticate(self.manager_a)

        response = self.client.get(f'/api/v1/products/{self.product_b.id}/')

        self.assertEqual(response.status_code, 404)

    def test_foreign_product_cannot_be_updated(self):
        self.client.force_authenticate(self.manager_a)

        response = self.client.patch(
            f'/api/v1/products/{self.product_b.id}/', {'name': 'Взлом'}, format='json'
        )

        self.assertEqual(response.status_code, 404)
        self.product_b.refresh_from_db()
        self.assertEqual(self.product_b.name, 'Товар Б')

    def test_foreign_product_cannot_be_deleted(self):
        self.client.force_authenticate(self.manager_a)

        response = self.client.delete(f'/api/v1/products/{self.product_b.id}/')

        self.assertEqual(response.status_code, 404)
        self.assertTrue(Product.objects.filter(id=self.product_b.id).exists())

    # --- создание ---

    def test_created_product_belongs_to_own_company_even_if_other_is_passed(self):
        """Чужой company в теле запроса игнорируется."""
        self.client.force_authenticate(self.manager_a)

        response = self.client.post('/api/v1/products/', {
            'name': 'Новый товар',
            'sku': 'SKU-NEW',
            'unit': 'pcs',
            'purchase_price': '10.00',
            'selling_price': '20.00',
            'warehouse': self.warehouse_a.id,
            'company': self.company_b.id,
        }, format='json')

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(Product.objects.get(id=response.data['id']).company, self.company_a)

    # --- отчёты ---

    def test_reports_count_only_own_company_revenue(self):
        self._make_sale(self.company_a, self.product_a, self.manager_a, '100.00')
        self._make_sale(self.company_b, self.product_b, self.manager_b, '900.00')
        self.client.force_authenticate(self.manager_a)

        response = self.client.get('/api/v1/reports/dashboard/')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['summary']['sales_count'], 1)
        self.assertEqual(response.data['summary']['sales_total'], '100.00')

    def _make_sale(self, company, product, user, amount):
        sale = Sale.objects.create(
            number=f'S-{company.id}-{product.id}', date=date(2026, 7, 16), company=company,
            warehouse=Warehouse.objects.get(company=company), sale_type='retail',
            retail_customer_name='Покупатель', created_by=user,
        )
        SaleItem.objects.create(
            sale=sale, product=product, quantity=Decimal('1.00'), price=Decimal(amount)
        )
        sale.calculate_total()
        return sale

    # --- сотрудники ---

    def test_company_admin_sees_only_own_staff(self):
        admin_a = User.objects.create_user(
            email='admin-a@example.com', password='pass12345', first_name='А',
            last_name='Админ', role='company_admin', company=self.company_a,
        )
        self.client.force_authenticate(admin_a)

        response = self.client.get('/api/v1/users/')

        self.assertEqual(response.status_code, 200)
        emails = {row['email'] for row in response.data['results']}
        self.assertNotIn('manager-b@example.com', emails)
        self.assertIn('manager-a@example.com', emails)

    def test_new_employee_lands_in_creator_company(self):
        admin_a = User.objects.create_user(
            email='admin-a2@example.com', password='pass12345', first_name='А',
            last_name='Админ', role='company_admin', company=self.company_a,
        )
        self.client.force_authenticate(admin_a)

        response = self.client.post('/api/v1/users/', {
            'email': 'new-worker@example.com',
            'first_name': 'Новый',
            'last_name': 'Сотрудник',
            'role': 'manager',
            'password': 'workerpass123',
        }, format='json')

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(User.objects.get(email='new-worker@example.com').company, self.company_a)

    def test_super_admin_with_company_works_inside_it(self):
        """Владелец сервиса ведёт и свой магазин: компания важнее роли.

        Раньше у super_admin компании не было вовсе, и он не мог завести даже
        категорию — а данные его собственного магазина смешивались с чужими.
        """
        self.owner.company = self.company_a
        self.owner.save(update_fields=['company'])
        self.client.force_authenticate(self.owner)

        created = self.client.post('/api/v1/categories/', {'name': 'Напитки'}, format='json')
        self.assertEqual(created.status_code, 201, created.data)

        products = self.client.get('/api/v1/products/')
        names = {row['name'] for row in products.data['results']}
        self.assertEqual(names, {'Товар А'})

    def test_super_admin_without_company_sees_everything(self):
        """«Чистый» владелец сервиса без компании видит всё — это нужно для поддержки."""
        self.client.force_authenticate(self.owner)

        response = self.client.get('/api/v1/products/')

        names = {row['name'] for row in response.data['results']}
        self.assertEqual(names, {'Товар А', 'Товар Б'})

    def test_membership_binds_user_to_company(self):
        """CompanyMember и User.company не должны расходиться."""
        user = User.objects.create_user(
            email='fresh@example.com', password='pass12345',
            first_name='Свежий', last_name='Сотрудник', role='manager',
        )

        CompanyMember.objects.create(company=self.company_b, user=user, role='employee')

        user.refresh_from_db()
        self.assertEqual(user.company, self.company_b)


class BlockedCompanyTests(APITestCase):
    """Отключённая компания не пускает своих сотрудников."""

    def setUp(self):
        self.manager = User.objects.create_user(
            email='blocked-manager@example.com', password='pass12345',
            first_name='Блок', last_name='Менеджер', role='manager',
        )
        self.company = Company.objects.create(name='Должник', created_by=self.manager)
        self.manager.company = self.company
        self.manager.save(update_fields=['company'])

    def test_blocked_company_cannot_log_in(self):
        self.company.is_active = False
        self.company.save(update_fields=['is_active'])

        response = self.client.post('/api/v1/auth/jwt/create/', {
            'email': 'blocked-manager@example.com',
            'password': 'pass12345',
        }, format='json')

        self.assertEqual(response.status_code, 401)

    def test_active_company_can_log_in(self):
        response = self.client.post('/api/v1/auth/jwt/create/', {
            'email': 'blocked-manager@example.com',
            'password': 'pass12345',
        }, format='json')

        self.assertEqual(response.status_code, 200, response.data)

    def test_blocking_cuts_off_existing_session(self):
        """Блокировка действует сразу, а не после истечения выданного токена."""
        tokens = self.client.post('/api/v1/auth/jwt/create/', {
            'email': 'blocked-manager@example.com',
            'password': 'pass12345',
        }, format='json').data
        self.client.credentials(HTTP_AUTHORIZATION=f'Bearer {tokens["access"]}')
        self.assertEqual(self.client.get('/api/v1/products/').status_code, 200)

        self.company.is_active = False
        self.company.save(update_fields=['is_active'])

        self.assertEqual(self.client.get('/api/v1/products/').status_code, 401)


class UserWithoutCompanyTests(APITestCase):
    """Сотрудник без компании получает объяснение, а не пустую систему.

    Так бывает после ``createsuperuser`` со сменой роли или если аккаунт завели
    в Django-админке, не заполнив компанию: изоляция данных не покажет ему ни
    складов, ни товаров — и человек не поймёт, почему всё пусто.
    """

    def setUp(self):
        self.orphan = User.objects.create_user(
            email='orphan@example.com', password='pass12345',
            first_name='Без', last_name='Компании', role='cashier',
        )

    def test_login_is_rejected_with_clear_reason(self):
        response = self.client.post('/api/v1/auth/jwt/create/', {
            'email': 'orphan@example.com',
            'password': 'pass12345',
        }, format='json')

        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.data.get('code'), 'no_company')

    def test_login_works_once_company_is_assigned(self):
        company = Company.objects.create(name='Приютившая', created_by=self.orphan)
        self.orphan.company = company
        self.orphan.save(update_fields=['company'])

        response = self.client.post('/api/v1/auth/jwt/create/', {
            'email': 'orphan@example.com',
            'password': 'pass12345',
        }, format='json')

        self.assertEqual(response.status_code, 200, response.data)

    def test_super_admin_without_company_still_logs_in(self):
        """Владельца сервиса это правило не касается — он не сотрудник арендатора."""
        User.objects.create_user(
            email='service@example.com', password='pass12345',
            first_name='Сервис', last_name='Владелец', role='super_admin',
        )

        response = self.client.post('/api/v1/auth/jwt/create/', {
            'email': 'service@example.com',
            'password': 'pass12345',
        }, format='json')

        self.assertEqual(response.status_code, 200, response.data)


class CashierWarehouseAccessTests(APITestCase):
    """Кассиру нужны склады: без них он не пробьёт ни одного чека."""

    def setUp(self):
        self.manager = User.objects.create_user(
            email='wh-manager@example.com', password='pass12345',
            first_name='Склад', last_name='Менеджер', role='manager',
        )
        self.company = Company.objects.create(name='Магазин', created_by=self.manager)
        self.manager.company = self.company
        self.manager.save(update_fields=['company'])

        self.cashier = User.objects.create_user(
            email='wh-cashier@example.com', password='pass12345',
            first_name='Кассир', last_name='Магазина', role='cashier',
            company=self.company,
        )
        Warehouse.objects.create(name='Основной', company=self.company, created_by=self.manager)

    def test_cashier_sees_company_warehouses(self):
        self.client.force_authenticate(self.cashier)

        response = self.client.get('/api/v1/warehouses/', {'page_size': 100, 'is_active': 'true'})

        self.assertEqual(response.status_code, 200)
        names = {row['name'] for row in response.data['results']}
        self.assertEqual(names, {'Основной'})

    def test_cashier_does_not_see_foreign_warehouses(self):
        other_manager = User.objects.create_user(
            email='other-wh@example.com', password='pass12345',
            first_name='Чужой', last_name='Менеджер', role='manager',
        )
        other_company = Company.objects.create(name='Чужой магазин', created_by=other_manager)
        Warehouse.objects.create(
            name='Чужой склад', company=other_company, created_by=other_manager
        )
        self.client.force_authenticate(self.cashier)

        response = self.client.get('/api/v1/warehouses/')

        names = {row['name'] for row in response.data['results']}
        self.assertEqual(names, {'Основной'})


class OwnerPanelTests(APITestCase):
    """Панель владельца сервиса: клиенты, статистика, блокировка."""

    def setUp(self):
        self.owner = User.objects.create_user(
            email='service-owner@kampa.kg', password='pass12345',
            first_name='Сервис', last_name='Владелец', role='super_admin',
        )
        self.manager = User.objects.create_user(
            email='tenant-manager@example.com', password='pass12345',
            first_name='Клиент', last_name='Менеджер', role='manager',
        )
        self.company = Company.objects.create(name='Клиентская компания', created_by=self.manager)
        self.manager.company = self.company
        self.manager.save(update_fields=['company'])

    def test_owner_sees_tenant_list_with_stats(self):
        self.client.force_authenticate(self.owner)

        response = self.client.get('/api/v1/tenants/')

        self.assertEqual(response.status_code, 200)
        row = next(r for r in response.data['results'] if r['id'] == self.company.id)
        self.assertEqual(row['name'], 'Клиентская компания')
        self.assertEqual(row['staff_count'], 1)
        self.assertTrue(row['is_active'])

    def test_tenant_panel_is_closed_for_company_staff(self):
        """Клиент не должен видеть других клиентов сервиса."""
        self.client.force_authenticate(self.manager)

        response = self.client.get('/api/v1/tenants/')

        self.assertEqual(response.status_code, 403)

    def test_owner_creates_company_with_owner_account(self):
        self.client.force_authenticate(self.owner)

        response = self.client.post('/api/v1/tenants/', {
            'name': 'Новый клиент',
            'phone': '+996555111222',
            'owner_email': 'new-owner@example.com',
            'owner_first_name': 'Новый',
            'owner_last_name': 'Владелец',
            'owner_password': 'ownerpass123',
        }, format='json')

        self.assertEqual(response.status_code, 201, response.data)
        company = Company.objects.get(name='Новый клиент')
        owner = User.objects.get(email='new-owner@example.com')
        self.assertEqual(owner.company, company)
        self.assertEqual(owner.role, 'company_admin')
        self.assertTrue(CompanyMember.objects.filter(company=company, user=owner, role='owner').exists())

    def test_created_owner_can_log_in(self):
        self.client.force_authenticate(self.owner)
        self.client.post('/api/v1/tenants/', {
            'name': 'Ещё клиент',
            'owner_email': 'login-owner@example.com',
            'owner_first_name': 'Вход',
            'owner_password': 'ownerpass123',
        }, format='json')
        self.client.force_authenticate(None)

        response = self.client.post('/api/v1/auth/jwt/create/', {
            'email': 'login-owner@example.com',
            'password': 'ownerpass123',
        }, format='json')

        self.assertEqual(response.status_code, 200, response.data)

    def test_duplicate_owner_email_is_rejected(self):
        self.client.force_authenticate(self.owner)

        response = self.client.post('/api/v1/tenants/', {
            'name': 'Дубль',
            'owner_email': 'tenant-manager@example.com',
            'owner_first_name': 'Дубль',
            'owner_password': 'ownerpass123',
        }, format='json')

        self.assertEqual(response.status_code, 400)
        self.assertIn('owner_email', response.data)
        self.assertFalse(Company.objects.filter(name='Дубль').exists())

    def test_owner_blocks_and_unblocks_company(self):
        self.client.force_authenticate(self.owner)

        blocked = self.client.post(f'/api/v1/tenants/{self.company.id}/block/')
        self.assertEqual(blocked.status_code, 200)
        self.company.refresh_from_db()
        self.assertFalse(self.company.is_active)

        unblocked = self.client.post(f'/api/v1/tenants/{self.company.id}/unblock/')
        self.assertEqual(unblocked.status_code, 200)
        self.company.refresh_from_db()
        self.assertTrue(self.company.is_active)

    def test_summary_counts_companies(self):
        self.client.force_authenticate(self.owner)

        response = self.client.get('/api/v1/tenants/summary/')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['companies_total'], 1)
        self.assertEqual(response.data['companies_active'], 1)
        self.assertEqual(response.data['companies_blocked'], 0)

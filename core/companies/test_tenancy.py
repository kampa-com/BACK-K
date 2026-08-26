"""Изоляция данных между компаниями и панель владельца сервиса.

Главное, что здесь проверяется: сотрудник одной компании не может ни увидеть, ни
достать по прямому id, ни изменить данные другой — ни через список, ни через
отчёты, ни подсунув чужой company в теле запроса.
"""
from datetime import date
from decimal import Decimal

from django.utils import timezone
from rest_framework.test import APITestCase

from accounts.models import User
from companies.models import Company, CompanyMember
from counterparties.models import Customer, Supplier
from finance.models import Cashbox
from products.models import Product
from sales.models import Sale, SaleItem
from warehouses.models import Stock, Warehouse


def error_fields(response):
    """Поля с ошибками из ответа 400.

    Обработчик исключений заворачивает ошибки сериализатора в ключ ``errors``,
    а ошибки, поднятые прямо во вьюхе, отдаёт плоским словарём — тестам нужен
    один способ до них добраться.
    """
    data = response.data
    if isinstance(data, dict) and isinstance(data.get('errors'), dict):
        return data['errors']
    return data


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

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['summary']['sales_count'], 1)
        self.assertEqual(response.data['summary']['sales_total'], '100.00')

    def _make_sale(self, company, product, user, amount, sale_date=None):
        sale = Sale.objects.create(
            number=f'S-{company.id}-{product.id}',
            date=sale_date or timezone.localdate(),
            company=company,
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

    # --- вложенные ссылки в теле запроса ---
    #
    # CompanyScopedMixin сужает только выборку вьюсета. Пока вложенные
    # PrimaryKeyRelatedField принимали любой существующий id, изоляция
    # обходилась подстановкой чужого pk прямо в тело запроса.

    def test_sale_cannot_use_foreign_warehouse_and_product(self):
        Stock.objects.update_or_create(
            warehouse=self.warehouse_b, product=self.product_b,
            defaults={'quantity': Decimal('100.00')},
        )
        self.client.force_authenticate(self.manager_a)

        response = self.client.post('/api/v1/sales/', {
            'date': '2026-07-16',
            'sale_type': 'retail',
            'retail_customer_name': 'Вор',
            'warehouse': self.warehouse_b.id,
            'items': [{'product': self.product_b.id, 'quantity': '7.00', 'price': '1.00'}],
        }, format='json')

        self.assertEqual(response.status_code, 400, response.data)
        stock = Stock.objects.get(warehouse=self.warehouse_b, product=self.product_b)
        self.assertEqual(stock.quantity, Decimal('100.00'))

    def test_sale_cannot_be_attached_to_foreign_customer(self):
        foreign_customer = Customer.objects.get(company=self.company_b)
        self.client.force_authenticate(self.manager_a)

        response = self.client.post('/api/v1/sales/', {
            'date': '2026-07-16',
            'sale_type': 'wholesale',
            'customer': foreign_customer.id,
            'warehouse': self.warehouse_a.id,
            'items': [{'product': self.product_a.id, 'quantity': '1.00', 'price': '10.00'}],
        }, format='json')

        self.assertEqual(response.status_code, 400, response.data)
        self.assertIn('customer', error_fields(response))

    def test_purchase_cannot_receive_into_foreign_warehouse(self):
        supplier = Supplier.objects.create(
            name='Поставщик А', company=self.company_a, created_by=self.manager_a,
        )
        self.client.force_authenticate(self.manager_a)

        response = self.client.post('/api/v1/purchases/', {
            'date': '2026-07-16',
            'supplier': supplier.id,
            'warehouse': self.warehouse_b.id,
            'items': [{'product': self.product_a.id, 'quantity': '5.00', 'price': '10.00'}],
        }, format='json')

        self.assertEqual(response.status_code, 400, response.data)
        self.assertIn('warehouse', error_fields(response))

    def test_expense_cannot_drain_foreign_cashbox(self):
        foreign_cashbox = Cashbox.objects.create(
            name='Касса Бета', company=self.company_b, created_by=self.manager_b,
        )
        self.client.force_authenticate(self.manager_a)

        response = self.client.post('/api/v1/expenses/', {
            'date': '2026-07-16',
            'cashbox': foreign_cashbox.id,
            'method': 'cash',
            'amount': '50000.00',
            'note': 'Вывод',
        }, format='json')

        self.assertEqual(response.status_code, 400, response.data)
        foreign_cashbox.refresh_from_db()
        self.assertEqual(foreign_cashbox.balance, Decimal('0.00'))

    def test_sale_total_overflow_is_rejected_before_commit(self):
        """Перебор разрядности не должен коммитить продажу и ронять список.

        Сумма сверх DecimalField(max_digits=12) проходила все проверки,
        списывала склад и падала уже на сериализации ответа: клиент получал
        500, а битая строка навсегда роняла GET /sales/.
        """
        Stock.objects.update_or_create(
            warehouse=self.warehouse_a, product=self.product_a,
            defaults={'quantity': Decimal('1000.00')},
        )
        self.client.force_authenticate(self.manager_a)

        response = self.client.post('/api/v1/sales/', {
            'date': '2026-07-16',
            'sale_type': 'retail',
            'retail_customer_name': 'Переполнение',
            'warehouse': self.warehouse_a.id,
            'items': [{
                'product': self.product_a.id,
                'quantity': '10.00',
                'price': '9999999999.99',
            }],
        }, format='json')

        self.assertEqual(response.status_code, 400, response.data)
        self.assertFalse(Sale.objects.filter(company=self.company_a).exists())
        self.assertEqual(self.client.get('/api/v1/sales/').status_code, 200)

    def test_sale_price_must_be_positive(self):
        Stock.objects.update_or_create(
            warehouse=self.warehouse_a, product=self.product_a,
            defaults={'quantity': Decimal('1000.00')},
        )
        self.client.force_authenticate(self.manager_a)

        for price in ('-500.00', '0.00'):
            with self.subTest(price=price):
                response = self.client.post('/api/v1/sales/', {
                    'date': '2026-07-16',
                    'sale_type': 'retail',
                    'retail_customer_name': 'Минус',
                    'warehouse': self.warehouse_a.id,
                    'items': [{
                        'product': self.product_a.id,
                        'quantity': '10.00',
                        'price': price,
                    }],
                }, format='json')

                self.assertEqual(response.status_code, 400, response.data)


class RoleEscalationTests(APITestCase):
    """Роль владельца сервиса нельзя выдать себе или своему сотруднику."""

    def setUp(self):
        self.company = Company.objects.create(name='Альфа', inn='1111111111')
        self.company_admin = User.objects.create_user(
            email='admin-a@example.com', password='pass12345',
            first_name='Админ', last_name='Компании', role='company_admin',
            company=self.company,
        )
        self.cashier = User.objects.create_user(
            email='cashier-a@example.com', password='pass12345',
            first_name='Кассир', last_name='Компании', role='cashier',
            company=self.company,
        )
        # Членство нужно, чтобы запрос дошёл до add_member: без него вьюсет
        # отвечает 404 ещё на get_object().
        CompanyMember.objects.create(
            company=self.company, user=self.company_admin, role='owner',
        )

    def test_company_admin_cannot_promote_himself_to_super_admin(self):
        self.client.force_authenticate(self.company_admin)

        response = self.client.patch(
            f'/api/v1/users/{self.company_admin.id}/', {'role': 'super_admin'}, format='json'
        )

        self.assertEqual(response.status_code, 400, response.data)
        self.company_admin.refresh_from_db()
        self.assertEqual(self.company_admin.role, 'company_admin')

    def test_company_admin_cannot_mint_super_admins(self):
        self.client.force_authenticate(self.company_admin)

        response = self.client.patch(
            f'/api/v1/users/{self.cashier.id}/', {'role': 'super_admin'}, format='json'
        )

        self.assertEqual(response.status_code, 400, response.data)
        self.cashier.refresh_from_db()
        self.assertEqual(self.cashier.role, 'cashier')

    def test_role_change_invalidates_issued_tokens(self):
        """Новые права не должны действовать на уже выданном токене."""
        self.client.force_authenticate(self.company_admin)
        before = self.cashier.token_version

        response = self.client.patch(
            f'/api/v1/users/{self.cashier.id}/', {'role': 'manager'}, format='json'
        )

        self.assertEqual(response.status_code, 200, response.data)
        self.cashier.refresh_from_db()
        self.assertEqual(self.cashier.role, 'manager')
        self.assertEqual(self.cashier.token_version, before + 1)

    def test_cashier_cannot_create_company_and_leave_his_own(self):
        self.client.force_authenticate(self.cashier)

        response = self.client.post(
            '/api/v1/companies/', {'name': 'Левая компания', 'inn': '2222222222'}, format='json'
        )

        self.assertEqual(response.status_code, 403, response.data)
        self.cashier.refresh_from_db()
        self.assertEqual(self.cashier.company_id, self.company.id)

    def test_add_member_cannot_kidnap_user_of_another_company(self):
        other_company = Company.objects.create(name='Бета', inn='3333333333')
        victim = User.objects.create_user(
            email='victim-b@example.com', password='pass12345',
            first_name='Жертва', last_name='Бета', role='manager',
            company=other_company,
        )
        self.client.force_authenticate(self.company_admin)

        response = self.client.post(f'/api/v1/companies/{self.company.id}/add_member/', {
            'user_id': victim.id,
            'role': 'manager',
        }, format='json')

        self.assertEqual(response.status_code, 403, response.data)
        victim.refresh_from_db()
        self.assertEqual(victim.company_id, other_company.id)


class ReportPeriodValidationTests(APITestCase):
    """Мусор в периоде отчёта — это 400, а не 500 и не тихие нули."""

    def setUp(self):
        self.company = Company.objects.create(name='Альфа', inn='1111111111')
        self.manager = User.objects.create_user(
            email='manager-r@example.com', password='pass12345',
            first_name='Менеджер', last_name='Отчётов', role='manager',
            company=self.company,
        )
        self.client.force_authenticate(self.manager)

    def test_garbage_date_returns_400(self):
        for value in ('not-a-date', '2026-13-45', '31.12.2026'):
            with self.subTest(value=value):
                response = self.client.get(
                    f'/api/v1/reports/dashboard/?start_date={value}&end_date=2026-12-31'
                )

                self.assertEqual(response.status_code, 400)
                self.assertIn('start_date', error_fields(response))

    def test_inverted_period_returns_400(self):
        response = self.client.get(
            '/api/v1/reports/dashboard/?start_date=2026-12-31&end_date=2026-01-01'
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn('end_date', error_fields(response))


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

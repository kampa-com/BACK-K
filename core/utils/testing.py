"""Хелперы для тестов."""

from decimal import Decimal

from rest_framework.test import APITestCase


def assign_company(company, test_case):
    """Привязать всех пользователей теста к компании.

    После включения изоляции данных сотрудник видит только свою компанию, поэтому
    в тестах пользователей нужно в неё завести. Обновляем и объекты в памяти:
    force_authenticate() берёт именно их, а queryset.update() их не трогает.
    """
    from accounts.models import User

    User.objects.filter(company__isnull=True).exclude(role='super_admin').update(company=company)

    for value in list(vars(test_case).values()):
        if isinstance(value, User) and value.company_id is None and value.role != 'super_admin':
            value.company = company


class TenantApiTestCase(APITestCase):
    """Компания + по пользователю на каждую роль + склад/товар/контрагенты.

    Один общий набор данных вместо копии setUp в каждом новом тесте: почти любой
    сценарий здесь упирается в связку «роль → компания → документ», и собирать её
    заново в каждом классе — это те же двадцать строк с другими email-ами.
    """

    #: Роли, под которые создаётся пользователь. Расширяйте в наследнике.
    roles = (
        'company_admin', 'manager', 'cashier', 'agent',
        'warehouse_worker', 'accountant', 'driver', 'employee',
    )

    def setUp(self):
        super().setUp()
        from accounts.models import User
        from companies.models import Company
        from counterparties.models import Customer, Supplier
        from finance.models import Cashbox
        from products.models import Product
        from warehouses.models import Warehouse

        prefix = self.__class__.__name__.lower()

        self.company = Company.objects.create(
            name=f'{prefix} Co',
            legal_name=f'{prefix} LLC',
            inn='1234567890',
            address='Bishkek',
            phone='+996555000000',
            mbank_phone='0555112233',
        )
        # Владелец сервиса намеренно без компании: только так он видит всех
        # арендаторов (см. utils.tenancy.scope_queryset_to_company).
        self.super_admin = User.objects.create_user(
            email=f'{prefix}-super@example.com',
            password='testpass123',
            first_name='Super',
            last_name='Admin',
            role='super_admin',
            is_staff=True,
            is_superuser=True,
        )
        for role in self.roles:
            setattr(self, role, User.objects.create_user(
                email=f'{prefix}-{role}@example.com',
                password='testpass123',
                first_name=role.title(),
                last_name='User',
                role=role,
                company=self.company,
            ))
        self.company.created_by = self.company_admin
        self.company.save(update_fields=['created_by'])

        self.warehouse = Warehouse.objects.create(
            name='Main', company=self.company, created_by=self.manager,
        )
        self.product = Product.objects.create(
            name='Test Product',
            sku=f'{prefix}-SKU-1',
            barcode='4600000000017',
            unit='pcs',
            company=self.company,
            warehouse=self.warehouse,
            purchase_price=Decimal('10.00'),
            selling_price=Decimal('25.00'),
            min_stock=Decimal('5.00'),
            created_by=self.manager,
        )
        self.customer = Customer.objects.create(
            name='Test Customer',
            company=self.company,
            phone='+996555111111',
            created_by=self.manager,
        )
        self.supplier = Supplier.objects.create(
            name='Test Supplier',
            company=self.company,
            phone='+996555222222',
            created_by=self.manager,
        )
        self.cashbox = Cashbox.objects.create(
            name='Main cashbox', company=self.company, created_by=self.manager,
        )

    def auth(self, user):
        """Переаутентифицировать клиент под указанным пользователем."""
        self.client.force_authenticate(user)
        return user

    def other_tenant(self):
        """Вторая компания с менеджером — для проверок изоляции данных."""
        from accounts.models import User
        from companies.models import Company

        company = Company.objects.create(name='Other Co', inn='9999999999')
        manager = User.objects.create_user(
            email=f'other-{company.id}@example.com',
            password='testpass123',
            first_name='Other',
            last_name='Manager',
            role='manager',
            company=company,
        )
        return company, manager

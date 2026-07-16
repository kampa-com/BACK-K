from django.contrib.auth.models import AbstractBaseUser, BaseUserManager, PermissionsMixin
from django.db import models
from django.utils import timezone


class UserManager(BaseUserManager):
    """Custom user manager"""

    def create_user(self, email, password=None, **extra_fields):
        """Create and return a regular user"""
        if not email:
            raise ValueError('Email обязателен')

        email = self.normalize_email(email)
        user = self.model(email=email, **extra_fields)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_superuser(self, email, password=None, **extra_fields):
        """Create and return a superuser"""
        extra_fields.setdefault('is_staff', True)
        extra_fields.setdefault('is_superuser', True)
        extra_fields.setdefault('role', 'super_admin')

        if extra_fields.get('is_staff') is not True:
            raise ValueError('Superuser должен иметь is_staff=True')
        if extra_fields.get('is_superuser') is not True:
            raise ValueError('Superuser должен иметь is_superuser=True')

        return self.create_user(email, password, **extra_fields)


class User(AbstractBaseUser, PermissionsMixin):
    """Custom user model"""

    ROLE_CHOICES = [
        ('super_admin', 'Владелец (Super Admin)'),
        ('company_admin', 'Администратор компании'),
        ('manager', 'Менеджер'),
        ('accountant', 'Бухгалтер'),
        ('warehouse_worker', 'Работник склада'),
        ('driver', 'Водитель'),
        ('agent', 'Агент'),
        ('cashier', 'Кассир'),
        ('employee', 'Сотрудник'),
    ]

    PRICE_TYPE_CHOICES = [
        ('vip', 'VIP цена'),
        ('regional', 'Региональная цена'),
        ('standard', 'Стандартная цена'),
    ]

    email = models.EmailField('Email', unique=True)
    first_name = models.CharField('Имя', max_length=150)
    last_name = models.CharField('Фамилия', max_length=150)
    phone = models.CharField('Телефон', max_length=20, blank=True)
    role = models.CharField('Роль', max_length=20, choices=ROLE_CHOICES, default='employee')
    agent_price_type = models.CharField('Тип цены агента', max_length=20, choices=PRICE_TYPE_CHOICES, default='standard')
    token_version = models.PositiveIntegerField('Версия токена', default=0)

    is_active = models.BooleanField('Активен', default=True)
    is_staff = models.BooleanField('Персонал', default=False)

    date_joined = models.DateTimeField('Дата регистрации', default=timezone.now)
    last_login = models.DateTimeField('Последний вход', null=True, blank=True)

    # Компания сотрудника — источник правды для изоляции данных: один аккаунт
    # работает ровно в одной компании и видит только её товары, продажи и деньги.
    # Пусто только у super_admin (владелец сервиса): он не принадлежит арендатору.
    company = models.ForeignKey(
        'companies.Company',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='staff',
        verbose_name='Компания'
    )

    companies = models.ManyToManyField(
        'companies.Company',
        through='companies.CompanyMember',
        related_name='users',
        blank=True
    )

    objects = UserManager()

    USERNAME_FIELD = 'email'
    REQUIRED_FIELDS = ['first_name', 'last_name']

    class Meta:
        verbose_name = 'Пользователь'
        verbose_name_plural = 'Пользователи'
        ordering = ['-date_joined']

    def __str__(self):
        return f'{self.get_full_name()} ({self.email})'

    def get_full_name(self):
        """Return full name"""
        return f'{self.first_name} {self.last_name}'.strip()

    def get_short_name(self):
        """Return short name"""
        return self.first_name

    @property
    def is_super_admin(self):
        """Check if user is super admin"""
        return self.role == 'super_admin'

    @property
    def is_company_admin(self):
        """Check if user is company admin"""
        return self.role == 'company_admin'

    @property
    def is_warehouse_worker(self):
        """Check if user is warehouse worker"""
        return self.role == 'warehouse_worker'

    @property
    def is_driver(self):
        """Check if user is driver"""
        return self.role == 'driver'

    @property
    def is_agent(self):
        """Check if user is agent"""
        return self.role == 'agent'

    @property
    def is_cashier(self):
        """Check if user is cashier"""
        return self.role == 'cashier'

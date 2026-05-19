from django.db import models
from django.conf import settings


class CounterpartyBase(models.Model):
    """Shared fields for customers and suppliers."""
    name = models.CharField('Название', max_length=255)
    legal_name = models.CharField('Юридическое название', max_length=255, blank=True)
    inn = models.CharField('ИНН', max_length=50, blank=True)

    contact_person = models.CharField('Контактное лицо', max_length=255, blank=True)
    phone = models.CharField('Телефон', max_length=20, blank=True)
    email = models.EmailField('Email', blank=True)
    address = models.TextField('Адрес', blank=True)

    company = models.ForeignKey(
        'companies.Company',
        on_delete=models.CASCADE,
        verbose_name='Компания'
    )

    balance = models.DecimalField('Баланс', max_digits=12, decimal_places=2, default=0)
    note = models.TextField('Примечание', blank=True)
    is_active = models.BooleanField('Активен', default=True)
    created_at = models.DateTimeField('Дата создания', auto_now_add=True)
    updated_at = models.DateTimeField('Дата обновления', auto_now=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        verbose_name='Создатель'
    )

    class Meta:
        abstract = True
        ordering = ['name']

    def __str__(self):
        return self.name


class Customer(CounterpartyBase):
    """Customer model."""
    PRICE_TYPE_CHOICES = [
        ('vip', 'VIP цена'),
        ('regional', 'Региональная цена'),
        ('standard', 'Стандартная цена'),
    ]

    company = models.ForeignKey(
        'companies.Company',
        on_delete=models.CASCADE,
        related_name='customers',
        verbose_name='Компания'
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name='created_customers',
        verbose_name='Создатель'
    )

    agent = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='assigned_customers',
        verbose_name='Агент'
    )
    price_type = models.CharField('Тип цены', max_length=20, choices=PRICE_TYPE_CHOICES, default='standard')

    class Meta(CounterpartyBase.Meta):
        verbose_name = 'Клиент'
        verbose_name_plural = 'Клиенты'


class Supplier(CounterpartyBase):
    """Supplier model."""
    company = models.ForeignKey(
        'companies.Company',
        on_delete=models.CASCADE,
        related_name='suppliers',
        verbose_name='Компания'
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name='created_suppliers',
        verbose_name='Создатель'
    )

    class Meta(CounterpartyBase.Meta):
        verbose_name = 'Поставщик'
        verbose_name_plural = 'Поставщики'

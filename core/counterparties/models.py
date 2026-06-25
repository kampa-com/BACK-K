from decimal import Decimal

from django.conf import settings
from django.db import models
from django.db.models import Sum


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
        related_name='primary_assigned_customers',
        verbose_name='Агент'
    )
    agents = models.ManyToManyField(
        settings.AUTH_USER_MODEL,
        blank=True,
        related_name='assigned_customers',
        verbose_name='Агенты'
    )
    price_type = models.CharField('Тип цены', max_length=20, choices=PRICE_TYPE_CHOICES, default='standard')

    class Meta(CounterpartyBase.Meta):
        verbose_name = 'Клиент'
        verbose_name_plural = 'Клиенты'

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        if not self.pk:
            return
        if self.agent_id and not self.agents.filter(id=self.agent_id).exists():
            self.agents.add(self.agent_id)
        elif not self.agent_id:
            primary_agent = self.agents.order_by('id').first()
            if primary_agent:
                type(self).objects.filter(pk=self.pk).update(agent_id=primary_agent.id)
                self.agent_id = primary_agent.id

    def get_primary_agent(self):
        if self.agent_id:
            return self.agent
        return self.agents.order_by('id').first()

    def has_agent(self, user_or_id):
        agent_id = getattr(user_or_id, 'id', user_or_id)
        if not agent_id:
            return False
        return self.agents.filter(id=agent_id).exists() or self.agent_id == agent_id

    def recalculate_balance(self):
        totals = self.debt_entries.values('direction').annotate(total=Sum('amount'))
        amounts = {row['direction']: row['total'] for row in totals}
        self.balance = (amounts.get('increase') or Decimal('0.00')) - (amounts.get('decrease') or Decimal('0.00'))
        self.save(update_fields=['balance'])
        return self.balance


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

    def recalculate_balance(self):
        totals = self.debt_entries.values('direction').annotate(total=Sum('amount'))
        amounts = {row['direction']: row['total'] for row in totals}
        self.balance = (amounts.get('increase') or Decimal('0.00')) - (amounts.get('decrease') or Decimal('0.00'))
        self.save(update_fields=['balance'])
        return self.balance


class DebtEntry(models.Model):
    """Counterparty debt history entry."""

    SOURCE_TYPE_CHOICES = [
        ('sale', 'Продажа'),
        ('purchase', 'Закупка'),
        ('payment', 'Платеж'),
        ('supplier_return', 'Возврат поставщику'),
        ('manual', 'Ручная корректировка'),
    ]
    DIRECTION_CHOICES = [
        ('increase', 'Увеличение долга'),
        ('decrease', 'Погашение долга'),
    ]

    date = models.DateField('Дата')
    company = models.ForeignKey(
        'companies.Company',
        on_delete=models.CASCADE,
        related_name='debt_entries',
        verbose_name='Компания'
    )
    customer = models.ForeignKey(
        Customer,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='debt_entries',
        verbose_name='Клиент'
    )
    supplier = models.ForeignKey(
        Supplier,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='debt_entries',
        verbose_name='Поставщик'
    )
    source_type = models.CharField('Источник', max_length=20, choices=SOURCE_TYPE_CHOICES)
    source_id = models.PositiveIntegerField('ID источника', null=True, blank=True)
    direction = models.CharField('Направление', max_length=20, choices=DIRECTION_CHOICES)
    amount = models.DecimalField('Сумма', max_digits=12, decimal_places=2)
    note = models.TextField('Примечание', blank=True)
    created_at = models.DateTimeField('Дата создания', auto_now_add=True)
    updated_at = models.DateTimeField('Дата обновления', auto_now=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name='created_debt_entries',
        verbose_name='Создатель'
    )

    class Meta:
        verbose_name = 'История долга'
        verbose_name_plural = 'История долгов'
        ordering = ['-date', '-created_at']
        constraints = [
            models.CheckConstraint(
                check=(
                    (models.Q(customer__isnull=False) & models.Q(supplier__isnull=True)) |
                    (models.Q(customer__isnull=True) & models.Q(supplier__isnull=False))
                ),
                name='debt_entry_exactly_one_counterparty',
            ),
            models.CheckConstraint(
                check=models.Q(amount__gt=0),
                name='debt_entry_amount_positive',
            ),
        ]

    def __str__(self):
        counterparty = self.customer.name if self.customer_id else self.supplier.name
        return f'{counterparty}: {self.amount}'

    @classmethod
    def _recalculate_related_balances(cls, customer_ids=None, supplier_ids=None):
        customer_ids = [item for item in (customer_ids or []) if item]
        supplier_ids = [item for item in (supplier_ids or []) if item]
        for customer in Customer.objects.filter(id__in=customer_ids):
            customer.recalculate_balance()
        for supplier in Supplier.objects.filter(id__in=supplier_ids):
            supplier.recalculate_balance()

    @classmethod
    def _replace_source_entries(cls, lookup, defaults):
        existing = cls.objects.filter(**lookup)
        customer_ids = list(existing.exclude(customer_id=None).values_list('customer_id', flat=True))
        supplier_ids = list(existing.exclude(supplier_id=None).values_list('supplier_id', flat=True))

        amount = defaults.get('amount')
        if amount and amount > 0:
            entry = existing.order_by('id').first()
            if entry:
                for field, value in defaults.items():
                    setattr(entry, field, value)
                entry.save()
            else:
                entry = cls.objects.create(**lookup, **defaults)
            cls.objects.filter(**lookup).exclude(id=entry.id).delete()
            customer_ids.append(entry.customer_id)
            supplier_ids.append(entry.supplier_id)
        else:
            existing.delete()

        cls._recalculate_related_balances(customer_ids=customer_ids, supplier_ids=supplier_ids)

    @classmethod
    def sync_from_sale(cls, sale):
        lookup = {'source_type': 'sale', 'source_id': sale.id}
        if sale.status == 'cancelled' or not sale.customer_id or sale.total_amount <= 0:
            cls._replace_source_entries(lookup, {'amount': Decimal('0.00')})
            return
        cls._replace_source_entries(
            lookup,
            {
                'date': sale.date,
                'company': sale.company,
                'customer': sale.customer,
                'supplier': None,
                'direction': 'increase',
                'amount': sale.total_amount,
                'note': f'Продажа {sale.number}',
                'created_by': sale.created_by,
            }
        )

    @classmethod
    def sync_from_purchase(cls, purchase):
        lookup = {'source_type': 'purchase', 'source_id': purchase.id}
        if purchase.status == 'cancelled' or not purchase.supplier_id or purchase.total_amount <= 0:
            cls._replace_source_entries(lookup, {'amount': Decimal('0.00')})
            return
        cls._replace_source_entries(
            lookup,
            {
                'date': purchase.date,
                'company': purchase.company,
                'customer': None,
                'supplier': purchase.supplier,
                'direction': 'increase',
                'amount': purchase.total_amount,
                'note': f'Закупка {purchase.number}',
                'created_by': purchase.created_by,
            }
        )

    @classmethod
    def sync_from_supplier_return(cls, supplier_return):
        lookup = {'source_type': 'supplier_return', 'source_id': supplier_return.id}
        if (
            supplier_return.status != 'confirmed' or
            not supplier_return.supplier_id or
            supplier_return.total_amount <= 0
        ):
            cls._replace_source_entries(lookup, {'amount': Decimal('0.00')})
            return
        cls._replace_source_entries(
            lookup,
            {
                'date': supplier_return.date,
                'company': supplier_return.company,
                'customer': None,
                'supplier': supplier_return.supplier,
                'direction': 'decrease',
                'amount': supplier_return.total_amount,
                'note': f'Возврат поставщику {supplier_return.number}',
                'created_by': supplier_return.created_by,
            }
        )

    @classmethod
    def sync_from_payment(cls, payment):
        lookup = {'source_type': 'payment', 'source_id': payment.id}
        customer = payment.sale.customer if payment.sale_id and payment.sale and payment.sale.customer_id else None
        supplier = payment.purchase.supplier if payment.purchase_id and payment.purchase and payment.purchase.supplier_id else None
        if not customer and not supplier:
            cls._replace_source_entries(lookup, {'amount': Decimal('0.00')})
            return
        cls._replace_source_entries(
            lookup,
            {
                'date': payment.date,
                'company': payment.company,
                'customer': customer,
                'supplier': supplier,
                'direction': 'decrease',
                'amount': payment.amount,
                'note': payment.note or (
                    f'Оплата по продаже {payment.sale.number}' if payment.sale_id else f'Оплата по закупке {payment.purchase.number}'
                ),
                'created_by': payment.created_by,
            }
        )

    @classmethod
    def delete_for_source(cls, source_type, source_id):
        entries = cls.objects.filter(source_type=source_type, source_id=source_id)
        customer_ids = list(entries.exclude(customer_id=None).values_list('customer_id', flat=True))
        supplier_ids = list(entries.exclude(supplier_id=None).values_list('supplier_id', flat=True))
        entries.delete()
        cls._recalculate_related_balances(customer_ids=customer_ids, supplier_ids=supplier_ids)

    def save(self, *args, **kwargs):
        previous_customer_id = None
        previous_supplier_id = None
        if self.pk:
            previous = DebtEntry.objects.get(pk=self.pk)
            previous_customer_id = previous.customer_id
            previous_supplier_id = previous.supplier_id
        super().save(*args, **kwargs)
        self._recalculate_related_balances(
            customer_ids=[previous_customer_id, self.customer_id],
            supplier_ids=[previous_supplier_id, self.supplier_id],
        )

    def delete(self, *args, **kwargs):
        customer_id = self.customer_id
        supplier_id = self.supplier_id
        super().delete(*args, **kwargs)
        self._recalculate_related_balances(customer_ids=[customer_id], supplier_ids=[supplier_id])

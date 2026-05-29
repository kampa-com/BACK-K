from django.conf import settings
from django.db import models, transaction
from django.db.models import F, Sum
from django.utils import timezone


class Purchase(models.Model):
    """Purchase document"""
    STATUS_CHOICES = [
        ('draft', 'Черновик'),
        ('confirmed', 'Подтвержден'),
        ('assigned', 'Назначен водителю'),
        ('in_transit', 'В пути'),
        ('arrived', 'Прибыл на склад'),
        ('received', 'Принят на склад'),
        ('completed', 'Завершен'),
        ('cancelled', 'Отменен'),
    ]
    PAYMENT_TYPE_CHOICES = [
        ('cash', 'Наличные'),
        ('credit', 'Кредит'),
    ]

    number = models.CharField('Номер', max_length=50, unique=True)
    date = models.DateField('Дата')

    company = models.ForeignKey(
        'companies.Company',
        on_delete=models.CASCADE,
        related_name='purchases',
        verbose_name='Компания'
    )
    supplier = models.ForeignKey(
        'counterparties.Supplier',
        on_delete=models.PROTECT,
        related_name='purchases',
        verbose_name='Поставщик'
    )
    warehouse = models.ForeignKey(
        'warehouses.Warehouse',
        on_delete=models.PROTECT,
        related_name='purchases',
        verbose_name='Склад'
    )

    status = models.CharField('Статус', max_length=20, choices=STATUS_CHOICES, default='draft')
    on_credit = models.BooleanField('В долг', default=False)
    payment_type = models.CharField('Тип оплаты', max_length=10, choices=PAYMENT_TYPE_CHOICES, default='cash')
    assigned_driver = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='assigned_purchase_deliveries',
        verbose_name='Водитель'
    )
    assigned_at = models.DateTimeField('Дата назначения', null=True, blank=True)
    delivery_started_at = models.DateTimeField('Выехал в', null=True, blank=True)
    arrived_at = models.DateTimeField('Прибыл в', null=True, blank=True)
    received_at = models.DateTimeField('Принят в', null=True, blank=True)
    received_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='received_purchases',
        verbose_name='Принял сотрудник склада'
    )
    driver_note = models.TextField('Комментарий водителя', blank=True)
    warehouse_note = models.TextField('Комментарий склада', blank=True)

    total_amount = models.DecimalField('Сумма', max_digits=12, decimal_places=2, default=0)
    paid_amount = models.DecimalField('Оплачено', max_digits=12, decimal_places=2, default=0)
    note = models.TextField('Примечание', blank=True)

    created_at = models.DateTimeField('Дата создания', auto_now_add=True)
    updated_at = models.DateTimeField('Дата обновления', auto_now=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name='created_purchases',
        verbose_name='Создатель'
    )

    class Meta:
        verbose_name = 'Закупка'
        verbose_name_plural = 'Закупки'
        ordering = ['-date', '-created_at']

    def __str__(self):
        return f'Закупка №{self.number} от {self.date}'

    def save(self, *args, **kwargs):
        if not self.number:
            last_purchase = Purchase.objects.filter(company=self.company).order_by('-id').first()
            if last_purchase and last_purchase.number.startswith('P-'):
                last_number = int(last_purchase.number.split('-')[1])
                self.number = f'P-{last_number + 1:06d}'
            else:
                self.number = 'P-000001'
        super().save(*args, **kwargs)
        from counterparties.models import DebtEntry
        DebtEntry.sync_from_purchase(self)

    def calculate_total(self):
        total = self.items.aggregate(
            total=Sum(F('quantity') * F('price'))
        )['total'] or 0
        self.total_amount = total
        self.save(update_fields=['total_amount'])
        return total

    def recalculate_paid_amount(self):
        total_paid = self.payments.aggregate(total=Sum('amount'))['total'] or 0
        self.paid_amount = total_paid
        self.save(update_fields=['paid_amount'])
        return total_paid

    def receive_to_stock(self, user, note=''):
        if self.status == 'received':
            return

        from warehouses.models import Stock, StockMovement

        with transaction.atomic():
            for item in self.items.all():
                stock, created = Stock.objects.get_or_create(
                    product=item.product,
                    warehouse=self.warehouse
                )
                stock.quantity += item.quantity
                stock.save()

                StockMovement.objects.create(
                    product=item.product,
                    warehouse=self.warehouse,
                    movement_type='in',
                    quantity=item.quantity,
                    reference_type='purchase_receipt',
                    reference_id=self.id,
                    note=f'Приемка закупки {self.number}',
                    created_by=user
                )

            self.status = 'received'
            self.received_by = user
            self.received_at = timezone.now()
            if note:
                self.warehouse_note = note
            self.save(update_fields=['status', 'received_by', 'received_at', 'warehouse_note'])

    @property
    def balance(self):
        return self.total_amount - self.paid_amount

    def delete(self, *args, **kwargs):
        purchase_id = self.id
        super().delete(*args, **kwargs)
        from counterparties.models import DebtEntry
        DebtEntry.delete_for_source('purchase', purchase_id)


class PurchaseItem(models.Model):
    """Purchase item"""
    purchase = models.ForeignKey(
        Purchase,
        on_delete=models.CASCADE,
        related_name='items',
        verbose_name='Закупка'
    )
    product = models.ForeignKey(
        'products.Product',
        on_delete=models.PROTECT,
        related_name='purchase_items',
        verbose_name='Товар'
    )

    quantity = models.DecimalField('Количество', max_digits=12, decimal_places=2)
    price = models.DecimalField('Цена', max_digits=12, decimal_places=2)

    @property
    def total(self):
        return self.quantity * self.price

    class Meta:
        verbose_name = 'Позиция закупки'
        verbose_name_plural = 'Позиции закупки'

    def __str__(self):
        return f'{self.product.name} x {self.quantity}'

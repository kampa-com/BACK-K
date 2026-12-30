from decimal import ROUND_HALF_UP, Decimal

from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.conf import settings
from django.db.models import Sum, F
from django.utils import timezone


def next_document_number(queryset, prefix):
    """Следующий номер документа вида ``S-000042``.

    Берём последний номер, у которого хвост — число. Импортированные и введённые
    руками номера (``S-2026/01``) пропускаем: раньше на них падал int() и
    создание документа отдавало 500 вместо номера.
    """
    for number in queryset.order_by('-id').values_list('number', flat=True):
        if not number.startswith(f'{prefix}-'):
            continue
        tail = number.split('-', 1)[1]
        if tail.isdigit():
            return f'{prefix}-{int(tail) + 1:06d}'
    return f'{prefix}-000001'


class Sale(models.Model):
    """Sale document"""
    FINAL_STATUSES = {'completed', 'cancelled'}
    STOCK_RESERVED_STATUSES = set()
    STOCK_WRITTEN_OFF_STATUSES = {
        'shipped', 'delivered', 'payment_pending', 'payment_rejected', 'completed'
    }
    STATUS_CHOICES = [
        ('draft', 'Черновик'),
        ('confirmed', 'Подтвержден'),
        ('shipped', 'Отгружен'),
        ('delivered', 'Доставлен'),
        ('payment_pending', 'Ожидает подтверждения оплаты'),
        ('payment_rejected', 'Оплата отклонена'),
        ('completed', 'Завершен'),
        ('cancelled', 'Отменен'),
    ]
    PAYMENT_TYPE_CHOICES = [
        ('cash', 'Наличные'),
        ('card', 'Карта'),
        ('transfer', 'Перевод'),
        ('credit', 'Кредит'),
    ]
    # Способы, которыми платят за прилавком. Кредит сюда не входит: долг за
    # анонимным розничным покупателем не числится, его не с кого спросить.
    CASHIER_PAYMENT_TYPES = {'cash', 'card', 'transfer'}
    SALE_TYPE_CHOICES = [
        ('wholesale', 'Оптовая'),
        ('retail', 'Розничная'),
    ]


    PRICE_TYPE_CHOICES = [
        ('vip', 'VIP цена'),
        ('regional', 'Региональная цена'),
        ('standard', 'Стандартная цена'),
    ]

    DELIVERY_STATUS_CHOICES = [
        ('pending', 'Ожидает'),
        ('delivered', 'Доставлен'),
        ('not_delivered', 'Не доставлен'),
    ]
    DELIVERY_RESPONSIBLE_TYPE_CHOICES = [
        ('agent', 'Агент'),
        ('pickup', 'Самовывоз клиентом'),
    ]

    number = models.CharField('Номер', max_length=50)
    date = models.DateField('Дата')

    company = models.ForeignKey(
        'companies.Company',
        on_delete=models.CASCADE,
        related_name='sales',
        verbose_name='Компания'
    )
    customer = models.ForeignKey(
        'counterparties.Customer',
        on_delete=models.PROTECT,
        related_name='sales',
        verbose_name='Клиент',
        null=True,
        blank=True
    )
    warehouse = models.ForeignKey(
        'warehouses.Warehouse',
        on_delete=models.PROTECT,
        related_name='sales',
        verbose_name='Склад'
    )

    status = models.CharField('Статус', max_length=20, choices=STATUS_CHOICES, default='completed')
    sale_type = models.CharField('Тип продажи', max_length=20, choices=SALE_TYPE_CHOICES, default='wholesale')
    retail_customer_name = models.CharField('Имя розничного покупателя', max_length=255, blank=True)
    retail_customer_phone = models.CharField('Телефон розничного покупателя', max_length=50, blank=True)
    on_credit = models.BooleanField('В долг', default=False)
    payment_type = models.CharField('Тип оплаты', max_length=10, choices=PAYMENT_TYPE_CHOICES, default='cash')
    price_type = models.CharField('Тип цены', max_length=20, choices=PRICE_TYPE_CHOICES, default='standard')
    delivery_responsible_type = models.CharField('Ответственный за доставку', max_length=20, choices=DELIVERY_RESPONSIBLE_TYPE_CHOICES, default='agent')
    assigned_agent = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='assigned_sales',
        verbose_name='Агент'
    )
    assigned_driver = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='assigned_sale_deliveries',
        verbose_name='Водитель'
    )
    delivery_status = models.CharField('Статус доставки', max_length=20, choices=DELIVERY_STATUS_CHOICES, default='pending')
    delivered_at = models.DateTimeField('Дата доставки', null=True, blank=True)
    delivery_checked_at = models.DateTimeField('Дата проверки доставки', null=True, blank=True)
    delivery_confirmed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='delivery_confirmed_sales',
        verbose_name='Проверил доставку'
    )
    delivery_note = models.TextField('Комментарий агента', blank=True)
    unloaded_at = models.DateTimeField('Дата выгрузки', null=True, blank=True)
    unloaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='unloaded_sales',
        verbose_name='Выгрузил'
    )
    payment_marked_at = models.DateTimeField('Дата отметки оплаты', null=True, blank=True)
    payment_marked_amount = models.DecimalField('Сумма, указанная при отметке оплаты', max_digits=12, decimal_places=2, null=True, blank=True)
    payment_marked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='payment_marked_sales',
        verbose_name='Отметил оплату'
    )
    payment_reviewed_at = models.DateTimeField('Дата проверки оплаты', null=True, blank=True)
    payment_reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='payment_reviewed_sales',
        verbose_name='Проверил оплату'
    )
    payment_rejection_note = models.TextField('Причина отказа оплаты', blank=True)

    # Итог к оплате: сумма позиций минус скидка. От него считаются оплата, сдача, долг и выручка.
    total_amount = models.DecimalField('Сумма', max_digits=12, decimal_places=2, default=0)
    # Скидка на весь чек в деньгах (кассир вводит, например, 200 сом).
    discount_amount = models.DecimalField('Скидка', max_digits=12, decimal_places=2, default=0)
    paid_amount = models.DecimalField('Оплачено', max_digits=12, decimal_places=2, default=0)
    # Сколько наличных дал покупатель. Нужно, чтобы посчитать сдачу и чтобы в конце
    # смены было видно, сколько денег реально прошло через руки кассира.
    # Пусто при оплате картой и переводом — там сдачи не бывает.
    cash_received = models.DecimalField(
        'Получено наличными', max_digits=12, decimal_places=2, null=True, blank=True
    )

    note = models.TextField('Примечание', blank=True)

    created_at = models.DateTimeField('Дата создания', auto_now_add=True)
    updated_at = models.DateTimeField('Дата обновления', auto_now=True)
    submitted_to_admin_at = models.DateTimeField('Дата отправки админу', null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name='created_sales',
        verbose_name='Создатель'
    )
    # Кто пробил чек. Заполняется автоматически, когда продажу создаёт кассир,
    # и остаётся пустым у оптовых продаж агентов и менеджеров.
    # PROTECT: кассира с продажами нельзя удалить — иначе выручка потеряет автора.
    cashier = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='cashier_sales',
        verbose_name='Кассир'
    )

    class Meta:
        verbose_name = 'Продажа'
        verbose_name_plural = 'Продажи'
        ordering = ['-date', '-created_at']
        constraints = [
            # Нумерация ведётся внутри компании (см. save()), поэтому и
            # уникальность должна быть в её границах: с глобальной вторая
            # компания не могла завести свой первый документ — номер
            # S-000001 был уже занят соседом.
            models.UniqueConstraint(
                fields=['company', 'number'], name='unique_sale_number_per_company',
            ),
        ]

    def __str__(self):
        return f'Продажа №{self.number} от {self.date}'

    def save(self, *args, **kwargs):
        if not self.number:
            self.number = next_document_number(
                Sale.objects.filter(company=self.company), 'S',
            )
        if self.sale_type == 'retail':
            self.customer = None
            if self.delivery_responsible_type == 'agent':
                self.delivery_responsible_type = 'pickup'
            self.assigned_agent = None
            self.assigned_driver = None
        else:
            self.retail_customer_name = ''
            self.retail_customer_phone = ''
        if self.delivery_responsible_type == 'agent' and not self.assigned_agent_id and self.customer_id:
            primary_agent = self.customer.get_primary_agent()
            if primary_agent:
                self.assigned_agent = primary_agent
        if self.customer_id and not self.price_type:
            self.price_type = self.customer.price_type
        super().save(*args, **kwargs)
        from counterparties.models import DebtEntry
        DebtEntry.sync_from_sale(self)

    def items_sum(self):
        return self.items.aggregate(
            total=Sum(F('quantity') * F('price'))
        )['total'] or Decimal('0.00')

    def calculate_total(self):
        subtotal = self.items_sum()
        discount = min(self.discount_amount or Decimal('0.00'), subtotal)
        self.discount_amount = discount
        self.total_amount = subtotal - discount
        self.save(update_fields=['total_amount', 'discount_amount'])
        return self.total_amount

    @property
    def subtotal(self):
        """Сумма позиций до скидки."""
        return self.total_amount + (self.discount_amount or Decimal('0.00'))

    def discounted_price(self, price):
        """Цена позиции с учётом скидки на чек (пропорционально) — по ней делается возврат."""
        price = Decimal(price)
        if not self.discount_amount or not self.subtotal:
            return price
        ratio = self.total_amount / self.subtotal
        return (price * ratio).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)

    def recalculate_paid_amount(self):
        total_paid = self.payments.aggregate(total=Sum('amount'))['total'] or 0
        self.paid_amount = total_paid
        self.save(update_fields=['paid_amount'])
        return total_paid

    @property
    def balance(self):
        return self.total_amount - self.paid_amount

    @property
    def change_due(self):
        """Сдача покупателю: сколько дал минус сумма чека.

        Считается, а не хранится: это разница двух известных чисел, и отдельное
        поле могло бы разойтись с ними после правки чека.
        """
        if self.cash_received is None:
            return Decimal('0.00')
        return max(self.cash_received - self.total_amount, Decimal('0.00'))

    @property
    def expenses_total(self):
        return self.expenses.aggregate(total=Sum('amount'))['total'] or 0

    @property
    def net_amount(self):
        return self.total_amount - self.expenses_total

    def delete(self, *args, **kwargs):
        sale_id = self.id
        with transaction.atomic():
            if self.pk:
                self.refresh_from_db()
            if self.status != 'cancelled':
                self.cancel(self.unloaded_by or self.created_by)
            super().delete(*args, **kwargs)
        from counterparties.models import DebtEntry
        DebtEntry.delete_for_source('sale', sale_id)

    @property
    def is_staged(self):
        """Оптовая продажа идёт по шагам (см. SALES_STAGED_WHOLESALE), а не проводится сразу."""
        return settings.SALES_STAGED_WHOLESALE and self.sale_type != 'retail'

    @property
    def is_stock_written_off(self):
        return self.unloaded_at is not None

    @property
    def is_stock_reserved(self):
        return False

    @property
    def is_submitted_to_admin(self):
        return self.submitted_to_admin_at is not None

    def item_quantities_by_product(self):
        return {
            row['product']: row['quantity']
            for row in self.items.values('product').annotate(quantity=Sum('quantity'))
        }

    def change_status(self, target_status, user):
        if self.status == 'cancelled':
            raise ValidationError('Нельзя изменить статус отмененной продажи.')
        if self.is_staged and (self.status in self.FINAL_STATUSES or target_status in self.FINAL_STATUSES):
            # Завершает продажу проверка оплаты, отменяет — отдельное действие.
            raise ValidationError('Финальный статус нельзя задать или изменить вручную.')
        if target_status == 'cancelled':
            self.cancel(user)
            return
        if target_status == self.status:
            return
        valid_statuses = {value for value, _ in self.STATUS_CHOICES}
        if target_status not in valid_statuses:
            raise ValidationError('Неизвестный статус продажи.')

        from warehouses.models import Stock, StockMovement

        target_writes_off_stock = target_status in self.STOCK_WRITTEN_OFF_STATUSES
        with transaction.atomic():
            if self.is_stock_written_off and not target_writes_off_stock:
                for item in self.items.select_related('product'):
                    stock, _ = Stock.objects.select_for_update().get_or_create(
                        product=item.product,
                        warehouse=self.warehouse,
                    )
                    stock.quantity += item.quantity
                    stock.save(update_fields=['quantity', 'updated_at'])
                    StockMovement.objects.create(
                        product=item.product,
                        warehouse=self.warehouse,
                        movement_type='in',
                        quantity=item.quantity,
                        reference_type='sale_status_rollback',
                        reference_id=self.id,
                        note=f'Смена статуса продажи {self.number} на {target_status}',
                        created_by=user,
                    )
                self.unloaded_at = None
                self.unloaded_by = None

            elif not self.is_stock_written_off and target_writes_off_stock:
                from sales.stock import validate_stock_availability

                items = list(self.items.select_related('product'))
                validate_stock_availability(
                    self.warehouse,
                    [{'product': item.product, 'quantity': item.quantity} for item in items],
                )
                required_by_product = {}
                for item in items:
                    required_by_product[item.product_id] = (
                        required_by_product.get(item.product_id, 0) + item.quantity
                    )

                for product_id, required_quantity in required_by_product.items():
                    stock, _ = Stock.objects.select_for_update().get_or_create(
                        product_id=product_id,
                        warehouse=self.warehouse,
                    )
                    stock.quantity -= required_quantity
                    stock.save(update_fields=['quantity', 'updated_at'])
                    StockMovement.objects.create(
                        product_id=product_id,
                        warehouse=self.warehouse,
                        movement_type='out',
                        quantity=required_quantity,
                        reference_type='sale_status_change',
                        reference_id=self.id,
                        note=f'Смена статуса продажи {self.number} на {target_status}',
                        created_by=user,
                    )
                self.unloaded_at = timezone.now()
                self.unloaded_by = user
            self.status = target_status
            if target_status in {'draft', 'confirmed'}:
                self.delivery_status = 'pending'
                self.delivered_at = None
                self.delivery_checked_at = None
                self.delivery_confirmed_by = None
                self.payment_marked_at = None
                self.payment_marked_amount = None
                self.payment_marked_by = None
                self.payment_reviewed_at = None
                self.payment_reviewed_by = None
                self.payment_rejection_note = ''
            elif target_status == 'shipped':
                self.delivery_status = 'pending'
                self.delivered_at = None
            elif target_status in {'delivered', 'payment_pending', 'payment_rejected'}:
                self.delivery_status = 'delivered'
                self.delivered_at = self.delivered_at or timezone.now()

            self.save(update_fields=[
                'status', 'delivery_status', 'delivered_at',
                'delivery_checked_at', 'delivery_confirmed_by',
                'unloaded_at', 'unloaded_by',
                'payment_marked_at', 'payment_marked_amount', 'payment_marked_by',
                'payment_reviewed_at', 'payment_reviewed_by',
                'payment_rejection_note', 'updated_at',
            ])

    def complete_sale(self, user=None):
        """Провести продажу: списать товары со склада и перевести статус в completed."""
        from sales.stock import validate_stock_availability
        from warehouses.models import Stock, StockMovement

        if self.status == 'cancelled':
            raise ValidationError('Нельзя провести отмененную продажу.')

        if self.unloaded_at is not None and self.status == 'completed':
            return

        items = list(self.items.select_related('product'))
        if not items:
            raise ValidationError('Нельзя провести продажу без товаров.')

        # Наличными нельзя дать меньше суммы чека — иначе касса ушла бы в минус,
        # а сдача получилась бы отрицательной.
        if self.cash_received is not None and self.cash_received < self.total_amount:
            raise ValidationError(
                {'cash_received': 'Полученная сумма меньше суммы чека.'}
            )

        validate_stock_availability(
            self.warehouse,
            [{'product': item.product, 'quantity': item.quantity} for item in items],
        )

        required_by_product = {}
        for item in items:
            required_by_product[item.product_id] = (
                required_by_product.get(item.product_id, 0) + item.quantity
            )

        with transaction.atomic():
            for product_id, required_quantity in required_by_product.items():
                stock, _ = Stock.objects.select_for_update().get_or_create(
                    product_id=product_id,
                    warehouse=self.warehouse,
                )
                if stock.quantity < required_quantity:
                    raise ValidationError('Недостаточно товара на складе.')
                stock.quantity -= required_quantity
                stock.save(update_fields=['quantity', 'updated_at'])
                StockMovement.objects.create(
                    product_id=product_id,
                    warehouse=self.warehouse,
                    movement_type='out',
                    quantity=required_quantity,
                    reference_type='sale',
                    reference_id=self.id,
                    note=f'Продажа {self.number}',
                    created_by=user or self.created_by,
                )

            self.status = 'completed'
            if not self.on_credit:
                self.paid_amount = self.total_amount
            self.delivery_status = 'delivered'
            now = timezone.now()
            self.delivered_at = self.delivered_at or now
            self.unloaded_at = self.unloaded_at or now
            self.unloaded_by = user or self.created_by
            self.save(update_fields=[
                'status', 'paid_amount', 'delivery_status', 'delivered_at',
                'unloaded_at', 'unloaded_by', 'updated_at',
            ])

    def settle_cash_sale(self, user):
        """Обратная совместимость для проведения розничного чека."""
        self.complete_sale(user)

    def cancel(self, user):
        if self.status == 'cancelled':
            raise ValidationError('Продажа уже отменена.')

        from warehouses.models import Stock, StockMovement

        stock_written_off = self.unloaded_at is not None or self.status in {
            'shipped', 'delivered', 'payment_pending', 'payment_rejected', 'completed'
        }

        with transaction.atomic():
            if stock_written_off:
                for item in self.items.select_related('product'):
                    stock, _ = Stock.objects.get_or_create(
                        product=item.product,
                        warehouse=self.warehouse,
                    )
                    stock.quantity += item.quantity
                    stock.save(update_fields=['quantity', 'updated_at'])

                    StockMovement.objects.create(
                        product=item.product,
                        warehouse=self.warehouse,
                        movement_type='in',
                        quantity=item.quantity,
                        reference_type='sale_cancel',
                        reference_id=self.id,
                        note=f'Отмена продажи {self.number}',
                        created_by=user,
                    )

            for payment in list(self.payments.all()):
                payment.delete()

            for expense in list(self.expenses.all()):
                expense.delete()

            self.status = 'cancelled'
            self.paid_amount = 0
            self.delivery_status = 'pending'
            self.unloaded_at = None
            self.unloaded_by = None
            self.delivered_at = None
            self.delivery_checked_at = None
            self.delivery_confirmed_by = None
            self.payment_marked_at = None
            self.payment_marked_amount = None
            self.payment_marked_by = None
            self.payment_reviewed_at = None
            self.payment_reviewed_by = None
            self.payment_rejection_note = ''
            self.save(update_fields=[
                'status',
                'paid_amount',
                'delivery_status',
                'unloaded_at',
                'unloaded_by',
                'delivered_at',
                'delivery_checked_at',
                'delivery_confirmed_by',
                'payment_marked_at',
                'payment_marked_amount',
                'payment_marked_by',
                'payment_reviewed_at',
                'payment_reviewed_by',
                'payment_rejection_note',
                'updated_at',
            ])


class SaleItem(models.Model):
    """Sale item"""
    sale = models.ForeignKey(
        Sale,
        on_delete=models.CASCADE,
        related_name='items',
        verbose_name='Продажа'
    )
    product = models.ForeignKey(
        'products.Product',
        on_delete=models.PROTECT,
        related_name='sale_items',
        verbose_name='Товар'
    )

    quantity = models.DecimalField('Количество', max_digits=12, decimal_places=2)
    price = models.DecimalField('Цена', max_digits=12, decimal_places=2)

    @property
    def total(self):
        return self.quantity * self.price

    class Meta:
        verbose_name = 'Позиция продажи'
        verbose_name_plural = 'Позиции продажи'

    def __str__(self):
        return f'{self.product.name} x {self.quantity}'


class SaleItemPackage(models.Model):
    """Selected package metadata for a sale item."""

    sale_item = models.OneToOneField(
        SaleItem,
        on_delete=models.CASCADE,
        related_name='package_selection',
        verbose_name='Позиция продажи'
    )
    package = models.ForeignKey(
        'products.ProductPackage',
        on_delete=models.PROTECT,
        related_name='sale_item_selections',
        verbose_name='Упаковка'
    )
    package_quantity = models.DecimalField('Количество упаковок', max_digits=12, decimal_places=2)

    class Meta:
        verbose_name = 'Упаковка позиции продажи'
        verbose_name_plural = 'Упаковки позиций продажи'

    def __str__(self):
        return f'{self.sale_item.product.name} - {self.package.name} x {self.package_quantity}'


class SaleExpense(models.Model):
    """Additional expense linked to a sale."""
    CATEGORY_CHOICES = [
        ('delivery', 'Доставка'),
        ('packaging', 'Упаковка'),
        ('commission', 'Комиссия'),
        ('salary', 'Зарплата'),
        ('other', 'Другое'),
    ]
    METHOD_CHOICES = [
        ('cash', 'Наличные'),
        ('bank_transfer', 'Банковский перевод'),
        ('card', 'Карта'),
        ('other', 'Другое'),
    ]

    sale = models.ForeignKey(
        Sale,
        on_delete=models.CASCADE,
        related_name='expenses',
        verbose_name='Продажа'
    )
    cashbox = models.ForeignKey(
        'finance.Cashbox',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='sale_expenses',
        verbose_name='Касса'
    )
    company = models.ForeignKey(
        'companies.Company',
        on_delete=models.CASCADE,
        related_name='sale_expenses',
        verbose_name='Компания'
    )
    date = models.DateField('Дата')
    category = models.CharField('Категория', max_length=20, choices=CATEGORY_CHOICES, default='other')
    method = models.CharField('Способ оплаты', max_length=20, choices=METHOD_CHOICES, default='cash')
    amount = models.DecimalField('Сумма', max_digits=12, decimal_places=2)
    note = models.TextField('Примечание', blank=True)
    created_at = models.DateTimeField('Дата создания', auto_now_add=True)
    updated_at = models.DateTimeField('Дата обновления', auto_now=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name='created_sale_expenses',
        verbose_name='Создатель'
    )

    class Meta:
        verbose_name = 'Расход по продаже'
        verbose_name_plural = 'Расходы по продажам'
        ordering = ['-date', '-created_at']

    def __str__(self):
        return f'{self.sale.number} - {self.amount}'

    def clean(self):
        if self.amount <= 0:
            raise ValidationError({'amount': 'Сумма расхода должна быть больше нуля.'})
        if not self.cashbox:
            raise ValidationError({'cashbox': 'Для расхода нужно выбрать кассу.'})

    def save(self, *args, **kwargs):
        self.full_clean()
        if not self.company_id and self.sale_id:
            self.company = self.sale.company

        old_cashbox = None
        if self.pk:
            previous = SaleExpense.objects.select_related('cashbox').get(pk=self.pk)
            old_cashbox = previous.cashbox

        with transaction.atomic():
            super().save(*args, **kwargs)

            from finance.models import FinanceTransaction

            FinanceTransaction.sync_from_sale_expense(self)
            self.cashbox.recalculate_balance()
            if old_cashbox and old_cashbox != self.cashbox:
                old_cashbox.recalculate_balance()

    def delete(self, *args, **kwargs):
        cashbox = self.cashbox
        with transaction.atomic():
            from finance.models import FinanceTransaction

            FinanceTransaction.objects.filter(source_type='sale_expense', source_id=self.id).delete()
            super().delete(*args, **kwargs)
            cashbox.recalculate_balance()


class SaleReturn(models.Model):
    """Customer return document."""
    STATUS_CHOICES = [
        ('draft', 'Черновик'),
        ('confirmed', 'Подтвержден'),
        ('cancelled', 'Отменен'),
    ]
    RESOLUTION_CHOICES = [
        ('return_to_customer', 'Вернуть клиенту'),
        ('restock', 'Добавить на склад'),
        ('return_to_supplier', 'Вернуть поставщику'),
    ]

    number = models.CharField('Номер', max_length=50)
    date = models.DateField('Дата')
    sale = models.ForeignKey(
        Sale,
        on_delete=models.PROTECT,
        related_name='returns',
        verbose_name='Продажа'
    )
    company = models.ForeignKey(
        'companies.Company',
        on_delete=models.CASCADE,
        related_name='sale_returns',
        verbose_name='Компания'
    )
    customer = models.ForeignKey(
        'counterparties.Customer',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='sale_returns',
        verbose_name='Клиент'
    )
    warehouse = models.ForeignKey(
        'warehouses.Warehouse',
        on_delete=models.PROTECT,
        related_name='sale_returns',
        verbose_name='Склад'
    )
    supplier = models.ForeignKey(
        'counterparties.Supplier',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='customer_returns',
        verbose_name='Поставщик'
    )
    status = models.CharField('Статус', max_length=20, choices=STATUS_CHOICES, default='draft')
    resolution = models.CharField('Решение по возврату', max_length=30, choices=RESOLUTION_CHOICES)
    total_amount = models.DecimalField('Сумма', max_digits=12, decimal_places=2, default=0)
    note = models.TextField('Примечание', blank=True)
    confirmed_at = models.DateTimeField('Дата подтверждения', null=True, blank=True)
    created_at = models.DateTimeField('Дата создания', auto_now_add=True)
    updated_at = models.DateTimeField('Дата обновления', auto_now=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name='created_sale_returns',
        verbose_name='Создатель'
    )
    confirmed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='confirmed_sale_returns',
        verbose_name='Подтвердил'
    )

    class Meta:
        verbose_name = 'Возврат от клиента'
        verbose_name_plural = 'Возвраты от клиентов'
        ordering = ['-date', '-created_at']
        constraints = [
            # Нумерация ведётся внутри компании (см. save()), поэтому и
            # уникальность должна быть в её границах: с глобальной вторая
            # компания не могла завести свой первый документ — номер
            # SR-000001 был уже занят соседом.
            models.UniqueConstraint(
                fields=['company', 'number'], name='unique_salereturn_number_per_company',
            ),
        ]

    def __str__(self):
        return f'Возврат №{self.number} от {self.date}'

    def save(self, *args, **kwargs):
        if not self.number:
            self.number = next_document_number(
                SaleReturn.objects.filter(company=self.company), 'SR',
            )
        super().save(*args, **kwargs)

    def calculate_total(self):
        total = self.items.aggregate(
            total=Sum(F('quantity') * F('price'))
        )['total'] or 0
        self.total_amount = total
        self.save(update_fields=['total_amount'])
        return total

    def clean(self):
        if self.resolution == 'return_to_supplier' and not self.supplier:
            raise ValidationError({'supplier': 'Выберите поставщика для возврата поставщику.'})

    def validate_return_quantities(self):
        if not self.items.exists():
            raise ValidationError('Добавьте хотя бы один товар в возврат.')

        sale_quantities = {
            row['product']: row['quantity']
            for row in self.sale.items.values('product').annotate(quantity=Sum('quantity'))
        }
        returned_quantities = {
            row['product']: row['quantity']
            for row in SaleReturnItem.objects.filter(
                sale_return__sale=self.sale,
                sale_return__status='confirmed'
            ).exclude(sale_return=self).values('product').annotate(quantity=Sum('quantity'))
        }
        requested_quantities = {
            row['product']: row['quantity']
            for row in self.items.values('product').annotate(quantity=Sum('quantity'))
        }

        for product_id, requested_quantity in requested_quantities.items():
            sold_quantity = sale_quantities.get(product_id)
            if sold_quantity is None:
                raise ValidationError('В возврате есть товар, которого нет в продаже.')

            available_quantity = sold_quantity - returned_quantities.get(product_id, 0)
            if requested_quantity > available_quantity:
                raise ValidationError(f'Количество возврата больше доступного. Доступно: {available_quantity}.')

    def confirm(self, user):
        if self.status != 'draft':
            raise ValidationError('Подтвердить можно только черновик возврата.')

        self.full_clean()
        self.validate_return_quantities()

        from warehouses.models import Stock, StockMovement

        with transaction.atomic():
            if self.resolution == 'restock':
                for item in self.items.select_related('product'):
                    stock, _ = Stock.objects.get_or_create(
                        product=item.product,
                        warehouse=self.warehouse
                    )
                    stock.quantity += item.quantity
                    stock.save(update_fields=['quantity', 'updated_at'])

                    StockMovement.objects.create(
                        product=item.product,
                        warehouse=self.warehouse,
                        movement_type='in',
                        quantity=item.quantity,
                        reference_type='sale_return',
                        reference_id=self.id,
                        note=f'Возврат от клиента {self.number}',
                        created_by=user
                    )

            self.status = 'confirmed'
            self.confirmed_by = user
            self.confirmed_at = timezone.now()
            self.save(update_fields=['status', 'confirmed_by', 'confirmed_at'])


class SaleReturnItem(models.Model):
    """Customer return line."""
    sale_return = models.ForeignKey(
        SaleReturn,
        on_delete=models.CASCADE,
        related_name='items',
        verbose_name='Возврат'
    )
    product = models.ForeignKey(
        'products.Product',
        on_delete=models.PROTECT,
        related_name='sale_return_items',
        verbose_name='Товар'
    )
    quantity = models.DecimalField('Количество', max_digits=12, decimal_places=2)
    price = models.DecimalField('Цена', max_digits=12, decimal_places=2)
    reason = models.CharField('Причина', max_length=255, blank=True)

    @property
    def total(self):
        return self.quantity * self.price

    class Meta:
        verbose_name = 'Позиция возврата от клиента'
        verbose_name_plural = 'Позиции возвратов от клиентов'

    def __str__(self):
        return f'{self.product.name} x {self.quantity}'

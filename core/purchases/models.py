from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.db.models import F, Sum
from django.utils import timezone


class Purchase(models.Model):
    """Purchase document"""
    FINAL_STATUSES = {'completed', 'cancelled'}
    AUTO_SUPPLIER_RETURN_PREFIX = '[auto_purchase_return]'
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
    READY_FOR_RECEIVING_STATUSES = ('confirmed', 'assigned', 'in_transit', 'arrived')

    number = models.CharField('Номер', max_length=50)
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
        constraints = [
            # Нумерация ведётся внутри компании (см. save()), поэтому и
            # уникальность должна быть в её границах: с глобальной вторая
            # компания не могла завести свой первый документ — номер
            # P-000001 был уже занят соседом.
            models.UniqueConstraint(
                fields=['company', 'number'], name='unique_purchase_number_per_company',
            ),
        ]

    def __str__(self):
        return f'Закупка №{self.number} от {self.date}'

    def save(self, *args, **kwargs):
        if not self.number:
            last_purchase = Purchase.objects.filter(company=self.company).order_by('-id').first()
            if last_purchase and last_purchase.number.startswith('P-'):
                try:
                    last_number = int(last_purchase.number.split('-')[1])
                    self.number = f'P-{last_number + 1:06d}'
                except (IndexError, ValueError):
                    self.number = 'P-000001'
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

    def receive_to_stock(self, user, note='', accepted_quantities=None):
        if self.status == 'received':
            return

        from warehouses.models import Stock, StockMovement

        accepted_quantities = accepted_quantities or {}
        return_items = []

        with transaction.atomic():
            received_total = Decimal('0')
            for item in self.items.all():
                accepted_quantity = accepted_quantities.get(item.id, item.quantity)
                returned_quantity = item.quantity - accepted_quantity

                item.accepted_quantity = accepted_quantity
                item.returned_quantity = returned_quantity
                item.save(update_fields=['accepted_quantity', 'returned_quantity'])
                if returned_quantity > 0:
                    return_items.append((item, returned_quantity))

                received_total += accepted_quantity * item.price
                if accepted_quantity <= 0:
                    continue

                stock, created = Stock.objects.get_or_create(
                    product=item.product,
                    warehouse=self.warehouse
                )
                stock.quantity += accepted_quantity
                stock.save()

                StockMovement.objects.create(
                    product=item.product,
                    warehouse=self.warehouse,
                    movement_type='in',
                    quantity=accepted_quantity,
                    reference_type='purchase_receipt',
                    reference_id=self.id,
                    note=f'Приемка закупки {self.number}',
                    created_by=user
                )

            self.total_amount = received_total
            self.status = 'received'
            self.received_by = user
            self.received_at = timezone.now()
            if not self.arrived_at:
                self.arrived_at = self.received_at
            if note:
                self.warehouse_note = note
            self.save(update_fields=['total_amount', 'status', 'received_by', 'received_at', 'arrived_at', 'warehouse_note'])

            if return_items:
                supplier_return = SupplierReturn.objects.create(
                    date=self.date,
                    company=self.company,
                    supplier=self.supplier,
                    warehouse=self.warehouse,
                    note=self.build_auto_supplier_return_note(note),
                    created_by=user,
                )
                for purchase_item, returned_quantity in return_items:
                    SupplierReturnItem.objects.create(
                        supplier_return=supplier_return,
                        product=purchase_item.product,
                        quantity=returned_quantity,
                        price=purchase_item.price,
                        reason=f'Возврат по приемке закупки {self.number}',
                    )
                supplier_return.calculate_total()
    @property
    def balance(self):
        return self.total_amount - self.paid_amount

    def build_auto_supplier_return_note(self, note=''):
        base_note = (note or '').strip()
        marker = f'{self.AUTO_SUPPLIER_RETURN_PREFIX} purchase_id={self.id}'
        return f'{marker}\n{base_note}'.strip()

    def change_status(self, target_status, user):
        valid_statuses = {value for value, _ in self.STATUS_CHOICES}
        if self.status in self.FINAL_STATUSES:
            raise ValidationError('Нельзя изменить финальный статус закупки.')
        if target_status not in valid_statuses:
            raise ValidationError('Неизвестный статус закупки.')
        if target_status in self.FINAL_STATUSES:
            raise ValidationError('Финальный статус устанавливается только штатным действием.')
        if target_status == self.status:
            return

        if self.status == 'received' and target_status != 'received':
            self.rollback_received_state(user, target_status=target_status)
        elif self.status != 'received' and target_status == 'received':
            self.receive_to_stock(user)
        else:
            self.status = target_status
            self.save(update_fields=['status'])

        fields = []
        if target_status == 'draft':
            self.assigned_driver = None
            self.assigned_at = None
            self.delivery_started_at = None
            self.arrived_at = None
            self.driver_note = ''
            self.warehouse_note = ''
            fields = [
                'assigned_driver', 'assigned_at', 'delivery_started_at',
                'arrived_at', 'driver_note', 'warehouse_note',
            ]
        elif target_status == 'confirmed':
            self.delivery_started_at = None
            self.arrived_at = None
            fields = ['delivery_started_at', 'arrived_at']
        elif target_status == 'assigned':
            self.assigned_at = self.assigned_at or timezone.now()
            fields = ['assigned_at']
        elif target_status == 'in_transit':
            self.delivery_started_at = self.delivery_started_at or timezone.now()
            fields = ['delivery_started_at']
        elif target_status == 'arrived':
            self.arrived_at = self.arrived_at or timezone.now()
            fields = ['arrived_at']
        if fields:
            self.save(update_fields=fields)

    def rollback_received_state(self, user, target_status='arrived'):
        if self.status != 'received':
            return

        from warehouses.models import Stock, StockMovement

        with transaction.atomic():
            items = list(self.items.select_related('product').all())
            for item in items:
                rollback_quantity = item.accepted_quantity or Decimal('0.00')
                if rollback_quantity <= 0:
                    continue

                stock = Stock.objects.select_for_update().filter(
                    product=item.product,
                    warehouse=self.warehouse,
                ).first()
                available_quantity = stock.available if stock else Decimal('0.00')
                if not stock or available_quantity < rollback_quantity:
                    raise ValidationError(
                        f'Нельзя изменить или удалить закупку {self.number}: '
                        f'на складе недостаточно свободного остатка для отката товара "{item.product.name}". '
                        f'Доступно: {available_quantity}, требуется: {rollback_quantity}.'
                    )

            for item in items:
                rollback_quantity = item.accepted_quantity or Decimal('0.00')
                if rollback_quantity > 0:
                    stock = Stock.objects.select_for_update().get(
                        product=item.product,
                        warehouse=self.warehouse,
                    )
                    stock.quantity -= rollback_quantity
                    stock.save(update_fields=['quantity', 'updated_at'])

                    StockMovement.objects.create(
                        product=item.product,
                        warehouse=self.warehouse,
                        movement_type='out',
                        quantity=rollback_quantity,
                        reference_type='purchase_receipt_reversal',
                        reference_id=self.id,
                        note=f'Откат приемки закупки {self.number}',
                        created_by=user,
                    )

                item.accepted_quantity = Decimal('0.00')
                item.returned_quantity = Decimal('0.00')
                item.save(update_fields=['accepted_quantity', 'returned_quantity'])

            self._delete_auto_supplier_returns()

            self.status = target_status
            self.received_by = None
            self.received_at = None
            self.save(update_fields=['status', 'received_by', 'received_at'])

    def _delete_auto_supplier_returns(self):
        marker = f'{self.AUTO_SUPPLIER_RETURN_PREFIX} purchase_id={self.id}'
        SupplierReturn.objects.filter(
            company=self.company,
            supplier=self.supplier,
            warehouse=self.warehouse,
            status='draft',
            note__startswith=marker,
        ).delete()

    def delete(self, *args, **kwargs):
        purchase_id = self.id
        with transaction.atomic():
            if self.pk:
                self.refresh_from_db()
            if self.status == 'received':
                self.rollback_received_state(self.received_by or self.created_by, target_status='draft')
            for payment in list(self.payments.all()):
                payment.delete()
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
    accepted_quantity = models.DecimalField('Принято', max_digits=12, decimal_places=2, default=0)
    returned_quantity = models.DecimalField('Возврат', max_digits=12, decimal_places=2, default=0)

    @property
    def total(self):
        return self.quantity * self.price

    class Meta:
        verbose_name = 'Позиция закупки'
        verbose_name_plural = 'Позиции закупки'

    def __str__(self):
        return f'{self.product.name} x {self.quantity}'


class PurchaseItemPackage(models.Model):
    """Selected package metadata for a purchase item."""

    purchase_item = models.OneToOneField(
        PurchaseItem,
        on_delete=models.CASCADE,
        related_name='package_selection',
        verbose_name='Позиция закупки'
    )
    package = models.ForeignKey(
        'products.ProductPackage',
        on_delete=models.PROTECT,
        related_name='purchase_item_selections',
        verbose_name='Упаковка'
    )
    package_quantity = models.DecimalField('Количество упаковок', max_digits=12, decimal_places=2)

    class Meta:
        verbose_name = 'Упаковка позиции закупки'
        verbose_name_plural = 'Упаковки позиций закупки'

    def __str__(self):
        return f'{self.purchase_item.product.name} - {self.package.name} x {self.package_quantity}'


class SupplierReturn(models.Model):
    """Return existing warehouse stock back to supplier."""

    STATUS_CHOICES = [
        ('draft', 'Черновик'),
        ('confirmed', 'Подтвержден'),
        ('cancelled', 'Отменен'),
    ]

    number = models.CharField('Номер', max_length=50)
    date = models.DateField('Дата')
    company = models.ForeignKey(
        'companies.Company',
        on_delete=models.CASCADE,
        related_name='supplier_returns',
        verbose_name='Компания'
    )
    supplier = models.ForeignKey(
        'counterparties.Supplier',
        on_delete=models.PROTECT,
        related_name='supplier_returns',
        verbose_name='Поставщик'
    )
    warehouse = models.ForeignKey(
        'warehouses.Warehouse',
        on_delete=models.PROTECT,
        related_name='supplier_returns',
        verbose_name='Склад'
    )
    status = models.CharField('Статус', max_length=20, choices=STATUS_CHOICES, default='draft')
    total_amount = models.DecimalField('Сумма', max_digits=12, decimal_places=2, default=0)
    note = models.TextField('Примечание', blank=True)
    confirmed_at = models.DateTimeField('Дата подтверждения', null=True, blank=True)
    confirmed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='confirmed_supplier_returns',
        verbose_name='Подтвердил'
    )
    created_at = models.DateTimeField('Дата создания', auto_now_add=True)
    updated_at = models.DateTimeField('Дата обновления', auto_now=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name='created_supplier_returns',
        verbose_name='Создатель'
    )

    class Meta:
        verbose_name = 'Возврат поставщику'
        verbose_name_plural = 'Возвраты поставщику'
        ordering = ['-date', '-created_at']
        constraints = [
            # Нумерация ведётся внутри компании (см. save()), поэтому и
            # уникальность должна быть в её границах: с глобальной вторая
            # компания не могла завести свой первый документ — номер
            # RTS-000001 был уже занят соседом.
            models.UniqueConstraint(
                fields=['company', 'number'], name='unique_supplierreturn_number_per_company',
            ),
        ]

    def __str__(self):
        return f'Возврат поставщику №{self.number} от {self.date}'

    def save(self, *args, **kwargs):
        if not self.number:
            last_return = SupplierReturn.objects.filter(company=self.company).order_by('-id').first()
            if last_return and last_return.number.startswith('RTS-'):
                last_number = int(last_return.number.split('-')[1])
                self.number = f'RTS-{last_number + 1:06d}'
            else:
                self.number = 'RTS-000001'
        super().save(*args, **kwargs)
        from counterparties.models import DebtEntry
        DebtEntry.sync_from_supplier_return(self)

    def calculate_total(self):
        total = self.items.aggregate(
            total=Sum(F('quantity') * F('price'))
        )['total'] or 0
        self.total_amount = total
        self.save(update_fields=['total_amount'])
        return total

    def validate_stock(self):
        from warehouses.models import Stock

        if not self.items.exists():
            raise ValidationError('Добавьте хотя бы один товар в возврат поставщику.')

        stock_by_product = {
            stock.product_id: stock
            for stock in Stock.objects.filter(
                warehouse=self.warehouse,
                product_id__in=self.items.values_list('product_id', flat=True),
            )
        }

        for row in self.items.values('product_id').annotate(quantity=Sum('quantity')):
            stock = stock_by_product.get(row['product_id'])
            available_quantity = stock.available if stock else Decimal('0.00')
            if row['quantity'] > available_quantity:
                product_name = stock.product.name if stock else self.items.filter(product_id=row['product_id']).select_related('product').first().product.name
                raise ValidationError(
                    f'Недостаточно остатка для возврата товара "{product_name}". '
                    f'Доступно: {available_quantity}, требуется: {row["quantity"]}.'
                )

    def confirm(self, user):
        if self.status != 'draft':
            raise ValidationError('Подтвердить можно только черновик возврата поставщику.')

        from warehouses.models import Stock, StockMovement

        self.validate_stock()

        with transaction.atomic():
            for item in self.items.select_related('product'):
                stock = Stock.objects.select_for_update().get(
                    product=item.product,
                    warehouse=self.warehouse,
                )
                if stock.available < item.quantity:
                    raise ValidationError(
                        f'Недостаточно остатка для возврата товара "{item.product.name}". '
                        f'Доступно: {stock.available}, требуется: {item.quantity}.'
                    )

                stock.quantity -= item.quantity
                stock.save(update_fields=['quantity', 'updated_at'])

                StockMovement.objects.create(
                    product=item.product,
                    warehouse=self.warehouse,
                    movement_type='out',
                    quantity=item.quantity,
                    reference_type='supplier_return',
                    reference_id=self.id,
                    note=f'Возврат поставщику {self.number}',
                    created_by=user,
                )

            self.status = 'confirmed'
            self.confirmed_by = user
            self.confirmed_at = timezone.now()
            self.save(update_fields=['status', 'confirmed_by', 'confirmed_at'])

    def delete(self, *args, **kwargs):
        supplier_return_id = self.id
        super().delete(*args, **kwargs)
        from counterparties.models import DebtEntry
        DebtEntry.delete_for_source('supplier_return', supplier_return_id)


class SupplierReturnItem(models.Model):
    """Supplier return line."""

    supplier_return = models.ForeignKey(
        SupplierReturn,
        on_delete=models.CASCADE,
        related_name='items',
        verbose_name='Возврат поставщику'
    )
    product = models.ForeignKey(
        'products.Product',
        on_delete=models.PROTECT,
        related_name='supplier_return_items',
        verbose_name='Товар'
    )
    quantity = models.DecimalField('Количество', max_digits=12, decimal_places=2)
    price = models.DecimalField('Цена', max_digits=12, decimal_places=2)
    reason = models.CharField('Причина', max_length=255, blank=True)

    @property
    def total(self):
        return self.quantity * self.price

    class Meta:
        verbose_name = 'Позиция возврата поставщику'
        verbose_name_plural = 'Позиции возврата поставщику'

    def __str__(self):
        return f'{self.product.name} x {self.quantity}'

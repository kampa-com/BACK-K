from django.db import models
from django.conf import settings


class Warehouse(models.Model):
    """Warehouse model"""
    name = models.CharField('Название', max_length=255)
    address = models.TextField('Адрес', blank=True)
    company = models.ForeignKey(
        'companies.Company',
        on_delete=models.CASCADE,
        related_name='warehouses',
        verbose_name='Компания'
    )
    is_active = models.BooleanField('Активен', default=True)
    created_at = models.DateTimeField('Дата создания', auto_now_add=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name='created_warehouses',
        verbose_name='Создатель'
    )

    class Meta:
        verbose_name = 'Склад'
        verbose_name_plural = 'Склады'
        ordering = ['name']
        unique_together = ['name', 'company']

    def __str__(self):
        return self.name


class Stock(models.Model):
    """Stock (inventory) model - tracks product quantities in warehouses"""
    product = models.ForeignKey(
        'products.Product',
        on_delete=models.CASCADE,
        related_name='stocks',
        verbose_name='Товар'
    )
    warehouse = models.ForeignKey(
        Warehouse,
        on_delete=models.CASCADE,
        related_name='stocks',
        verbose_name='Склад'
    )
    quantity = models.DecimalField('Количество', max_digits=12, decimal_places=2, default=0)
    reserved = models.DecimalField('Зарезервировано', max_digits=12, decimal_places=2, default=0)
    updated_at = models.DateTimeField('Дата обновления', auto_now=True)

    class Meta:
        verbose_name = 'Остаток'
        verbose_name_plural = 'Остатки'
        unique_together = ['product', 'warehouse']

    def __str__(self):
        return f'{self.product.name} - {self.warehouse.name}: {self.quantity}'

    @property
    def available(self):
        """Available quantity (total - reserved)"""
        return self.quantity - self.reserved


class StockMovement(models.Model):
    """Stock movement history"""
    MOVEMENT_TYPE_CHOICES = [
        ('in', 'Приход'),
        ('out', 'Расход'),
        ('transfer', 'Перемещение'),
        ('adjustment', 'Корректировка'),
    ]

    product = models.ForeignKey(
        'products.Product',
        on_delete=models.CASCADE,
        related_name='movements',
        verbose_name='Товар'
    )
    warehouse = models.ForeignKey(
        Warehouse,
        on_delete=models.CASCADE,
        related_name='movements',
        verbose_name='Склад'
    )
    movement_type = models.CharField('Тип движения', max_length=20, choices=MOVEMENT_TYPE_CHOICES)
    quantity = models.DecimalField('Количество', max_digits=12, decimal_places=2)

    # Reference to related document (sale, purchase, etc.)
    reference_type = models.CharField('Тип документа', max_length=50, blank=True)
    reference_id = models.IntegerField('ID документа', null=True, blank=True)

    note = models.TextField('Примечание', blank=True)
    created_at = models.DateTimeField('Дата', auto_now_add=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name='stock_movements',
        verbose_name='Создатель'
    )

    class Meta:
        verbose_name = 'Движение товара'
        verbose_name_plural = 'Движения товаров'
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.get_movement_type_display()} - {self.product.name} ({self.quantity})'

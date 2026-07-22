from django.db import models
from django.conf import settings


class Category(models.Model):
    """Product category"""
    name = models.CharField('Название', max_length=255)
    description = models.TextField('Описание', blank=True)
    parent = models.ForeignKey(
        'self',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='children',
        verbose_name='Родительская категория'
    )
    company = models.ForeignKey(
        'companies.Company',
        on_delete=models.CASCADE,
        related_name='categories',
        verbose_name='Компания'
    )
    is_active = models.BooleanField('Активна', default=True)
    created_at = models.DateTimeField('Дата создания', auto_now_add=True)

    class Meta:
        verbose_name = 'Категория'
        verbose_name_plural = 'Категории'
        ordering = ['name']
        unique_together = ['name', 'company']

    def __str__(self):
        return self.name


class Product(models.Model):
    """Product model"""
    UNIT_CHOICES = [
        ('pcs', 'Шт'),
        ('kg', 'Кг'),
        ('l', 'Литр'),
        ('m', 'Метр'),
        ('m2', 'М²'),
        ('m3', 'М³'),
    ]

    name = models.CharField('Название', max_length=255)
    sku = models.CharField('Артикул', max_length=100, blank=True)
    barcode = models.CharField('Штрих-код', max_length=100, blank=True)

    category = models.ForeignKey(
        Category,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='products',
        verbose_name='Категория'
    )
    company = models.ForeignKey(
        'companies.Company',
        on_delete=models.CASCADE,
        related_name='products',
        verbose_name='Компания'
    )
    warehouse = models.ForeignKey(
        'warehouses.Warehouse',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='products',
        verbose_name='Склад'
    )

    description = models.TextField('Описание', blank=True)
    unit = models.CharField('Единица измерения', max_length=10, choices=UNIT_CHOICES, default='pcs')

    # Pricing
    purchase_price = models.DecimalField('Цена закупки', max_digits=12, decimal_places=2, default=0)
    selling_price = models.DecimalField('Цена продажи', max_digits=12, decimal_places=2, default=0)
    vip_price = models.DecimalField('VIP цена', max_digits=12, decimal_places=2, default=0)
    regional_price = models.DecimalField('Региональная цена', max_digits=12, decimal_places=2, default=0)

    # Stock tracking
    min_stock = models.DecimalField('Минимальный остаток', max_digits=12, decimal_places=2, default=0)

    # Image
    image = models.ImageField('Изображение', upload_to='products/', blank=True, null=True)
    # Ссылка на фото из внешней базы (EAN-Search / ean13.info / barcode-list.ru)
    # или введённая оператором вручную. Храним URL, а не файл — фото приходит
    # при сканировании штрих-кода, скачивать его на сервер не требуется.
    image_url = models.URLField('Ссылка на изображение', max_length=500, blank=True)

    # Metadata
    is_active = models.BooleanField('Активен', default=True)
    created_at = models.DateTimeField('Дата создания', auto_now_add=True)
    updated_at = models.DateTimeField('Дата обновления', auto_now=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name='created_products',
        verbose_name='Создатель'
    )

    class Meta:
        verbose_name = 'Товар'
        verbose_name_plural = 'Товары'
        ordering = ['name']
        unique_together = ['name', 'company']

    def __str__(self):
        return self.name

    @classmethod
    def find_by_barcode(cls, barcode, company=None):
        """Resolve a scanned barcode to a product.

        Matches an active product's own barcode first, then falls back to an
        active package barcode. Returns a ``(product, package)`` tuple where
        ``package`` is the matched :class:`ProductPackage` or ``None`` when the
        product's own barcode matched. Returns ``(None, None)`` if nothing matches.
        """
        barcode = (barcode or '').strip()
        if not barcode:
            return None, None

        products = cls.objects.filter(barcode=barcode, is_active=True)
        if company is not None:
            products = products.filter(company=company)
        product = products.first()
        if product is not None:
            return product, None

        packages = ProductPackage.objects.filter(
            barcode=barcode,
            is_active=True,
            product__is_active=True,
        ).select_related('product')
        if company is not None:
            packages = packages.filter(product__company=company)
        package = packages.first()
        if package is not None:
            return package.product, package

        return None, None

    @classmethod
    def archived_with_name(cls, name, company):
        """Найти «удалённый» (is_active=False) товар с таким именем в компании.

        Удаление у товара мягкое (см. ProductViewSet.destroy), поэтому имя остаётся
        занятым уникальным ограничением (name, company). Этот метод позволяет при
        повторном заведении вернуть товар из архива, а не упереться в дубль.
        """
        if not name or company is None:
            return None
        return cls.objects.filter(name=name, company=company, is_active=False).first()

    @property
    def margin(self):
        """Calculate margin"""
        if self.purchase_price > 0:
            return ((self.selling_price - self.purchase_price) / self.purchase_price) * 100
        return 0

    def get_price_for_type(self, price_type):
        """Return product selling price for selected customer/sale price type."""
        if price_type == 'vip':
            return self.vip_price
        if price_type == 'regional':
            return self.regional_price
        return self.selling_price


class ProductPackage(models.Model):
    """Alternative package configuration for a product."""

    product = models.ForeignKey(
        Product,
        on_delete=models.CASCADE,
        related_name='packages',
        verbose_name='Товар'
    )
    name = models.CharField('Название упаковки', max_length=100)
    code = models.CharField('Код упаковки', max_length=50, blank=True)
    barcode = models.CharField('Штрих-код упаковки', max_length=100, blank=True)
    units_count = models.DecimalField('Количество базовых единиц', max_digits=12, decimal_places=2)
    purchase_price = models.DecimalField('Цена закупки упаковки', max_digits=12, decimal_places=2, default=0)
    selling_price = models.DecimalField('Цена продажи упаковки', max_digits=12, decimal_places=2, default=0)
    vip_price = models.DecimalField('VIP цена упаковки', max_digits=12, decimal_places=2, default=0)
    regional_price = models.DecimalField('Региональная цена упаковки', max_digits=12, decimal_places=2, default=0)
    is_active = models.BooleanField('Активна', default=True)
    created_at = models.DateTimeField('Дата создания', auto_now_add=True)
    updated_at = models.DateTimeField('Дата обновления', auto_now=True)

    class Meta:
        verbose_name = 'Упаковка товара'
        verbose_name_plural = 'Упаковки товаров'
        ordering = ['name']
        unique_together = ['product', 'name']

    def __str__(self):
        return f'{self.product.name} - {self.name}'

    def get_price_for_type(self, price_type):
        if price_type == 'vip':
            return self.vip_price
        if price_type == 'regional':
            return self.regional_price
        return self.selling_price


class BarcodeCache(models.Model):
    """Answers from external barcode databases (EAN-Search, ean13.info, barcode-list.ru).

    Cached so that scanning the same barcode again does not hit the network and
    keeps working without internet access.
    """

    barcode = models.CharField('Штрих-код', max_length=100, unique=True, db_index=True)
    name = models.CharField('Название из базы', max_length=255)
    brand = models.CharField('Производитель', max_length=120, blank=True)
    category_hint = models.CharField('Категория из базы', max_length=120, blank=True)
    image_url = models.URLField('Ссылка на изображение', max_length=500, blank=True)
    source = models.CharField('Источник', max_length=50)
    created_at = models.DateTimeField('Дата создания', auto_now_add=True)
    updated_at = models.DateTimeField('Дата обновления', auto_now=True)

    class Meta:
        verbose_name = 'Штрих-код из внешней базы'
        verbose_name_plural = 'Кеш штрих-кодов'
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.barcode} — {self.name} ({self.source})'

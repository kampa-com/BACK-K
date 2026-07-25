from decimal import Decimal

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

    # Weight barcode support (EAN-13 scales format: 22XXXXXWWWWWC)
    weight_barcode_prefix = models.CharField(
        'Код для весового штрихкода',
        max_length=5,
        blank=True,
        db_index=True,
        help_text='5-значный код товара, прошиваемый в весы (формат штрихкода: 22XXXXXWWWWWC)',
    )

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
    def parse_weight_barcode(cls, barcode, company=None):
        """Разобрать весовой штрихкод EAN-13 формата 22XXXXXWWWWWC.

        Формат весовых штрихкодов, генерируемых электронными весами:
          - Символ 0:   '2'
          - Символ 1:   '2'
          - Символы 2-6: XXXXX — 5-значный код товара (weight_barcode_prefix)
          - Символы 7-11: WWWWW — вес в граммах (например 01450 = 1.450 кг)
          - Символ 12:  C — контрольная цифра EAN-13

        Возвращает ``(product, weight_kg)`` или ``(None, None)`` если штрихкод
        не является весовым или товар не найден.
        """
        barcode = (barcode or '').strip()
        if len(barcode) != 13 or not barcode.startswith('22') or not barcode.isdigit():
            return None, None

        product_code = barcode[2:7]   # XXXXX
        weight_raw = barcode[7:12]     # WWWWW
        try:
            weight_kg = Decimal(weight_raw) / Decimal('1000')
        except Exception:
            return None, None

        if weight_kg <= 0:
            return None, None

        products = cls.objects.filter(weight_barcode_prefix=product_code, is_active=True)
        if company is not None:
            products = products.filter(company=company)
        product = products.first()
        return product, weight_kg

    @classmethod
    def find_by_barcode(cls, barcode, company=None):
        """Resolve a scanned barcode to a product.

        Matches an active product's own barcode first, then falls back to an
        active package barcode, then tries to parse as a weight barcode
        (EAN-13 format 22XXXXXWWWWWC used by electronic scales).

        Returns a ``(product, package, weight_kg)`` tuple where:
          - ``package`` is the matched :class:`ProductPackage` or ``None``
          - ``weight_kg`` is a Decimal with the weight from a scale barcode, or ``None``
        Returns ``(None, None, None)`` if nothing matches.
        """
        barcode = (barcode or '').strip()
        if not barcode:
            return None, None, None

        products = cls.objects.filter(barcode=barcode, is_active=True)
        if company is not None:
            products = products.filter(company=company)
        product = products.first()
        if product is not None:
            return product, None, None

        packages = ProductPackage.objects.filter(
            barcode=barcode,
            is_active=True,
            product__is_active=True,
        ).select_related('product')
        if company is not None:
            packages = packages.filter(product__company=company)
        package = packages.first()
        if package is not None:
            return package.product, package, None

        # Fall back to weight barcode (electronic scales EAN-13 format)
        product, weight_kg = cls.parse_weight_barcode(barcode, company=company)
        if product is not None:
            return product, None, weight_kg

        return None, None, None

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

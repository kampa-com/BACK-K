from django.db import transaction
from rest_framework import serializers

from companies.utils import get_request_company
from utils.names import name_taken
from warehouses.models import Stock, StockMovement

from .models import Category, Product, ProductPackage


def get_request_agent_price_type(serializer):
    request = serializer.context.get('request')
    if request and getattr(request.user, 'role', None) == 'agent':
        return request.user.agent_price_type
    return None


class CategorySerializer(serializers.ModelSerializer):
    """Serializer for Category model"""

    parent_name = serializers.CharField(source='parent.name', read_only=True)
    children_count = serializers.SerializerMethodField()

    class Meta:
        model = Category
        fields = (
            'id',
            'name',
            'description',
            'parent',
            'parent_name',
            'company',
            'is_active',
            'created_at',
            'children_count',
        )
        read_only_fields = ('id', 'created_at', 'company')

    def validate(self, attrs):
        # Те же причины, что и у склада: company read-only, поэтому уникальность
        # названия (unique_together) и принадлежность родителя проверяем вручную —
        # иначе дубль падал в БД как 500, а родителем можно было взять чужую категорию.
        if 'name' in attrs:
            attrs['name'] = ' '.join(attrs['name'].split())
            if not attrs['name']:
                raise serializers.ValidationError({'name': 'Введите название категории.'})
        name = attrs.get('name', getattr(self.instance, 'name', None))

        company = self.instance.company if self.instance is not None else get_request_company(
            self.context.get('request')
        )
        if name and company:
            exclude_pk = self.instance.pk if self.instance is not None else None
            if name_taken(Category.objects.filter(company=company), name, exclude_pk):
                raise serializers.ValidationError({'name': 'Категория с таким названием уже существует.'})

        parent = attrs.get('parent')
        if parent is not None:
            if company and parent.company_id != company.id:
                raise serializers.ValidationError({'parent': 'Родительская категория принадлежит другой компании.'})
            if self.instance is not None:
                node = parent
                while node is not None:
                    if node.pk == self.instance.pk:
                        raise serializers.ValidationError(
                            {'parent': 'Категория не может быть вложена сама в себя.'}
                        )
                    node = node.parent
        return attrs

    def create(self, validated_data):
        validated_data.setdefault('company', get_request_company(self.context.get('request')))
        return super().create(validated_data)

    def get_children_count(self, obj):
        return obj.children.count()


class CategoryListSerializer(serializers.ModelSerializer):
    """Simplified serializer for category list"""

    parent_name = serializers.CharField(source='parent.name', read_only=True)
    # Считается аннотацией во вьюсете — иначе список категорий делал бы
    # по отдельному COUNT-запросу на каждую строку.
    products_count = serializers.IntegerField(read_only=True)

    class Meta:
        model = Category
        fields = ('id', 'name', 'parent', 'parent_name', 'is_active', 'products_count')


class ProductPackageSerializer(serializers.ModelSerializer):
    id = serializers.IntegerField(required=False)
    effective_price = serializers.SerializerMethodField()
    effective_price_type = serializers.SerializerMethodField()

    class Meta:
        model = ProductPackage
        fields = (
            'id',
            'name',
            'code',
            'barcode',
            'units_count',
            'purchase_price',
            'selling_price',
            'vip_price',
            'regional_price',
            'effective_price',
            'effective_price_type',
            'is_active',
        )

    def validate_units_count(self, value):
        if value <= 0:
            raise serializers.ValidationError(
                'Количество единиц в упаковке должно быть больше нуля.'
            )
        return value

    def get_effective_price(self, obj):
        agent_price_type = get_request_agent_price_type(self)
        price = obj.get_price_for_type(agent_price_type) if agent_price_type else obj.selling_price
        return f'{price:.2f}'

    def get_effective_price_type(self, obj):
        return get_request_agent_price_type(self) or 'standard'

    def to_representation(self, instance):
        data = super().to_representation(instance)
        if get_request_agent_price_type(self):
            data['selling_price'] = data['effective_price']
        return data


class ProductSerializer(serializers.ModelSerializer):
    """Serializer for Product model"""

    category_name = serializers.CharField(source='category.name', read_only=True)
    company_name = serializers.CharField(source='company.name', read_only=True)
    warehouse_name = serializers.CharField(source='warehouse.name', read_only=True)
    created_by_name = serializers.CharField(source='created_by.get_full_name', read_only=True)
    margin = serializers.ReadOnlyField()
    unit_display = serializers.CharField(source='get_unit_display', read_only=True)
    effective_price = serializers.SerializerMethodField()
    effective_price_type = serializers.SerializerMethodField()
    packages = ProductPackageSerializer(many=True, required=False)
    # Стартовый остаток при заведении товара: не поле модели, применяется в create.
    initial_quantity = serializers.DecimalField(
        max_digits=12, decimal_places=2, required=False, allow_null=True, write_only=True
    )

    class Meta:
        model = Product
        fields = (
            'id',
            'name',
            'initial_quantity',
            'sku',
            'barcode',
            'category',
            'category_name',
            'company',
            'company_name',
            'warehouse',
            'warehouse_name',
            'description',
            'unit',
            'unit_display',
            'purchase_price',
            'selling_price',
            'vip_price',
            'regional_price',
            'effective_price',
            'effective_price_type',
            'margin',
            'min_stock',
            'weight_barcode_prefix',
            'image',
            'image_url',
            'is_active',
            'created_at',
            'updated_at',
            'created_by',
            'created_by_name',
            'packages',
        )
        read_only_fields = ('id', 'created_at', 'updated_at', 'created_by', 'company')

    def get_effective_price(self, obj):
        agent_price_type = get_request_agent_price_type(self)
        price = obj.get_price_for_type(agent_price_type) if agent_price_type else obj.selling_price
        return f'{price:.2f}'

    def get_effective_price_type(self, obj):
        return get_request_agent_price_type(self) or 'standard'

    def to_representation(self, instance):
        data = super().to_representation(instance)
        if get_request_agent_price_type(self):
            data['selling_price'] = data['effective_price']
        return data

    def validate(self, attrs):
        warehouse = attrs.get('warehouse', getattr(self.instance, 'warehouse', None))
        if not warehouse:
            raise serializers.ValidationError(
                {'warehouse': 'Укажите склад для товара.'}
            )

        company = attrs.get('company')
        if company is None and self.instance is not None:
            company = self.instance.company
        if company is None:
            company = get_request_company(self.context.get('request'))

        if company and warehouse.company_id != company.id:
            raise serializers.ValidationError(
                {'warehouse': 'Склад принадлежит другой компании.'}
            )

        # Название товара уникально в пределах компании (unique_together в модели).
        # Проверяем здесь, иначе дубль долетал бы до БД и падал как 500 IntegrityError
        # вместо понятной ошибки формы. company приходит из запроса (read-only поле),
        # поэтому UniqueTogetherValidator от DRF тут не строится — валидируем вручную.
        # Блокируем только АКТИВНЫЙ дубль: если товар с таким именем «удалён»
        # (is_active=False), его не видно в списке — при создании он будет возрождён
        # (см. create), поэтому ошибку показывать не нужно.
        name = attrs.get('name', getattr(self.instance, 'name', None))
        if name and company:
            duplicates = Product.objects.filter(name=name, company=company, is_active=True)
            if self.instance is not None:
                duplicates = duplicates.exclude(pk=self.instance.pk)
            if duplicates.exists():
                raise serializers.ValidationError(
                    {'name': 'Товар с таким названием уже существует.'}
                )

        # Штрихкод должен однозначно находить товар на кассе. Проверяем только когда его
        # меняют: у старых данных уже могут быть повторы, и правка названия или цены не должна
        # из-за этого отклоняться.
        if 'barcode' in attrs:
            barcode = attrs['barcode'] = (attrs['barcode'] or '').strip()
            current = getattr(self.instance, 'barcode', '') if self.instance is not None else ''
            if barcode and barcode != current and company:
                taken = Product.objects.filter(company=company, barcode=barcode, is_active=True)
                if self.instance is not None:
                    taken = taken.exclude(pk=self.instance.pk)
                owner = taken.first()
                if owner is not None:
                    raise serializers.ValidationError(
                        {'barcode': f'Этот штрихкод уже у товара «{owner.name}».'}
                    )
        return attrs

    def create(self, validated_data):
        packages_data = validated_data.pop('packages', [])
        initial_quantity = validated_data.pop('initial_quantity', None)
        validated_data['created_by'] = self.context['request'].user
        company = validated_data.setdefault(
            'company', get_request_company(self.context.get('request'))
        )
        with transaction.atomic():
            # Имя занято «удалённым» товаром — возрождаем его с новыми данными формы,
            # иначе создание нового ряда упёрлось бы в unique_together (name, company).
            archived = Product.archived_with_name(validated_data.get('name'), company)
            if archived is not None:
                for attr, value in validated_data.items():
                    setattr(archived, attr, value)
                archived.is_active = True
                archived.save()
                product = archived
            else:
                product = super().create(validated_data)
            self._ensure_stock_row(product)
            self._sync_packages(product, packages_data)
            self._apply_initial_stock(product, initial_quantity)
        return product

    def _apply_initial_stock(self, product, quantity):
        """Проставить стартовый остаток при заведении товара + движение «приход».

        Чтобы оператору не приходилось отдельно заходить в приёмку/редактирование
        сразу после создания. Ноль/пусто — остаток не трогаем.
        """
        if quantity is None or quantity <= 0 or not product.warehouse_id:
            return

        stock, _ = Stock.objects.get_or_create(product=product, warehouse=product.warehouse)
        stock.quantity += quantity
        stock.save(update_fields=['quantity', 'updated_at'])

        StockMovement.objects.create(
            product=product,
            warehouse=product.warehouse,
            movement_type='in',
            quantity=quantity,
            reference_type='initial_stock',
            reference_id=stock.id,
            note='Начальный остаток при создании товара.',
            created_by=self.context['request'].user,
        )

    def update(self, instance, validated_data):
        packages_data = validated_data.pop('packages', None)
        with transaction.atomic():
            product = super().update(instance, validated_data)
            self._ensure_stock_row(product)
            if packages_data is not None:
                self._sync_packages(product, packages_data)
        return product

    def _sync_packages(self, product, packages_data):
        existing_packages = {package.id: package for package in product.packages.all()}
        existing_packages_by_name = {package.name: package for package in product.packages.all()}
        seen_ids = set()

        for package_data in packages_data:
            package_id = package_data.pop('id', None)
            package_name = package_data.get('name')

            if package_id is not None:
                package = existing_packages.get(package_id)
                if package is None:
                    raise serializers.ValidationError(
                        {'packages': f'Упаковка {package_id} не найдена у этого товара.'}
                    )
            else:
                package = existing_packages_by_name.get(package_name)
                if package is None:
                    package = ProductPackage.objects.create(product=product, **package_data)
                    existing_packages[package.id] = package
                    existing_packages_by_name[package.name] = package
                    seen_ids.add(package.id)
                    continue

            duplicate_package = existing_packages_by_name.get(package_name)
            if package_name and duplicate_package is not None and duplicate_package.id != package.id:
                raise serializers.ValidationError(
                    {'packages': f'У товара уже есть упаковка с названием "{package_name}".'}
                )

            old_name = package.name
            for attr, value in package_data.items():
                setattr(package, attr, value)
            package.save()
            seen_ids.add(package.id)
            if old_name != package.name:
                existing_packages_by_name.pop(old_name, None)
            existing_packages_by_name[package.name] = package

        for package_id, package in existing_packages.items():
            if package_id not in seen_ids:
                package.delete()

    def _ensure_stock_row(self, product):
        if product.warehouse_id:
            Stock.objects.get_or_create(
                product=product,
                warehouse=product.warehouse,
            )


class ProductListSerializer(serializers.ModelSerializer):
    """Simplified serializer for product list"""

    category_name = serializers.CharField(source='category.name', read_only=True)
    warehouse_name = serializers.CharField(source='warehouse.name', read_only=True)
    unit_display = serializers.CharField(source='get_unit_display', read_only=True)
    effective_price = serializers.SerializerMethodField()
    effective_price_type = serializers.SerializerMethodField()
    packages = ProductPackageSerializer(many=True, read_only=True)
    total_stock = serializers.SerializerMethodField()
    reserved_stock = serializers.SerializerMethodField()
    available_stock = serializers.SerializerMethodField()

    class Meta:
        model = Product
        fields = (
            'id',
            'name',
            'sku',
            'barcode',
            'category_name',
            'unit',
            'unit_display',
            'warehouse',
            'warehouse_name',
            'purchase_price',
            'selling_price',
            'vip_price',
            'regional_price',
            'effective_price',
            'effective_price_type',
            'image',
            'image_url',
            'is_active',
            'packages',
            'total_stock',
            'reserved_stock',
            'available_stock',
        )

    def get_effective_price(self, obj):
        agent_price_type = get_request_agent_price_type(self)
        price = obj.get_price_for_type(agent_price_type) if agent_price_type else obj.selling_price
        return f'{price:.2f}'

    def get_effective_price_type(self, obj):
        return get_request_agent_price_type(self) or 'standard'

    def to_representation(self, instance):
        data = super().to_representation(instance)
        if get_request_agent_price_type(self):
            data['selling_price'] = data['effective_price']
        return data

    def _get_stock_totals(self, obj):
        total_stock = getattr(obj, 'total_stock', None)
        reserved_stock = getattr(obj, 'reserved_stock', None)
        available_stock = getattr(obj, 'available_stock', None)

        if total_stock is None or reserved_stock is None or available_stock is None:
            from django.db.models import Sum

            totals = obj.stocks.aggregate(
                total_stock=Sum('quantity'),
                reserved_stock=Sum('reserved'),
            )
            total_stock = totals['total_stock'] or 0
            reserved_stock = totals['reserved_stock'] or 0
            available_stock = total_stock

        return total_stock, reserved_stock, available_stock

    def get_total_stock(self, obj):
        return self._get_stock_totals(obj)[0]

    def get_reserved_stock(self, obj):
        return self._get_stock_totals(obj)[1]

    def get_available_stock(self, obj):
        return self._get_stock_totals(obj)[2]


class ProductDetailSerializer(ProductSerializer):
    """Detailed serializer for product with additional info"""

    category = CategorySerializer(read_only=True)
    total_stock = serializers.SerializerMethodField()

    class Meta(ProductSerializer.Meta):
        fields = ProductSerializer.Meta.fields + ('total_stock',)

    def get_total_stock(self, obj):
        """Get total stock across all warehouses"""
        from django.db.models import Sum

        total = obj.stocks.aggregate(total=Sum('quantity'))['total']
        return total or 0


class BarcodeReceiveSerializer(serializers.Serializer):
    """Receive goods by a scanned barcode, creating the product card if needed.

    The operator only enters the quantity when the barcode is already in the
    catalog. For a brand new barcode the name comes from the external databases
    (see :mod:`products.barcode_lookup`) and only the prices have to be filled in.
    """

    barcode = serializers.CharField(max_length=100)
    warehouse = serializers.IntegerField()
    quantity = serializers.DecimalField(max_digits=12, decimal_places=2)

    # Used only when the product is created for the first time.
    name = serializers.CharField(max_length=255, required=False, allow_blank=True)
    purchase_price = serializers.DecimalField(
        max_digits=12, decimal_places=2, required=False, allow_null=True
    )
    selling_price = serializers.DecimalField(
        max_digits=12, decimal_places=2, required=False, allow_null=True
    )
    category = serializers.IntegerField(required=False, allow_null=True)
    unit = serializers.ChoiceField(choices=Product.UNIT_CHOICES, required=False, default='pcs')
    image_url = serializers.URLField(max_length=500, required=False, allow_blank=True)
    note = serializers.CharField(required=False, allow_blank=True)

    def validate_quantity(self, value):
        if value <= 0:
            raise serializers.ValidationError('Количество должно быть больше нуля.')
        return value

    def validate_barcode(self, value):
        barcode = (value or '').strip()
        if not barcode:
            raise serializers.ValidationError('Укажите штрих-код.')
        return barcode

    def validate(self, attrs):
        from warehouses.models import Warehouse

        from .barcode_lookup import lookup_with_cache

        try:
            warehouse = Warehouse.objects.get(id=attrs['warehouse'])
        except Warehouse.DoesNotExist as exc:
            raise serializers.ValidationError({'warehouse': 'Склад не найден.'}) from exc
        attrs['warehouse_obj'] = warehouse

        product, package, _weight_kg = Product.find_by_barcode(attrs['barcode'])
        attrs['product'] = product
        attrs['package'] = package

        # Known barcode: nothing to create, the quantity is enough.
        if product is not None:
            return attrs

        # New barcode: the name (and a photo) may come from the external databases,
        # prices may not. Look up once — the answer is cached — to backfill whatever
        # the operator did not type in by hand.
        name = (attrs.get('name') or '').strip()
        image_url = (attrs.get('image_url') or '').strip()
        info = None
        if not name or not image_url:
            info, _ = lookup_with_cache(attrs['barcode'])
        if not name:
            name = info.name if info else ''
        if not name:
            raise serializers.ValidationError(
                {'name': 'Товар не найден во внешних базах — укажите название.'}
            )
        attrs['name'] = name
        if not image_url and info and info.image_url:
            image_url = info.image_url
        attrs['image_url'] = image_url

        if attrs.get('purchase_price') is None or attrs.get('selling_price') is None:
            raise serializers.ValidationError(
                {'purchase_price': 'Новый товар — укажите цену закупки и цену продажи.'}
            )
        if attrs['purchase_price'] < 0 or attrs['selling_price'] < 0:
            raise serializers.ValidationError({'purchase_price': 'Цена не может быть отрицательной.'})

        if attrs.get('category'):
            category = Category.objects.filter(id=attrs['category']).first()
            if category is None:
                raise serializers.ValidationError({'category': 'Категория не найдена.'})
            attrs['category_obj'] = category

        return attrs

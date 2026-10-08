from rest_framework import serializers
from companies.utils import get_request_company
from utils.names import name_taken
from utils.tenancy import scope_queryset_to_company
from .models import Warehouse, Stock, StockMovement
from products.serializers import ProductListSerializer


def own_warehouse(context, warehouse_id):
    """Склад из компании текущего пользователя.

    Склад приходит обычным id в теле запроса, поэтому без явного сужения по
    компании можно было списать остаток на чужом складе.

    :raises Warehouse.DoesNotExist: если склада нет или он принадлежит другой компании.
    """
    request = context.get('request')
    return scope_queryset_to_company(Warehouse.objects.all(), request.user).get(id=warehouse_id)


class WarehouseSerializer(serializers.ModelSerializer):
    """Serializer for Warehouse model"""
    created_by_name = serializers.CharField(source='created_by.get_full_name', read_only=True)
    stocks_count = serializers.SerializerMethodField()

    class Meta:
        model = Warehouse
        fields = (
            'id', 'name', 'address', 'company', 'is_active',
            'created_at', 'created_by', 'created_by_name', 'stocks_count'
        )
        read_only_fields = ('id', 'created_at', 'created_by', 'company')

    def get_stocks_count(self, obj):
        return obj.stocks.count()

    def validate(self, attrs):
        # Название склада уникально в пределах компании (unique_together в модели).
        # company — read-only поле, поэтому DRF сам такую проверку не строит, и повтор
        # названия долетал до БД и возвращался как 500 вместо понятной ошибки формы.
        name = attrs.get('name', getattr(self.instance, 'name', None))
        if 'name' in attrs:
            name = attrs['name'] = ' '.join(attrs['name'].split())
            if not name:
                raise serializers.ValidationError({'name': 'Введите название склада.'})

        company = self.instance.company if self.instance is not None else get_request_company(
            self.context.get('request')
        )
        if name and company:
            exclude_pk = self.instance.pk if self.instance is not None else None
            if name_taken(Warehouse.objects.filter(company=company), name, exclude_pk):
                raise serializers.ValidationError({'name': 'Склад с таким названием уже существует.'})
        return attrs

    def create(self, validated_data):
        validated_data['created_by'] = self.context['request'].user
        validated_data.setdefault('company', get_request_company(self.context.get('request')))
        return super().create(validated_data)


class StockSerializer(serializers.ModelSerializer):
    """Serializer for Stock model"""
    product = ProductListSerializer(read_only=True)
    product_id = serializers.IntegerField(source='product.id', write_only=True)
    warehouse_name = serializers.CharField(source='warehouse.name', read_only=True)
    available = serializers.ReadOnlyField()
    as_of_date = serializers.DateField(read_only=True)
    note = serializers.CharField(write_only=True, required=False, allow_blank=True)

    class Meta:
        model = Stock
        fields = (
            'id', 'product', 'product_id', 'warehouse', 'warehouse_name',
            'quantity', 'reserved', 'available', 'updated_at', 'as_of_date', 'note'
        )
        read_only_fields = ('id', 'updated_at')

    def create(self, validated_data):
        validated_data.pop('note', None)
        product_id = validated_data.pop('product')['id']
        from products.models import Product
        product = Product.objects.get(id=product_id)
        return Stock.objects.create(product=product, **validated_data)

    def update(self, instance, validated_data):
        validated_data.pop('note', None)
        if 'product' in validated_data:
            product_id = validated_data.pop('product')['id']
            from products.models import Product
            instance.product = Product.objects.get(id=product_id)
        return super().update(instance, validated_data)

    def validate(self, attrs):
        if 'warehouse' in attrs:
            try:
                own_warehouse(self.context, attrs['warehouse'].id)
            except Warehouse.DoesNotExist as exc:
                raise serializers.ValidationError({'warehouse': 'Склад не найден.'}) from exc

        quantity = attrs.get('quantity', getattr(self.instance, 'quantity', None))
        reserved = attrs.get('reserved', getattr(self.instance, 'reserved', None))

        if quantity is not None and quantity < 0:
            raise serializers.ValidationError({'quantity': 'Количество не может быть отрицательным.'})
        if reserved is not None and reserved < 0:
            raise serializers.ValidationError({'reserved': 'Резерв не может быть отрицательным.'})
        if quantity is not None and reserved is not None and reserved > quantity:
            raise serializers.ValidationError({'reserved': 'Резерв не может быть больше количества.'})

        return attrs


class StockListSerializer(serializers.ModelSerializer):
    """Simplified serializer for stock list"""
    product_name = serializers.CharField(source='product.name', read_only=True)
    product_sku = serializers.CharField(source='product.sku', read_only=True)
    warehouse_name = serializers.CharField(source='warehouse.name', read_only=True)
    available = serializers.ReadOnlyField()
    as_of_date = serializers.DateField(read_only=True)

    class Meta:
        model = Stock
        fields = (
            'id', 'product_name', 'product_sku', 'warehouse_name',
            'quantity', 'reserved', 'available', 'as_of_date'
        )


class StockMovementSerializer(serializers.ModelSerializer):
    """Serializer for StockMovement model"""
    product_name = serializers.CharField(source='product.name', read_only=True)
    warehouse_name = serializers.CharField(source='warehouse.name', read_only=True)
    created_by_name = serializers.CharField(source='created_by.get_full_name', read_only=True)
    movement_type_display = serializers.CharField(source='get_movement_type_display', read_only=True)
    quantity_before = serializers.DecimalField(max_digits=12, decimal_places=2, read_only=True)
    quantity_after = serializers.DecimalField(max_digits=12, decimal_places=2, read_only=True)

    class Meta:
        model = StockMovement
        fields = (
            'id', 'product', 'product_name', 'warehouse', 'warehouse_name',
            'movement_type', 'movement_type_display', 'quantity',
            'quantity_before', 'quantity_after',
            'reference_type', 'reference_id', 'note', 'created_at',
            'created_by', 'created_by_name'
        )
        read_only_fields = ('id', 'created_at', 'created_by')

    def create(self, validated_data):
        validated_data['created_by'] = self.context['request'].user
        return super().create(validated_data)


class StockAdjustmentSerializer(serializers.Serializer):
    """Serializer for manual stock adjustments."""

    quantity = serializers.DecimalField(max_digits=12, decimal_places=2, required=False)
    reserved = serializers.DecimalField(max_digits=12, decimal_places=2, required=False)
    note = serializers.CharField(required=False, allow_blank=True)

    def validate(self, attrs):
        stock = self.context['stock']
        quantity = attrs.get('quantity', stock.quantity)
        reserved = attrs.get('reserved', stock.reserved)

        if 'quantity' not in attrs and 'reserved' not in attrs:
            raise serializers.ValidationError('Укажите quantity, reserved или оба поля.')
        if quantity < 0:
            raise serializers.ValidationError({'quantity': 'Количество не может быть отрицательным.'})
        if reserved < 0:
            raise serializers.ValidationError({'reserved': 'Резерв не может быть отрицательным.'})
        if reserved > quantity:
            raise serializers.ValidationError({'reserved': 'Резерв не может быть больше количества.'})

        return attrs


class StockScanSerializer(serializers.Serializer):
    """Resolve a scanned barcode and apply a stock movement in one step.

    ``quantity`` is expressed in the scanned unit: base units when the product's
    own barcode matched, or number of packages when a package barcode matched
    (it is converted to base units via the package ``units_count``).
    """

    OPERATION_CHOICES = (
        ('out', 'Расход'),
        ('in', 'Приход'),
    )

    barcode = serializers.CharField()
    warehouse = serializers.IntegerField()
    quantity = serializers.DecimalField(max_digits=12, decimal_places=2)
    operation = serializers.ChoiceField(choices=OPERATION_CHOICES, default='out')
    note = serializers.CharField(required=False, allow_blank=True)

    def validate_quantity(self, value):
        if value <= 0:
            raise serializers.ValidationError('Количество должно быть больше нуля.')
        return value

    def validate(self, attrs):
        from products.models import Product

        product, package, _weight_kg = Product.find_by_barcode(attrs['barcode'])
        if product is None:
            raise serializers.ValidationError(
                {'barcode': 'Товар с таким штрих-кодом не найден.'}
            )

        try:
            warehouse = own_warehouse(self.context, attrs['warehouse'])
        except Warehouse.DoesNotExist as exc:
            raise serializers.ValidationError({'warehouse': 'Склад не найден.'}) from exc

        attrs['product'] = product
        attrs['package'] = package
        attrs['warehouse_obj'] = warehouse
        # Convert the scanned quantity to base stock units.
        attrs['base_quantity'] = attrs['quantity'] * package.units_count if package else attrs['quantity']
        return attrs


class StockBulkAdjustmentSerializer(serializers.Serializer):
    """Serializer for creating or adjusting stock by product and warehouse."""

    product_id = serializers.IntegerField()
    warehouse = serializers.IntegerField()
    quantity = serializers.DecimalField(max_digits=12, decimal_places=2, required=False)
    reserved = serializers.DecimalField(max_digits=12, decimal_places=2, required=False)
    note = serializers.CharField(required=False, allow_blank=True)

    def validate(self, attrs):
        if 'quantity' not in attrs and 'reserved' not in attrs:
            raise serializers.ValidationError('Укажите quantity, reserved или оба поля.')

        from products.models import Product

        try:
            attrs['product'] = scope_queryset_to_company(
                Product.objects.all(), self.context['request'].user,
            ).get(id=attrs['product_id'])
        except Product.DoesNotExist as exc:
            raise serializers.ValidationError({'product_id': 'Товар не найден.'}) from exc

        try:
            attrs['warehouse_obj'] = own_warehouse(self.context, attrs['warehouse'])
        except Warehouse.DoesNotExist as exc:
            raise serializers.ValidationError({'warehouse': 'Склад не найден.'}) from exc

        quantity = attrs.get('quantity', 0)
        reserved = attrs.get('reserved', 0)

        if quantity < 0:
            raise serializers.ValidationError({'quantity': 'Количество не может быть отрицательным.'})
        if reserved < 0:
            raise serializers.ValidationError({'reserved': 'Резерв не может быть отрицательным.'})
        if reserved > quantity:
            raise serializers.ValidationError({'reserved': 'Резерв не может быть больше количества.'})

        return attrs

from rest_framework import serializers
from companies.utils import get_default_company
from .models import Warehouse, Stock, StockMovement
from products.serializers import ProductListSerializer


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

    def create(self, validated_data):
        validated_data['created_by'] = self.context['request'].user
        validated_data.setdefault('company', get_default_company())
        return super().create(validated_data)


class StockSerializer(serializers.ModelSerializer):
    """Serializer for Stock model"""
    product = ProductListSerializer(read_only=True)
    product_id = serializers.IntegerField(source='product.id', write_only=True)
    warehouse_name = serializers.CharField(source='warehouse.name', read_only=True)
    available = serializers.ReadOnlyField()

    class Meta:
        model = Stock
        fields = (
            'id', 'product', 'product_id', 'warehouse', 'warehouse_name',
            'quantity', 'reserved', 'available', 'updated_at'
        )
        read_only_fields = ('id', 'updated_at')

    def create(self, validated_data):
        product_id = validated_data.pop('product')['id']
        from products.models import Product
        product = Product.objects.get(id=product_id)
        return Stock.objects.create(product=product, **validated_data)

    def update(self, instance, validated_data):
        if 'product' in validated_data:
            product_id = validated_data.pop('product')['id']
            from products.models import Product
            instance.product = Product.objects.get(id=product_id)
        return super().update(instance, validated_data)


class StockListSerializer(serializers.ModelSerializer):
    """Simplified serializer for stock list"""
    product_name = serializers.CharField(source='product.name', read_only=True)
    product_sku = serializers.CharField(source='product.sku', read_only=True)
    warehouse_name = serializers.CharField(source='warehouse.name', read_only=True)
    available = serializers.ReadOnlyField()

    class Meta:
        model = Stock
        fields = (
            'id', 'product_name', 'product_sku', 'warehouse_name',
            'quantity', 'reserved', 'available'
        )


class StockMovementSerializer(serializers.ModelSerializer):
    """Serializer for StockMovement model"""
    product_name = serializers.CharField(source='product.name', read_only=True)
    warehouse_name = serializers.CharField(source='warehouse.name', read_only=True)
    created_by_name = serializers.CharField(source='created_by.get_full_name', read_only=True)
    movement_type_display = serializers.CharField(source='get_movement_type_display', read_only=True)

    class Meta:
        model = StockMovement
        fields = (
            'id', 'product', 'product_name', 'warehouse', 'warehouse_name',
            'movement_type', 'movement_type_display', 'quantity',
            'reference_type', 'reference_id', 'note', 'created_at',
            'created_by', 'created_by_name'
        )
        read_only_fields = ('id', 'created_at', 'created_by')

    def create(self, validated_data):
        validated_data['created_by'] = self.context['request'].user
        return super().create(validated_data)

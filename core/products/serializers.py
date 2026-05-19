from rest_framework import serializers
from companies.utils import get_default_company
from .models import Category, Product


class CategorySerializer(serializers.ModelSerializer):
    """Serializer for Category model"""
    parent_name = serializers.CharField(source='parent.name', read_only=True)
    children_count = serializers.SerializerMethodField()

    class Meta:
        model = Category
        fields = (
            'id', 'name', 'description', 'parent', 'parent_name',
            'company', 'is_active', 'created_at', 'children_count'
        )
        read_only_fields = ('id', 'created_at', 'company')

    def create(self, validated_data):
        validated_data.setdefault('company', get_default_company())
        return super().create(validated_data)

    def get_children_count(self, obj):
        return obj.children.count()


class CategoryListSerializer(serializers.ModelSerializer):
    """Simplified serializer for category list"""
    parent_name = serializers.CharField(source='parent.name', read_only=True)

    class Meta:
        model = Category
        fields = ('id', 'name', 'parent', 'parent_name', 'is_active')


class ProductSerializer(serializers.ModelSerializer):
    """Serializer for Product model"""
    category_name = serializers.CharField(source='category.name', read_only=True)
    company_name = serializers.CharField(source='company.name', read_only=True)
    warehouse_name = serializers.CharField(source='warehouse.name', read_only=True)
    created_by_name = serializers.CharField(source='created_by.get_full_name', read_only=True)
    margin = serializers.ReadOnlyField()
    unit_display = serializers.CharField(source='get_unit_display', read_only=True)

    class Meta:
        model = Product
        fields = (
            'id', 'name', 'sku', 'barcode', 'category', 'category_name',
            'company', 'company_name', 'warehouse', 'warehouse_name',
            'description', 'unit', 'unit_display',
            'purchase_price', 'selling_price', 'vip_price', 'regional_price',
            'margin', 'min_stock',
            'image', 'is_active', 'created_at', 'updated_at',
            'created_by', 'created_by_name'
        )
        read_only_fields = ('id', 'created_at', 'updated_at', 'created_by', 'company')

    def validate(self, attrs):
        warehouse = attrs.get('warehouse', getattr(self.instance, 'warehouse', None))
        if not warehouse:
            raise serializers.ValidationError({'warehouse': 'Для товара нужно выбрать склад.'})
        return attrs

    def create(self, validated_data):
        validated_data['created_by'] = self.context['request'].user
        validated_data.setdefault('company', get_default_company())
        return super().create(validated_data)


class ProductListSerializer(serializers.ModelSerializer):
    """Simplified serializer for product list"""
    category_name = serializers.CharField(source='category.name', read_only=True)
    warehouse_name = serializers.CharField(source='warehouse.name', read_only=True)
    unit_display = serializers.CharField(source='get_unit_display', read_only=True)

    class Meta:
        model = Product
        fields = (
            'id', 'name', 'sku', 'barcode', 'category_name', 'unit', 'unit_display',
            'warehouse', 'warehouse_name', 'purchase_price', 'selling_price',
            'vip_price', 'regional_price', 'is_active'
        )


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

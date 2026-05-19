from rest_framework import viewsets, status, filters
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated
from django_filters.rest_framework import DjangoFilterBackend
from django.db.models import Sum

from companies.utils import get_default_company
from .models import Category, Product
from .serializers import (
    CategorySerializer,
    CategoryListSerializer,
    ProductSerializer,
    ProductListSerializer,
    ProductDetailSerializer
)
from accounts.permissions import IsManager


def get_company_for_create(request):
    return get_default_company(), None


class CategoryViewSet(viewsets.ModelViewSet):
    """
    ViewSet for Category model

    list: Get list of categories
    create: Create new category
    retrieve: Get category details
    update: Update category
    partial_update: Partially update category
    destroy: Delete category
    """
    queryset = Category.objects.all()
    permission_classes = [IsAuthenticated, IsManager]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_fields = ['company', 'parent', 'is_active']
    search_fields = ['name', 'description']
    ordering_fields = ['name', 'created_at']
    ordering = ['name']

    def get_serializer_class(self):
        if self.action == 'list':
            return CategoryListSerializer
        return CategorySerializer

    def get_queryset(self):
        return Category.objects.all()

    def create(self, request, *args, **kwargs):
        company, error_response = get_company_for_create(request)
        if error_response:
            return error_response

        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        serializer.save(company=company)
        headers = self.get_success_headers(serializer.data)
        return Response(serializer.data, status=status.HTTP_201_CREATED, headers=headers)

    @action(detail=True, methods=['get'])
    def children(self, request, pk=None):
        """Get child categories"""
        category = self.get_object()
        children = category.children.all()
        serializer = CategoryListSerializer(children, many=True)
        return Response(serializer.data)

    @action(detail=True, methods=['get'])
    def products(self, request, pk=None):
        """Get products in this category"""
        category = self.get_object()
        products = category.products.all()
        serializer = ProductListSerializer(products, many=True)
        return Response(serializer.data)


class ProductViewSet(viewsets.ModelViewSet):
    """
    ViewSet for Product model

    list: Get list of products with filtering and search
    create: Create new product
    retrieve: Get product details
    update: Update product
    partial_update: Partially update product
    destroy: Delete product
    low_stock: Get products with low stock
    """
    queryset = Product.objects.all()
    permission_classes = [IsAuthenticated, IsManager]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_fields = ['company', 'category', 'warehouse', 'unit', 'is_active']
    search_fields = ['name', 'sku', 'barcode', 'description']
    ordering_fields = ['name', 'created_at', 'selling_price', 'vip_price', 'regional_price', 'purchase_price']
    ordering = ['name']

    def get_serializer_class(self):
        if self.action == 'list':
            return ProductListSerializer
        elif self.action == 'retrieve':
            return ProductDetailSerializer
        return ProductSerializer

    def get_queryset(self):
        return Product.objects.select_related('category', 'company', 'warehouse', 'created_by')

    def create(self, request, *args, **kwargs):
        company, error_response = get_company_for_create(request)
        if error_response:
            return error_response

        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        serializer.save(company=company)
        headers = self.get_success_headers(serializer.data)
        return Response(serializer.data, status=status.HTTP_201_CREATED, headers=headers)

    @action(detail=False, methods=['get'])
    def low_stock(self, request):
        """Get products with stock below minimum"""
        from warehouses.models import Stock

        products = []
        for product in self.get_queryset():
            total_stock = Stock.objects.filter(
                product=product
            ).aggregate(total=Sum('quantity'))['total'] or 0

            if total_stock < product.min_stock:
                products.append(product)

        serializer = self.get_serializer(products, many=True)
        return Response(serializer.data)

    @action(detail=False, methods=['get'], url_path='by-barcode')
    def by_barcode(self, request):
        """Find a product by exact barcode for scanner-based retail sales."""
        barcode = (request.query_params.get('barcode') or '').strip()
        if not barcode:
            return Response(
                {'barcode': ['Укажите штрих-код.']},
                status=status.HTTP_400_BAD_REQUEST
            )

        product = self.get_queryset().filter(barcode=barcode, is_active=True).first()
        if not product:
            return Response(
                {'detail': 'Товар с таким штрих-кодом не найден.'},
                status=status.HTTP_404_NOT_FOUND
            )

        serializer = ProductDetailSerializer(product, context=self.get_serializer_context())
        data = dict(serializer.data)
        total_stock = product.stocks.aggregate(total=Sum('quantity'))['total'] or 0
        data['total_stock'] = total_stock
        return Response(data)

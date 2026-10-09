from django.db import transaction
from django.db.models import Count, DecimalField, Q, Sum, Value
from django.db.models.functions import Coalesce
from django.http import HttpResponse
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework import filters, status, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from accounts.permissions import (
    IsManager,
    IsManagerOrCashierReadOnly,
    IsManagerOrLogisticsReadOnly,
)
from companies.utils import get_request_company
from utils.api import apply_ordering, apply_search, int_param, paginate_response
from utils.tenancy import CompanyScopedMixin, scope_queryset_to_company
from warehouses.models import Stock, StockMovement, Warehouse

from .barcode_lookup import lookup_with_cache
from .importers import (
    ImportFileError,
    export_products_xlsx,
    import_products,
    read_rows,
    report_to_dict,
    template_xlsx,
)
from .barcodes import next_internal_barcode
from .models import Category, Product
from .serializers import (
    BarcodeReceiveSerializer,
    CategoryListSerializer,
    CategorySerializer,
    ProductDetailSerializer,
    ProductListSerializer,
    ProductSerializer,
)


def get_company_for_create(request):
    """Компания, в которую заводится новый объект — компания автора запроса."""
    company = get_request_company(request)
    if company is None:
        return None, Response(
            {'detail': 'Пользователь не привязан к компании.'},
            status=status.HTTP_400_BAD_REQUEST,
        )
    return company, None


class CategoryViewSet(CompanyScopedMixin, viewsets.ModelViewSet):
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
    # Категории кассиру нужны для поиска товара — но менять их он не может.
    permission_classes = [IsAuthenticated, IsManagerOrCashierReadOnly]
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
        return Category.objects.select_related('parent').annotate(
            products_count=Count('products', filter=Q(products__is_active=True), distinct=True),
        )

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
        category = self.get_scoped_object()
        children = category.children.all()
        is_active = request.query_params.get('is_active')
        if is_active is not None:
            children = children.filter(is_active=is_active.lower() in {'1', 'true', 'yes'})
        children = apply_search(children, request, ['name', 'description'])
        children = apply_ordering(children, request, ['name', 'created_at'], ['name'])
        return paginate_response(request, children, CategoryListSerializer)

    @action(detail=True, methods=['get'])
    def products(self, request, pk=None):
        """Get products in this category"""
        category = self.get_scoped_object()
        products = category.products.all()
        is_active = request.query_params.get('is_active')
        if is_active is None:
            products = products.filter(is_active=True)
        else:
            products = products.filter(is_active=is_active.lower() in {'1', 'true', 'yes'})
        warehouse_id = int_param(request, 'warehouse')
        if warehouse_id:
            products = products.filter(warehouse_id=warehouse_id)
        products = apply_search(products, request, ['name', 'sku', 'barcode', 'description'])
        products = apply_ordering(
            products,
            request,
            ['name', 'created_at', 'selling_price', 'vip_price', 'regional_price', 'purchase_price'],
            ['name'],
        )
        return paginate_response(request, products, ProductListSerializer)


class ProductViewSet(CompanyScopedMixin, viewsets.ModelViewSet):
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
    permission_classes = [IsAuthenticated, IsManagerOrLogisticsReadOnly]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_fields = ['company', 'category', 'warehouse', 'unit', 'is_active']
    search_fields = ['name', 'sku', 'barcode', 'description']
    ordering_fields = [
        'name',
        'created_at',
        'selling_price',
        'vip_price',
        'regional_price',
        'purchase_price',
        'total_stock',
        'reserved_stock',
        'available_stock',
    ]
    ordering = ['name']

    def get_serializer_class(self):
        if self.action == 'list':
            return ProductListSerializer
        if self.action == 'retrieve':
            return ProductDetailSerializer
        return ProductSerializer

    def get_queryset(self):
        warehouse_id = int_param(self.request, 'warehouse')
        is_active = self.request.query_params.get('is_active')
        stock_filter = Q()
        if warehouse_id:
            stock_filter = Q(stocks__warehouse_id=warehouse_id)

        zero = Value(0, output_field=DecimalField(max_digits=12, decimal_places=2))
        queryset = Product.objects.select_related(
            'category',
            'company',
            'warehouse',
            'created_by',
        ).prefetch_related('packages').annotate(
            total_stock=Coalesce(
                Sum('stocks__quantity', filter=stock_filter),
                zero,
            ),
            reserved_stock=Coalesce(
                Sum('stocks__reserved', filter=stock_filter),
                zero,
            ),
            available_stock=Coalesce(
                Sum('stocks__quantity', filter=stock_filter),
                zero,
            ),
        )
        if is_active is None:
            queryset = queryset.filter(is_active=True)
        return queryset

    def create(self, request, *args, **kwargs):
        company, error_response = get_company_for_create(request)
        if error_response:
            return error_response

        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        serializer.save(company=company)
        headers = self.get_success_headers(serializer.data)
        return Response(serializer.data, status=status.HTTP_201_CREATED, headers=headers)

    # ----- импорт / экспорт каталога (Excel) -------------------------------------
    # Файл содержит закупочные цены, поэтому только руководству: кассиру и агенту
    # каталог доступен на чтение, но выгружать его целиком им нельзя.

    XLSX_TYPE = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    MAX_IMPORT_BYTES = 5 * 1024 * 1024

    def _xlsx_response(self, content, filename):
        response = HttpResponse(content, content_type=self.XLSX_TYPE)
        response['Content-Disposition'] = f'attachment; filename="{filename}"'
        return response

    @action(detail=False, methods=['get'], url_path='export', permission_classes=[IsAuthenticated, IsManager])
    def export(self, request):
        """Скачать каталог своей компании в Excel (активные товары, с остатками)."""
        products = scope_queryset_to_company(
            Product.objects.filter(is_active=True).order_by('name'), request.user
        )
        return self._xlsx_response(export_products_xlsx(products), 'products.xlsx')

    @action(detail=False, methods=['get'], url_path='import-template', permission_classes=[IsAuthenticated, IsManager])
    def import_template(self, request):
        """Пример файла для импорта."""
        return self._xlsx_response(template_xlsx(), 'products_template.xlsx')

    @action(detail=False, methods=['post'], url_path='import', permission_classes=[IsAuthenticated, IsManager])
    def import_file(self, request):
        """Загрузить товары из Excel. ``dry_run=true`` — только показать, что произойдёт.

        multipart/form-data: ``file`` (.xlsx, до 5 МБ), ``warehouse`` (необязателен, если склад
        у компании один), ``dry_run``, ``update_existing``, ``include_placeholders``.
        """
        company, error_response = get_company_for_create(request)
        if error_response:
            return error_response

        upload = request.FILES.get('file')
        if upload is None:
            return Response({'file': ['Прикрепите файл Excel (.xlsx).']}, status=status.HTTP_400_BAD_REQUEST)
        if not upload.name.lower().endswith('.xlsx'):
            return Response({'file': ['Поддерживается только формат .xlsx.']}, status=status.HTTP_400_BAD_REQUEST)
        if upload.size > self.MAX_IMPORT_BYTES:
            return Response({'file': ['Файл больше 5 МБ.']}, status=status.HTTP_400_BAD_REQUEST)

        warehouses = Warehouse.objects.filter(company=company)
        warehouse_id = request.data.get('warehouse')
        if warehouse_id:
            try:
                warehouse = warehouses.filter(pk=int(warehouse_id)).first()
            except (TypeError, ValueError):
                warehouse = None
            if warehouse is None:
                return Response({'warehouse': ['Склад не найден.']}, status=status.HTTP_400_BAD_REQUEST)
        elif warehouses.count() == 1:
            warehouse = warehouses.get()
        else:
            return Response({'warehouse': ['Выберите склад.']}, status=status.HTTP_400_BAD_REQUEST)

        def flag(name):
            return str(request.data.get(name, '')).lower() in {'1', 'true', 'yes', 'on'}

        try:
            rows, read_errors = read_rows(upload)
            report = import_products(
                rows, company=company, warehouse=warehouse, created_by=request.user,
                update_existing=flag('update_existing'),
                include_placeholders=flag('include_placeholders'),
                dry_run=flag('dry_run'), read_errors=read_errors,
            )
        except ImportFileError as exc:
            return Response({'file': [str(exc)]}, status=status.HTTP_400_BAD_REQUEST)

        return Response(report_to_dict(report), status=status.HTTP_200_OK)

    def destroy(self, request, *args, **kwargs):
        product = self.get_object()
        if not product.is_active:
            return Response(status=status.HTTP_204_NO_CONTENT)

        product.is_active = False
        product.save(update_fields=['is_active', 'updated_at'])
        product.packages.filter(is_active=True).update(is_active=False)
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=False, methods=['get'])
    def low_stock(self, request):
        """Get products with stock below minimum"""
        from warehouses.models import Stock

        products = []
        for product in self.get_queryset():
            total_stock = Stock.objects.filter(product=product).aggregate(total=Sum('quantity'))['total'] or 0

            if total_stock < product.min_stock:
                products.append(product)
        products_qs = Product.objects.filter(id__in=[product.id for product in products])
        warehouse_id = int_param(request, 'warehouse')
        if warehouse_id:
            products_qs = products_qs.filter(warehouse_id=warehouse_id)
        products_qs = apply_search(products_qs, request, ['name', 'sku', 'barcode', 'description'])
        products_qs = apply_ordering(
            products_qs,
            request,
            ['name', 'created_at', 'selling_price', 'vip_price', 'regional_price', 'purchase_price'],
            ['name'],
        )
        return paginate_response(
            request,
            products_qs,
            ProductListSerializer,
            context=self.get_serializer_context(),
        )

    @action(detail=False, methods=['post'], url_path='generate-barcode')
    def generate_barcode(self, request):
        """Свободный внутренний штрихкод (EAN-13) для товара, у которого своего кода нет.

        Не занимает номер: пока товар с этим кодом не сохранён, повторный вызов вернёт тот же
        код. Дубль при одновременном создании ловит проверка штрихкода при сохранении товара.
        """
        company, error_response = get_company_for_create(request)
        if error_response:
            return error_response

        try:
            barcode = next_internal_barcode(company)
        except OverflowError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response({'barcode': barcode})

    @action(detail=False, methods=['get'], url_path='by-barcode')
    def by_barcode(self, request):
        """Find a product by scanned barcode (product or package) for scanner flows.

        The barcode may belong to the product itself or to one of its packages.
        Returns the product with its per-warehouse stock so the operator can pick
        where to write the quantity off. Pass ``warehouse`` to narrow the stock
        breakdown to a single warehouse.
        """
        barcode = (request.query_params.get('barcode') or '').strip()
        if not barcode:
            return Response(
                {'barcode': ['Укажите штрих-код.']},
                status=status.HTTP_400_BAD_REQUEST,
            )

        product, package, weight_kg = Product.find_by_barcode(barcode)
        if not product:
            # Not in the catalog — ask the external barcode databases for the name so
            # the operator can create the card without typing it. The 404 status and
            # `detail` are kept intact: old clients keep working, new ones read `external`.
            info, cached = lookup_with_cache(barcode)
            return Response(
                {
                    'detail': 'Товар с таким штрих-кодом не найден.',
                    'barcode': barcode,
                    'external': (
                        {**info.as_dict(), 'cached': cached} if info is not None else None
                    ),
                },
                status=status.HTTP_404_NOT_FOUND,
            )

        serializer = ProductDetailSerializer(product, context=self.get_serializer_context())
        data = dict(serializer.data)

        stocks = product.stocks.select_related('warehouse')
        warehouse_id = int_param(request, 'warehouse')
        if warehouse_id:
            stocks = stocks.filter(warehouse_id=warehouse_id)

        data['matched'] = 'product' if not package and not weight_kg else ('package' if package else 'weight')
        data['matched_barcode'] = barcode
        data['matched_package'] = (
            {
                'id': package.id,
                'name': package.name,
                'barcode': package.barcode,
                'units_count': package.units_count,
            }
            if package
            else None
        )
        data['is_weight_barcode'] = weight_kg is not None
        data['weight_kg'] = str(weight_kg) if weight_kg is not None else None
        data['total_stock'] = product.stocks.aggregate(total=Sum('quantity'))['total'] or 0
        data['stock_by_warehouse'] = [
            {
                'warehouse': stock.warehouse_id,
                'warehouse_name': stock.warehouse.name,
                'quantity': stock.quantity,
                'reserved': stock.reserved,
                'available': stock.available,
            }
            for stock in stocks
        ]
        return Response(data)

    @action(detail=False, methods=['post'], url_path='barcode-receive')
    def barcode_receive(self, request):
        """Receive goods by a scanned barcode, creating the product card if needed.

        Known barcode: only the quantity is required. Unknown barcode: the name is
        pulled from the external databases (see :mod:`products.barcode_lookup`) and
        the operator adds the prices. Both cases end with an ``in`` stock movement,
        the same one ``/stocks/scan/`` writes.
        """
        serializer = BarcodeReceiveSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        product = data['product']
        package = data['package']
        warehouse = data['warehouse_obj']
        created = product is None

        with transaction.atomic():
            if created:
                company = get_request_company(request)
                fields = dict(
                    name=data['name'],
                    barcode=data['barcode'],
                    category=data.get('category_obj'),
                    warehouse=warehouse,
                    unit=data.get('unit', 'pcs'),
                    purchase_price=data['purchase_price'],
                    selling_price=data['selling_price'],
                    image_url=data.get('image_url', ''),
                )
                # Имя занято «удалённым» товаром — возрождаем из архива, а не плодим
                # дубль (иначе unique_together (name, company) даст 500).
                product = Product.archived_with_name(data['name'], company)
                if product is not None:
                    for attr, value in fields.items():
                        setattr(product, attr, value)
                    product.is_active = True
                    product.created_by = request.user
                    product.save()
                else:
                    product = Product.objects.create(
                        sku=self._sku_from_barcode(data['barcode']),
                        company=company,
                        created_by=request.user,
                        **fields,
                    )

            # A package barcode carries several base units.
            base_quantity = data['quantity'] * package.units_count if package else data['quantity']

            stock, _ = Stock.objects.select_for_update().get_or_create(
                product=product,
                warehouse=warehouse,
            )
            stock.quantity += base_quantity
            stock.save(update_fields=['quantity', 'updated_at'])

            note = f'Приёмка по штрих-коду {data["barcode"]}.'
            if created:
                note = f'{note} Товар заведён при сканировании.'
            if package:
                note = f'{note} Упаковка "{package.name}" x{data["quantity"]}.'
            if data.get('note'):
                note = f'{note} {data["note"]}'

            StockMovement.objects.create(
                product=product,
                warehouse=warehouse,
                movement_type='in',
                quantity=base_quantity,
                reference_type='barcode_scan',
                reference_id=stock.id,
                note=note,
                created_by=request.user,
            )

        serializer = ProductDetailSerializer(product, context=self.get_serializer_context())
        return Response(
            {
                'detail': 'Товар заведён и принят на склад.' if created else 'Товар принят на склад.',
                'created': created,
                'received_quantity': base_quantity,
                'stock_quantity': stock.quantity,
                'product': serializer.data,
            },
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )

    @staticmethod
    def _sku_from_barcode(barcode):
        """Build a free SKU out of the barcode: EAN-03010032, EAN-03010032-2, ..."""
        base = f'EAN-{barcode[-8:]}'
        sku = base
        counter = 1
        while Product.objects.filter(sku=sku).exists():
            counter += 1
            sku = f'{base}-{counter}'
        return sku

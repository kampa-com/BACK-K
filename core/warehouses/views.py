from decimal import Decimal

from django.db import IntegrityError, transaction
from django.db.models import Sum
from django.db.models.deletion import ProtectedError
from django.utils import timezone
from rest_framework import viewsets, filters, status
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated
from rest_framework.views import APIView
from django_filters.rest_framework import DjangoFilterBackend
from utils.api import apply_date_range, apply_ordering, apply_param_search, apply_search, int_param, paginate_response
from utils.tenancy import CompanyScopedMixin, scope_queryset_to_company

from purchases.models import Purchase
from sales.models import Sale
from .models import Warehouse, Stock, StockMovement
from .history import apply_stock_movement_balances, apply_stock_snapshot
from .serializers import (
    WarehouseSerializer,
    StockSerializer,
    StockListSerializer,
    StockMovementSerializer,
    StockAdjustmentSerializer,
    StockBulkAdjustmentSerializer,
    StockScanSerializer,
)
from accounts.permissions import (
    IsManager,
    IsManagerOrLogisticsReadOnly,
    IsManagerWarehouseAgentReadOnly,
    IsNotCashier,
)
from utils.helpers import get_date_range


def parse_warehouse_dates(request):
    start_date = request.query_params.get('start_date')
    end_date = request.query_params.get('end_date')
    period = request.query_params.get('period')

    if start_date and end_date:
        return start_date, end_date

    if period:
        return get_date_range(period)

    return get_date_range('today')


def decimal_str(value):
    if value is None:
        value = Decimal('0.00')
    return f'{Decimal(value):.2f}'


def current_month_range():
    today = timezone.localdate()
    return today.replace(day=1), today


def apply_stock_movement_filters(queryset, request):
    product_id = request.query_params.get('product')
    if product_id:
        queryset = queryset.filter(product_id=product_id)

    warehouse_id = int_param(request, 'warehouse')
    if warehouse_id:
        queryset = queryset.filter(warehouse_id=warehouse_id)

    movement_type = request.query_params.get('movement_type')
    if movement_type:
        queryset = queryset.filter(movement_type=movement_type)

    reference_type = request.query_params.get('reference_type')
    if reference_type:
        queryset = queryset.filter(reference_type=reference_type)

    created_by = request.query_params.get('created_by')
    if created_by:
        queryset = queryset.filter(created_by_id=created_by)

    queryset = apply_param_search(
        queryset,
        request,
        {
            'product_name': ['product__name', 'product__sku'],
            'warehouse_name': ['warehouse__name'],
            'user': ['created_by__first_name', 'created_by__last_name', 'created_by__email'],
            'reference': ['reference_type', 'note'],
            'note': ['note'],
        },
    )
    queryset = apply_date_range(queryset, request, 'created_at__date')
    queryset = apply_search(
        queryset,
        request,
        [
            'product__name',
            'product__sku',
            'warehouse__name',
            'reference_type',
            'note',
            'created_by__first_name',
            'created_by__last_name',
            'created_by__email',
        ],
    )
    return apply_ordering(
        queryset,
        request,
        ['created_at', 'quantity', 'product__name', 'warehouse__name'],
        ['-created_at'],
    )


class WarehouseViewSet(CompanyScopedMixin, viewsets.ModelViewSet):
    """
    ViewSet for Warehouse model

    list: Get list of warehouses
    create: Create new warehouse
    retrieve: Get warehouse details
    update: Update warehouse
    partial_update: Partially update warehouse
    destroy: Delete warehouse
    stocks: Get stocks in warehouse
    """
    queryset = Warehouse.objects.all()
    serializer_class = WarehouseSerializer
    permission_classes = [IsAuthenticated, IsManagerOrLogisticsReadOnly]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_fields = ['company', 'is_active']
    search_fields = ['name', 'address']
    ordering_fields = ['name', 'created_at']
    ordering = ['name']

    def get_queryset(self):
        return Warehouse.objects.all()

    def perform_create(self, serializer):
        self._save_unique_name(serializer)

    def perform_update(self, serializer):
        self._save_unique_name(serializer)

    def _save_unique_name(self, serializer):
        """Сохранение с защитой от гонки на уникальном названии.

        validate() ловит обычный дубль, но два одновременных запроса (двойной клик
        «Сохранить») оба проходят проверку, и второй упирался в unique_together → 500.
        """
        try:
            with transaction.atomic():
                serializer.save()
        except IntegrityError:
            raise ValidationError({'name': 'Склад с таким названием уже существует.'})

    def destroy(self, request, *args, **kwargs):
        """Пустой склад удаляется, склад с товарами или документами уходит в архив.

        PROTECT-связи (Product.warehouse, продажи, закупки) не дают удалить склад, а
        терять историю нельзя, поэтому такой склад просто делаем неактивным.
        """
        warehouse = self.get_object()
        try:
            with transaction.atomic():
                warehouse.delete()
        except ProtectedError:
            if warehouse.is_active:
                warehouse.is_active = False
                warehouse.save(update_fields=['is_active'])
            return Response(
                {
                    'archived': True,
                    'detail': (
                        'Склад нельзя удалить: к нему привязаны товары или документы '
                        '(продажи, закупки). Он перенесён в архив (неактивен).'
                    ),
                },
                status=status.HTTP_200_OK,
            )
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=True, methods=['get'])
    def stocks(self, request, pk=None):
        """Get stocks in this warehouse"""
        warehouse = self.get_scoped_object()
        stocks = warehouse.stocks.select_related('product')
        as_of_date = request.query_params.get('date')
        product_id = request.query_params.get('product')
        if product_id:
            stocks = stocks.filter(product_id=product_id)
        stocks = apply_search(stocks, request, ['product__name', 'product__sku'])
        stocks = apply_ordering(stocks, request, ['quantity', 'updated_at', 'product__name'], ['-updated_at'])
        stocks = apply_stock_snapshot(stocks, as_of_date)
        return paginate_response(request, stocks, StockListSerializer)

    @action(detail=True, methods=['get'])
    def movements(self, request, pk=None):
        """Get stock movements for this warehouse"""
        warehouse = self.get_scoped_object()
        movements = warehouse.movements.select_related('product', 'created_by')
        movements = apply_stock_movement_filters(movements, request)
        page = self.paginator.paginate_queryset(movements, request, view=self)
        if page is not None:
            apply_stock_movement_balances(page)
            serializer = StockMovementSerializer(page, many=True)
            return self.paginator.get_paginated_response(serializer.data)
        apply_stock_movement_balances(movements)
        serializer = StockMovementSerializer(movements, many=True)
        return Response(serializer.data)


class StockViewSet(CompanyScopedMixin, viewsets.ModelViewSet):
    """
    ViewSet for Stock model

    list: Get list of stocks
    retrieve: Get stock details
    update: Update stock quantity
    partial_update: Partially update stock
    """
    company_field = 'warehouse__company'
    queryset = Stock.objects.all()
    permission_classes = [IsAuthenticated, IsManagerWarehouseAgentReadOnly]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_fields = ['warehouse', 'product']
    search_fields = ['product__name', 'product__sku']
    ordering_fields = ['quantity', 'updated_at']
    ordering = ['-updated_at']

    def get_serializer_class(self):
        if self.action == 'list':
            return StockListSerializer
        if self.action == 'create_or_adjust':
            return StockBulkAdjustmentSerializer
        if self.action == 'adjust':
            return StockAdjustmentSerializer
        if self.action == 'scan':
            return StockScanSerializer
        return StockSerializer

    def get_queryset(self):
        return Stock.objects.select_related('product', 'warehouse')

    def list(self, request, *args, **kwargs):
        queryset = self.filter_queryset(self.get_queryset())
        queryset = apply_stock_snapshot(queryset, request.query_params.get('date'))
        return paginate_response(request, queryset, StockListSerializer)

    def retrieve(self, request, *args, **kwargs):
        stock = self.get_object()
        apply_stock_snapshot([stock], request.query_params.get('date'))
        serializer = self.get_serializer(stock)
        return Response(serializer.data)

    def _apply_stock_adjustment(self, stock, validated_data, user):
        old_quantity = stock.quantity
        old_reserved = stock.reserved
        note = validated_data.pop('note', '')

        quantity = validated_data.get('quantity', old_quantity)
        reserved = validated_data.get('reserved', old_reserved)
        quantity_delta = quantity - old_quantity

        with transaction.atomic():
            stock.quantity = quantity
            stock.reserved = reserved
            stock.save(update_fields=['quantity', 'reserved', 'updated_at'])

            if quantity != old_quantity or reserved != old_reserved:
                self._create_adjustment_movement(
                    stock=stock,
                    quantity_delta=quantity_delta,
                    old_quantity=old_quantity,
                    old_reserved=old_reserved,
                    note=note,
                    user=user,
                )

        return stock

    def _create_adjustment_movement(self, stock, quantity_delta, old_quantity, old_reserved, note, user):
        change_note = (
            f'Ручная корректировка остатка. Было: qty={old_quantity}, reserved={old_reserved}. '
            f'Стало: qty={stock.quantity}, reserved={stock.reserved}.'
        )
        if note:
            change_note = f'{change_note} {note}'

        StockMovement.objects.create(
            product=stock.product,
            warehouse=stock.warehouse,
            movement_type='adjustment',
            quantity=abs(quantity_delta),
            reference_type='manual_adjustment',
            reference_id=stock.id,
            note=change_note,
            created_by=user,
        )

    def update(self, request, *args, **kwargs):
        partial = kwargs.pop('partial', False)
        instance = self.get_object()
        serializer = self.get_serializer(instance, data=request.data, partial=partial)
        serializer.is_valid(raise_exception=True)
        stock = self._apply_stock_adjustment(instance, dict(serializer.validated_data), request.user)
        response_serializer = StockSerializer(stock, context=self.get_serializer_context())
        return Response(response_serializer.data)

    def partial_update(self, request, *args, **kwargs):
        kwargs['partial'] = True
        return self.update(request, *args, **kwargs)

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        stock = serializer.save()

        if stock.quantity != 0 or stock.reserved != 0:
            self._create_adjustment_movement(
                stock=stock,
                quantity_delta=stock.quantity,
                old_quantity=Decimal('0.00'),
                old_reserved=Decimal('0.00'),
                note=request.data.get('note', 'Начальная установка остатка.'),
                user=request.user,
            )

        headers = self.get_success_headers(serializer.data)
        response_serializer = StockSerializer(stock, context=self.get_serializer_context())
        return Response(response_serializer.data, status=status.HTTP_201_CREATED, headers=headers)

    @action(detail=True, methods=['post'])
    def adjust(self, request, pk=None):
        """Manually adjust stock without sale or purchase."""
        stock = self.get_object()
        serializer = self.get_serializer(data=request.data, context={'stock': stock, 'request': request})
        serializer.is_valid(raise_exception=True)
        self._apply_stock_adjustment(stock, dict(serializer.validated_data), request.user)
        response_serializer = StockSerializer(stock, context=self.get_serializer_context())
        return Response({
            'detail': 'Остаток скорректирован.',
            'stock': response_serializer.data,
        })

    @action(detail=False, methods=['post'], url_path='adjust')
    def create_or_adjust(self, request):
        """Create missing stock row for a new product or adjust an existing one."""
        serializer = self.get_serializer(data=request.data, context={'request': request})
        serializer.is_valid(raise_exception=True)

        stock, _ = Stock.objects.get_or_create(
            product=serializer.validated_data['product'],
            warehouse=serializer.validated_data['warehouse_obj'],
        )
        validated_data = {
            'quantity': serializer.validated_data.get('quantity', stock.quantity),
            'reserved': serializer.validated_data.get('reserved', stock.reserved),
            'note': serializer.validated_data.get('note', ''),
        }
        self._apply_stock_adjustment(stock, validated_data, request.user)

        response_serializer = StockSerializer(stock, context=self.get_serializer_context())
        return Response({
            'detail': 'Остаток скорректирован.',
            'stock': response_serializer.data,
        })

    @action(detail=False, methods=['post'])
    def scan(self, request):
        """Apply an in/out stock movement from a scanned barcode.

        Resolves the barcode to a product (or package), then writes the quantity
        off the given warehouse ('out', the default) or adds it ('in'). This is
        the write step of the scanner flow; use ``/products/by-barcode/`` to look
        the product up first.
        """
        serializer = self.get_serializer(data=request.data, context={'request': request})
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        product = data['product']
        package = data['package']
        warehouse = data['warehouse_obj']
        base_quantity = data['base_quantity']
        operation = data['operation']
        note = data.get('note', '')

        with transaction.atomic():
            stock, _ = Stock.objects.select_for_update().get_or_create(
                product=product,
                warehouse=warehouse,
            )

            if operation == 'out':
                if stock.available < base_quantity:
                    return Response(
                        {
                            'detail': (
                                f'Недостаточно остатка для списания товара "{product.name}". '
                                f'Доступно: {decimal_str(stock.available)}, требуется: {decimal_str(base_quantity)}.'
                            )
                        },
                        status=status.HTTP_400_BAD_REQUEST,
                    )
                stock.quantity -= base_quantity
                movement_type = 'out'
            else:
                stock.quantity += base_quantity
                movement_type = 'in'

            stock.save(update_fields=['quantity', 'updated_at'])

            scan_note = f'Сканирование штрих-кода {data["barcode"]}.'
            if package:
                scan_note = f'{scan_note} Упаковка "{package.name}" x{decimal_str(data["quantity"])}.'
            if note:
                scan_note = f'{scan_note} {note}'

            StockMovement.objects.create(
                product=product,
                warehouse=warehouse,
                movement_type=movement_type,
                quantity=base_quantity,
                reference_type='barcode_scan',
                reference_id=stock.id,
                note=scan_note,
                created_by=request.user,
            )

        response_serializer = StockSerializer(stock, context=self.get_serializer_context())
        return Response({
            'detail': 'Остаток обновлён по штрих-коду.',
            'operation': operation,
            'scanned_quantity': decimal_str(data['quantity']),
            'base_quantity': decimal_str(base_quantity),
            'stock': response_serializer.data,
        })


class StockMovementViewSet(CompanyScopedMixin, viewsets.ReadOnlyModelViewSet):
    """
    ViewSet for StockMovement model (Read-only)

    list: Get list of stock movements
    retrieve: Get stock movement details
    """
    company_field = 'warehouse__company'
    queryset = StockMovement.objects.all()
    serializer_class = StockMovementSerializer
    permission_classes = [IsAuthenticated, IsManager]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_fields = ['warehouse', 'product', 'movement_type', 'reference_type', 'created_by']
    search_fields = [
        'product__name', 'product__sku', 'warehouse__name',
        'reference_type', 'note',
        'created_by__first_name', 'created_by__last_name', 'created_by__email',
    ]
    ordering_fields = ['created_at', 'quantity', 'product__name', 'warehouse__name']
    ordering = ['-created_at']

    def get_queryset(self):
        return StockMovement.objects.select_related('product', 'warehouse', 'created_by')

    def list(self, request, *args, **kwargs):
        # Свой набор фильтров идёт мимо filter_queryset(), где живёт изоляция
        # арендаторов, поэтому сужаем компанию здесь явно — иначе список отдавал
        # движения чужих складов.
        queryset = scope_queryset_to_company(self.get_queryset(), request.user, self.company_field)
        queryset = apply_stock_movement_filters(queryset, request)
        page = self.paginate_queryset(queryset)
        if page is not None:
            apply_stock_movement_balances(page)
            serializer = self.get_serializer(page, many=True)
            return self.get_paginated_response(serializer.data)

        apply_stock_movement_balances(queryset)
        serializer = self.get_serializer(queryset, many=True)
        return Response(serializer.data)

    def retrieve(self, request, *args, **kwargs):
        movement = self.get_object()
        apply_stock_movement_balances([movement])
        serializer = self.get_serializer(movement)
        return Response(serializer.data)


class WarehouseWorkerDashboardView(APIView):
    # Рабочее место кладовщика — кассиру там делать нечего.
    permission_classes = [IsAuthenticated, IsNotCashier]

    def get(self, request):
        start_date, end_date = parse_warehouse_dates(request)
        warehouse_id = int_param(request, 'warehouse')
        today = timezone.localdate()
        month_start, month_end = current_month_range()

        # APIView не проходит через CompanyScopedMixin, поэтому изоляцию
        # арендаторов проставляем руками: иначе кладовщик видел бы приходы,
        # закупки и отгрузки чужих компаний.
        def own(queryset, company_field='company'):
            return scope_queryset_to_company(queryset, request.user, company_field)

        movements = own(
            StockMovement.objects.filter(created_at__date__range=(start_date, end_date)).select_related(
                'product', 'warehouse', 'created_by'
            ),
            'warehouse__company',
        )
        purchases = own(
            Purchase.objects.filter(date__range=(start_date, end_date)).select_related('supplier', 'warehouse')
        )
        sales = own(Sale.objects.filter(date__range=(start_date, end_date)).select_related('customer', 'warehouse'))
        stocks = own(Stock.objects.select_related('product', 'warehouse'), 'warehouse__company')
        dashboard_purchases = own(Purchase.objects.all())
        dashboard_sales = own(Sale.objects.all())

        if warehouse_id:
            movements = movements.filter(warehouse_id=warehouse_id)
            purchases = purchases.filter(warehouse_id=warehouse_id)
            sales = sales.filter(warehouse_id=warehouse_id)
            stocks = stocks.filter(warehouse_id=warehouse_id)
            dashboard_purchases = dashboard_purchases.filter(warehouse_id=warehouse_id)
            dashboard_sales = dashboard_sales.filter(warehouse_id=warehouse_id)

        incoming_qty = movements.filter(movement_type='in').aggregate(total=Sum('quantity'))['total'] or Decimal('0.00')
        outgoing_qty = movements.filter(movement_type='out').aggregate(total=Sum('quantity'))['total'] or Decimal('0.00')

        low_stock = []
        for stock in stocks:
            if stock.quantity < stock.product.min_stock:
                low_stock.append({
                    'stock_id': stock.id,
                    'product_id': stock.product_id,
                    'product_name': stock.product.name,
                    'warehouse_id': stock.warehouse_id,
                    'warehouse_name': stock.warehouse.name,
                    'quantity': decimal_str(stock.quantity),
                    'min_stock': decimal_str(stock.product.min_stock),
                    'available': decimal_str(stock.available),
                })

        recent_receipts = [
            {
                'movement_id': movement.id,
                'date': movement.created_at.isoformat(),
                'product_id': movement.product_id,
                'product_name': movement.product.name,
                'warehouse_id': movement.warehouse_id,
                'warehouse_name': movement.warehouse.name,
                'quantity': decimal_str(movement.quantity),
                'reference_type': movement.reference_type,
                'reference_id': movement.reference_id,
                'note': movement.note,
            }
            for movement in movements.filter(movement_type='in').order_by('-created_at')[:20]
        ]

        pending_purchases = [
            {
                'purchase_id': purchase.id,
                'number': purchase.number,
                'date': str(purchase.date),
                'supplier_name': purchase.supplier.name,
                'warehouse_name': purchase.warehouse.name,
                'status': purchase.status,
                'total_amount': decimal_str(purchase.total_amount),
            }
            for purchase in purchases.filter(status__in=['confirmed', 'assigned', 'in_transit', 'arrived']).order_by('-date', '-created_at')[:20]
        ]

        pending_shipments = [
            {
                'sale_id': sale.id,
                'number': sale.number,
                'date': str(sale.date),
                'customer_name': sale.customer.name,
                'warehouse_name': sale.warehouse.name,
                'status': sale.status,
                'total_amount': decimal_str(sale.total_amount),
            }
            for sale in sales.filter(status='draft').order_by('-date', '-created_at')[:20]
        ]

        return Response({
            'start_date': str(start_date),
            'end_date': str(end_date),
            'purchases': {
                'ready_for_receiving': dashboard_purchases.filter(status='arrived').count(),
                'received_today': dashboard_purchases.filter(status='received', received_at__date=today).count(),
                'received_month': dashboard_purchases.filter(
                    status='received',
                    received_at__date__range=(month_start, month_end),
                ).count(),
            },
            'sales': {
                'warehouse_queue': dashboard_sales.filter(status='confirmed').count(),
                'unloaded_today': dashboard_sales.filter(unloaded_at__date=today).count(),
                'pickup_payment_waiting': dashboard_sales.filter(
                    delivery_responsible_type='pickup',
                    status='delivered',
                ).count(),
            },
            'summary': {
                'incoming_quantity': decimal_str(incoming_qty),
                'outgoing_quantity': decimal_str(outgoing_qty),
                'incoming_documents_count': purchases.filter(status__in=['confirmed', 'received', 'completed']).count(),
                'outgoing_documents_count': sales.filter(status__in=['confirmed', 'shipped', 'completed']).count(),
                'pending_receipts_count': len(pending_purchases),
                'pending_shipments_count': len(pending_shipments),
                'low_stock_count': len(low_stock),
            },
            'recent_receipts': recent_receipts,
            'pending_receipts': pending_purchases,
            'pending_shipments': pending_shipments,
            'low_stock': low_stock[:20],
        })


class WarehouseWorkerReceiptsView(APIView):
    # Приёмка склада — кассиру там делать нечего.
    permission_classes = [IsAuthenticated, IsNotCashier]

    def get(self, request):
        start_date, end_date = parse_warehouse_dates(request)
        warehouse_id = int_param(request, 'warehouse')

        # См. WarehouseWorkerDashboardView: APIView изолируем вручную.
        movements = scope_queryset_to_company(
            StockMovement.objects.filter(
                movement_type='in',
                created_at__date__range=(start_date, end_date)
            ).select_related('product', 'warehouse', 'created_by'),
            request.user,
            'warehouse__company',
        )

        if warehouse_id:
            movements = movements.filter(warehouse_id=warehouse_id)

        grouped = (
            movements.values('product_id', 'product__name', 'warehouse_id', 'warehouse__name')
            .annotate(total_quantity=Sum('quantity'))
            .order_by('-total_quantity', 'product__name')
        )

        return Response({
            'start_date': str(start_date),
            'end_date': str(end_date),
            'summary': {
                'total_quantity': decimal_str(movements.aggregate(total=Sum('quantity'))['total'] or Decimal('0.00')),
                'movements_count': movements.count(),
                'products_count': len(grouped),
            },
            'by_product': [
                {
                    'product_id': row['product_id'],
                    'product_name': row['product__name'],
                    'warehouse_id': row['warehouse_id'],
                    'warehouse_name': row['warehouse__name'],
                    'total_quantity': decimal_str(row['total_quantity']),
                }
                for row in grouped
            ],
            'movements': [
                {
                    'movement_id': movement.id,
                    'date': movement.created_at.isoformat(),
                    'product_id': movement.product_id,
                    'product_name': movement.product.name,
                    'warehouse_id': movement.warehouse_id,
                    'warehouse_name': movement.warehouse.name,
                    'quantity': decimal_str(movement.quantity),
                    'reference_type': movement.reference_type,
                    'reference_id': movement.reference_id,
                    'note': movement.note,
                    'created_by_name': movement.created_by.get_full_name() if movement.created_by else '',
                }
                for movement in movements.order_by('-created_at')[:100]
            ],
        })

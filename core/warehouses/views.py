from decimal import Decimal

from django.db.models import Sum
from django.utils import timezone
from rest_framework import viewsets, filters
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated
from rest_framework.views import APIView
from django_filters.rest_framework import DjangoFilterBackend

from purchases.models import Purchase
from sales.models import Sale
from .models import Warehouse, Stock, StockMovement
from .serializers import (
    WarehouseSerializer,
    StockSerializer,
    StockListSerializer,
    StockMovementSerializer
)
from accounts.permissions import IsManager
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


class WarehouseViewSet(viewsets.ModelViewSet):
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
    permission_classes = [IsAuthenticated, IsManager]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_fields = ['company', 'is_active']
    search_fields = ['name', 'address']
    ordering_fields = ['name', 'created_at']
    ordering = ['name']

    def get_queryset(self):
        return Warehouse.objects.all()

    @action(detail=True, methods=['get'])
    def stocks(self, request, pk=None):
        """Get stocks in this warehouse"""
        warehouse = self.get_object()
        stocks = warehouse.stocks.select_related('product')
        serializer = StockListSerializer(stocks, many=True)
        return Response(serializer.data)

    @action(detail=True, methods=['get'])
    def movements(self, request, pk=None):
        """Get stock movements for this warehouse"""
        warehouse = self.get_object()
        movements = warehouse.movements.select_related('product', 'created_by').order_by('-created_at')[:50]
        serializer = StockMovementSerializer(movements, many=True)
        return Response(serializer.data)


class StockViewSet(viewsets.ModelViewSet):
    """
    ViewSet for Stock model

    list: Get list of stocks
    retrieve: Get stock details
    update: Update stock quantity
    partial_update: Partially update stock
    """
    queryset = Stock.objects.all()
    permission_classes = [IsAuthenticated, IsManager]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_fields = ['warehouse', 'product']
    search_fields = ['product__name', 'product__sku']
    ordering_fields = ['quantity', 'updated_at']
    ordering = ['-updated_at']

    def get_serializer_class(self):
        if self.action == 'list':
            return StockListSerializer
        return StockSerializer

    def get_queryset(self):
        return Stock.objects.select_related('product', 'warehouse')


class StockMovementViewSet(viewsets.ReadOnlyModelViewSet):
    """
    ViewSet for StockMovement model (Read-only)

    list: Get list of stock movements
    retrieve: Get stock movement details
    """
    queryset = StockMovement.objects.all()
    serializer_class = StockMovementSerializer
    permission_classes = [IsAuthenticated, IsManager]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_fields = ['warehouse', 'product', 'movement_type', 'reference_type']
    search_fields = ['product__name', 'note']
    ordering_fields = ['created_at']
    ordering = ['-created_at']

    def get_queryset(self):
        return StockMovement.objects.select_related('product', 'warehouse', 'created_by')


class WarehouseWorkerDashboardView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        start_date, end_date = parse_warehouse_dates(request)
        warehouse_id = request.query_params.get('warehouse')
        today = timezone.localdate()
        month_start, month_end = current_month_range()

        movements = StockMovement.objects.filter(created_at__date__range=(start_date, end_date)).select_related(
            'product', 'warehouse', 'created_by'
        )
        purchases = Purchase.objects.filter(date__range=(start_date, end_date)).select_related('supplier', 'warehouse')
        sales = Sale.objects.filter(date__range=(start_date, end_date)).select_related('customer', 'warehouse')
        stocks = Stock.objects.select_related('product', 'warehouse')
        dashboard_purchases = Purchase.objects.all()
        dashboard_sales = Sale.objects.all()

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
    permission_classes = [IsAuthenticated]

    def get(self, request):
        start_date, end_date = parse_warehouse_dates(request)
        warehouse_id = request.query_params.get('warehouse')

        movements = StockMovement.objects.filter(
            movement_type='in',
            created_at__date__range=(start_date, end_date)
        ).select_related('product', 'warehouse', 'created_by')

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

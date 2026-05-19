from rest_framework import viewsets, status, filters
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated
from django_filters.rest_framework import DjangoFilterBackend
from django.utils import timezone

from accounts.models import User
from accounts.permissions import IsLogisticsStaff
from purchases.models import Purchase, PurchaseItem
from purchases.serializers import (
    PurchaseSerializer,
    PurchaseListSerializer,
    PurchaseItemSerializer,
    PurchaseInvoiceSerializer,
    DeliveryStatusSerializer,
    AssignDriverSerializer,
)


MANAGER_ROLES = {'super_admin', 'company_admin', 'manager'}
WAREHOUSE_RECEIVER_ROLES = {'super_admin', 'company_admin', 'manager', 'warehouse_worker'}


class PurchaseViewSet(viewsets.ModelViewSet):
    """
    ViewSet for Purchase model
    """
    queryset = Purchase.objects.all()
    permission_classes = [IsAuthenticated, IsLogisticsStaff]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_fields = ['company', 'supplier', 'warehouse', 'assigned_driver', 'status', 'on_credit']
    search_fields = ['number', 'supplier__name', 'note', 'warehouse_note']
    ordering_fields = ['date', 'created_at', 'total_amount']
    ordering = ['-date', '-created_at']

    def get_serializer_class(self):
        if self.action == 'list':
            return PurchaseListSerializer
        return PurchaseSerializer

    def get_queryset(self):
        queryset = Purchase.objects.select_related(
            'supplier', 'warehouse', 'company', 'created_by', 'assigned_driver', 'received_by'
        ).prefetch_related('items__product')
        if self.request.user.role == 'driver':
            return queryset.filter(assigned_driver=self.request.user)
        return queryset

    @action(detail=True, methods=['get'])
    def invoice(self, request, pk=None):
        """Get printable supply invoice data for this purchase."""
        purchase = self.get_object()
        serializer = PurchaseInvoiceSerializer(purchase)
        return Response(serializer.data)

    def create(self, request, *args, **kwargs):
        if request.user.role not in MANAGER_ROLES:
            return Response({'detail': 'Создавать закупки может только менеджер'}, status=status.HTTP_403_FORBIDDEN)
        return super().create(request, *args, **kwargs)

    def update(self, request, *args, **kwargs):
        if request.user.role not in MANAGER_ROLES:
            return Response({'detail': 'Изменять закупки может только менеджер'}, status=status.HTTP_403_FORBIDDEN)
        return super().update(request, *args, **kwargs)

    def partial_update(self, request, *args, **kwargs):
        if request.user.role not in MANAGER_ROLES:
            return Response({'detail': 'Изменять закупки может только менеджер'}, status=status.HTTP_403_FORBIDDEN)
        return super().partial_update(request, *args, **kwargs)

    @action(detail=True, methods=['post'])
    def confirm(self, request, pk=None):
        """Approve purchase so warehouse can receive it."""
        if request.user.role not in MANAGER_ROLES:
            return Response({'detail': 'Подтверждать закупку может только менеджер'}, status=status.HTTP_403_FORBIDDEN)

        purchase = self.get_object()
        if purchase.status != 'draft':
            return Response({'detail': 'Можно подтвердить только черновик'}, status=status.HTTP_400_BAD_REQUEST)

        purchase.status = 'confirmed'
        purchase.save(update_fields=['status'])
        return Response({'detail': 'Закупка подтверждена и готова к приемке на склад', 'status': purchase.status})

    @action(detail=False, methods=['get'])
    def ready_for_receiving(self, request):
        """Warehouse worker queue for receiving."""
        if request.user.role not in WAREHOUSE_RECEIVER_ROLES:
            return Response({'detail': 'Список приемки доступен только складу'}, status=status.HTTP_403_FORBIDDEN)

        purchases = self.get_queryset().filter(status='arrived')
        serializer = PurchaseListSerializer(purchases, many=True)
        return Response(serializer.data)

    @action(detail=True, methods=['post'])
    def assign_driver(self, request, pk=None):
        """Assign driver to confirmed purchase."""
        if request.user.role not in MANAGER_ROLES:
            return Response({'detail': 'Назначать водителя может только менеджер'}, status=status.HTTP_403_FORBIDDEN)

        purchase = self.get_object()
        if purchase.status not in ['confirmed', 'assigned']:
            return Response({'detail': 'Назначить водителя можно только для подтвержденной закупки'}, status=status.HTTP_400_BAD_REQUEST)

        serializer = AssignDriverSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        driver = User.objects.filter(id=serializer.validated_data['driver_id'], role='driver', is_active=True).first()
        if not driver:
            return Response({'driver_id': 'Активный водитель не найден'}, status=status.HTTP_400_BAD_REQUEST)

        purchase.assigned_driver = driver
        purchase.assigned_at = timezone.now()
        purchase.status = 'assigned'
        note = serializer.validated_data.get('note', '')
        if note:
            purchase.driver_note = note
        purchase.save(update_fields=['assigned_driver', 'assigned_at', 'status', 'driver_note'])

        return Response(PurchaseSerializer(purchase, context={'request': request}).data)

    @action(detail=False, methods=['get'])
    def my_deliveries(self, request):
        """Driver queue with assigned purchase deliveries."""
        if request.user.role != 'driver':
            return Response({'detail': 'Список доставок доступен только водителю'}, status=status.HTTP_403_FORBIDDEN)

        purchases = self.get_queryset().filter(status__in=['assigned', 'in_transit'])
        serializer = PurchaseListSerializer(purchases, many=True)
        return Response(serializer.data)

    @action(detail=True, methods=['post'])
    def start_delivery(self, request, pk=None):
        """Driver starts delivery from supplier to warehouse."""
        purchase = self.get_object()
        if request.user.role != 'driver':
            return Response({'detail': 'Начать доставку может только водитель'}, status=status.HTTP_403_FORBIDDEN)
        if purchase.assigned_driver_id != request.user.id:
            return Response({'detail': 'Эта доставка не назначена текущему водителю'}, status=status.HTTP_403_FORBIDDEN)
        if purchase.status != 'assigned':
            return Response({'detail': 'Начать можно только назначенную доставку'}, status=status.HTTP_400_BAD_REQUEST)

        serializer = DeliveryStatusSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        purchase.status = 'in_transit'
        purchase.delivery_started_at = timezone.now()
        note = serializer.validated_data.get('note', '')
        if note:
            purchase.driver_note = note
        purchase.save(update_fields=['status', 'delivery_started_at', 'driver_note'])

        return Response(PurchaseSerializer(purchase, context={'request': request}).data)

    @action(detail=True, methods=['post'])
    def arrive(self, request, pk=None):
        """Driver marks delivery as arrived to warehouse."""
        purchase = self.get_object()
        if request.user.role != 'driver':
            return Response({'detail': 'Отметить прибытие может только водитель'}, status=status.HTTP_403_FORBIDDEN)
        if purchase.assigned_driver_id != request.user.id:
            return Response({'detail': 'Эта доставка не назначена текущему водителю'}, status=status.HTTP_403_FORBIDDEN)
        if purchase.status != 'in_transit':
            return Response({'detail': 'Прибытие можно отметить только для доставки в пути'}, status=status.HTTP_400_BAD_REQUEST)

        serializer = DeliveryStatusSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        purchase.status = 'arrived'
        purchase.arrived_at = timezone.now()
        note = serializer.validated_data.get('note', '')
        if note:
            purchase.driver_note = note
        purchase.save(update_fields=['status', 'arrived_at', 'driver_note'])

        return Response(PurchaseSerializer(purchase, context={'request': request}).data)

    @action(detail=True, methods=['post'])
    def receive(self, request, pk=None):
        """Warehouse worker accepts goods and adds to stock."""
        if request.user.role not in WAREHOUSE_RECEIVER_ROLES:
            return Response({'detail': 'Принимать товар может только склад'}, status=status.HTTP_403_FORBIDDEN)

        purchase = self.get_object()
        if purchase.status == 'received':
            return Response({'detail': 'Закупка уже принята на склад'}, status=status.HTTP_400_BAD_REQUEST)
        if purchase.status != 'arrived':
            return Response({'detail': 'Принять на склад можно только подтвержденную закупку'}, status=status.HTTP_400_BAD_REQUEST)

        serializer = DeliveryStatusSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        purchase.receive_to_stock(request.user, serializer.validated_data.get('note', ''))

        return Response({'detail': 'Товар принят на склад', 'status': purchase.status})

    @action(detail=True, methods=['post'])
    def cancel(self, request, pk=None):
        """Cancel purchase"""
        if request.user.role not in MANAGER_ROLES:
            return Response({'detail': 'Отменять закупку может только менеджер'}, status=status.HTTP_403_FORBIDDEN)

        purchase = self.get_object()
        if purchase.status == 'cancelled':
            return Response({'detail': 'Закупка уже отменена'}, status=status.HTTP_400_BAD_REQUEST)
        if purchase.status == 'received':
            return Response({'detail': 'Нельзя отменить уже принятую закупку'}, status=status.HTTP_400_BAD_REQUEST)

        purchase.status = 'cancelled'
        purchase.save(update_fields=['status'])

        return Response({'detail': 'Закупка отменена', 'status': purchase.status})

    @action(detail=True, methods=['get'])
    def payments(self, request, pk=None):
        """Get payments for this purchase."""
        from finance.models import Payment
        from finance.serializers import PaymentListSerializer

        purchase = self.get_object()
        payments = Payment.objects.filter(purchase=purchase).select_related('cashbox').order_by('-date', '-created_at')
        serializer = PaymentListSerializer(payments, many=True)
        return Response(serializer.data)

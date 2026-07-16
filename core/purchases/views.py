from rest_framework import viewsets, status, filters
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models.deletion import ProtectedError
from django_filters.rest_framework import DjangoFilterBackend
from django.utils import timezone
from utils.api import apply_date_range, apply_ordering, apply_param_search, apply_search, paginate_response
from utils.tenancy import CompanyScopedMixin

from accounts.models import User
from accounts.permissions import IsLogisticsStaff
from purchases.models import Purchase, PurchaseItem, SupplierReturn
from purchases.serializers import (
    PurchaseSerializer,
    PurchaseListSerializer,
    PurchaseItemSerializer,
    PurchaseInvoiceSerializer,
    DeliveryStatusSerializer,
    PurchaseReceiveSerializer,
    AssignDriverSerializer,
    SupplierReturnSerializer,
    SupplierReturnListSerializer,
    PurchaseStatusSerializer,
    build_supplier_driver_note,
    update_supplier_driver_note,
)


MANAGER_ROLES = {'super_admin', 'company_admin', 'manager'}
WAREHOUSE_RECEIVER_ROLES = {'super_admin', 'company_admin', 'manager', 'warehouse_worker'}


class PurchaseViewSet(CompanyScopedMixin, viewsets.ModelViewSet):
    """
    ViewSet for Purchase model
    """
    queryset = Purchase.objects.all()
    permission_classes = [IsAuthenticated, IsLogisticsStaff]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_fields = ['company', 'supplier', 'warehouse', 'assigned_driver', 'status', 'on_credit']
    search_fields = [
        'number', 'supplier__name', 'supplier__phone', 'supplier__email',
        'assigned_driver__first_name', 'assigned_driver__last_name',
        'created_by__first_name', 'created_by__last_name',
        'items__product__name', 'items__product__sku', 'items__product__barcode',
        'note', 'warehouse_note',
    ]
    ordering_fields = ['date', 'created_at', 'total_amount']
    ordering = ['-date', '-created_at']

    @staticmethod
    def _validation_error_response(exc):
        detail = exc.message_dict if hasattr(exc, 'message_dict') else exc.messages
        return Response({'detail': detail}, status=status.HTTP_400_BAD_REQUEST)

    def get_serializer_class(self):
        if self.action == 'list':
            return PurchaseListSerializer
        return PurchaseSerializer

    def get_queryset(self):
        queryset = Purchase.objects.select_related(
            'supplier', 'warehouse', 'company', 'created_by', 'assigned_driver', 'received_by'
        ).prefetch_related('items__product', 'items__package_selection__package')
        if self.request.user.role == 'driver':
            return queryset.filter(assigned_driver=self.request.user)
        return queryset

    def _apply_purchase_search_filters(self, queryset, request):
        queryset = apply_param_search(
            queryset,
            request,
            {
                'number': ['number'],
                'supplier_name': ['supplier__name', 'supplier__phone', 'supplier__email'],
                'agent': [
                    'created_by__first_name',
                    'created_by__last_name',
                    'created_by__email',
                    'created_by__phone',
                    'assigned_driver__first_name',
                    'assigned_driver__last_name',
                    'assigned_driver__email',
                    'assigned_driver__phone',
                ],
                'product_name': [
                    'items__product__name',
                    'items__product__sku',
                    'items__product__barcode',
                ],
            },
        )
        queryset = apply_date_range(queryset, request, 'date')
        return queryset.distinct()

    def list(self, request, *args, **kwargs):
        queryset = self.filter_queryset(self.get_queryset())
        queryset = self._apply_purchase_search_filters(queryset, request)
        return paginate_response(
            request,
            queryset,
            PurchaseListSerializer,
            context={'request': request},
        )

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

    def _can_edit_purchase(self, request, purchase):
        if request.user.role in MANAGER_ROLES:
            return True
        return request.user.role == 'warehouse_worker' and purchase.status != 'received'

    def update(self, request, *args, **kwargs):
        purchase = self.get_object()
        if not self._can_edit_purchase(request, purchase):
            return Response({'detail': 'Purchases can be edited by managers, or by warehouse before receiving.'}, status=status.HTTP_403_FORBIDDEN)
        try:
            return super().update(request, *args, **kwargs)
        except ValidationError as exc:
            return self._validation_error_response(exc)

    def partial_update(self, request, *args, **kwargs):
        purchase = self.get_object()
        if not self._can_edit_purchase(request, purchase):
            return Response({'detail': 'Purchases can be edited by managers, or by warehouse before receiving.'}, status=status.HTTP_403_FORBIDDEN)
        try:
            return super().partial_update(request, *args, **kwargs)
        except ValidationError as exc:
            return self._validation_error_response(exc)

    def destroy(self, request, *args, **kwargs):
        if request.user.role not in MANAGER_ROLES:
            return Response({'detail': 'Удалять закупки может только менеджер'}, status=status.HTTP_403_FORBIDDEN)

        purchase = self.get_object()
        if purchase.status in Purchase.FINAL_STATUSES:
            return Response(
                {'detail': 'Нельзя удалить закупку с финальным статусом.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            if purchase.status == 'received':
                purchase.rollback_received_state(
                    request.user,
                    target_status='draft',
                )
            for payment in list(purchase.payments.all()):
                payment.delete()
            self.perform_destroy(purchase)
        except ValidationError as exc:
            return self._validation_error_response(exc)
        except ProtectedError:
            return Response(
                {'detail': 'Нельзя удалить закупку, пока с ней связаны платежи или другие защищенные документы.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=True, methods=['post'])
    def set_status(self, request, pk=None):
        if request.user.role not in MANAGER_ROLES:
            return Response(
                {'detail': 'Менять статус закупки может только менеджер.'},
                status=status.HTTP_403_FORBIDDEN,
            )
        purchase = self.get_object()
        serializer = PurchaseStatusSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            purchase.change_status(serializer.validated_data['status'], request.user)
        except ValidationError as exc:
            return self._validation_error_response(exc)
        purchase.refresh_from_db()
        return Response(PurchaseSerializer(purchase, context={'request': request}).data)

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

        purchases = self.get_queryset().filter(status__in=Purchase.READY_FOR_RECEIVING_STATUSES)
        purchases = self._apply_purchase_search_filters(purchases, request)
        supplier_id = request.query_params.get('supplier')
        if supplier_id:
            purchases = purchases.filter(supplier_id=supplier_id)
        warehouse_id = request.query_params.get('warehouse')
        if warehouse_id:
            purchases = purchases.filter(warehouse_id=warehouse_id)
        purchases = apply_search(purchases, request, ['number', 'supplier__name', 'note', 'warehouse_note'])
        purchases = apply_ordering(purchases, request, ['date', 'created_at', 'total_amount'], ['-date', '-created_at'])
        return paginate_response(request, purchases, PurchaseListSerializer, context={'request': request})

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
        purchases = self._apply_purchase_search_filters(purchases, request)
        status_value = request.query_params.get('status')
        if status_value:
            purchases = purchases.filter(status=status_value)
        purchases = apply_search(purchases, request, ['number', 'supplier__name', 'note', 'warehouse_note'])
        purchases = apply_ordering(purchases, request, ['date', 'created_at', 'total_amount'], ['-date', '-created_at'])
        return paginate_response(request, purchases, PurchaseListSerializer, context={'request': request})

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
    def assign_driver(self, request, pk=None):
        """Assign internal driver or supplier driver to confirmed purchase."""
        if request.user.role not in MANAGER_ROLES:
            return Response({'detail': 'Назначать водителя может только менеджер'}, status=status.HTTP_403_FORBIDDEN)

        purchase = self.get_object()
        if purchase.status not in ['confirmed', 'assigned']:
            return Response({'detail': 'Назначить водителя можно только для подтвержденной закупки'}, status=status.HTTP_400_BAD_REQUEST)

        serializer = AssignDriverSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        driver_id = serializer.validated_data.get('driver_id')
        supplier_driver_name = serializer.validated_data.get('supplier_driver_name', '').strip()
        supplier_driver_phone = serializer.validated_data.get('supplier_driver_phone', '').strip()
        note = serializer.validated_data.get('note', '')

        purchase.assigned_at = timezone.now()
        purchase.status = 'assigned'

        if driver_id:
            driver = User.objects.filter(id=driver_id, role='driver', is_active=True).first()
            if not driver:
                return Response({'driver_id': 'Активный водитель не найден'}, status=status.HTTP_400_BAD_REQUEST)
            purchase.assigned_driver = driver
            purchase.driver_note = note
        else:
            purchase.assigned_driver = None
            purchase.driver_note = build_supplier_driver_note(
                name=supplier_driver_name,
                phone=supplier_driver_phone,
                note=note,
            )

        purchase.save(update_fields=['assigned_driver', 'assigned_at', 'status', 'driver_note'])
        return Response(PurchaseSerializer(purchase, context={'request': request}).data)

    @action(detail=False, methods=['get'])
    def my_deliveries(self, request):
        """Driver queue or manager delivery overview for purchases."""
        if request.user.role != 'driver' and request.user.role not in MANAGER_ROLES:
            return Response({'detail': 'Список доставок доступен только водителю или менеджеру'}, status=status.HTTP_403_FORBIDDEN)

        statuses = ['assigned', 'in_transit'] if request.user.role == 'driver' else ['assigned', 'in_transit', 'arrived']
        purchases = self.get_queryset().filter(status__in=statuses)
        purchases = apply_date_range(purchases, request, 'date')
        status_value = request.query_params.get('status')
        if status_value:
            purchases = purchases.filter(status=status_value)
        supplier_id = request.query_params.get('supplier')
        if supplier_id:
            purchases = purchases.filter(supplier_id=supplier_id)
        warehouse_id = request.query_params.get('warehouse')
        if warehouse_id:
            purchases = purchases.filter(warehouse_id=warehouse_id)
        delivery_type = request.query_params.get('delivery_type')
        if delivery_type == 'internal':
            purchases = purchases.filter(assigned_driver__isnull=False)
        elif delivery_type == 'supplier':
            purchases = purchases.filter(assigned_driver__isnull=True, driver_note__startswith='[supplier_driver]')
        purchases = apply_search(purchases, request, ['number', 'supplier__name', 'note', 'warehouse_note', 'driver_note'])
        purchases = apply_ordering(purchases, request, ['date', 'created_at', 'total_amount'], ['-date', '-created_at'])
        return paginate_response(request, purchases, PurchaseListSerializer, context={'request': request})

    @action(detail=True, methods=['post'])
    def start_delivery(self, request, pk=None):
        """Driver or manager marks purchase delivery as started."""
        purchase = self.get_object()
        if request.user.role != 'driver' and request.user.role not in MANAGER_ROLES:
            return Response({'detail': 'Начать доставку может только водитель или менеджер'}, status=status.HTTP_403_FORBIDDEN)
        if request.user.role == 'driver' and purchase.assigned_driver_id != request.user.id:
            return Response({'detail': 'Эта доставка не назначена текущему водителю'}, status=status.HTTP_403_FORBIDDEN)
        if purchase.status != 'assigned':
            return Response({'detail': 'Начать можно только назначенную доставку'}, status=status.HTTP_400_BAD_REQUEST)

        serializer = DeliveryStatusSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        purchase.status = 'in_transit'
        purchase.delivery_started_at = timezone.now()
        note = serializer.validated_data.get('note', '')
        if note:
            purchase.driver_note = update_supplier_driver_note(purchase.driver_note, note=note)
        purchase.save(update_fields=['status', 'delivery_started_at', 'driver_note'])

        return Response(PurchaseSerializer(purchase, context={'request': request}).data)

    @action(detail=True, methods=['post'])
    def arrive(self, request, pk=None):
        """Driver or manager marks purchase delivery as arrived."""
        purchase = self.get_object()
        if request.user.role != 'driver' and request.user.role not in MANAGER_ROLES:
            return Response({'detail': 'Отметить прибытие может только водитель или менеджер'}, status=status.HTTP_403_FORBIDDEN)
        if request.user.role == 'driver' and purchase.assigned_driver_id != request.user.id:
            return Response({'detail': 'Эта доставка не назначена текущему водителю'}, status=status.HTTP_403_FORBIDDEN)
        if purchase.status != 'in_transit':
            return Response({'detail': 'Прибытие можно отметить только для доставки в пути'}, status=status.HTTP_400_BAD_REQUEST)

        serializer = DeliveryStatusSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        purchase.status = 'arrived'
        purchase.arrived_at = timezone.now()
        note = serializer.validated_data.get('note', '')
        if note:
            purchase.driver_note = update_supplier_driver_note(purchase.driver_note, note=note)
        purchase.save(update_fields=['status', 'arrived_at', 'driver_note'])

        return Response(PurchaseSerializer(purchase, context={'request': request}).data)

    @action(detail=True, methods=['post'])
    def arrive(self, request, pk=None):
        """Driver or manager marks purchase delivery as arrived."""
        purchase = self.get_object()
        if request.user.role != 'driver' and request.user.role not in MANAGER_ROLES:
            return Response({'detail': 'Отметить прибытие может только водитель'}, status=status.HTTP_403_FORBIDDEN)
        if request.user.role == 'driver' and purchase.assigned_driver_id != request.user.id:
            return Response({'detail': 'Эта доставка не назначена текущему водителю'}, status=status.HTTP_403_FORBIDDEN)
        if purchase.status != 'in_transit':
            return Response({'detail': 'Прибытие можно отметить только для доставки в пути'}, status=status.HTTP_400_BAD_REQUEST)

        serializer = DeliveryStatusSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        purchase.status = 'arrived'
        purchase.arrived_at = timezone.now()
        note = serializer.validated_data.get('note', '')
        if note:
            purchase.driver_note = update_supplier_driver_note(purchase.driver_note, note=note)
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
        if purchase.status not in Purchase.READY_FOR_RECEIVING_STATUSES:
            return Response({'detail': 'Принять на склад можно только подтвержденную закупку'}, status=status.HTTP_400_BAD_REQUEST)

        serializer = PurchaseReceiveSerializer(data=request.data, context={'purchase': purchase})
        serializer.is_valid(raise_exception=True)
        purchase.receive_to_stock(
            request.user,
            serializer.validated_data.get('note', ''),
            serializer.validated_data.get('accepted_quantities', {}),
        )
        purchase.refresh_from_db()
        return Response(PurchaseSerializer(purchase, context={'request': request}).data)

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

        with transaction.atomic():
            for payment in list(purchase.payments.all()):
                payment.delete()
            purchase.status = 'cancelled'
            purchase.save(update_fields=['status', 'updated_at'])

        return Response({'detail': 'Закупка отменена', 'status': purchase.status})

    @action(detail=True, methods=['get'])
    def payments(self, request, pk=None):
        """Get payments for this purchase."""
        from finance.models import Payment
        from finance.serializers import PaymentListSerializer

        purchase = self.get_object()
        payments = Payment.objects.filter(purchase=purchase).select_related('cashbox')
        payments = apply_date_range(payments, request, 'date')
        direction = request.query_params.get('direction')
        if direction:
            payments = payments.filter(direction=direction)
        method = request.query_params.get('method')
        if method:
            payments = payments.filter(method=method)
        payments = apply_search(payments, request, ['note'])
        payments = apply_ordering(payments, request, ['date', 'amount', 'created_at'], ['-date', '-created_at'])
        return paginate_response(request, payments, PaymentListSerializer)


class SupplierReturnViewSet(CompanyScopedMixin, viewsets.ModelViewSet):
    """Return existing warehouse stock back to supplier."""

    queryset = SupplierReturn.objects.all()
    permission_classes = [IsAuthenticated, IsLogisticsStaff]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_fields = ['company', 'supplier', 'warehouse', 'status']
    search_fields = ['number', 'supplier__name', 'note']
    ordering_fields = ['date', 'created_at', 'total_amount', 'confirmed_at']
    ordering = ['-date', '-created_at']

    def get_serializer_class(self):
        if self.action == 'list':
            return SupplierReturnListSerializer
        return SupplierReturnSerializer

    def get_queryset(self):
        return SupplierReturn.objects.select_related(
            'supplier', 'warehouse', 'company', 'created_by', 'confirmed_by'
        ).prefetch_related('items__product')

    def create(self, request, *args, **kwargs):
        if request.user.role not in MANAGER_ROLES:
            return Response({'detail': 'Создавать возврат поставщику может только менеджер.'}, status=status.HTTP_403_FORBIDDEN)
        return super().create(request, *args, **kwargs)

    def update(self, request, *args, **kwargs):
        if request.user.role not in MANAGER_ROLES:
            return Response({'detail': 'Изменять возврат поставщику может только менеджер.'}, status=status.HTTP_403_FORBIDDEN)
        return super().update(request, *args, **kwargs)

    def partial_update(self, request, *args, **kwargs):
        if request.user.role not in MANAGER_ROLES:
            return Response({'detail': 'Изменять возврат поставщику может только менеджер.'}, status=status.HTTP_403_FORBIDDEN)
        return super().partial_update(request, *args, **kwargs)

    @action(detail=True, methods=['post'])
    def confirm(self, request, pk=None):
        if request.user.role not in MANAGER_ROLES:
            return Response({'detail': 'Подтверждать возврат поставщику может только менеджер.'}, status=status.HTTP_403_FORBIDDEN)

        supplier_return = self.get_object()
        try:
            supplier_return.confirm(request.user)
        except ValidationError as exc:
            message = exc.message if hasattr(exc, 'message') else (
                exc.messages if hasattr(exc, 'messages') else str(exc)
            )
            return Response({'detail': message}, status=status.HTTP_400_BAD_REQUEST)

        serializer = SupplierReturnSerializer(supplier_return, context={'request': request})
        return Response(serializer.data)

    @action(detail=True, methods=['post'])
    def cancel(self, request, pk=None):
        if request.user.role not in MANAGER_ROLES:
            return Response({'detail': 'Отменять возврат поставщику может только менеджер.'}, status=status.HTTP_403_FORBIDDEN)

        supplier_return = self.get_object()
        if supplier_return.status == 'confirmed':
            return Response({'detail': 'Нельзя отменить уже подтвержденный возврат поставщику.'}, status=status.HTTP_400_BAD_REQUEST)
        if supplier_return.status == 'cancelled':
            return Response({'detail': 'Возврат поставщику уже отменен.'}, status=status.HTTP_400_BAD_REQUEST)

        supplier_return.status = 'cancelled'
        supplier_return.save(update_fields=['status'])
        return Response({'detail': 'Возврат поставщику отменен.', 'status': supplier_return.status})

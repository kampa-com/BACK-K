from rest_framework import viewsets, status, filters
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError as DRFValidationError
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated
from django_filters.rest_framework import DjangoFilterBackend
from django.core.exceptions import ValidationError

from sales.models import Sale, SaleExpense, SaleItem, SaleReturn
from sales.serializers import (
    SaleSerializer,
    SaleListSerializer,
    SaleItemSerializer,
    SaleInvoiceSerializer,
    SaleReturnSerializer,
    SaleReturnListSerializer,
    SaleDeliveryStatusSerializer,
    SalePaymentReviewSerializer,
    SaleExpenseSerializer,
    validate_sale_stock_availability,
)
from accounts.permissions import IsLogisticsStaff, IsManagerOrAgent


MANAGER_ROLES = {'super_admin', 'company_admin', 'manager'}
WAREHOUSE_ROLES = {'super_admin', 'company_admin', 'manager', 'warehouse_worker'}
DELIVERY_ROLES = {'agent', 'driver'}


class SaleViewSet(viewsets.ModelViewSet):
    """
    ViewSet for Sale model

    list: Get list of sales
    create: Create new sale
    retrieve: Get sale details
    update: Update sale
    partial_update: Partially update sale
    destroy: Delete sale
    confirm: Confirm sale and update stock
    cancel: Cancel sale
    """
    queryset = Sale.objects.all()
    permission_classes = [IsAuthenticated, IsLogisticsStaff]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_fields = [
        'company', 'customer', 'warehouse', 'delivery_responsible_type',
        'assigned_agent', 'assigned_driver', 'status', 'delivery_status', 'on_credit'
    ]
    search_fields = ['number', 'customer__name', 'note']
    ordering_fields = ['date', 'created_at', 'total_amount']
    ordering = ['-date', '-created_at']

    def get_serializer_class(self):
        if self.action == 'list':
            return SaleListSerializer
        return SaleSerializer

    def get_queryset(self):
        queryset = Sale.objects.select_related(
            'customer', 'warehouse', 'company', 'created_by',
            'assigned_agent', 'assigned_driver', 'delivery_confirmed_by'
        ).prefetch_related('items__product')
        if self.request.user.role == 'agent':
            return queryset.filter(delivery_responsible_type='agent', assigned_agent=self.request.user)
        if self.request.user.role == 'driver':
            return queryset.filter(delivery_responsible_type='driver', assigned_driver=self.request.user)
        if self.request.user.role == 'warehouse_worker':
            return queryset.filter(status='confirmed')
        return queryset

    def create(self, request, *args, **kwargs):
        if request.user.role not in MANAGER_ROLES:
            return Response({'detail': 'Создавать продажи может только менеджер.'}, status=status.HTTP_403_FORBIDDEN)
        return super().create(request, *args, **kwargs)

    def update(self, request, *args, **kwargs):
        if request.user.role not in MANAGER_ROLES:
            return Response({'detail': 'Изменять продажи может только менеджер.'}, status=status.HTTP_403_FORBIDDEN)
        return super().update(request, *args, **kwargs)

    def partial_update(self, request, *args, **kwargs):
        if request.user.role not in MANAGER_ROLES:
            return Response({'detail': 'Изменять продажи может только менеджер.'}, status=status.HTTP_403_FORBIDDEN)
        return super().partial_update(request, *args, **kwargs)

    @action(detail=False, methods=['get'])
    def my_deliveries(self, request):
        """Agent or driver delivery queue."""
        if request.user.role not in ['agent', 'driver'] and request.user.role not in MANAGER_ROLES:
            return Response({'detail': 'Список доставок доступен только агенту, водителю или менеджеру.'}, status=status.HTTP_403_FORBIDDEN)
        queryset = self.get_queryset()
        if request.user.role in DELIVERY_ROLES:
            queryset = queryset.filter(status='shipped')
        else:
            queryset = queryset.filter(status__in=['shipped', 'delivered', 'payment_pending'])
        serializer = SaleListSerializer(queryset, many=True)
        return Response(serializer.data)

    @action(detail=False, methods=['get'])
    def warehouse_queue(self, request):
        """Warehouse worker queue for unloading sale goods."""
        if request.user.role not in WAREHOUSE_ROLES:
            return Response({'detail': 'Очередь выгрузки доступна только складу или менеджеру.'}, status=status.HTTP_403_FORBIDDEN)
        sales = self.get_queryset().filter(status='confirmed')
        serializer = SaleListSerializer(sales, many=True)
        return Response(serializer.data)

    @action(detail=False, methods=['get'])
    def payment_review_queue(self, request):
        """Admin queue for payment confirmation."""
        if request.user.role not in MANAGER_ROLES:
            return Response({'detail': 'Очередь подтверждения оплаты доступна только администратору.'}, status=status.HTTP_403_FORBIDDEN)
        sales = self.get_queryset().filter(status='payment_pending')
        serializer = SaleListSerializer(sales, many=True)
        return Response(serializer.data)

    @action(detail=True, methods=['post'])
    def update_delivery_status(self, request, pk=None):
        """Assigned agent or driver marks whether goods reached the customer."""
        sale = self.get_object()
        if sale.status != 'shipped':
            return Response({'detail': 'Статус доставки можно отметить только после выгрузки товара со склада.'}, status=status.HTTP_400_BAD_REQUEST)
        if request.user.role == 'agent' and sale.assigned_agent_id != request.user.id:
            return Response({'detail': 'Эта продажа не назначена текущему агенту.'}, status=status.HTTP_403_FORBIDDEN)
        if request.user.role == 'driver' and sale.assigned_driver_id != request.user.id:
            return Response({'detail': 'Эта продажа не назначена текущему водителю.'}, status=status.HTTP_403_FORBIDDEN)
        if request.user.role not in ['agent', 'driver'] and request.user.role not in MANAGER_ROLES:
            return Response({'detail': 'Отмечать доставку может назначенный агент, водитель или менеджер.'}, status=status.HTTP_403_FORBIDDEN)

        serializer = SaleDeliveryStatusSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        from django.utils import timezone

        delivery_status = serializer.validated_data['delivery_status']
        sale.delivery_status = delivery_status
        sale.delivery_note = serializer.validated_data.get('note', '')
        sale.delivery_checked_at = timezone.now()
        sale.delivery_confirmed_by = request.user
        sale.delivered_at = timezone.now() if delivery_status == 'delivered' else None
        if delivery_status == 'delivered':
            sale.status = 'delivered'
        sale.save(update_fields=[
            'status',
            'delivery_status',
            'delivery_note',
            'delivery_checked_at',
            'delivery_confirmed_by',
            'delivered_at',
            'updated_at',
        ])

        return Response(SaleSerializer(sale, context={'request': request}).data)

    @action(detail=True, methods=['get'])
    def invoice(self, request, pk=None):
        """Get printable delivery invoice data for this sale."""
        sale = self.get_object()
        serializer = SaleInvoiceSerializer(sale)
        return Response(serializer.data)

    @action(detail=True, methods=['post'])
    def confirm(self, request, pk=None):
        """Confirm sale and send it to warehouse queue."""
        if request.user.role not in MANAGER_ROLES:
            return Response({'detail': 'Подтверждать продажи может только менеджер.'}, status=status.HTTP_403_FORBIDDEN)

        sale = self.get_object()

        if sale.status != 'draft':
            return Response(
                {'detail': 'Можно подтвердить только черновик'},
                status=status.HTTP_400_BAD_REQUEST
            )

        try:
            validate_sale_stock_availability(
                sale.warehouse,
                [{'product': item.product, 'quantity': item.quantity} for item in sale.items.select_related('product')],
            )
        except (ValidationError, DRFValidationError) as exc:
            detail = exc.message_dict if hasattr(exc, 'message_dict') else getattr(exc, 'detail', exc.args)
            return Response(detail, status=status.HTTP_400_BAD_REQUEST)

        sale.status = 'confirmed'
        sale.save(update_fields=['status'])

        return Response({'detail': 'Продажа подтверждена и отправлена на склад', 'status': sale.status})

    @action(detail=True, methods=['post'])
    def unload(self, request, pk=None):
        """Warehouse unloads goods and writes them off stock."""
        if request.user.role not in WAREHOUSE_ROLES:
            return Response({'detail': 'Выгрузить товар может только склад или менеджер.'}, status=status.HTTP_403_FORBIDDEN)

        sale = self.get_object()
        if sale.status != 'confirmed':
            return Response({'detail': 'Выгрузить можно только подтвержденную продажу.'}, status=status.HTTP_400_BAD_REQUEST)

        from django.utils import timezone
        from warehouses.models import Stock, StockMovement

        for item in sale.items.all():
            stock, created = Stock.objects.get_or_create(
                product=item.product,
                warehouse=sale.warehouse
            )
            if stock.quantity < item.quantity:
                return Response(
                    {
                        'detail': (
                            f'Недостаточно остатка для товара "{item.product.name}". '
                            f'Доступно: {stock.quantity}, требуется: {item.quantity}.'
                        )
                    },
                    status=status.HTTP_400_BAD_REQUEST
                )
            stock.quantity -= item.quantity
            stock.save()

            StockMovement.objects.create(
                product=item.product,
                warehouse=sale.warehouse,
                movement_type='out',
                quantity=item.quantity,
                reference_type='sale',
                reference_id=sale.id,
                note=f'Продажа {sale.number}',
                created_by=request.user
            )

        sale.unloaded_at = timezone.now()
        sale.unloaded_by = request.user
        if sale.delivery_responsible_type == 'pickup':
            sale.status = 'delivered'
            sale.delivery_status = 'delivered'
            sale.delivered_at = timezone.now()
            sale.delivery_checked_at = timezone.now()
            sale.delivery_confirmed_by = request.user
        else:
            sale.status = 'shipped'
        sale.save(update_fields=[
            'status',
            'unloaded_at',
            'unloaded_by',
            'delivery_status',
            'delivered_at',
            'delivery_checked_at',
            'delivery_confirmed_by',
            'updated_at',
        ])

        return Response(SaleSerializer(sale, context={'request': request}).data)

    @action(detail=True, methods=['post'])
    def mark_paid(self, request, pk=None):
        """Delivery responsible marks sale as paid and sends it to admin review."""
        sale = self.get_object()
        if sale.status != 'delivered':
            return Response({'detail': 'Отметить оплату можно только после доставки или самовывоза.'}, status=status.HTTP_400_BAD_REQUEST)
        if sale.delivery_responsible_type == 'agent' and request.user.role == 'agent' and sale.assigned_agent_id != request.user.id:
            return Response({'detail': 'Эта продажа не назначена текущему агенту.'}, status=status.HTTP_403_FORBIDDEN)
        if sale.delivery_responsible_type == 'driver' and request.user.role == 'driver' and sale.assigned_driver_id != request.user.id:
            return Response({'detail': 'Эта продажа не назначена текущему водителю.'}, status=status.HTTP_403_FORBIDDEN)
        if request.user.role not in DELIVERY_ROLES and request.user.role not in MANAGER_ROLES and request.user.role != 'warehouse_worker':
            return Response({'detail': 'Отметить оплату может ответственный за доставку, склад или менеджер.'}, status=status.HTTP_403_FORBIDDEN)

        from django.utils import timezone

        sale.status = 'payment_pending'
        sale.payment_marked_at = timezone.now()
        sale.payment_marked_by = request.user
        sale.payment_rejection_note = ''
        sale.save(update_fields=['status', 'payment_marked_at', 'payment_marked_by', 'payment_rejection_note', 'updated_at'])
        return Response(SaleSerializer(sale, context={'request': request}).data)

    @action(detail=True, methods=['post'])
    def approve_payment(self, request, pk=None):
        """Admin approves payment and completes sale."""
        if request.user.role not in MANAGER_ROLES:
            return Response({'detail': 'Подтвердить оплату может только администратор.'}, status=status.HTTP_403_FORBIDDEN)
        sale = self.get_object()
        if sale.status != 'payment_pending':
            return Response({'detail': 'Подтвердить можно только продажу, ожидающую проверки оплаты.'}, status=status.HTTP_400_BAD_REQUEST)

        from django.utils import timezone

        sale.status = 'completed'
        sale.paid_amount = sale.total_amount
        sale.payment_reviewed_at = timezone.now()
        sale.payment_reviewed_by = request.user
        sale.payment_rejection_note = ''
        sale.save(update_fields=['status', 'paid_amount', 'payment_reviewed_at', 'payment_reviewed_by', 'payment_rejection_note', 'updated_at'])
        return Response(SaleSerializer(sale, context={'request': request}).data)

    @action(detail=True, methods=['post'])
    def reject_payment(self, request, pk=None):
        """Admin rejects payment confirmation."""
        if request.user.role not in MANAGER_ROLES:
            return Response({'detail': 'Отклонить оплату может только администратор.'}, status=status.HTTP_403_FORBIDDEN)
        sale = self.get_object()
        if sale.status != 'payment_pending':
            return Response({'detail': 'Отклонить можно только продажу, ожидающую проверки оплаты.'}, status=status.HTTP_400_BAD_REQUEST)

        serializer = SalePaymentReviewSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        from django.utils import timezone

        sale.status = 'payment_rejected'
        sale.payment_reviewed_at = timezone.now()
        sale.payment_reviewed_by = request.user
        sale.payment_rejection_note = serializer.validated_data.get('note', '')
        sale.save(update_fields=['status', 'payment_reviewed_at', 'payment_reviewed_by', 'payment_rejection_note', 'updated_at'])
        return Response(SaleSerializer(sale, context={'request': request}).data)

    @action(detail=True, methods=['post'])
    def cancel(self, request, pk=None):
        """Cancel sale"""
        if request.user.role not in MANAGER_ROLES:
            return Response({'detail': 'Отменять продажи может только менеджер.'}, status=status.HTTP_403_FORBIDDEN)

        sale = self.get_object()

        if sale.status == 'cancelled':
            return Response(
                {'detail': 'Продажа уже отменена'},
                status=status.HTTP_400_BAD_REQUEST
            )

        sale.status = 'cancelled'
        sale.save()

        return Response({'detail': 'Продажа отменена', 'status': sale.status})

    @action(detail=True, methods=['get'])
    def payments(self, request, pk=None):
        """Get payments for this sale."""
        from finance.models import Payment
        from finance.serializers import PaymentListSerializer

        sale = self.get_object()
        payments = Payment.objects.filter(sale=sale).select_related('cashbox').order_by('-date', '-created_at')
        serializer = PaymentListSerializer(payments, many=True)
        return Response(serializer.data)

    @action(detail=True, methods=['get'])
    def expenses(self, request, pk=None):
        """Get expenses for this sale."""
        sale = self.get_object()
        expenses = sale.expenses.select_related('created_by').order_by('-date', '-created_at')
        serializer = SaleExpenseSerializer(expenses, many=True)
        return Response(serializer.data)


class SaleExpenseViewSet(viewsets.ModelViewSet):
    """ViewSet for additional sale expenses."""
    queryset = SaleExpense.objects.all()
    serializer_class = SaleExpenseSerializer
    permission_classes = [IsAuthenticated, IsManagerOrAgent]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_fields = ['company', 'sale', 'category', 'date']
    search_fields = ['sale__number', 'note']
    ordering_fields = ['date', 'amount', 'created_at']
    ordering = ['-date', '-created_at']

    def get_queryset(self):
        queryset = SaleExpense.objects.select_related('sale', 'company', 'cashbox', 'created_by')
        if self.request.user.role == 'agent':
            return queryset.filter(sale__assigned_agent=self.request.user)
        return queryset

    def create(self, request, *args, **kwargs):
        if request.user.role not in MANAGER_ROLES:
            return Response({'detail': 'Создавать расходы по продаже может только менеджер.'}, status=status.HTTP_403_FORBIDDEN)
        return super().create(request, *args, **kwargs)

    def update(self, request, *args, **kwargs):
        if request.user.role not in MANAGER_ROLES:
            return Response({'detail': 'Изменять расходы по продаже может только менеджер.'}, status=status.HTTP_403_FORBIDDEN)
        return super().update(request, *args, **kwargs)

    def partial_update(self, request, *args, **kwargs):
        if request.user.role not in MANAGER_ROLES:
            return Response({'detail': 'Изменять расходы по продаже может только менеджер.'}, status=status.HTTP_403_FORBIDDEN)
        return super().partial_update(request, *args, **kwargs)


class SaleReturnViewSet(viewsets.ModelViewSet):
    """
    ViewSet for customer returns.

    A return is always saved as a separate document. The resolution field defines
    what happens with returned goods: return to customer, add to stock, or return
    to supplier.
    """
    queryset = SaleReturn.objects.all()
    permission_classes = [IsAuthenticated, IsManagerOrAgent]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_fields = ['company', 'sale', 'customer', 'warehouse', 'supplier', 'status', 'resolution']
    search_fields = ['number', 'sale__number', 'customer__name', 'supplier__name', 'note']
    ordering_fields = ['date', 'created_at', 'total_amount']
    ordering = ['-date', '-created_at']

    def get_serializer_class(self):
        if self.action == 'list':
            return SaleReturnListSerializer
        return SaleReturnSerializer

    def get_queryset(self):
        queryset = SaleReturn.objects.select_related(
            'sale', 'company', 'customer', 'warehouse', 'supplier', 'created_by', 'confirmed_by'
        ).prefetch_related('items__product')
        if self.request.user.role == 'agent':
            return queryset.filter(sale__assigned_agent=self.request.user)
        return queryset

    @action(detail=True, methods=['post'])
    def confirm(self, request, pk=None):
        """Confirm return and apply selected resolution."""
        sale_return = self.get_object()
        try:
            sale_return.confirm(request.user)
        except ValidationError as exc:
            return Response({'detail': exc.message if hasattr(exc, 'message') else exc.messages}, status=status.HTTP_400_BAD_REQUEST)

        serializer = SaleReturnSerializer(sale_return, context={'request': request})
        return Response(serializer.data)

    @action(detail=True, methods=['post'])
    def cancel(self, request, pk=None):
        """Cancel draft return."""
        sale_return = self.get_object()
        if sale_return.status == 'confirmed':
            return Response({'detail': 'Нельзя отменить уже подтвержденный возврат.'}, status=status.HTTP_400_BAD_REQUEST)
        if sale_return.status == 'cancelled':
            return Response({'detail': 'Возврат уже отменен.'}, status=status.HTTP_400_BAD_REQUEST)

        sale_return.status = 'cancelled'
        sale_return.save(update_fields=['status'])
        return Response({'detail': 'Возврат отменен.', 'status': sale_return.status})

    def destroy(self, request, *args, **kwargs):
        sale_return = self.get_object()
        if sale_return.status == 'confirmed':
            return Response({'detail': 'Нельзя удалить подтвержденный возврат.'}, status=status.HTTP_400_BAD_REQUEST)
        return super().destroy(request, *args, **kwargs)

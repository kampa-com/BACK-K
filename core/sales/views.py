from decimal import Decimal

from rest_framework import viewsets, status, filters
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError as DRFValidationError
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated
from django_filters.rest_framework import DjangoFilterBackend
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models.deletion import ProtectedError
from django.db.models import Q, Sum
from django.utils import timezone
from utils.api import apply_date_range, apply_ordering, apply_param_search, apply_search, paginate_response
from utils.tenancy import CompanyScopedMixin

from sales.models import Sale, SaleExpense, SaleItem, SaleReturn
from sales.stock import InsufficientStockError
from sales.printing import (
    format_receipt_text,
    parse_receipt_width,
    send_sale_receipt_to_printer_async,
)
from sales.serializers import (
    SaleSerializer,
    SaleListSerializer,
    SaleItemSerializer,
    SaleInvoiceSerializer,
    SaleReturnSerializer,
    SaleReturnListSerializer,
    SaleDeliveryStatusSerializer,
    SaleMarkPaidSerializer,
    SalePaymentReviewSerializer,
    SaleExpenseSerializer,
    SaleStatusSerializer,
    validate_sale_stock_availability,
)
from finance.serializers import SaleMixedPaySerializer
from accounts.permissions import IsLogisticsStaff, IsManagerOrAgent, IsSalesStaff


MANAGER_ROLES = {'super_admin', 'company_admin', 'manager'}
# Кассир пробивает чеки, поэтому продажи он создаёт наравне с агентом.
SALE_CREATE_ROLES = MANAGER_ROLES | {'agent', 'cashier'}
WAREHOUSE_ROLES = {'super_admin', 'company_admin', 'manager', 'warehouse_worker'}
DELIVERY_ROLES = {'agent'}


class SaleViewSet(CompanyScopedMixin, viewsets.ModelViewSet):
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
    # Кассир продаёт, поэтому продажи ему нужны — но закупки (IsLogisticsStaff) нет.
    permission_classes = [IsAuthenticated, IsSalesStaff]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_fields = [
        'company', 'customer', 'warehouse', 'sale_type', 'delivery_responsible_type',
        'assigned_agent', 'cashier', 'status', 'delivery_status', 'on_credit'
    ]
    search_fields = [
        'number', 'customer__name', 'customer__phone', 'retail_customer_name',
        'retail_customer_phone', 'assigned_agent__first_name',
        'assigned_agent__last_name', 'assigned_agent__email',
        'items__product__name', 'items__product__sku', 'items__product__barcode',
        'note',
    ]
    ordering_fields = ['date', 'created_at', 'total_amount']
    ordering = ['-date', '-created_at']

    def get_serializer_class(self):
        if self.action == 'list':
            return SaleListSerializer
        return SaleSerializer

    def get_queryset(self):
        queryset = Sale.objects.select_related(
            'customer', 'warehouse', 'company', 'created_by', 'cashier',
            'assigned_agent', 'assigned_driver', 'delivery_confirmed_by'
        ).prefetch_related('items__product', 'items__package_selection__package')
        if self.request.user.role == 'agent':
            return queryset.filter(
                Q(created_by=self.request.user) |
                Q(delivery_responsible_type='agent', assigned_agent=self.request.user)
            ).distinct()
        if self.request.user.is_cashier:
            return queryset.filter(cashier=self.request.user)
        if settings.SALES_STAGED_WHOLESALE:
            # Неотправленный черновик агента — его личная заготовка.
            queryset = queryset.exclude(
                created_by__role='agent',
                status='draft',
                submitted_to_admin_at__isnull=True,
            )
            if self.request.user.role == 'warehouse_worker':
                return queryset.filter(status='confirmed')
        return queryset

    def _apply_sale_search_filters(self, queryset, request):
        queryset = apply_param_search(
            queryset,
            request,
            {
                'number': ['number'],
                'customer_name': [
                    'customer__name',
                    'customer__phone',
                    'retail_customer_name',
                    'retail_customer_phone',
                ],
                'agent': [
                    'assigned_agent__first_name',
                    'assigned_agent__last_name',
                    'assigned_agent__email',
                    'assigned_agent__phone',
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
        queryset = self._apply_sale_search_filters(queryset, request)
        return paginate_response(
            request,
            queryset,
            SaleListSerializer,
            context={'request': request},
        )

    def _extract_first_error_message(self, detail):
        if isinstance(detail, list):
            for item in detail:
                message = self._extract_first_error_message(item)
                if message:
                    return message
            return ''
        if isinstance(detail, dict):
            for value in detail.values():
                message = self._extract_first_error_message(value)
                if message:
                    return message
            return ''
        return str(detail)

    def _normalize_validation_error(self, exc):
        errors = exc.detail
        detail = self._extract_first_error_message(errors) or 'Проверьте данные формы.'
        code = 'validation_error'
        if detail == 'Нельзя продавать неактивный товар.':
            code = 'product_inactive'
        return {
            'code': code,
            'detail': detail,
            'errors': errors,
        }

    def _can_change_sale(self, request, sale):
        if request.user.role in MANAGER_ROLES or self._can_warehouse_edit_sale(request, sale):
            return True
        if sale.is_staged:
            return self._is_own_open_draft(request, sale)
        return sale.created_by_id == request.user.id

    def _is_own_open_draft(self, request, sale):
        return (
            sale.created_by_id == request.user.id
            and sale.status == 'draft'
            and sale.submitted_to_admin_at is None
        )

    def _can_warehouse_edit_sale(self, request, sale):
        if sale.is_staged:
            return (
                request.user.role == 'warehouse_worker'
                and sale.status == 'confirmed'
                and not sale.is_stock_written_off
            )
        return (
            request.user.role == 'warehouse_worker'
            and sale.status in {'completed', 'confirmed'}
        )

    def create(self, request, *args, **kwargs):
        if request.user.role not in SALE_CREATE_ROLES:
            return Response(
                {'detail': 'Создавать продажи могут менеджер, агент и кассир.'},
                status=status.HTTP_403_FORBIDDEN,
            )
        try:
            response = super().create(request, *args, **kwargs)
            # Чек печатается у проведённой продажи; оптовый черновик ещё не чек.
            if (
                response.status_code == status.HTTP_201_CREATED
                and isinstance(response.data, dict)
                and 'id' in response.data
                and response.data.get('status') != 'draft'
            ):
                sale_id = response.data['id']
                transaction.on_commit(lambda: send_sale_receipt_to_printer_async(sale_id))
            return response
        except InsufficientStockError as exc:
            return Response(exc.as_response_data(), status=status.HTTP_400_BAD_REQUEST)
        except DRFValidationError as exc:
            return Response(self._normalize_validation_error(exc), status=status.HTTP_400_BAD_REQUEST)
        except ValidationError as exc:
            # Модель проверяет то, что известно только после расчёта суммы чека
            # (например, хватает ли полученных наличных). Для клиента это ошибка
            # ввода — 400, а не падение сервера.
            detail = exc.message_dict if hasattr(exc, 'message_dict') else {'detail': exc.messages}
            return Response(detail, status=status.HTTP_400_BAD_REQUEST)

    def update(self, request, *args, **kwargs):
        sale = self.get_object()
        if not self._can_change_sale(request, sale):
            return Response({'detail': 'Изменять продажу может только менеджер или её создатель.'}, status=status.HTTP_403_FORBIDDEN)
        try:
            return super().update(request, *args, **kwargs)
        except InsufficientStockError as exc:
            return Response(exc.as_response_data(), status=status.HTTP_400_BAD_REQUEST)
        except DRFValidationError as exc:
            return Response(self._normalize_validation_error(exc), status=status.HTTP_400_BAD_REQUEST)

    def partial_update(self, request, *args, **kwargs):
        sale = self.get_object()
        if not self._can_change_sale(request, sale):
            return Response({'detail': 'Изменять продажу может только менеджер или её создатель.'}, status=status.HTTP_403_FORBIDDEN)
        try:
            return super().partial_update(request, *args, **kwargs)
        except InsufficientStockError as exc:
            return Response(exc.as_response_data(), status=status.HTTP_400_BAD_REQUEST)
        except DRFValidationError as exc:
            return Response(self._normalize_validation_error(exc), status=status.HTTP_400_BAD_REQUEST)

    def destroy(self, request, *args, **kwargs):
        sale = self.get_object()
        if sale.is_staged and sale.status in Sale.FINAL_STATUSES:
            return Response(
                {'detail': 'Нельзя удалить продажу с финальным статусом.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        allowed = self._is_own_open_draft(request, sale) if sale.is_staged else sale.created_by_id == request.user.id
        if request.user.role not in MANAGER_ROLES and not allowed:
            return Response({'detail': 'Удалять продажу может только менеджер или её создатель.'}, status=status.HTTP_403_FORBIDDEN)
        try:
            sale.cancel(request.user)
            sale.delete()
        except ValidationError as exc:
            detail = exc.message_dict if hasattr(exc, 'message_dict') else exc.messages
            return Response({'detail': detail}, status=status.HTTP_400_BAD_REQUEST)
        except ProtectedError:
            return Response(
                {'detail': 'Продажу нельзя удалить, пока с ней связаны защищенные документы.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=True, methods=['post'])
    def set_status(self, request, pk=None):
        if request.user.role not in MANAGER_ROLES:
            return Response(
                {'detail': 'Менять статус продажи может только менеджер.'},
                status=status.HTTP_403_FORBIDDEN,
            )
        sale = self.get_object()
        serializer = SaleStatusSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            sale.change_status(serializer.validated_data['status'], request.user)
        except InsufficientStockError as exc:
            return Response(exc.as_response_data(), status=status.HTTP_400_BAD_REQUEST)
        except ValidationError as exc:
            detail = exc.message_dict if hasattr(exc, 'message_dict') else exc.messages
            return Response({'detail': detail}, status=status.HTTP_400_BAD_REQUEST)
        sale.refresh_from_db()
        return Response(SaleSerializer(sale, context={'request': request}).data)

    @action(detail=False, methods=['get'])
    def my_deliveries(self, request):
        """Agent or manager delivery queue."""
        if request.user.role not in DELIVERY_ROLES and request.user.role not in MANAGER_ROLES:
            return Response({'detail': 'Список доставок доступен только агенту или менеджеру.'}, status=status.HTTP_403_FORBIDDEN)
        queryset = self.get_queryset()
        if settings.SALES_STAGED_WHOLESALE:
            statuses = ['shipped', 'delivered', 'payment_pending']
            if request.user.role in DELIVERY_ROLES:
                statuses.append('payment_rejected')
            queryset = queryset.filter(status__in=statuses)
        else:
            queryset = queryset.filter(status='completed')
        queryset = self._apply_sale_search_filters(queryset, request)
        delivery_status = request.query_params.get('delivery_status')
        if delivery_status:
            queryset = queryset.filter(delivery_status=delivery_status)
        queryset = apply_search(queryset, request, ['number', 'customer__name', 'note'])
        queryset = apply_ordering(queryset, request, ['date', 'created_at', 'total_amount'], ['-date', '-created_at'])
        return paginate_response(request, queryset, SaleListSerializer, context={'request': request})

    @action(detail=False, methods=['get'])
    def warehouse_queue(self, request):
        """Warehouse worker queue for unloading sale goods."""
        if request.user.role not in WAREHOUSE_ROLES:
            return Response({'detail': 'Очередь выгрузки доступна только складу или менеджеру.'}, status=status.HTTP_403_FORBIDDEN)
        sales = self.get_queryset().filter(status='confirmed')
        sales = self._apply_sale_search_filters(sales, request)
        delivery_type = request.query_params.get('delivery_responsible_type')
        if delivery_type:
            sales = sales.filter(delivery_responsible_type=delivery_type)
        sales = apply_search(sales, request, ['number', 'customer__name', 'note'])
        sales = apply_ordering(sales, request, ['date', 'created_at', 'total_amount'], ['-date', '-created_at'])
        return paginate_response(request, sales, SaleListSerializer, context={'request': request})

    @action(detail=False, methods=['get'])
    def payment_review_queue(self, request):
        """Admin queue for payment confirmation."""
        if request.user.role not in MANAGER_ROLES:
            return Response({'detail': 'Очередь подтверждения оплаты доступна только администратору.'}, status=status.HTTP_403_FORBIDDEN)
        sales = self.get_queryset().filter(status='payment_pending')
        sales = self._apply_sale_search_filters(sales, request)
        sales = apply_search(sales, request, ['number', 'customer__name', 'note'])
        sales = apply_ordering(sales, request, ['date', 'created_at', 'total_amount'], ['-date', '-created_at'])
        return paginate_response(request, sales, SaleListSerializer, context={'request': request})

    @action(detail=True, methods=['post'])
    def update_delivery_status(self, request, pk=None):
        """Assigned agent or manager marks whether goods reached the customer."""
        sale = self.get_object()
        if sale.status not in ({'shipped'} if sale.is_staged else {'completed', 'shipped'}):
            return Response({'detail': 'Статус доставки можно отметить только для проведенной продажи.'}, status=status.HTTP_400_BAD_REQUEST)
        if request.user.role == 'agent' and sale.assigned_agent_id != request.user.id:
            return Response({'detail': 'Эта продажа не назначена текущему агенту.'}, status=status.HTTP_403_FORBIDDEN)
        if request.user.role not in DELIVERY_ROLES and request.user.role not in MANAGER_ROLES:
            return Response({'detail': 'Отмечать доставку может назначенный агент или менеджер.'}, status=status.HTTP_403_FORBIDDEN)

        serializer = SaleDeliveryStatusSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        from django.utils import timezone

        delivery_status = serializer.validated_data['delivery_status']
        sale.delivery_status = delivery_status
        sale.delivery_note = serializer.validated_data.get('note', '')
        sale.delivery_checked_at = timezone.now()
        sale.delivery_confirmed_by = request.user
        sale.delivered_at = timezone.now() if delivery_status == 'delivered' else None
        if delivery_status == 'delivered' and sale.status != 'completed':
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
    def receipt(self, request, pk=None):
        """Текст кассового чека для повторной печати. ``?width=`` — символов в строке (24–64)."""
        sale = self.get_object()
        if sale.status == 'cancelled':
            return Response({'detail': 'Чек отменённой продажи не печатается.'}, status=status.HTTP_400_BAD_REQUEST)
        return Response({
            'number': sale.number,
            'receipt_text': format_receipt_text(sale, parse_receipt_width(request.query_params.get('width'))),
        })

    @action(detail=True, methods=['get'])
    def invoice(self, request, pk=None):
        """Get printable delivery invoice data for this sale."""
        sale = self.get_object()
        serializer = SaleInvoiceSerializer(sale)
        return Response(serializer.data)

    @action(detail=True, methods=['post'])
    def confirm(self, request, pk=None):
        """Отправить черновик дальше: агент — админу, менеджер — на склад.

        Без шагов продажа проведена уже при создании, подтверждать нечего.
        """
        sale = self.get_object()
        if sale.is_staged:
            return self._confirm_staged_sale(request, sale)
        return Response({'detail': 'Продажа проведена', 'status': sale.status})

    def _confirm_staged_sale(self, request, sale):
        if sale.status != 'draft':
            return Response({'detail': 'Можно подтвердить только черновик'}, status=status.HTTP_400_BAD_REQUEST)

        if request.user.role == 'agent':
            if sale.submitted_to_admin_at is not None:
                return Response({'detail': 'Этот черновик уже отправлен админу.'}, status=status.HTTP_400_BAD_REQUEST)
            sale.submitted_to_admin_at = timezone.now()
            sale.save(update_fields=['submitted_to_admin_at'])
            return Response({
                'detail': 'Черновик отправлен админу.',
                'status': sale.status,
                'submitted_to_admin_at': sale.submitted_to_admin_at,
            })

        if request.user.role not in MANAGER_ROLES:
            return Response({'detail': 'Подтверждать продажи может только менеджер.'}, status=status.HTTP_403_FORBIDDEN)

        try:
            validate_sale_stock_availability(
                sale.warehouse,
                [{'product': item.product, 'quantity': item.quantity} for item in sale.items.select_related('product')],
            )
        except InsufficientStockError as exc:
            return Response(exc.as_response_data(), status=status.HTTP_400_BAD_REQUEST)
        except (ValidationError, DRFValidationError) as exc:
            detail = exc.message_dict if hasattr(exc, 'message_dict') else getattr(exc, 'detail', exc.args)
            return Response(detail, status=status.HTTP_400_BAD_REQUEST)

        sale.status = 'confirmed'
        sale.save(update_fields=['status'])
        return Response({'detail': 'Продажа подтверждена и отправлена на склад', 'status': sale.status})

    @action(detail=True, methods=['post'])
    def unload(self, request, pk=None):
        """Склад выгружает товар. Без шагов товар уже списан при создании продажи."""
        sale = self.get_object()
        if sale.is_staged:
            return self._safe_unload_sale(request, sale.pk)
        return Response({'detail': 'Продажа выгружена со склада', 'status': sale.status})

    def _safe_unload_sale(self, request, pk):
        if request.user.role not in WAREHOUSE_ROLES:
            return Response({'detail': 'Выгрузить товар может только склад или менеджер.'}, status=status.HTTP_403_FORBIDDEN)

        from django.utils import timezone
        from warehouses.models import Stock, StockMovement

        with transaction.atomic():
            sale = Sale.objects.select_for_update().get(pk=pk)
            if sale.status != 'confirmed':
                return Response({'detail': 'Выгрузить можно только подтвержденную продажу.'}, status=status.HTTP_400_BAD_REQUEST)

            required_by_product = {}
            items_by_product = {}
            for item in sale.items.select_related('product'):
                required_by_product[item.product_id] = required_by_product.get(item.product_id, 0) + item.quantity
                items_by_product[item.product_id] = item

            stocks_by_product = {}
            insufficient_item = None
            for product_id, required_quantity in required_by_product.items():
                item = items_by_product[product_id]
                stock, _ = Stock.objects.select_for_update().get_or_create(
                    product=item.product,
                    warehouse=sale.warehouse,
                )
                stocks_by_product[product_id] = stock
                if stock.quantity < required_quantity and insufficient_item is None:
                    insufficient_item = (item, stock.quantity, required_quantity)

            if insufficient_item is not None:
                item, available_quantity, required_quantity = insufficient_item
                return Response(
                    {
                        'detail': (
                            f'Недостаточно остатка для товара "{item.product.name}". '
                            f'Доступно: {available_quantity}, требуется: {required_quantity}.'
                        )
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )

            for product_id, required_quantity in required_by_product.items():
                item = items_by_product[product_id]
                stock = stocks_by_product[product_id]
                stock.quantity -= required_quantity
                stock.save(update_fields=['quantity', 'updated_at'])

                StockMovement.objects.create(
                    product=item.product,
                    warehouse=sale.warehouse,
                    movement_type='out',
                    quantity=required_quantity,
                    reference_type='sale',
                    reference_id=sale.id,
                    note=f'Продажа {sale.number}',
                    created_by=request.user,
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
        """Delivery responsible marks sale as paid and completes it."""
        sale = self.get_object()
        if sale.status not in ({'delivered', 'payment_rejected'} if sale.is_staged else {'completed', 'delivered', 'payment_rejected'}):
            return Response({'detail': 'Отметить оплату можно только для проведенной продажи.'}, status=status.HTTP_400_BAD_REQUEST)
        if sale.delivery_responsible_type == 'agent' and request.user.role == 'agent' and sale.assigned_agent_id != request.user.id:
            return Response({'detail': 'Эта продажа не назначена текущему агенту.'}, status=status.HTTP_403_FORBIDDEN)
        if request.user.role not in DELIVERY_ROLES and request.user.role not in MANAGER_ROLES and request.user.role != 'warehouse_worker':
            return Response({'detail': 'Отметить оплату может ответственный за доставку, склад или менеджер.'}, status=status.HTTP_403_FORBIDDEN)

        from django.utils import timezone
        serializer = SaleMarkPaidSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        marked_amount = serializer.validated_data.get('amount', sale.total_amount)
        if marked_amount > sale.total_amount:
            return Response({'amount': 'Сумма оплаты не может быть больше суммы продажи.'}, status=status.HTTP_400_BAD_REQUEST)

        now = timezone.now()
        if sale.is_staged:
            # Деньги засчитает менеджер, когда проверит оплату.
            sale.status = 'payment_pending'
            sale.payment_marked_at = now
            sale.payment_marked_amount = marked_amount
            sale.payment_marked_by = request.user
            sale.payment_rejection_note = ''
            sale.save(update_fields=[
                'status', 'payment_marked_at', 'payment_marked_amount',
                'payment_marked_by', 'payment_rejection_note', 'updated_at',
            ])
            return Response(SaleSerializer(sale, context={'request': request}).data)

        sale.status = 'completed'
        sale.paid_amount = marked_amount
        sale.payment_marked_at = now
        sale.payment_marked_amount = marked_amount
        sale.payment_marked_by = request.user
        sale.payment_reviewed_at = now
        sale.payment_reviewed_by = request.user
        sale.payment_rejection_note = ''
        sale.save(update_fields=[
            'status',
            'paid_amount',
            'payment_marked_at',
            'payment_marked_amount',
            'payment_marked_by',
            'payment_reviewed_at',
            'payment_reviewed_by',
            'payment_rejection_note',
            'updated_at',
        ])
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
        sale.paid_amount = sale.payment_marked_amount or sale.total_amount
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
        try:
            sale.cancel(request.user)
        except ValidationError as exc:
            return Response(
                {'detail': exc.message if hasattr(exc, 'message') else exc.messages},
                status=status.HTTP_400_BAD_REQUEST
            )

        sale.refresh_from_db()
        data = SaleSerializer(sale, context={'request': request}).data
        data['detail'] = 'Продажа отменена.'
        return Response(data)

    @action(detail=True, methods=['get'])
    def payments(self, request, pk=None):
        """Get payments for this sale."""
        from finance.models import Payment
        from finance.serializers import PaymentListSerializer

        sale = self.get_object()
        payments = Payment.objects.filter(sale=sale).select_related('cashbox')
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

    @action(detail=True, methods=['get'])
    def expenses(self, request, pk=None):
        """Get expenses for this sale."""
        sale = self.get_object()
        expenses = sale.expenses.select_related('created_by', 'cashbox')
        expenses = apply_date_range(expenses, request, 'date')
        category = request.query_params.get('category')
        if category:
            expenses = expenses.filter(category=category)
        method = request.query_params.get('method')
        if method:
            expenses = expenses.filter(method=method)
        expenses = apply_search(expenses, request, ['note'])
        expenses = apply_ordering(expenses, request, ['date', 'amount', 'created_at'], ['-date', '-created_at'])
        return paginate_response(request, expenses, SaleExpenseSerializer, context={'request': request})

    @action(detail=True, methods=['post'])
    def pay(self, request, pk=None):
        """
        Принять оплату чека одним или несколькими способами (Mixed Payment).

        Тело запроса:
        {
            "payments": [
                {"method": "cash",     "cashbox": 1, "amount": "500.00"},
                {"method": "qr_kaspi", "cashbox": 2, "amount": "1000.00"}
            ],
            "complete_sale": true,
            "shift": 3  (необязательно — ID открытой кассовой смены)
        }
        """
        PAY_ROLES = {'super_admin', 'company_admin', 'manager', 'cashier', 'accountant'}
        if request.user.role not in PAY_ROLES:
            return Response(
                {'detail': 'У вас недостаточно прав для регистрации оплаты.'},
                status=status.HTTP_403_FORBIDDEN,
            )

        sale = self.get_object()

        if sale.status == 'cancelled':
            return Response(
                {'detail': 'Нельзя принять оплату по отменённой продаже.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        serializer = SaleMixedPaySerializer(data=request.data, context={'request': request})
        serializer.is_valid(raise_exception=True)

        payment_lines = serializer.validated_data['payments']
        do_complete = serializer.validated_data.get('complete_sale', True)
        shift = serializer.validated_data.get('shift')

        # Суммарная оплата
        total_paying = sum(p['amount'] for p in payment_lines)
        # Считаем по записанным платежам, а не по полю paid_amount. Розничный чек при
        # создании сразу получает paid_amount = итогу (он «не в долг»), хотя денег в кассу
        # ещё не проведено: касса создаёт чек, а затем платежом через /pay/ фиксирует
        # оплату, смену и кассу. По paid_amount остаток был бы 0, и каждая оплата на кассе
        # отклонялась бы как «превышает остаток долга».
        already_paid = sale.payments.aggregate(total=Sum('amount'))['total'] or Decimal('0.00')
        remaining = sale.total_amount - already_paid

        if total_paying > remaining:
            return Response(
                {
                    'detail': (
                        f'Сумма оплаты ({total_paying}) превышает остаток долга ({remaining}). '
                        f'Итог чека: {sale.total_amount}, уже оплачено: {already_paid}.'
                    )
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        from finance.models import Payment as FinPayment
        created_payments = []

        with transaction.atomic():
            for line in payment_lines:
                p = FinPayment.objects.create(
                    date=timezone.now().date(),
                    company=sale.company,
                    cashbox=line['cashbox'],
                    direction='in',
                    method=line['method'],
                    amount=line['amount'],
                    sale=sale,
                    shift=shift,
                    note=f'Оплата чека {sale.number}',
                    created_by=request.user,
                )
                created_payments.append(p)

            sale.refresh_from_db()

            # Оптовую продажу по шагам оплата не проводит: товар списывает выгрузка.
            if do_complete and not sale.is_staged and sale.paid_amount >= sale.total_amount:
                try:
                    sale.complete_sale(user=request.user)
                except (ValidationError, Exception) as exc:
                    raise DRFValidationError({'detail': str(exc)})

                try:
                    send_sale_receipt_to_printer_async(sale)
                except Exception:
                    pass

        sale.refresh_from_db()
        from sales.serializers import SaleSerializer as SS

        # Готовый текст чека — касса печатает его сразу в браузере, без отдельной
        # программы-агента. Сбой форматирования не должен отменять уже принятую оплату.
        try:
            receipt_text = format_receipt_text(
                sale, parse_receipt_width(request.data.get('receipt_width'))
            ) if sale.status == 'completed' else ''
        except Exception:  # noqa: BLE001
            receipt_text = ''

        return Response({
            'detail': f'Принято {len(created_payments)} платёж(а/ей) на сумму {total_paying}.',
            'sale': SS(sale, context={'request': request}).data,
            'receipt_text': receipt_text,
        })



class SaleExpenseViewSet(CompanyScopedMixin, viewsets.ModelViewSet):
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


class SaleReturnViewSet(CompanyScopedMixin, viewsets.ModelViewSet):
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

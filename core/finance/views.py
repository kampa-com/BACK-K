from rest_framework import viewsets, filters, status
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated
from django_filters.rest_framework import DjangoFilterBackend
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from accounts.permissions import IsAccountant, IsAccountantOrAgentReadOnly, IsNotCashier
from finance.filters import (
    CashboxFilter,
    EmployeeSalaryFilter,
    FinanceTransactionFilter,
    PaymentFilter,
)
from finance.models import (
    Cashbox, CashOperation, CashShift,
    EmployeeSalary, Payment, FinanceTransaction,
)
from finance.serializers import (
    CashboxSerializer,
    CashboxListSerializer,
    CashOperationSerializer,
    CashShiftSerializer,
    CashShiftListSerializer,
    CloseShiftSerializer,
    EmployeeSalarySerializer,
    EmployeeSalaryListSerializer,
    ManualExpenseListSerializer,
    ManualExpenseSerializer,
    OpenShiftSerializer,
    PaymentSerializer,
    PaymentListSerializer,
    FinanceTransactionSerializer,
)
from finance.shift_report import build_shift_report
from sales.models import Sale
from utils.api import StandardResultsSetPagination, paginate_response
from utils.tenancy import CompanyScopedMixin


MANUAL_EXPENSE_WRITE_ROLES = {'super_admin', 'company_admin', 'accountant', 'manager'}


class CashboxViewSet(CompanyScopedMixin, viewsets.ModelViewSet):
    """ViewSet for cashboxes."""
    queryset = Cashbox.objects.all()
    permission_classes = [IsAuthenticated, IsAccountantOrAgentReadOnly]
    pagination_class = StandardResultsSetPagination
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_class = CashboxFilter
    search_fields = ['name', 'currency']
    ordering_fields = ['name', 'balance', 'created_at']
    ordering = ['name']

    def get_serializer_class(self):
        if self.action == 'list':
            return CashboxListSerializer
        return CashboxSerializer

    def get_queryset(self):
        return Cashbox.objects.all()


# ─── Кассовые Смены ────────────────────────────────────────────────────────────

class CashShiftViewSet(CompanyScopedMixin, viewsets.GenericViewSet):
    """Управление кассовыми сменами (POS Shift Management)."""
    queryset = CashShift.objects.all()
    permission_classes = [IsAuthenticated]
    serializer_class = CashShiftSerializer
    pagination_class = StandardResultsSetPagination
    filter_backends = [DjangoFilterBackend, filters.OrderingFilter]
    filterset_fields = ['cashbox', 'cashier', 'status']
    ordering_fields = ['opened_at', 'closed_at']
    ordering = ['-opened_at']

    def get_queryset(self):
        qs = CashShift.objects.select_related('cashbox', 'cashier', 'company')
        user = self.request.user
        # В списке кассир видит только свои смены. В detail-действиях (close)
        # чужую смену отсекает явная проверка внутри close() — она даёт 403.
        # Если фильтровать по кассиру и здесь, get_object() отдаст 404 раньше,
        # чем сработает эта проверка (компания всё равно ограничена миксином).
        if self.action == 'list' and user.role == 'cashier':
            return qs.filter(cashier=user)
        return qs

    def list(self, request, *args, **kwargs):
        queryset = self.filter_queryset(self.get_queryset())
        return paginate_response(
            request, queryset, CashShiftListSerializer, context={'request': request}
        )

    def retrieve(self, request, *args, **kwargs):
        shift = self.get_object()
        return Response(CashShiftSerializer(shift).data)

    @action(detail=False, methods=['post'])
    def open(self, request):
        """Открыть новую кассовую смену."""
        serializer = OpenShiftSerializer(data=request.data, context={'request': request})
        serializer.is_valid(raise_exception=True)

        cashbox = serializer.validated_data['cashbox']
        company = request.user.company

        # Проверяем, нет ли уже открытой смены у этого кассира на этой кассе
        existing = CashShift.objects.filter(
            cashier=request.user,
            cashbox=cashbox,
            status='open',
        ).first()
        if existing:
            return Response(
                {'detail': f'У вас уже есть открытая смена #{existing.id} на кассе «{cashbox.name}».'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        shift = CashShift.objects.create(
            cashbox=cashbox,
            company=company,
            cashier=request.user,
            status='open',
            opening_amount=serializer.validated_data.get('opening_amount', 0),
            opening_note=serializer.validated_data.get('opening_note', ''),
        )
        return Response(CashShiftSerializer(shift).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=['post'])
    def close(self, request, pk=None):
        """Закрыть кассовую смену (Z-отчёт)."""
        shift = self.get_object()

        if shift.status == 'closed':
            return Response(
                {'detail': 'Смена уже закрыта.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Кассир может закрывать только свою смену; менеджер/админ — любую
        if request.user.role == 'cashier' and shift.cashier != request.user:
            return Response(
                {'detail': 'Вы можете закрывать только свою смену.'},
                status=status.HTTP_403_FORBIDDEN,
            )

        serializer = CloseShiftSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        try:
            shift.close(
                actual_amount=serializer.validated_data['closing_amount_actual'],
                closing_note=serializer.validated_data.get('closing_note', ''),
                user=request.user,
            )
        except ValidationError as e:
            return Response({'detail': str(e)}, status=status.HTTP_400_BAD_REQUEST)

        report = build_shift_report(shift)
        return Response({'shift': CashShiftSerializer(shift).data, 'z_report': report})

    @action(detail=True, methods=['get'])
    def x_report(self, request, pk=None):
        """X-отчёт: промежуточная сводка текущей смены (смена НЕ закрывается)."""
        shift = self.get_object()
        shift.calculate_expected_closing()
        report = build_shift_report(shift)
        return Response(report)

    @action(detail=False, methods=['get'])
    def current(self, request):
        """Текущая открытая смена кассира."""
        cashbox_id = request.query_params.get('cashbox')
        qs = CashShift.objects.filter(cashier=request.user, status='open')
        if cashbox_id:
            qs = qs.filter(cashbox_id=cashbox_id)
        shift = qs.select_related('cashbox', 'cashier').first()
        if not shift:
            return Response({'detail': 'Нет открытой смены.', 'shift': None})
        shift.calculate_expected_closing()
        return Response(CashShiftSerializer(shift).data)


# ─── Операции внесения / выемки ────────────────────────────────────────────────

class CashOperationViewSet(CompanyScopedMixin, viewsets.ModelViewSet):
    """Внесение и выемка (инкассация) наличных в кассовой смене."""
    queryset = CashOperation.objects.all()
    permission_classes = [IsAuthenticated]
    serializer_class = CashOperationSerializer
    pagination_class = StandardResultsSetPagination
    filter_backends = [DjangoFilterBackend, filters.OrderingFilter]
    filterset_fields = ['shift', 'cashbox', 'operation_type']
    ordering_fields = ['created_at', 'amount']
    ordering = ['-created_at']

    def get_queryset(self):
        return CashOperation.objects.select_related('shift', 'cashbox', 'company', 'created_by')

    def create(self, request, *args, **kwargs):
        # Проверяем права — кассир, менеджер, адм
        allowed_roles = {'super_admin', 'company_admin', 'manager', 'accountant', 'cashier'}
        if request.user.role not in allowed_roles:
            return Response(
                {'detail': 'Недостаточно прав для кассовых операций.'},
                status=status.HTTP_403_FORBIDDEN,
            )
        return super().create(request, *args, **kwargs)


# ─── Payments ──────────────────────────────────────────────────────────────────

class PaymentViewSet(CompanyScopedMixin, viewsets.ModelViewSet):
    """ViewSet for payments."""
    queryset = Payment.objects.all()
    # Деньги магазина — не дело кассира.
    permission_classes = [IsAuthenticated, IsNotCashier]
    pagination_class = StandardResultsSetPagination
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_class = PaymentFilter
    search_fields = ['sale__number', 'purchase__number', 'note']
    ordering_fields = ['date', 'amount', 'created_at']
    ordering = ['-date', '-created_at']

    def get_serializer_class(self):
        if self.action == 'list':
            return PaymentListSerializer
        return PaymentSerializer

    def get_queryset(self):
        queryset = Payment.objects.select_related('cashbox', 'sale', 'purchase', 'created_by')
        user = self.request.user
        if user.role == 'agent':
            return queryset.filter(
                Q(sale__assigned_agent=user) | Q(sale__created_by=user)
            ).distinct()
        return queryset

    def create(self, request, *args, **kwargs):
        if not hasattr(request.data, 'get'):
            # Тело-список или строка вместо объекта: .get() ниже упал бы с 500.
            return Response({'detail': 'Ожидается JSON-объект с полями платежа.'}, status=status.HTTP_400_BAD_REQUEST)
        if request.user.role == 'agent':
            sale_id = request.data.get('sale')
            purchase_id = request.data.get('purchase')
            direction = request.data.get('direction')

            if purchase_id:
                return Response({'detail': 'Агент не может создавать платежи по закупкам.'}, status=status.HTTP_403_FORBIDDEN)
            if not sale_id:
                return Response({'detail': 'Агент может создавать платеж только для своей продажи.'}, status=status.HTTP_403_FORBIDDEN)
            if direction != 'in':
                return Response({'detail': 'Агент может создавать только входящий платеж по продаже.'}, status=status.HTTP_403_FORBIDDEN)

            sale = Sale.objects.filter(id=sale_id).filter(
                Q(assigned_agent=request.user) | Q(created_by=request.user)
            ).first()
            if not sale:
                return Response({'detail': 'У вас недостаточно прав для платежа по этой продаже.'}, status=status.HTTP_403_FORBIDDEN)

            return super().create(request, *args, **kwargs)

        if request.user.role not in {'super_admin', 'company_admin', 'accountant'}:
            return Response({'detail': 'У вас недостаточно прав для выполнения данного действия.'}, status=status.HTTP_403_FORBIDDEN)
        return super().create(request, *args, **kwargs)

    def update(self, request, *args, **kwargs):
        if request.user.role not in {'super_admin', 'company_admin', 'accountant'}:
            return Response({'detail': 'У вас недостаточно прав для выполнения данного действия.'}, status=status.HTTP_403_FORBIDDEN)
        return super().update(request, *args, **kwargs)

    def partial_update(self, request, *args, **kwargs):
        if request.user.role not in {'super_admin', 'company_admin', 'accountant'}:
            return Response({'detail': 'У вас недостаточно прав для выполнения данного действия.'}, status=status.HTTP_403_FORBIDDEN)
        return super().partial_update(request, *args, **kwargs)

    def destroy(self, request, *args, **kwargs):
        if request.user.role not in {'super_admin', 'company_admin', 'accountant'}:
            return Response({'detail': 'У вас недостаточно прав для выполнения данного действия.'}, status=status.HTTP_403_FORBIDDEN)
        return super().destroy(request, *args, **kwargs)


class ManualExpenseViewSet(CompanyScopedMixin, viewsets.ModelViewSet):
    """ViewSet for standalone manual expenses like lunch and office costs."""
    queryset = Payment.objects.all()
    # Расходы магазина — не дело кассира.
    permission_classes = [IsAuthenticated, IsNotCashier]
    pagination_class = StandardResultsSetPagination
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_class = PaymentFilter
    search_fields = ['note']
    ordering_fields = ['date', 'amount', 'created_at']
    ordering = ['-date', '-created_at']

    def get_serializer_class(self):
        if self.action == 'list':
            return ManualExpenseListSerializer
        return ManualExpenseSerializer

    def get_queryset(self):
        return Payment.objects.select_related('cashbox', 'created_by').filter(
            direction='out',
            sale__isnull=True,
            purchase__isnull=True,
        )

    def create(self, request, *args, **kwargs):
        if request.user.role not in MANUAL_EXPENSE_WRITE_ROLES:
            return Response({'detail': 'У вас недостаточно прав для создания прочего расхода.'}, status=status.HTTP_403_FORBIDDEN)
        return super().create(request, *args, **kwargs)

    def update(self, request, *args, **kwargs):
        if request.user.role not in MANUAL_EXPENSE_WRITE_ROLES:
            return Response({'detail': 'У вас недостаточно прав для изменения прочего расхода.'}, status=status.HTTP_403_FORBIDDEN)
        return super().update(request, *args, **kwargs)

    def partial_update(self, request, *args, **kwargs):
        if request.user.role not in MANUAL_EXPENSE_WRITE_ROLES:
            return Response({'detail': 'У вас недостаточно прав для изменения прочего расхода.'}, status=status.HTTP_403_FORBIDDEN)
        return super().partial_update(request, *args, **kwargs)

    def destroy(self, request, *args, **kwargs):
        if request.user.role not in MANUAL_EXPENSE_WRITE_ROLES:
            return Response({'detail': 'У вас недостаточно прав для удаления прочего расхода.'}, status=status.HTTP_403_FORBIDDEN)
        return super().destroy(request, *args, **kwargs)


class TransactionViewSet(CompanyScopedMixin, viewsets.ReadOnlyModelViewSet):
    """Read-only viewset for finance transactions."""
    queryset = FinanceTransaction.objects.all()
    serializer_class = FinanceTransactionSerializer
    permission_classes = [IsAuthenticated, IsAccountant]
    pagination_class = StandardResultsSetPagination
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_class = FinanceTransactionFilter
    search_fields = ['note', 'payment__sale__number', 'payment__purchase__number']
    ordering_fields = ['date', 'amount', 'created_at']
    ordering = ['-date', '-created_at']

    def get_queryset(self):
        return FinanceTransaction.objects.select_related('cashbox', 'payment', 'created_by')


class EmployeeSalaryViewSet(CompanyScopedMixin, viewsets.ModelViewSet):
    """ViewSet for employee salaries."""
    queryset = EmployeeSalary.objects.all()
    permission_classes = [IsAuthenticated, IsAccountant]
    pagination_class = StandardResultsSetPagination
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_class = EmployeeSalaryFilter
    search_fields = ['employee__email', 'employee__first_name', 'employee__last_name', 'note']
    ordering_fields = ['date', 'amount', 'created_at', 'paid_at']
    ordering = ['-date', '-created_at']

    def get_serializer_class(self):
        if self.action == 'list':
            return EmployeeSalaryListSerializer
        return EmployeeSalarySerializer

    def get_queryset(self):
        return EmployeeSalary.objects.select_related('company', 'employee', 'cashbox', 'created_by')

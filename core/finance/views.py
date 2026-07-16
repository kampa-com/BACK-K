from rest_framework import viewsets, filters, status
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated
from django_filters.rest_framework import DjangoFilterBackend
from django.db.models import Q

from accounts.permissions import IsAccountant, IsAccountantOrAgentReadOnly, IsNotCashier
from finance.filters import (
    CashboxFilter,
    EmployeeSalaryFilter,
    FinanceTransactionFilter,
    PaymentFilter,
)
from finance.models import Cashbox, EmployeeSalary, Payment, FinanceTransaction
from finance.serializers import (
    CashboxSerializer,
    CashboxListSerializer,
    EmployeeSalarySerializer,
    EmployeeSalaryListSerializer,
    ManualExpenseListSerializer,
    ManualExpenseSerializer,
    PaymentSerializer,
    PaymentListSerializer,
    FinanceTransactionSerializer,
)
from sales.models import Sale
from utils.api import StandardResultsSetPagination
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

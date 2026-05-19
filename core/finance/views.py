from rest_framework import viewsets, filters
from rest_framework.permissions import IsAuthenticated
from django_filters.rest_framework import DjangoFilterBackend

from accounts.permissions import IsAccountant
from finance.models import Cashbox, EmployeeSalary, Payment, FinanceTransaction
from finance.serializers import (
    CashboxSerializer,
    CashboxListSerializer,
    EmployeeSalarySerializer,
    EmployeeSalaryListSerializer,
    PaymentSerializer,
    PaymentListSerializer,
    FinanceTransactionSerializer,
)


class CashboxViewSet(viewsets.ModelViewSet):
    """ViewSet for cashboxes."""
    queryset = Cashbox.objects.all()
    permission_classes = [IsAuthenticated, IsAccountant]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_fields = ['company', 'type', 'is_active']
    search_fields = ['name', 'currency']
    ordering_fields = ['name', 'balance', 'created_at']
    ordering = ['name']

    def get_serializer_class(self):
        if self.action == 'list':
            return CashboxListSerializer
        return CashboxSerializer

    def get_queryset(self):
        return Cashbox.objects.all()


class PaymentViewSet(viewsets.ModelViewSet):
    """ViewSet for payments."""
    queryset = Payment.objects.all()
    permission_classes = [IsAuthenticated, IsAccountant]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_fields = ['company', 'cashbox', 'direction', 'method', 'sale', 'purchase']
    search_fields = ['sale__number', 'purchase__number', 'note']
    ordering_fields = ['date', 'amount', 'created_at']
    ordering = ['-date', '-created_at']

    def get_serializer_class(self):
        if self.action == 'list':
            return PaymentListSerializer
        return PaymentSerializer

    def get_queryset(self):
        return Payment.objects.select_related('cashbox', 'sale', 'purchase', 'created_by')


class TransactionViewSet(viewsets.ReadOnlyModelViewSet):
    """Read-only viewset for finance transactions."""
    queryset = FinanceTransaction.objects.all()
    serializer_class = FinanceTransactionSerializer
    permission_classes = [IsAuthenticated, IsAccountant]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_fields = ['company', 'cashbox', 'direction', 'payment']
    search_fields = ['note', 'payment__sale__number', 'payment__purchase__number']
    ordering_fields = ['date', 'amount', 'created_at']
    ordering = ['-date', '-created_at']

    def get_queryset(self):
        return FinanceTransaction.objects.select_related('cashbox', 'payment', 'created_by')


class EmployeeSalaryViewSet(viewsets.ModelViewSet):
    """ViewSet for employee salaries."""
    queryset = EmployeeSalary.objects.all()
    permission_classes = [IsAuthenticated, IsAccountant]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_fields = ['company', 'employee', 'cashbox', 'status', 'date']
    search_fields = ['employee__email', 'employee__first_name', 'employee__last_name', 'note']
    ordering_fields = ['date', 'amount', 'created_at', 'paid_at']
    ordering = ['-date', '-created_at']

    def get_serializer_class(self):
        if self.action == 'list':
            return EmployeeSalaryListSerializer
        return EmployeeSalarySerializer

    def get_queryset(self):
        return EmployeeSalary.objects.select_related('company', 'employee', 'cashbox', 'created_by')

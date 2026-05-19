from rest_framework import viewsets, filters, status
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated
from django_filters.rest_framework import DjangoFilterBackend

from counterparties.models import Customer, Supplier
from counterparties.serializers import (
    CustomerSerializer,
    CustomerListSerializer,
    SupplierSerializer,
    SupplierListSerializer,
)
from accounts.permissions import IsManager, IsManagerOrAgent


MANAGER_ROLES = {'super_admin', 'company_admin', 'manager'}


class CustomerViewSet(viewsets.ModelViewSet):
    """ViewSet for customer model."""
    queryset = Customer.objects.all()
    permission_classes = [IsAuthenticated, IsManagerOrAgent]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_fields = ['company', 'agent', 'is_active']
    search_fields = ['name', 'legal_name', 'inn', 'phone', 'email', 'contact_person']
    ordering_fields = ['name', 'created_at', 'balance']
    ordering = ['name']

    def get_serializer_class(self):
        if self.action == 'list':
            return CustomerListSerializer
        return CustomerSerializer

    def get_queryset(self):
        queryset = Customer.objects.select_related('agent', 'company', 'created_by')
        if self.request.user.role == 'agent':
            return queryset.filter(agent=self.request.user)
        return queryset

    def create(self, request, *args, **kwargs):
        if request.user.role not in MANAGER_ROLES:
            return Response({'detail': 'Создавать клиентов может только менеджер.'}, status=status.HTTP_403_FORBIDDEN)
        return super().create(request, *args, **kwargs)

    def update(self, request, *args, **kwargs):
        if request.user.role not in MANAGER_ROLES:
            return Response({'detail': 'Изменять клиентов может только менеджер.'}, status=status.HTTP_403_FORBIDDEN)
        return super().update(request, *args, **kwargs)

    def partial_update(self, request, *args, **kwargs):
        if request.user.role not in MANAGER_ROLES:
            return Response({'detail': 'Изменять клиентов может только менеджер.'}, status=status.HTTP_403_FORBIDDEN)
        return super().partial_update(request, *args, **kwargs)

    @action(detail=True, methods=['get'])
    def sales(self, request, pk=None):
        """Get sales for this customer."""
        from sales.models import Sale
        from sales.serializers import SaleListSerializer

        customer = self.get_object()
        sales = Sale.objects.filter(customer=customer).order_by('-date')[:20]
        serializer = SaleListSerializer(sales, many=True)
        return Response(serializer.data)


class SupplierViewSet(viewsets.ModelViewSet):
    """ViewSet for supplier model."""
    queryset = Supplier.objects.all()
    permission_classes = [IsAuthenticated, IsManager]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_fields = ['company', 'is_active']
    search_fields = ['name', 'legal_name', 'inn', 'phone', 'email', 'contact_person']
    ordering_fields = ['name', 'created_at', 'balance']
    ordering = ['name']

    def get_serializer_class(self):
        if self.action == 'list':
            return SupplierListSerializer
        return SupplierSerializer

    def get_queryset(self):
        return Supplier.objects.all()

    @action(detail=True, methods=['get'])
    def purchases(self, request, pk=None):
        """Get purchases for this supplier."""
        from purchases.models import Purchase
        from purchases.serializers import PurchaseListSerializer

        supplier = self.get_object()
        purchases = Purchase.objects.filter(supplier=supplier).order_by('-date')[:20]
        serializer = PurchaseListSerializer(purchases, many=True)
        return Response(serializer.data)

from rest_framework import viewsets, filters, status
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated
from django_filters.rest_framework import DjangoFilterBackend
from django.db.models import Q
from utils.api import apply_date_range, apply_ordering, apply_search, paginate_response
from utils.tenancy import CompanyScopedMixin

from companies.models import Company
from companies.utils import get_request_company
from counterparties.models import Customer, DebtEntry, Supplier
from counterparties.serializers import (
    CustomerManualDebtSerializer,
    CustomerSerializer,
    CustomerListSerializer,
    CustomerSelectSerializer,
    DebtEntrySerializer,
    ManualDebtSettlementSerializer,
    SupplierSerializer,
    SupplierListSerializer,
    SupplierSelectSerializer,
)
from accounts.permissions import IsManager, IsManagerAgentOrCashier, IsManagerOrAgent


MANAGER_ROLES = {'super_admin', 'company_admin', 'manager'}


def get_visible_company_ids_for_user(user):
    """Компании, чьи данные пользователь вправе видеть.

    У сотрудника это ровно его компания; у super_admin — все (он владелец сервиса).
    """
    if getattr(user, 'is_super_admin', False):
        return list(Company.objects.values_list('id', flat=True))

    company_id = getattr(user, 'company_id', None)
    return [company_id] if company_id else []


class CustomerViewSet(CompanyScopedMixin, viewsets.ModelViewSet):
    """ViewSet for customer model."""
    queryset = Customer.objects.all()
    # Кассир обслуживает покупателей: ему нужно их находить и заводить.
    permission_classes = [IsAuthenticated, IsManagerAgentOrCashier]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_fields = ['company', 'agent', 'is_active']
    search_fields = ['name', 'legal_name', 'inn', 'phone', 'email', 'contact_person']
    ordering_fields = ['name', 'created_at', 'balance']
    ordering = ['name']
    select_search_fields = ['name', 'legal_name', 'inn', 'phone', 'email', 'contact_person']

    def get_serializer_class(self):
        if self.action == 'list':
            return CustomerListSerializer
        return CustomerSerializer

    def get_queryset(self):
        queryset = Customer.objects.select_related('agent', 'company', 'created_by').prefetch_related('agents')
        if self.request.user.role == 'agent':
            return queryset.filter(
                company_id__in=get_visible_company_ids_for_user(self.request.user)
            ).filter(
                Q(agents=self.request.user)
            ).distinct()
        return queryset

    @action(detail=False, methods=['get'])
    def select(self, request):
        queryset = self.get_queryset().order_by('name').distinct()
        queryset = apply_search(queryset, request, self.select_search_fields)
        return paginate_response(request, queryset, CustomerSelectSerializer, context={'request': request})

    def create(self, request, *args, **kwargs):
        if request.user.role not in MANAGER_ROLES and request.user.role != 'agent':
            return Response({'detail': '?????????????????? ???????????????? ?????????? ???????????? ????????????????.'}, status=status.HTTP_403_FORBIDDEN)
        return super().create(request, *args, **kwargs)

    def update(self, request, *args, **kwargs):
        if request.user.role not in MANAGER_ROLES:
            return Response({'detail': 'РР·РјРµРЅСЏС‚СЊ РєР»РёРµРЅС‚РѕРІ РјРѕР¶РµС‚ С‚РѕР»СЊРєРѕ РјРµРЅРµРґР¶РµСЂ.'}, status=status.HTTP_403_FORBIDDEN)
        return super().update(request, *args, **kwargs)

    def partial_update(self, request, *args, **kwargs):
        if request.user.role not in MANAGER_ROLES:
            return Response({'detail': 'РР·РјРµРЅСЏС‚СЊ РєР»РёРµРЅС‚РѕРІ РјРѕР¶РµС‚ С‚РѕР»СЊРєРѕ РјРµРЅРµРґР¶РµСЂ.'}, status=status.HTTP_403_FORBIDDEN)
        return super().partial_update(request, *args, **kwargs)

    @action(detail=True, methods=['get'])
    def sales(self, request, pk=None):
        """Get sales for this customer."""
        from sales.models import Sale
        from sales.serializers import SaleListSerializer

        customer = self.get_object()
        sales = Sale.objects.filter(customer=customer)
        sales = apply_date_range(sales, request, 'date')
        status_value = request.query_params.get('status')
        if status_value:
            sales = sales.filter(status=status_value)
        delivery_status = request.query_params.get('delivery_status')
        if delivery_status:
            sales = sales.filter(delivery_status=delivery_status)
        sales = apply_search(sales, request, ['number', 'note'])
        sales = apply_ordering(sales, request, ['date', 'created_at', 'total_amount'], ['-date', '-created_at'])
        return paginate_response(request, sales, SaleListSerializer)

    @action(detail=True, methods=['get'])
    def debt_history(self, request, pk=None):
        customer = self.get_object()
        entries = customer.debt_entries.select_related('created_by')
        entries = apply_date_range(entries, request, 'date')
        source_type = request.query_params.get('source_type')
        if source_type:
            entries = entries.filter(source_type=source_type)
        direction = request.query_params.get('direction')
        if direction:
            entries = entries.filter(direction=direction)
        entries = apply_search(entries, request, ['note'])
        entries = apply_ordering(entries, request, ['date', 'amount', 'created_at'], ['-date', '-created_at'])
        return paginate_response(request, entries, DebtEntrySerializer, context={'request': request})

    @action(detail=True, methods=['post'])
    def add_manual_debt(self, request, pk=None):
        if request.user.role not in MANAGER_ROLES and request.user.role != 'agent':
            return Response({'detail': 'Р”РѕР±Р°РІР»СЏС‚СЊ РґРѕР»Рі РІСЂСѓС‡РЅСѓСЋ РјРѕР¶РµС‚ С‚РѕР»СЊРєРѕ РјРµРЅРµРґР¶РµСЂ.'}, status=status.HTTP_403_FORBIDDEN)

        customer = self.get_object()
        serializer = CustomerManualDebtSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        entry = DebtEntry.objects.create(
            date=serializer.validated_data['date'],
            company=customer.company,
            customer=customer,
            source_type='manual',
            direction='increase',
            amount=serializer.validated_data['amount'],
            note=serializer.validated_data.get('note', ''),
            created_by=request.user,
        )
        return Response(DebtEntrySerializer(entry, context={'request': request}).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=['post'])
    def settle_manual_debt(self, request, pk=None):
        if request.user.role not in MANAGER_ROLES and request.user.role != 'agent':
            return Response({'detail': 'РЎРїРёСЃС‹РІР°С‚СЊ РґРѕР»Рі РІСЂСѓС‡РЅСѓСЋ РјРѕР¶РµС‚ С‚РѕР»СЊРєРѕ РјРµРЅРµРґР¶РµСЂ.'}, status=status.HTTP_403_FORBIDDEN)

        customer = self.get_object()
        serializer = ManualDebtSettlementSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        amount = serializer.validated_data['amount']
        if amount > customer.balance:
            return Response({'amount': 'РЎСѓРјРјР° СЃРїРёСЃР°РЅРёСЏ РЅРµ РјРѕР¶РµС‚ Р±С‹С‚СЊ Р±РѕР»СЊС€Рµ С‚РµРєСѓС‰РµРіРѕ РґРѕР»РіР°.'}, status=status.HTTP_400_BAD_REQUEST)

        entry = DebtEntry.objects.create(
            date=serializer.validated_data['date'],
            company=customer.company,
            customer=customer,
            source_type='manual',
            direction='decrease',
            amount=amount,
            note=serializer.validated_data.get('note', ''),
            created_by=request.user,
        )
        return Response(DebtEntrySerializer(entry, context={'request': request}).data, status=status.HTTP_201_CREATED)


class SupplierViewSet(CompanyScopedMixin, viewsets.ModelViewSet):
    """ViewSet for supplier model."""
    queryset = Supplier.objects.all()
    permission_classes = [IsAuthenticated, IsManager]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_fields = ['company', 'is_active']
    search_fields = ['name', 'legal_name', 'inn', 'phone', 'email', 'contact_person']
    ordering_fields = ['name', 'created_at', 'balance']
    ordering = ['name']
    select_search_fields = ['name', 'legal_name', 'inn', 'phone', 'email', 'contact_person']

    def get_serializer_class(self):
        if self.action == 'list':
            return SupplierListSerializer
        return SupplierSerializer

    def get_queryset(self):
        return Supplier.objects.all()

    @action(detail=False, methods=['get'])
    def select(self, request):
        queryset = self.get_queryset().order_by('name').distinct()
        queryset = apply_search(queryset, request, self.select_search_fields)
        return paginate_response(request, queryset, SupplierSelectSerializer, context={'request': request})

    @action(detail=True, methods=['get'])
    def purchases(self, request, pk=None):
        """Get purchases for this supplier."""
        from purchases.models import Purchase
        from purchases.serializers import PurchaseListSerializer

        supplier = self.get_object()
        purchases = Purchase.objects.filter(supplier=supplier)
        purchases = apply_date_range(purchases, request, 'date')
        status_value = request.query_params.get('status')
        if status_value:
            purchases = purchases.filter(status=status_value)
        purchases = apply_search(purchases, request, ['number', 'note', 'warehouse_note'])
        purchases = apply_ordering(purchases, request, ['date', 'created_at', 'total_amount'], ['-date', '-created_at'])
        return paginate_response(request, purchases, PurchaseListSerializer)

    @action(detail=True, methods=['get'])
    def debt_history(self, request, pk=None):
        supplier = self.get_object()
        entries = supplier.debt_entries.select_related('created_by')
        entries = apply_date_range(entries, request, 'date')
        source_type = request.query_params.get('source_type')
        if source_type:
            entries = entries.filter(source_type=source_type)
        direction = request.query_params.get('direction')
        if direction:
            entries = entries.filter(direction=direction)
        entries = apply_search(entries, request, ['note'])
        entries = apply_ordering(entries, request, ['date', 'amount', 'created_at'], ['-date', '-created_at'])
        return paginate_response(request, entries, DebtEntrySerializer, context={'request': request})

    @action(detail=True, methods=['post'])
    def add_manual_debt(self, request, pk=None):
        supplier = self.get_object()
        serializer = CustomerManualDebtSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        entry = DebtEntry.objects.create(
            date=serializer.validated_data['date'],
            company=supplier.company,
            supplier=supplier,
            source_type='manual',
            direction='increase',
            amount=serializer.validated_data['amount'],
            note=serializer.validated_data.get('note', ''),
            created_by=request.user,
        )
        return Response(DebtEntrySerializer(entry, context={'request': request}).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=['post'])
    def settle_manual_debt(self, request, pk=None):
        supplier = self.get_object()
        serializer = ManualDebtSettlementSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        amount = serializer.validated_data['amount']
        if amount > supplier.balance:
            return Response({'amount': 'РЎСѓРјРјР° СЃРїРёСЃР°РЅРёСЏ РЅРµ РјРѕР¶РµС‚ Р±С‹С‚СЊ Р±РѕР»СЊС€Рµ С‚РµРєСѓС‰РµРіРѕ РґРѕР»РіР°.'}, status=status.HTTP_400_BAD_REQUEST)

        entry = DebtEntry.objects.create(
            date=serializer.validated_data['date'],
            company=supplier.company,
            supplier=supplier,
            source_type='manual',
            direction='decrease',
            amount=amount,
            note=serializer.validated_data.get('note', ''),
            created_by=request.user,
        )
        return Response(DebtEntrySerializer(entry, context={'request': request}).data, status=status.HTTP_201_CREATED)

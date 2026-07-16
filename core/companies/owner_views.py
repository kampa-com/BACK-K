"""Панель владельца сервиса: управление компаниями-клиентами.

Доступна только super_admin. Тут владелец KAMPA видит своих клиентов
(компании-арендаторов), заводит новых и отключает тех, кто перестал платить.
"""
from django.db.models import Count, Max, Q, Sum
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework import filters, status, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from accounts.permissions import IsSuperAdmin
from utils.api import paginate_response

from .models import Company
from .owner_serializers import TenantCreateSerializer, TenantListSerializer


class TenantViewSet(viewsets.GenericViewSet):
    """Компании-клиенты глазами владельца сервиса."""

    queryset = Company.objects.all()
    permission_classes = [IsAuthenticated, IsSuperAdmin]
    serializer_class = TenantListSerializer
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_fields = ['is_active']
    search_fields = ['name', 'legal_name', 'inn', 'phone', 'email']
    ordering_fields = ['name', 'created_at']
    ordering = ['-created_at']

    def get_queryset(self):
        # Считаем по каждой компании отдельными агрегатами: distinct обязателен,
        # иначе JOIN'ы размножат строки и цифры будут завышены.
        return Company.objects.prefetch_related('members__user').annotate(
            staff_count=Count('staff', distinct=True),
            products_count=Count('products', filter=Q(products__is_active=True), distinct=True),
            sales_count=Count('sales', distinct=True),
            revenue=Sum('sales__total_amount', filter=Q(sales__status='completed')),
            last_sale_at=Max('sales__created_at'),
        )

    def list(self, request, *args, **kwargs):
        queryset = self.filter_queryset(self.get_queryset())
        return paginate_response(
            request, queryset, TenantListSerializer, context={'request': request}
        )

    def retrieve(self, request, *args, **kwargs):
        company = self.get_object()
        return Response(TenantListSerializer(company, context={'request': request}).data)

    def create(self, request, *args, **kwargs):
        """Завести компанию вместе с её владельцем."""
        serializer = TenantCreateSerializer(data=request.data, context={'request': request})
        serializer.is_valid(raise_exception=True)
        company = serializer.save()

        created = self.get_queryset().get(pk=company.pk)
        return Response(
            TenantListSerializer(created, context={'request': request}).data,
            status=status.HTTP_201_CREATED,
        )

    @action(detail=True, methods=['post'])
    def block(self, request, pk=None):
        """Отключить компанию: её сотрудники перестают попадать в систему."""
        company = self.get_object()
        if not company.is_active:
            return Response({'detail': 'Компания уже отключена.'}, status=status.HTTP_400_BAD_REQUEST)

        company.is_active = False
        company.save(update_fields=['is_active', 'updated_at'])
        return Response(TenantListSerializer(self.get_queryset().get(pk=company.pk)).data)

    @action(detail=True, methods=['post'])
    def unblock(self, request, pk=None):
        """Вернуть компании доступ."""
        company = self.get_object()
        if company.is_active:
            return Response({'detail': 'Компания уже активна.'}, status=status.HTTP_400_BAD_REQUEST)

        company.is_active = True
        company.save(update_fields=['is_active', 'updated_at'])
        return Response(TenantListSerializer(self.get_queryset().get(pk=company.pk)).data)

    @action(detail=False, methods=['get'])
    def summary(self, request):
        """Сводка по всем клиентам для шапки панели."""
        companies = Company.objects.all()
        active = companies.filter(is_active=True).count()

        return Response({
            'companies_total': companies.count(),
            'companies_active': active,
            'companies_blocked': companies.count() - active,
        })

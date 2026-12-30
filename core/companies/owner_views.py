"""Панель владельца сервиса: управление компаниями-клиентами.

Доступна только super_admin. Тут владелец KAMPA видит своих клиентов
(компании-арендаторов), заводит новых, отключает тех, кто перестал платить,
управляет их пользователями/паролями, смотрит глубокую аналитику и ошибки.
"""
from django.db.models import Count, IntegerField, Max, OuterRef, Subquery, Sum
from django.db.models.functions import Coalesce
from django.utils import timezone
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework import filters, status, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework_simplejwt.tokens import RefreshToken

from accounts.models import User
from accounts.permissions import IsSuperAdmin
from products.models import Product
from sales.models import Sale
from utils.api import paginate_response

from .models import Company
from .owner_serializers import (
    TenantCreateSerializer,
    TenantListSerializer,
    TenantUserSerializer,
    TenantResetPasswordSerializer,
    TenantSupportNotesSerializer,
    TenantImpersonateSerializer,
)


def _per_company(queryset, aggregate):
    """Агрегат по строкам одной компании отдельным подзапросом.

    Через общий annotate() товары, продажи и сотрудники перемножались: на тысяче
    товаров и нескольких тысячах продаж список зависал, а выручка завышалась.
    """
    return Subquery(
        queryset.filter(company=OuterRef('pk')).order_by().values('company').annotate(value=aggregate).values('value')
    )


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
        return Company.objects.prefetch_related('members__user').annotate(
            staff_count=Coalesce(_per_company(User.objects.all(), Count('pk')), 0, output_field=IntegerField()),
            products_count=Coalesce(
                _per_company(Product.objects.filter(is_active=True), Count('pk')), 0, output_field=IntegerField(),
            ),
            sales_count=Coalesce(_per_company(Sale.objects.all(), Count('pk')), 0, output_field=IntegerField()),
            revenue=_per_company(
                Sale.objects.filter(status__in=Sale.STOCK_WRITTEN_OFF_STATUSES), Sum('total_amount'),
            ),
            last_sale_at=_per_company(Sale.objects.all(), Max('created_at')),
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

    @action(detail=True, methods=['get'])
    def users(self, request, pk=None):
        """Список всех пользователей выбранной компании."""
        company = self.get_object()
        users = User.objects.filter(company=company).order_by('-date_joined')
        return Response(TenantUserSerializer(users, many=True).data)

    @action(detail=True, methods=['post'])
    def reset_user_password(self, request, pk=None):
        """Сбросить или установить новый пароль для сотрудника компании."""
        company = self.get_object()
        serializer = TenantResetPasswordSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        user_id = serializer.validated_data['user_id']
        new_password = serializer.validated_data['new_password']

        try:
            target_user = User.objects.get(pk=user_id, company=company)
        except User.DoesNotExist:
            return Response(
                {'detail': 'Пользователь не найден в данной компании.'},
                status=status.HTTP_404_NOT_FOUND
            )

        target_user.set_password(new_password)
        target_user.token_version += 1  # Сбрасываем текущие сессии
        target_user.save(update_fields=['password', 'token_version'])

        return Response({
            'detail': f'Пароль для {target_user.email} успешно обновлён.',
            'user': TenantUserSerializer(target_user).data
        })

    @action(detail=True, methods=['post'])
    def impersonate(self, request, pk=None):
        """Войти в систему от имени сотрудника компании (для техподдержки)."""
        company = self.get_object()
        serializer = TenantImpersonateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        user_id = serializer.validated_data['user_id']
        try:
            target_user = User.objects.get(pk=user_id, company=company)
        except User.DoesNotExist:
            return Response(
                {'detail': 'Пользователь не найден в данной компании.'},
                status=status.HTTP_404_NOT_FOUND
            )

        refresh = RefreshToken.for_user(target_user)
        refresh['token_version'] = target_user.token_version

        return Response({
            'access': str(refresh.access_token),
            'refresh': str(refresh),
            'user': TenantUserSerializer(target_user).data,
            'detail': f'Сгенерирован токен авторизации для входа под пользователем {target_user.email}'
        })

    @action(detail=True, methods=['post'])
    def update_support_notes(self, request, pk=None):
        """Сохранить заметки техподдержки по компании."""
        company = self.get_object()
        serializer = TenantSupportNotesSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        company.support_notes = serializer.validated_data['support_notes']
        company.save(update_fields=['support_notes', 'updated_at'])

        return Response(TenantListSerializer(company, context={'request': request}).data)

    @action(detail=True, methods=['get'])
    def analytics(self, request, pk=None):
        """Детальная аналитика компании (продажи, склады, сотрудники, ошибки)."""
        company = self.get_object()

        # Статистика по продажам
        sales_qs = company.sales.all()
        revenue_total = sales_qs.filter(status__in=Sale.STOCK_WRITTEN_OFF_STATUSES).aggregate(total=Sum('total_amount'))['total'] or 0
        sales_count = sales_qs.count()
        sales_completed = sales_qs.filter(status='completed').count()
        sales_draft = sales_qs.filter(status='draft').count()

        # Продукты и склады
        products_count = company.products.filter(is_active=True).count()
        warehouses_count = company.warehouses.filter(is_active=True).count()
        staff_count = company.staff.filter(is_active=True).count()

        # Ошибки компании
        from logs.models import SystemErrorLog
        unresolved_errors = SystemErrorLog.objects.filter(company=company, is_resolved=False).count()

        # Последние продажи
        recent_sales = list(
            sales_qs.order_by('-created_at')[:5].values('id', 'number', 'date', 'total_amount', 'status')
        )

        return Response({
            'company_id': company.id,
            'company_name': company.name,
            'revenue_total': f'{revenue_total:.2f}',
            'sales_count': sales_count,
            'sales_completed_count': sales_completed,
            'sales_draft_count': sales_draft,
            'products_count': products_count,
            'warehouses_count': warehouses_count,
            'staff_count': staff_count,
            'unresolved_errors_count': unresolved_errors,
            'recent_sales': recent_sales,
        })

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

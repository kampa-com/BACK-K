from decimal import Decimal
from rest_framework import viewsets, status
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated
from django.contrib.auth import update_session_auth_hash
from django.db.models import Q
from utils.api import StandardResultsSetPagination, apply_date_range, apply_ordering, apply_search, paginate_response

from companies.utils import get_default_company
from .models import User
from .serializers import (
    UserSerializer,
    UserListSerializer,
    UserAdminCreateSerializer,
    UserAdminUpdateSerializer,
    UserUpdateSerializer,
    ChangePasswordSerializer,
    AdminSetPasswordSerializer,
)
from .permissions import IsSuperAdmin, IsCompanyAdmin, IsNotCashier


class UserViewSet(viewsets.ModelViewSet):
    """ViewSet for User model"""
    queryset = User.objects.all()
    permission_classes = [IsAuthenticated]

    def get_permissions(self):
        """Список сотрудников кассиру не положен, но свой профиль он открывать должен."""
        if self.action == 'list':
            return [IsAuthenticated(), IsNotCashier()]
        return super().get_permissions()

    def get_serializer_class(self):
        user = getattr(self.request, 'user', None)
        role = getattr(user, 'role', None) if getattr(user, 'is_authenticated', False) else None

        if self.action == 'list':
            return UserListSerializer
        elif self.action == 'create':
            return UserAdminCreateSerializer
        elif self.action in ['update', 'partial_update']:
            if role in ['super_admin', 'company_admin']:
                return UserAdminUpdateSerializer
            return UserUpdateSerializer
        return UserSerializer

    def create(self, request, *args, **kwargs):
        role = getattr(request.user, 'role', None) if getattr(request.user, 'is_authenticated', False) else None
        if role not in ['super_admin', 'company_admin']:
            return Response({'detail': 'Создавать пользователей может только администратор.'}, status=status.HTTP_403_FORBIDDEN)
        return super().create(request, *args, **kwargs)

    def update(self, request, *args, **kwargs):
        user = self.get_object()
        role = getattr(request.user, 'role', None) if getattr(request.user, 'is_authenticated', False) else None
        if role not in ['super_admin', 'company_admin'] and user != request.user:
            return Response({'detail': 'Можно изменять только свой профиль.'}, status=status.HTTP_403_FORBIDDEN)
        return super().update(request, *args, **kwargs)

    def partial_update(self, request, *args, **kwargs):
        user = self.get_object()
        role = getattr(request.user, 'role', None) if getattr(request.user, 'is_authenticated', False) else None
        if role not in ['super_admin', 'company_admin'] and user != request.user:
            return Response({'detail': 'Можно изменять только свой профиль.'}, status=status.HTTP_403_FORBIDDEN)
        return super().partial_update(request, *args, **kwargs)

    def get_queryset(self):
        user = getattr(self.request, 'user', None)

        # If unauthenticated, return empty queryset
        if not getattr(user, 'is_authenticated', False):
            return User.objects.none()

        # Super admin can see all users
        if getattr(user, 'is_super_admin', False):
            return User.objects.all()

        # Company admin can see users in their companies
        if getattr(user, 'is_company_admin', False):
            return User.objects.filter(companies__in=user.companies.all()).distinct()

        # Others can only see themselves
        return User.objects.filter(id=user.id)

    @action(detail=False, methods=['get'])
    def me(self, request):
        """Get current user info"""
        serializer = self.get_serializer(request.user)
        return Response(serializer.data)

    @action(detail=False, methods=['put', 'patch'])
    def update_profile(self, request):
        """Update current user profile"""
        serializer = UserUpdateSerializer(request.user, data=request.data, partial=True)
        if serializer.is_valid():
            serializer.save()
            return Response(serializer.data)
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

    @action(detail=False, methods=['post'])
    def change_password(self, request):
        """Change user password"""
        serializer = ChangePasswordSerializer(data=request.data, context={'user': request.user})
        if serializer.is_valid():
            user = request.user

            # Check old password
            if not user.check_password(serializer.validated_data['old_password']):
                return Response(
                    {'old_password': 'Неверный пароль'},
                    status=status.HTTP_400_BAD_REQUEST
                )

            # Set new password
            user.set_password(serializer.validated_data['new_password'])
            user.token_version += 1
            user.save(update_fields=['password', 'token_version'])

            # Update session to prevent logout
            update_session_auth_hash(request, user)

            return Response({
                'detail': 'Пароль успешно изменен',
                'reauth_required': True,
            })

        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

    @action(detail=True, methods=['post'])
    def set_password(self, request, pk=None):
        """Allow admins to change another user's password without old password."""
        role = getattr(request.user, 'role', None) if getattr(request.user, 'is_authenticated', False) else None
        if role not in ['super_admin', 'company_admin']:
            return Response(
                {'detail': 'Только администратор может менять пароль другому пользователю.'},
                status=status.HTTP_403_FORBIDDEN
            )

        target_user = self.get_object()
        serializer = AdminSetPasswordSerializer(data=request.data, context={'user': target_user})
        if serializer.is_valid():
            target_user.set_password(serializer.validated_data['new_password'])
            target_user.token_version += 1
            target_user.save(update_fields=['password', 'token_version'])
            return Response({
                'detail': 'Пароль пользователя успешно изменен',
                'reauth_required': True,
            })

        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

    @action(detail=False, methods=['get'])
    def my_customers(self, request):
        """Customers visible to current agent inside their company."""
        if not getattr(request.user, 'is_authenticated', False) or getattr(request.user, 'role', None) != 'agent':
            return Response({'detail': 'Доступно только агенту'}, status=status.HTTP_403_FORBIDDEN)

        from counterparties.models import Customer
        from counterparties.serializers import CustomerListSerializer

        company_ids = list(request.user.companies.values_list('id', flat=True))
        if not company_ids:
            default_company = get_default_company()
            company_ids = [default_company.id] if default_company else []

        customers = Customer.objects.filter(
            company_id__in=company_ids
        ).filter(
            Q(agents=request.user)
        ).distinct()
        customers = apply_search(customers, request, ['name', 'phone', 'email', 'contact_person'])
        is_active = request.query_params.get('is_active')
        if is_active is not None:
            customers = customers.filter(is_active=is_active.lower() in {'1', 'true', 'yes'})
        customers = apply_ordering(customers, request, ['name', 'created_at', 'balance'], ['name'])
        return paginate_response(request, customers, CustomerListSerializer)

    @action(detail=False, methods=['get'])
    def my_debts(self, request):
        """Debt section for current agent customers."""
        if not getattr(request.user, 'is_authenticated', False) or getattr(request.user, 'role', None) != 'agent':
            return Response({'detail': '???????????????? ???????????? ????????????'}, status=status.HTTP_403_FORBIDDEN)

        from counterparties.models import Customer
        from counterparties.serializers import CustomerListSerializer

        company_ids = list(request.user.companies.values_list('id', flat=True))
        if not company_ids:
            default_company = get_default_company()
            company_ids = [default_company.id] if default_company else []

        debts = Customer.objects.filter(
            company_id__in=company_ids,
            agents=request.user,
            balance__gt=0,
        ).distinct()
        debts = apply_search(debts, request, ['name', 'phone', 'email', 'contact_person'])
        debts = apply_ordering(debts, request, ['name', 'created_at', 'balance'], ['-balance', 'name'])

        paginator = StandardResultsSetPagination()
        page = paginator.paginate_queryset(debts, request)
        serializer = CustomerListSerializer(page if page is not None else debts, many=True)
        customers_payload = paginator.get_paginated_response(serializer.data).data if page is not None else serializer.data
        total_balance = sum((customer.balance for customer in debts), Decimal('0.00'))

        return Response({
            'summary': {
                'customers_count': debts.count(),
                'total_balance': f'{Decimal(total_balance):.2f}',
            },
            'customers': customers_payload,
        })

    @action(detail=False, methods=['get'])
    def my_sales(self, request):
        """Sales assigned to current agent."""
        if not getattr(request.user, 'is_authenticated', False) or getattr(request.user, 'role', None) != 'agent':
            return Response({'detail': 'Доступно только агенту'}, status=status.HTTP_403_FORBIDDEN)

        from sales.models import Sale
        from sales.serializers import SaleListSerializer

        sales = Sale.objects.filter(assigned_agent=request.user)
        sales = apply_date_range(sales, request, 'date')
        status_value = request.query_params.get('status')
        if status_value:
            sales = sales.filter(status=status_value)
        delivery_status = request.query_params.get('delivery_status')
        if delivery_status:
            sales = sales.filter(delivery_status=delivery_status)
        sales = apply_search(sales, request, ['number', 'customer__name', 'note'])
        sales = apply_ordering(sales, request, ['date', 'created_at', 'total_amount'], ['-date', '-created_at'])
        return paginate_response(request, sales, SaleListSerializer)

    @action(detail=False, methods=['get'])
    def my_returns(self, request):
        """Customer returns created for current agent sales."""
        if not getattr(request.user, 'is_authenticated', False) or getattr(request.user, 'role', None) != 'agent':
            return Response({'detail': 'Доступно только агенту'}, status=status.HTTP_403_FORBIDDEN)

        from sales.models import SaleReturn
        from sales.serializers import SaleReturnListSerializer

        returns = SaleReturn.objects.filter(sale__assigned_agent=request.user)
        returns = apply_date_range(returns, request, 'date')
        status_value = request.query_params.get('status')
        if status_value:
            returns = returns.filter(status=status_value)
        resolution = request.query_params.get('resolution')
        if resolution:
            returns = returns.filter(resolution=resolution)
        returns = apply_search(returns, request, ['number', 'sale__number', 'customer__name', 'note'])
        returns = apply_ordering(returns, request, ['date', 'created_at', 'total_amount'], ['-date', '-created_at'])
        return paginate_response(request, returns, SaleReturnListSerializer)

from rest_framework import viewsets, status
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated
from django.contrib.auth import update_session_auth_hash

from .models import User
from .serializers import (
    UserSerializer,
    UserListSerializer,
    UserAdminCreateSerializer,
    UserAdminUpdateSerializer,
    UserUpdateSerializer,
    ChangePasswordSerializer
)
from .permissions import IsSuperAdmin, IsCompanyAdmin


class UserViewSet(viewsets.ModelViewSet):
    """ViewSet for User model"""
    queryset = User.objects.all()
    permission_classes = [IsAuthenticated]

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
        serializer = ChangePasswordSerializer(data=request.data)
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
            user.save()

            # Update session to prevent logout
            update_session_auth_hash(request, user)

            return Response({'detail': 'Пароль успешно изменен'})

        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

    @action(detail=False, methods=['get'])
    def my_customers(self, request):
        """Customers assigned to current agent."""
        if not getattr(request.user, 'is_authenticated', False) or getattr(request.user, 'role', None) != 'agent':
            return Response({'detail': 'Доступно только агенту'}, status=status.HTTP_403_FORBIDDEN)

        from counterparties.models import Customer
        from counterparties.serializers import CustomerListSerializer

        customers = Customer.objects.filter(agent=request.user).order_by('name')
        serializer = CustomerListSerializer(customers, many=True)
        return Response(serializer.data)

    @action(detail=False, methods=['get'])
    def my_sales(self, request):
        """Sales assigned to current agent."""
        if not getattr(request.user, 'is_authenticated', False) or getattr(request.user, 'role', None) != 'agent':
            return Response({'detail': 'Доступно только агенту'}, status=status.HTTP_403_FORBIDDEN)

        from sales.models import Sale
        from sales.serializers import SaleListSerializer

        sales = Sale.objects.filter(assigned_agent=request.user).order_by('-date', '-created_at')
        serializer = SaleListSerializer(sales, many=True)
        return Response(serializer.data)

    @action(detail=False, methods=['get'])
    def my_returns(self, request):
        """Customer returns created for current agent sales."""
        if not getattr(request.user, 'is_authenticated', False) or getattr(request.user, 'role', None) != 'agent':
            return Response({'detail': 'Доступно только агенту'}, status=status.HTTP_403_FORBIDDEN)

        from sales.models import SaleReturn
        from sales.serializers import SaleReturnListSerializer

        returns = SaleReturn.objects.filter(sale__assigned_agent=request.user).order_by('-date', '-created_at')
        serializer = SaleReturnListSerializer(returns, many=True)
        return Response(serializer.data)

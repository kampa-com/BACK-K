from django.contrib.auth.password_validation import validate_password
from rest_framework import serializers
from djoser.serializers import UserCreateSerializer as BaseUserCreateSerializer
from djoser.serializers import UserSerializer as BaseUserSerializer
from companies.utils import get_request_company
from counterparties.models import Customer
from .models import User


class RoleAssignmentMixin:
    """Кто какие роли вправе выдавать.

    Роль была обычным записываемым полем: администратор компании присваивал
    себе (и своим сотрудникам) ``super_admin`` и получал панель владельца
    сервиса — список всех компаний, их выручку и кнопку блокировки.
    """

    def validate_role(self, value):
        request = self.context.get('request')
        actor = getattr(request, 'user', None)

        if value == 'super_admin' and not getattr(actor, 'is_super_admin', False):
            raise serializers.ValidationError(
                'Роль владельца сервиса может выдавать только владелец сервиса.'
            )

        return value


class AgentCustomerAssignmentMixin:
    assigned_customer_ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1),
        required=False,
        allow_empty=True,
    )
    assigned_customers_count = serializers.IntegerField(source='assigned_customers.count', read_only=True)

    def validate_assigned_customer_ids(self, value):
        role = self.initial_data.get('role', getattr(self.instance, 'role', None))
        if role != 'agent' and value:
            raise serializers.ValidationError('Клиентов можно назначить только пользователю с ролью agent.')
        return value

    def _allowed_company_ids(self):
        request = self.context.get('request')
        if not request:
            return None
        if getattr(request.user, 'role', None) == 'super_admin':
            return None
        # Сотрудник работает ровно в одной компании — её клиентов ему и назначаем.
        company_id = getattr(request.user, 'company_id', None)
        return [company_id] if company_id else []

    def _sync_assigned_customers(self, user, customer_ids):
        if customer_ids is None:
            return

        allowed_company_ids = self._allowed_company_ids()
        queryset = Customer.objects.filter(id__in=customer_ids)
        if allowed_company_ids is not None:
            queryset = queryset.filter(company_id__in=allowed_company_ids)

        found_ids = set(queryset.values_list('id', flat=True))
        missing_ids = sorted(set(customer_ids) - found_ids)
        if missing_ids:
            raise serializers.ValidationError({
                'assigned_customer_ids': f'Клиенты не найдены или недоступны: {", ".join(str(item) for item in missing_ids)}'
            })

        current = Customer.objects.filter(agents=user)
        if allowed_company_ids is not None:
            current = current.filter(company_id__in=allowed_company_ids)

        for customer in current.exclude(id__in=customer_ids).distinct():
            customer.agents.remove(user)
            next_primary = customer.agents.order_by('id').first()
            desired_primary_id = next_primary.id if next_primary else None
            if customer.agent_id != desired_primary_id:
                Customer.objects.filter(pk=customer.pk).update(agent_id=desired_primary_id)

        for customer in queryset.distinct():
            customer.agents.add(user)
            if customer.agent_id != user.id:
                Customer.objects.filter(pk=customer.pk).update(agent_id=user.id)


class UserCreateSerializer(BaseUserCreateSerializer):
    """Serializer for user registration"""

    class Meta(BaseUserCreateSerializer.Meta):
        model = User
        fields = ('id', 'email', 'first_name', 'last_name', 'phone', 'password')


class UserSerializer(BaseUserSerializer):
    """Serializer for user data"""
    full_name = serializers.CharField(source='get_full_name', read_only=True)
    agent_price_type_display = serializers.CharField(source='get_agent_price_type_display', read_only=True)
    assigned_customer_ids = serializers.SerializerMethodField()
    assigned_customers_count = serializers.SerializerMethodField()
    assigned_customers = serializers.SerializerMethodField()

    class Meta(BaseUserSerializer.Meta):
        model = User
        fields = (
            'id', 'email', 'first_name', 'last_name', 'phone', 'full_name',
            'role', 'agent_price_type', 'agent_price_type_display',
            'assigned_customer_ids', 'assigned_customers_count', 'assigned_customers',
            'is_active', 'date_joined', 'last_login', 'company'
        )
        read_only_fields = ('id', 'date_joined', 'last_login', 'company')

    def get_assigned_customer_ids(self, obj):
        if obj.role != 'agent':
            return []
        return list(obj.assigned_customers.order_by('id').values_list('id', flat=True))

    def get_assigned_customers_count(self, obj):
        if obj.role != 'agent':
            return 0
        return obj.assigned_customers.count()

    def get_assigned_customers(self, obj):
        if obj.role != 'agent':
            return []
        customers = obj.assigned_customers.order_by('name')
        return [
            {
                'id': customer.id,
                'name': customer.name,
                'phone': customer.phone,
                'email': customer.email,
                'is_primary': customer.agent_id == obj.id,
            }
            for customer in customers
        ]


class UserListSerializer(serializers.ModelSerializer):
    """Serializer for user list"""
    full_name = serializers.CharField(source='get_full_name', read_only=True)
    role_display = serializers.CharField(source='get_role_display', read_only=True)
    agent_price_type_display = serializers.CharField(source='get_agent_price_type_display', read_only=True)

    class Meta:
        model = User
        fields = ('id', 'email', 'full_name', 'role', 'role_display', 'agent_price_type', 'agent_price_type_display', 'is_active')


class UserAdminCreateSerializer(RoleAssignmentMixin, AgentCustomerAssignmentMixin, serializers.ModelSerializer):
    """Serializer for admin-created users."""
    password = serializers.CharField(write_only=True, min_length=6)
    full_name = serializers.CharField(source='get_full_name', read_only=True)
    assigned_customer_ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1),
        required=False,
        allow_empty=True,
    )
    assigned_customers_count = serializers.IntegerField(source='assigned_customers.count', read_only=True)

    class Meta:
        model = User
        fields = (
            'id', 'email', 'first_name', 'last_name', 'phone', 'full_name',
            'role', 'agent_price_type', 'assigned_customer_ids', 'assigned_customers_count', 'password', 'is_active'
        )
        read_only_fields = ('id', 'full_name')

    def create(self, validated_data):
        password = validated_data.pop('password')
        assigned_customer_ids = validated_data.pop('assigned_customer_ids', None)

        # Сотрудник заводится в компанию того, кто его создал: админ компании
        # набирает людей только себе. Клиент компанию не передаёт — подменить нельзя.
        request = self.context.get('request')
        creator_company = get_request_company(request)
        if creator_company is not None:
            validated_data['company'] = creator_company

        user = User.objects.create_user(password=password, **validated_data)
        self._sync_assigned_customers(user, assigned_customer_ids)
        return user


class UserUpdateSerializer(serializers.ModelSerializer):
    """Serializer for updating user profile"""

    class Meta:
        model = User
        fields = ('first_name', 'last_name', 'phone')


class UserAdminUpdateSerializer(RoleAssignmentMixin, AgentCustomerAssignmentMixin, serializers.ModelSerializer):
    """Serializer for admin user updates."""
    full_name = serializers.CharField(source='get_full_name', read_only=True)
    assigned_customer_ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1),
        required=False,
        allow_empty=True,
    )
    assigned_customers_count = serializers.IntegerField(source='assigned_customers.count', read_only=True)

    class Meta:
        model = User
        fields = (
            'id', 'email', 'first_name', 'last_name', 'phone', 'full_name',
            'role', 'agent_price_type', 'assigned_customer_ids', 'assigned_customers_count', 'is_active'
        )
        read_only_fields = ('id', 'full_name')



    def update(self, instance, validated_data):
        assigned_customer_ids = validated_data.pop('assigned_customer_ids', None)
        # Роль и блокировка меняют объём прав, поэтому уже выданные токены надо
        # обесценить: иначе новые права (или отзыв старых) действуют без
        # перелогина, а заблокированный сотрудник продолжает работать.
        privileges_changed = (
            ('role' in validated_data and validated_data['role'] != instance.role)
            or ('is_active' in validated_data and validated_data['is_active'] != instance.is_active)
        )
        if privileges_changed:
            validated_data['token_version'] = instance.token_version + 1

        user = super().update(instance, validated_data)
        self._sync_assigned_customers(user, assigned_customer_ids)
        return user

class ChangePasswordSerializer(serializers.Serializer):
    """Serializer for changing password"""
    old_password = serializers.CharField(required=True)
    new_password = serializers.CharField(required=True)
    new_password_confirm = serializers.CharField(required=True)

    def validate(self, data):
        if data['new_password'] != data['new_password_confirm']:
            raise serializers.ValidationError({"new_password_confirm": "Пароли не совпадают"})
        if data['old_password'] == data['new_password']:
            raise serializers.ValidationError({"new_password": "Новый пароль должен отличаться от текущего"})
        validate_password(data['new_password'], user=self.context.get('user'))
        return data


class AdminSetPasswordSerializer(serializers.Serializer):
    """Serializer for admin password reset"""
    new_password = serializers.CharField(required=True)
    new_password_confirm = serializers.CharField(required=True)

    def validate(self, data):
        if data['new_password'] != data['new_password_confirm']:
            raise serializers.ValidationError({"new_password_confirm": "Пароли не совпадают"})
        validate_password(data['new_password'], user=self.context.get('user'))
        return data

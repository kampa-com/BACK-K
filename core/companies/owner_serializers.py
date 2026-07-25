"""Сериализаторы панели владельца сервиса (super_admin).

Здесь «клиент» — это компания-арендатор, которая платит за KAMPA, а не покупатель
внутри неё. Панель доступна только владельцу сервиса: он заводит компании руками
(заявки приходят с сайта в телеграм), смотрит их активность и отключает доступ.
"""
from django.contrib.auth import password_validation
from django.db import transaction
from rest_framework import serializers

from accounts.models import User

from .models import Company, CompanyMember


class TenantListSerializer(serializers.ModelSerializer):
    """Строка списка компаний со сводкой активности."""

    staff_count = serializers.IntegerField(read_only=True)
    products_count = serializers.IntegerField(read_only=True)
    sales_count = serializers.IntegerField(read_only=True)
    revenue = serializers.SerializerMethodField()
    owner = serializers.SerializerMethodField()
    last_sale_at = serializers.DateTimeField(read_only=True, allow_null=True)

    class Meta:
        model = Company
        fields = (
            'id', 'name', 'legal_name', 'inn', 'phone', 'email', 'address', 'website',
            'description', 'support_notes', 'is_active',
            'created_at', 'staff_count', 'products_count', 'sales_count',
            'revenue', 'last_sale_at', 'owner',
        )

    def get_revenue(self, obj):
        return f'{(getattr(obj, "revenue", None) or 0):.2f}'

    def get_owner(self, obj):
        owner = next(
            (member.user for member in obj.members.all() if member.role == 'owner'),
            None,
        )
        if owner is None:
            return None
        return {
            'id': owner.id,
            'full_name': owner.get_full_name(),
            'email': owner.email,
            'phone': owner.phone,
        }


class TenantCreateSerializer(serializers.Serializer):
    """Завести компанию вместе с её владельцем — одной операцией."""

    name = serializers.CharField(max_length=255)
    legal_name = serializers.CharField(max_length=255, required=False, allow_blank=True)
    inn = serializers.CharField(max_length=50, required=False, allow_blank=True)
    address = serializers.CharField(required=False, allow_blank=True)
    phone = serializers.CharField(max_length=20, required=False, allow_blank=True)
    email = serializers.EmailField(required=False, allow_blank=True)
    support_notes = serializers.CharField(required=False, allow_blank=True, default='')

    owner_email = serializers.EmailField()
    owner_first_name = serializers.CharField(max_length=150)
    owner_last_name = serializers.CharField(max_length=150, required=False, allow_blank=True)
    owner_phone = serializers.CharField(max_length=20, required=False, allow_blank=True)
    owner_password = serializers.CharField(min_length=6, write_only=True)

    def validate_owner_email(self, value):
        if User.objects.filter(email__iexact=value).exists():
            raise serializers.ValidationError('Пользователь с таким email уже существует.')
        return value

    def validate_owner_password(self, value):
        password_validation.validate_password(value)
        return value

    def create(self, validated_data):
        request = self.context['request']

        with transaction.atomic():
            company = Company.objects.create(
                name=validated_data['name'],
                legal_name=validated_data.get('legal_name', ''),
                inn=validated_data.get('inn', ''),
                address=validated_data.get('address', ''),
                phone=validated_data.get('phone', ''),
                email=validated_data.get('email', ''),
                support_notes=validated_data.get('support_notes', ''),
                is_active=True,
                created_by=request.user,
            )

            owner = User.objects.create_user(
                email=validated_data['owner_email'],
                password=validated_data['owner_password'],
                first_name=validated_data['owner_first_name'],
                last_name=validated_data.get('owner_last_name', ''),
                phone=validated_data.get('owner_phone', ''),
                role='company_admin',
                company=company,
            )
            CompanyMember.objects.create(company=company, user=owner, role='owner')

        return company


class TenantUserSerializer(serializers.ModelSerializer):
    """Информация о пользователе компании для SuperAdmin."""

    role_display = serializers.CharField(source='get_role_display', read_only=True)
    full_name = serializers.CharField(source='get_full_name', read_only=True)

    class Meta:
        model = User
        fields = (
            'id', 'email', 'first_name', 'last_name', 'full_name', 'phone',
            'role', 'role_display', 'is_active', 'last_login', 'date_joined',
        )


class TenantResetPasswordSerializer(serializers.Serializer):
    """Сброс/смена пароля сотрудника компании владельцем сервиса."""

    user_id = serializers.IntegerField()
    new_password = serializers.CharField(min_length=6)

    def validate_new_password(self, value):
        password_validation.validate_password(value)
        return value


class TenantSupportNotesSerializer(serializers.Serializer):
    """Обновление заметок техподдержки компании."""

    support_notes = serializers.CharField(allow_blank=True)


class TenantImpersonateSerializer(serializers.Serializer):
    """Вход под учетной записью клиента для техподдержки."""

    user_id = serializers.IntegerField()

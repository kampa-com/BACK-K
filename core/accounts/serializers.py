from django.contrib.auth.password_validation import validate_password
from rest_framework import serializers
from djoser.serializers import UserCreateSerializer as BaseUserCreateSerializer
from djoser.serializers import UserSerializer as BaseUserSerializer
from .models import User


class UserCreateSerializer(BaseUserCreateSerializer):
    """Serializer for user registration"""

    class Meta(BaseUserCreateSerializer.Meta):
        model = User
        fields = ('id', 'email', 'first_name', 'last_name', 'phone', 'password')


class UserSerializer(BaseUserSerializer):
    """Serializer for user data"""
    full_name = serializers.CharField(source='get_full_name', read_only=True)

    class Meta(BaseUserSerializer.Meta):
        model = User
        fields = (
            'id', 'email', 'first_name', 'last_name', 'phone', 'full_name',
            'role', 'is_active', 'date_joined', 'last_login'
        )
        read_only_fields = ('id', 'date_joined', 'last_login')


class UserListSerializer(serializers.ModelSerializer):
    """Serializer for user list"""
    full_name = serializers.CharField(source='get_full_name', read_only=True)
    role_display = serializers.CharField(source='get_role_display', read_only=True)

    class Meta:
        model = User
        fields = ('id', 'email', 'full_name', 'role', 'role_display', 'is_active')


class UserAdminCreateSerializer(serializers.ModelSerializer):
    """Serializer for admin-created users."""
    password = serializers.CharField(write_only=True, min_length=6)
    full_name = serializers.CharField(source='get_full_name', read_only=True)

    class Meta:
        model = User
        fields = (
            'id', 'email', 'first_name', 'last_name', 'phone', 'full_name',
            'role', 'password', 'is_active'
        )
        read_only_fields = ('id', 'full_name')

    def create(self, validated_data):
        password = validated_data.pop('password')
        return User.objects.create_user(password=password, **validated_data)


class UserUpdateSerializer(serializers.ModelSerializer):
    """Serializer for updating user profile"""

    class Meta:
        model = User
        fields = ('first_name', 'last_name', 'phone')


class UserAdminUpdateSerializer(serializers.ModelSerializer):
    """Serializer for admin user updates."""
    full_name = serializers.CharField(source='get_full_name', read_only=True)

    class Meta:
        model = User
        fields = (
            'id', 'email', 'first_name', 'last_name', 'phone', 'full_name',
            'role', 'is_active'
        )
        read_only_fields = ('id', 'full_name')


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

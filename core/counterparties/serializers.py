from rest_framework import serializers
from companies.utils import get_default_company
from counterparties.models import Customer, Supplier


class CustomerSerializer(serializers.ModelSerializer):
    """Serializer for customer model."""
    created_by_name = serializers.CharField(source='created_by.get_full_name', read_only=True)
    agent_name = serializers.CharField(source='agent.get_full_name', read_only=True)

    class Meta:
        model = Customer
        fields = (
            'id', 'name', 'legal_name', 'inn', 'contact_person', 'phone',
            'email', 'address', 'company', 'agent', 'agent_name', 'price_type',
            'balance', 'note', 'is_active', 'created_at', 'updated_at',
            'created_by', 'created_by_name'
        )
        read_only_fields = ('id', 'balance', 'created_at', 'updated_at', 'created_by', 'company')

    def validate_agent(self, value):
        if value and value.role != 'agent':
            raise serializers.ValidationError('У выбранного пользователя должна быть роль agent.')
        return value

    def validate(self, attrs):
        agent = attrs.get('agent', getattr(self.instance, 'agent', None))
        if not agent:
            raise serializers.ValidationError({'agent': 'Для клиента нужно выбрать агента.'})
        return attrs

    def create(self, validated_data):
        validated_data['created_by'] = self.context['request'].user
        validated_data.setdefault('company', get_default_company())
        return super().create(validated_data)


class CustomerListSerializer(serializers.ModelSerializer):
    """Simplified serializer for customer list."""
    agent_name = serializers.CharField(source='agent.get_full_name', read_only=True)

    class Meta:
        model = Customer
        fields = ('id', 'name', 'phone', 'email', 'agent', 'agent_name', 'price_type', 'balance', 'is_active')


class SupplierSerializer(serializers.ModelSerializer):
    """Serializer for supplier model."""
    created_by_name = serializers.CharField(source='created_by.get_full_name', read_only=True)

    class Meta:
        model = Supplier
        fields = (
            'id', 'name', 'legal_name', 'inn', 'contact_person', 'phone',
            'email', 'address', 'company', 'balance', 'note', 'is_active',
            'created_at', 'updated_at', 'created_by', 'created_by_name'
        )
        read_only_fields = ('id', 'balance', 'created_at', 'updated_at', 'created_by', 'company')

    def create(self, validated_data):
        validated_data['created_by'] = self.context['request'].user
        validated_data.setdefault('company', get_default_company())
        return super().create(validated_data)


class SupplierListSerializer(serializers.ModelSerializer):
    """Simplified serializer for supplier list."""

    class Meta:
        model = Supplier
        fields = ('id', 'name', 'phone', 'email', 'balance', 'is_active')

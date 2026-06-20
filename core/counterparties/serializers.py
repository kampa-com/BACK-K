from rest_framework import serializers

from companies.utils import get_default_company
from counterparties.models import Customer, DebtEntry, Supplier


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

    def create(self, validated_data):
        request = self.context['request']
        validated_data['created_by'] = request.user
        validated_data.setdefault('company', get_default_company())
        if request.user.role == 'agent':
            validated_data['agent'] = request.user
        return super().create(validated_data)


class CustomerListSerializer(serializers.ModelSerializer):
    """Simplified serializer for customer list."""

    agent_name = serializers.CharField(source='agent.get_full_name', read_only=True)

    class Meta:
        model = Customer
        fields = ('id', 'name', 'phone', 'email', 'agent', 'agent_name', 'price_type', 'balance', 'is_active')


class CustomerSelectSerializer(serializers.ModelSerializer):
    value = serializers.IntegerField(source='id', read_only=True)
    label = serializers.CharField(source='name', read_only=True)

    class Meta:
        model = Customer
        fields = ('id', 'value', 'label', 'name', 'phone', 'email', 'balance', 'is_active')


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


class SupplierSelectSerializer(serializers.ModelSerializer):
    value = serializers.IntegerField(source='id', read_only=True)
    label = serializers.CharField(source='name', read_only=True)

    class Meta:
        model = Supplier
        fields = ('id', 'value', 'label', 'name', 'phone', 'email', 'balance', 'is_active')


class DebtEntrySerializer(serializers.ModelSerializer):
    created_by_name = serializers.CharField(source='created_by.get_full_name', read_only=True)
    source_type_display = serializers.CharField(source='get_source_type_display', read_only=True)
    direction_display = serializers.CharField(source='get_direction_display', read_only=True)

    class Meta:
        model = DebtEntry
        fields = (
            'id', 'date', 'company', 'customer', 'supplier',
            'source_type', 'source_type_display', 'source_id',
            'direction', 'direction_display', 'amount', 'note',
            'created_at', 'updated_at', 'created_by', 'created_by_name',
        )
        read_only_fields = (
            'id', 'company', 'customer', 'supplier', 'source_type', 'source_id',
            'direction', 'created_at', 'updated_at', 'created_by',
        )


class CustomerManualDebtSerializer(serializers.Serializer):
    date = serializers.DateField()
    amount = serializers.DecimalField(max_digits=12, decimal_places=2)
    note = serializers.CharField(required=False, allow_blank=True)

    def validate_amount(self, value):
        if value <= 0:
            raise serializers.ValidationError('Сумма долга должна быть больше нуля.')
        return value


class ManualDebtSettlementSerializer(serializers.Serializer):
    date = serializers.DateField()
    amount = serializers.DecimalField(max_digits=12, decimal_places=2)
    note = serializers.CharField(required=False, allow_blank=True)

    def validate_amount(self, value):
        if value <= 0:
            raise serializers.ValidationError('Сумма списания должна быть больше нуля.')
        return value

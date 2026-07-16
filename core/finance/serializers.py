from rest_framework import serializers

from companies.utils import get_request_company
from finance.models import Cashbox, EmployeeSalary, Payment, FinanceTransaction


class CashboxSerializer(serializers.ModelSerializer):
    """Serializer for cashboxes."""
    created_by_name = serializers.CharField(source='created_by.get_full_name', read_only=True)

    class Meta:
        model = Cashbox
        fields = (
            'id', 'name', 'type', 'company', 'currency', 'balance',
            'is_active', 'created_at', 'updated_at', 'created_by', 'created_by_name'
        )
        read_only_fields = ('id', 'company', 'balance', 'created_at', 'updated_at', 'created_by')

    def create(self, validated_data):
        validated_data['created_by'] = self.context['request'].user
        validated_data.setdefault('company', get_request_company(self.context.get('request')))
        return super().create(validated_data)


class CashboxListSerializer(serializers.ModelSerializer):
    """Simplified serializer for cashboxes."""

    class Meta:
        model = Cashbox
        fields = ('id', 'name', 'type', 'currency', 'balance', 'is_active')


class PaymentSerializer(serializers.ModelSerializer):
    """Serializer for payments."""
    cashbox_name = serializers.CharField(source='cashbox.name', read_only=True)
    sale_number = serializers.CharField(source='sale.number', read_only=True)
    purchase_number = serializers.CharField(source='purchase.number', read_only=True)
    created_by_name = serializers.CharField(source='created_by.get_full_name', read_only=True)

    class Meta:
        model = Payment
        fields = (
            'id', 'date', 'company', 'cashbox', 'cashbox_name', 'direction',
            'method', 'amount', 'sale', 'sale_number', 'purchase', 'purchase_number',
            'note', 'created_at', 'updated_at', 'created_by', 'created_by_name'
        )
        read_only_fields = ('id', 'company', 'created_at', 'updated_at', 'created_by')

    def validate(self, attrs):
        sale = attrs.get('sale', getattr(self.instance, 'sale', None))
        purchase = attrs.get('purchase', getattr(self.instance, 'purchase', None))
        direction = attrs.get('direction', getattr(self.instance, 'direction', None))

        if bool(sale) == bool(purchase):
            raise serializers.ValidationError('Платеж должен быть привязан либо к продаже, либо к закупке')

        if sale and direction != 'in':
            raise serializers.ValidationError({'direction': 'Для продажи допустим только приход'})

        if purchase and direction != 'out':
            raise serializers.ValidationError({'direction': 'Для закупки допустим только расход'})

        return attrs

    def create(self, validated_data):
        validated_data['created_by'] = self.context['request'].user
        validated_data.setdefault('company', get_request_company(self.context.get('request')))
        return super().create(validated_data)

    def validate(self, attrs):
        sale = attrs.get('sale', getattr(self.instance, 'sale', None))
        purchase = attrs.get('purchase', getattr(self.instance, 'purchase', None))
        direction = attrs.get('direction', getattr(self.instance, 'direction', None))
        note = attrs.get('note', getattr(self.instance, 'note', ''))

        if sale and purchase:
            raise serializers.ValidationError('Платеж нельзя одновременно привязывать и к продаже, и к закупке')

        if sale and direction != 'in':
            raise serializers.ValidationError({'direction': 'Для продажи допустим только приход'})

        if purchase and direction != 'out':
            raise serializers.ValidationError({'direction': 'Для закупки допустим только расход'})

        if not sale and not purchase and not str(note or '').strip():
            raise serializers.ValidationError({'note': 'Для прочего дохода или расхода укажите комментарий.'})

        return attrs

    def to_representation(self, instance):
        data = super().to_representation(instance)
        data['payment_scope'] = instance.payment_scope
        return data


class PaymentListSerializer(serializers.ModelSerializer):
    """Simplified serializer for payments."""
    cashbox_name = serializers.CharField(source='cashbox.name', read_only=True)
    sale_number = serializers.CharField(source='sale.number', read_only=True)
    purchase_number = serializers.CharField(source='purchase.number', read_only=True)

    class Meta:
        model = Payment
        fields = (
            'id', 'date', 'direction', 'method', 'amount',
            'cashbox_name', 'sale_number', 'purchase_number'
        )

    def to_representation(self, instance):
        data = super().to_representation(instance)
        data['payment_scope'] = instance.payment_scope
        data['note'] = instance.note
        return data


class ManualExpenseSerializer(serializers.ModelSerializer):
    """Serializer for standalone expenses not linked to sale or purchase."""
    cashbox_name = serializers.CharField(source='cashbox.name', read_only=True)
    created_by_name = serializers.CharField(source='created_by.get_full_name', read_only=True)

    class Meta:
        model = Payment
        fields = (
            'id', 'date', 'company', 'cashbox', 'cashbox_name', 'method',
            'amount', 'note', 'created_at', 'updated_at', 'created_by',
            'created_by_name'
        )
        read_only_fields = ('id', 'company', 'created_at', 'updated_at', 'created_by')

    def validate(self, attrs):
        note = attrs.get('note', getattr(self.instance, 'note', ''))
        sale = attrs.get('sale', getattr(self.instance, 'sale', None))
        purchase = attrs.get('purchase', getattr(self.instance, 'purchase', None))

        if sale or purchase:
            raise serializers.ValidationError('Прочий расход нельзя привязывать к продаже или закупке.')

        if not str(note or '').strip():
            raise serializers.ValidationError({'note': 'Укажите комментарий, например "Обед" или "Хозрасходы".'})

        return attrs

    def create(self, validated_data):
        validated_data['created_by'] = self.context['request'].user
        validated_data.setdefault('company', get_request_company(self.context.get('request')))
        validated_data['direction'] = 'out'
        validated_data['sale'] = None
        validated_data['purchase'] = None
        return super().create(validated_data)

    def update(self, instance, validated_data):
        validated_data['direction'] = 'out'
        validated_data['sale'] = None
        validated_data['purchase'] = None
        return super().update(instance, validated_data)

    def to_representation(self, instance):
        data = super().to_representation(instance)
        data['payment_scope'] = instance.payment_scope
        data['direction'] = instance.direction
        return data


class ManualExpenseListSerializer(serializers.ModelSerializer):
    """Simplified serializer for standalone expenses."""
    cashbox_name = serializers.CharField(source='cashbox.name', read_only=True)

    class Meta:
        model = Payment
        fields = (
            'id', 'date', 'method', 'amount', 'cashbox_name', 'note',
        )

    def to_representation(self, instance):
        data = super().to_representation(instance)
        data['payment_scope'] = instance.payment_scope
        data['direction'] = instance.direction
        return data


class FinanceTransactionSerializer(serializers.ModelSerializer):
    """Serializer for financial transactions."""
    cashbox_name = serializers.CharField(source='cashbox.name', read_only=True)
    payment_id = serializers.IntegerField(source='payment.id', read_only=True)

    class Meta:
        model = FinanceTransaction
        fields = (
            'id', 'date', 'cashbox', 'cashbox_name', 'payment_id',
            'source_type', 'source_id', 'direction', 'amount', 'note', 'created_at'
        )
        read_only_fields = fields

    def to_representation(self, instance):
        data = super().to_representation(instance)
        data['payment_scope'] = instance.payment.payment_scope if instance.payment_id else None
        return data


class EmployeeSalarySerializer(serializers.ModelSerializer):
    """Serializer for employee salaries."""
    employee_name = serializers.CharField(source='employee.get_full_name', read_only=True)
    cashbox_name = serializers.CharField(source='cashbox.name', read_only=True)
    status_display = serializers.CharField(source='get_status_display', read_only=True)
    created_by_name = serializers.CharField(source='created_by.get_full_name', read_only=True)

    class Meta:
        model = EmployeeSalary
        fields = (
            'id', 'date', 'company', 'employee', 'employee_name',
            'cashbox', 'cashbox_name', 'period_start', 'period_end',
            'amount', 'status', 'status_display', 'note', 'paid_at',
            'created_at', 'updated_at', 'created_by', 'created_by_name'
        )
        read_only_fields = ('id', 'company', 'paid_at', 'created_at', 'updated_at', 'created_by')

    def create(self, validated_data):
        validated_data['created_by'] = self.context['request'].user
        validated_data.setdefault('company', get_request_company(self.context.get('request')))
        return super().create(validated_data)


class EmployeeSalaryListSerializer(serializers.ModelSerializer):
    """Simplified serializer for employee salaries."""
    employee_name = serializers.CharField(source='employee.get_full_name', read_only=True)
    cashbox_name = serializers.CharField(source='cashbox.name', read_only=True)
    status_display = serializers.CharField(source='get_status_display', read_only=True)

    class Meta:
        model = EmployeeSalary
        fields = (
            'id', 'date', 'employee', 'employee_name', 'cashbox_name',
            'amount', 'status', 'status_display', 'paid_at'
        )

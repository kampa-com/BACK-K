from rest_framework import serializers
from django.utils import timezone

from accounts.models import User
from companies.utils import get_request_company
from finance.models import Cashbox, CashOperation, CashShift, EmployeeSalary, Payment, FinanceTransaction
from purchases.models import Purchase
from sales.models import Sale
from utils.tenancy import CompanyScopedPrimaryKeyRelatedField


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


# ─── CashShift ─────────────────────────────────────────────────────────────────

class OpenShiftSerializer(serializers.Serializer):
    """Открытие кассовой смены."""
    cashbox = CompanyScopedPrimaryKeyRelatedField(queryset=Cashbox.objects.all())
    opening_amount = serializers.DecimalField(max_digits=12, decimal_places=2, default=0)
    opening_note = serializers.CharField(required=False, allow_blank=True, default='')

    def validate_opening_amount(self, value):
        if value < 0:
            raise serializers.ValidationError('Начальная сумма не может быть отрицательной.')
        return value


class CloseShiftSerializer(serializers.Serializer):
    """Закрытие кассовой смены."""
    closing_amount_actual = serializers.DecimalField(max_digits=12, decimal_places=2)
    closing_note = serializers.CharField(required=False, allow_blank=True, default='')

    def validate_closing_amount_actual(self, value):
        if value < 0:
            raise serializers.ValidationError('Фактическая сумма не может быть отрицательной.')
        return value


class CashShiftSerializer(serializers.ModelSerializer):
    """Полный сериализатор кассовой смены."""
    cashier_name = serializers.CharField(source='cashier.get_full_name', read_only=True)
    cashbox_name = serializers.CharField(source='cashbox.name', read_only=True)
    status_display = serializers.CharField(source='get_status_display', read_only=True)
    discrepancy_type = serializers.SerializerMethodField()

    class Meta:
        model = CashShift
        fields = (
            'id', 'cashbox', 'cashbox_name', 'cashier', 'cashier_name', 'company',
            'status', 'status_display',
            'opening_amount', 'opening_note', 'opened_at',
            'closing_amount_expected', 'closing_amount_actual',
            'discrepancy', 'discrepancy_type', 'closing_note', 'closed_at',
        )
        read_only_fields = (
            'id', 'cashier', 'company', 'status', 'opened_at', 'closed_at',
            'closing_amount_expected', 'discrepancy',
        )

    def get_discrepancy_type(self, obj):
        if obj.discrepancy is None:
            return None
        if obj.discrepancy > 0:
            return 'surplus'
        if obj.discrepancy < 0:
            return 'shortage'
        return 'exact'


class CashShiftListSerializer(serializers.ModelSerializer):
    """Краткий сериализатор для списка смен."""
    cashier_name = serializers.CharField(source='cashier.get_full_name', read_only=True)
    cashbox_name = serializers.CharField(source='cashbox.name', read_only=True)
    status_display = serializers.CharField(source='get_status_display', read_only=True)

    class Meta:
        model = CashShift
        fields = (
            'id', 'cashbox_name', 'cashier_name', 'status', 'status_display',
            'opening_amount', 'closing_amount_actual', 'discrepancy',
            'opened_at', 'closed_at',
        )


# ─── CashOperation ─────────────────────────────────────────────────────────────

class CashOperationSerializer(serializers.ModelSerializer):
    """Сериализатор для операций внесения/выемки."""
    # Касса и смена — только своей компании: подстановка чужого id уводила
    # выемку в Z-отчёт другого арендатора и вешала на его кассира недостачу.
    shift = CompanyScopedPrimaryKeyRelatedField(queryset=CashShift.objects.all())
    # Кассу можно не передавать — она берётся из смены (см. create).
    cashbox = CompanyScopedPrimaryKeyRelatedField(
        queryset=Cashbox.objects.all(), required=False,
    )
    created_by_name = serializers.CharField(source='created_by.get_full_name', read_only=True)
    operation_type_display = serializers.CharField(source='get_operation_type_display', read_only=True)

    class Meta:
        model = CashOperation
        fields = (
            'id', 'shift', 'cashbox', 'company',
            'operation_type', 'operation_type_display',
            'amount', 'note', 'created_at', 'created_by', 'created_by_name',
        )
        read_only_fields = ('id', 'company', 'created_at', 'created_by')

    def validate_amount(self, value):
        if value <= 0:
            raise serializers.ValidationError('Сумма должна быть больше нуля.')
        return value

    def validate(self, attrs):
        shift = attrs.get('shift')
        cashbox = attrs.get('cashbox')
        if shift and cashbox and shift.cashbox_id != cashbox.id:
            raise serializers.ValidationError(
                'Кассовая операция должна быть привязана к той же кассе, что и смена.'
            )
        if shift and shift.status == 'closed':
            raise serializers.ValidationError('Нельзя добавлять операции в закрытую смену.')
        return attrs

    def create(self, validated_data):
        validated_data['created_by'] = self.context['request'].user
        validated_data.setdefault('company', get_request_company(self.context.get('request')))
        # Автозаполнение кассы из смены
        if 'shift' in validated_data and 'cashbox' not in validated_data:
            validated_data['cashbox'] = validated_data['shift'].cashbox
        return super().create(validated_data)


# ─── Payment ───────────────────────────────────────────────────────────────────

class PaymentSerializer(serializers.ModelSerializer):
    """Serializer for payments."""
    cashbox = CompanyScopedPrimaryKeyRelatedField(queryset=Cashbox.objects.all())
    sale = CompanyScopedPrimaryKeyRelatedField(
        queryset=Sale.objects.all(), required=False, allow_null=True,
    )
    purchase = CompanyScopedPrimaryKeyRelatedField(
        queryset=Purchase.objects.all(), required=False, allow_null=True,
    )
    shift = CompanyScopedPrimaryKeyRelatedField(
        queryset=CashShift.objects.all(), required=False, allow_null=True,
    )
    cashbox_name = serializers.CharField(source='cashbox.name', read_only=True)
    sale_number = serializers.CharField(source='sale.number', read_only=True)
    purchase_number = serializers.CharField(source='purchase.number', read_only=True)
    created_by_name = serializers.CharField(source='created_by.get_full_name', read_only=True)
    method_display = serializers.CharField(source='get_method_display', read_only=True)

    class Meta:
        model = Payment
        fields = (
            'id', 'date', 'company', 'cashbox', 'cashbox_name', 'direction',
            'method', 'method_display', 'amount', 'sale', 'sale_number',
            'purchase', 'purchase_number', 'shift',
            'note', 'created_at', 'updated_at', 'created_by', 'created_by_name'
        )
        read_only_fields = ('id', 'company', 'created_at', 'updated_at', 'created_by')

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

    def create(self, validated_data):
        validated_data['created_by'] = self.context['request'].user
        validated_data.setdefault('company', get_request_company(self.context.get('request')))
        return super().create(validated_data)

    def to_representation(self, instance):
        data = super().to_representation(instance)
        data['payment_scope'] = instance.payment_scope
        return data


class PaymentListSerializer(serializers.ModelSerializer):
    """Simplified serializer for payments."""
    cashbox_name = serializers.CharField(source='cashbox.name', read_only=True)
    sale_number = serializers.CharField(source='sale.number', read_only=True)
    purchase_number = serializers.CharField(source='purchase.number', read_only=True)
    method_display = serializers.CharField(source='get_method_display', read_only=True)

    class Meta:
        model = Payment
        fields = (
            'id', 'date', 'direction', 'method', 'method_display', 'amount',
            'cashbox_name', 'sale_number', 'purchase_number'
        )

    def to_representation(self, instance):
        data = super().to_representation(instance)
        data['payment_scope'] = instance.payment_scope
        data['note'] = instance.note
        return data


# ─── Составная оплата чека ────────────────────────────────────────────────────

class SalePaymentLineSerializer(serializers.Serializer):
    """Одна строка составной оплаты чека."""
    method = serializers.ChoiceField(choices=Payment.METHOD_CHOICES)
    cashbox = CompanyScopedPrimaryKeyRelatedField(queryset=Cashbox.objects.all())
    amount = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=0)

    def validate_amount(self, value):
        if value <= 0:
            raise serializers.ValidationError('Сумма должна быть больше нуля.')
        return value


class SaleMixedPaySerializer(serializers.Serializer):
    """Составная оплата одного чека несколькими способами."""
    payments = SalePaymentLineSerializer(many=True)
    complete_sale = serializers.BooleanField(default=True)
    shift = CompanyScopedPrimaryKeyRelatedField(
        queryset=CashShift.objects.filter(status='open'),
        required=False,
        allow_null=True,
    )

    def validate_payments(self, value):
        if not value:
            raise serializers.ValidationError('Нужно передать хотя бы один способ оплаты.')
        return value


# ─── ManualExpense ─────────────────────────────────────────────────────────────

class ManualExpenseSerializer(serializers.ModelSerializer):
    """Serializer for standalone expenses not linked to sale or purchase."""
    # Без сужения расход проводился по кассе чужой компании и уводил её баланс
    # в минус — при этом сам платёж лежал в компании атакующего.
    cashbox = CompanyScopedPrimaryKeyRelatedField(queryset=Cashbox.objects.all())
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


# ─── FinanceTransaction ────────────────────────────────────────────────────────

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


# ─── EmployeeSalary ────────────────────────────────────────────────────────────

class EmployeeSalarySerializer(serializers.ModelSerializer):
    """Serializer for employee salaries."""
    employee = CompanyScopedPrimaryKeyRelatedField(queryset=User.objects.all())
    cashbox = CompanyScopedPrimaryKeyRelatedField(queryset=Cashbox.objects.all(), required=False, allow_null=True)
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

    def validate(self, attrs):
        # Начисленная зарплата кассы ещё не имеет — её выбирают при выплате.
        value = lambda name: attrs.get(name, getattr(self.instance, name, None))
        if value('status') == 'paid' and not value('cashbox'):
            raise serializers.ValidationError({'cashbox': 'Для оплаченной зарплаты нужно выбрать кассу.'})
        return attrs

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

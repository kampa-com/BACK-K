from rest_framework import serializers

from accounts.models import User
from companies.utils import get_request_company
from counterparties.models import Customer, DebtEntry, Supplier


AGENT_QUERYSET = User.objects.filter(role='agent', is_active=True)
MISSING = object()


class CustomerSerializer(serializers.ModelSerializer):
    """Serializer for customer model."""

    agent = serializers.PrimaryKeyRelatedField(queryset=AGENT_QUERYSET, required=False, allow_null=True)
    agents = serializers.PrimaryKeyRelatedField(queryset=AGENT_QUERYSET, many=True, required=False)
    created_by_name = serializers.CharField(source='created_by.get_full_name', read_only=True)
    agent_name = serializers.SerializerMethodField()
    agents_info = serializers.SerializerMethodField()

    class Meta:
        model = Customer
        fields = (
            'id', 'name', 'legal_name', 'inn', 'contact_person', 'phone',
            'email', 'address', 'company', 'agent', 'agent_name', 'agents', 'agents_info', 'price_type',
            'balance', 'note', 'is_active', 'created_at', 'updated_at',
            'created_by', 'created_by_name'
        )
        read_only_fields = ('id', 'balance', 'created_at', 'updated_at', 'created_by', 'company')

    def get_agent_name(self, obj):
        primary_agent = obj.get_primary_agent()
        return primary_agent.get_full_name() if primary_agent else ''

    def get_agents_info(self, obj):
        agents = list(obj.agents.order_by('id'))
        return [
            {'id': agent.id, 'full_name': agent.get_full_name()}
            for agent in agents
        ]

    def _extract_agent_assignment(self, validated_data):
        request = self.context['request']
        agent_value = validated_data.pop('agent', MISSING)
        agents_value = validated_data.pop('agents', MISSING)

        if request.user.role == 'agent':
            return request.user, [request.user]

        if agent_value is MISSING and agents_value is MISSING:
            return MISSING, MISSING

        agents = list(agents_value) if agents_value is not MISSING else None
        primary_agent = None if agent_value is MISSING else agent_value

        if agents is None:
            agents = [primary_agent] if primary_agent else []
        elif primary_agent and all(agent.id != primary_agent.id for agent in agents):
            agents.insert(0, primary_agent)

        if primary_agent is None:
            primary_agent = agents[0] if agents else None

        return primary_agent, agents

    def _apply_agent_assignment(self, customer, primary_agent, agents):
        if primary_agent is MISSING and agents is MISSING:
            if customer.agent_id:
                customer.agents.add(customer.agent_id)
            return customer

        agent_ids = [agent.id for agent in agents]
        customer.agents.set(agent_ids)
        desired_primary_id = primary_agent.id if primary_agent else (agent_ids[0] if agent_ids else None)
        if customer.agent_id != desired_primary_id:
            Customer.objects.filter(pk=customer.pk).update(agent_id=desired_primary_id)
            customer.agent_id = desired_primary_id
        return customer

    def create(self, validated_data):
        request = self.context['request']
        primary_agent, agents = self._extract_agent_assignment(validated_data)
        validated_data['created_by'] = request.user
        validated_data.setdefault('company', get_request_company(self.context.get('request')))
        if primary_agent is not MISSING:
            validated_data['agent'] = primary_agent
        customer = super().create(validated_data)
        self._apply_agent_assignment(customer, primary_agent, agents)
        return customer

    def update(self, instance, validated_data):
        primary_agent, agents = self._extract_agent_assignment(validated_data)
        if primary_agent is not MISSING:
            validated_data['agent'] = primary_agent
        customer = super().update(instance, validated_data)
        self._apply_agent_assignment(customer, primary_agent, agents)
        return customer


class CustomerListSerializer(serializers.ModelSerializer):
    """Simplified serializer for customer list."""

    agent_name = serializers.SerializerMethodField()
    agents = serializers.PrimaryKeyRelatedField(many=True, read_only=True)
    agents_info = serializers.SerializerMethodField()

    class Meta:
        model = Customer
        fields = ('id', 'name', 'phone', 'email', 'agent', 'agent_name', 'agents', 'agents_info', 'price_type', 'balance', 'is_active')

    def get_agent_name(self, obj):
        primary_agent = obj.get_primary_agent()
        return primary_agent.get_full_name() if primary_agent else ''

    def get_agents_info(self, obj):
        agents = list(obj.agents.order_by('id'))
        return [
            {'id': agent.id, 'full_name': agent.get_full_name()}
            for agent in agents
        ]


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
        validated_data.setdefault('company', get_request_company(self.context.get('request')))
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
            raise serializers.ValidationError('?????????? ?????????? ???????????? ???????? ???????????? ????????.')
        return value


class ManualDebtSettlementSerializer(serializers.Serializer):
    date = serializers.DateField()
    amount = serializers.DecimalField(max_digits=12, decimal_places=2)
    note = serializers.CharField(required=False, allow_blank=True)

    def validate_amount(self, value):
        if value <= 0:
            raise serializers.ValidationError('?????????? ???????????????? ???????????? ???????? ???????????? ????????.')
        return value

import django_filters

from finance.models import Cashbox, EmployeeSalary, Payment, FinanceTransaction


class CashboxFilter(django_filters.FilterSet):
    balance_min = django_filters.NumberFilter(field_name='balance', lookup_expr='gte')
    balance_max = django_filters.NumberFilter(field_name='balance', lookup_expr='lte')
    created_at_from = django_filters.IsoDateTimeFilter(field_name='created_at', lookup_expr='gte')
    created_at_to = django_filters.IsoDateTimeFilter(field_name='created_at', lookup_expr='lte')

    class Meta:
        model = Cashbox
        fields = ['company', 'type', 'is_active']


class PaymentFilter(django_filters.FilterSet):
    scope = django_filters.CharFilter(method='filter_scope')
    date_from = django_filters.DateFilter(field_name='date', lookup_expr='gte')
    date_to = django_filters.DateFilter(field_name='date', lookup_expr='lte')
    amount_min = django_filters.NumberFilter(field_name='amount', lookup_expr='gte')
    amount_max = django_filters.NumberFilter(field_name='amount', lookup_expr='lte')
    created_at_from = django_filters.IsoDateTimeFilter(field_name='created_at', lookup_expr='gte')
    created_at_to = django_filters.IsoDateTimeFilter(field_name='created_at', lookup_expr='lte')

    class Meta:
        model = Payment
        fields = ['company', 'cashbox', 'direction', 'method', 'sale', 'purchase']

    def filter_scope(self, queryset, name, value):
        normalized = (value or '').strip().lower()
        if normalized == 'sale':
            return queryset.filter(sale__isnull=False)
        if normalized == 'purchase':
            return queryset.filter(purchase__isnull=False)
        if normalized == 'manual':
            return queryset.filter(sale__isnull=True, purchase__isnull=True)
        return queryset


class FinanceTransactionFilter(django_filters.FilterSet):
    scope = django_filters.CharFilter(method='filter_scope')
    date_from = django_filters.DateFilter(field_name='date', lookup_expr='gte')
    date_to = django_filters.DateFilter(field_name='date', lookup_expr='lte')
    amount_min = django_filters.NumberFilter(field_name='amount', lookup_expr='gte')
    amount_max = django_filters.NumberFilter(field_name='amount', lookup_expr='lte')
    created_at_from = django_filters.IsoDateTimeFilter(field_name='created_at', lookup_expr='gte')
    created_at_to = django_filters.IsoDateTimeFilter(field_name='created_at', lookup_expr='lte')

    class Meta:
        model = FinanceTransaction
        fields = ['company', 'cashbox', 'direction', 'payment', 'source_type', 'source_id']

    def filter_scope(self, queryset, name, value):
        normalized = (value or '').strip().lower()
        if normalized == 'sale':
            return queryset.filter(payment__sale__isnull=False)
        if normalized == 'purchase':
            return queryset.filter(payment__purchase__isnull=False)
        if normalized == 'manual':
            return queryset.filter(payment__isnull=False, payment__sale__isnull=True, payment__purchase__isnull=True)
        return queryset


class EmployeeSalaryFilter(django_filters.FilterSet):
    date_from = django_filters.DateFilter(field_name='date', lookup_expr='gte')
    date_to = django_filters.DateFilter(field_name='date', lookup_expr='lte')
    amount_min = django_filters.NumberFilter(field_name='amount', lookup_expr='gte')
    amount_max = django_filters.NumberFilter(field_name='amount', lookup_expr='lte')
    paid_at_from = django_filters.IsoDateTimeFilter(field_name='paid_at', lookup_expr='gte')
    paid_at_to = django_filters.IsoDateTimeFilter(field_name='paid_at', lookup_expr='lte')
    created_at_from = django_filters.IsoDateTimeFilter(field_name='created_at', lookup_expr='gte')
    created_at_to = django_filters.IsoDateTimeFilter(field_name='created_at', lookup_expr='lte')

    class Meta:
        model = EmployeeSalary
        fields = ['company', 'employee', 'cashbox', 'status', 'date']

from django.contrib import admin

from finance.models import Cashbox, EmployeeSalary, Payment, FinanceTransaction


@admin.register(Cashbox)
class CashboxAdmin(admin.ModelAdmin):
    list_display = ('name', 'type', 'currency', 'balance', 'is_active', 'created_at')
    list_filter = ('type', 'currency', 'is_active')
    search_fields = ('name',)
    readonly_fields = ('balance', 'created_at', 'updated_at', 'created_by')


@admin.register(Payment)
class PaymentAdmin(admin.ModelAdmin):
    list_display = ('date', 'cashbox', 'direction', 'amount', 'sale', 'purchase', 'created_at')
    list_filter = ('direction', 'method', 'date')
    search_fields = ('sale__number', 'purchase__number', 'note')
    raw_id_fields = ('company', 'cashbox', 'sale', 'purchase')
    readonly_fields = ('created_at', 'updated_at', 'created_by')


@admin.register(FinanceTransaction)
class FinanceTransactionAdmin(admin.ModelAdmin):
    list_display = ('date', 'cashbox', 'direction', 'amount', 'payment', 'source_type', 'source_id', 'created_at')
    list_filter = ('direction', 'source_type', 'date')
    search_fields = ('note', 'payment__sale__number', 'payment__purchase__number')
    raw_id_fields = ('company', 'cashbox', 'payment')
    readonly_fields = ('created_at', 'created_by')


@admin.register(EmployeeSalary)
class EmployeeSalaryAdmin(admin.ModelAdmin):
    list_display = ('date', 'employee', 'amount', 'status', 'cashbox', 'paid_at', 'created_at')
    list_filter = ('status', 'date', 'cashbox')
    search_fields = ('employee__email', 'employee__first_name', 'employee__last_name', 'note')
    raw_id_fields = ('company', 'employee', 'cashbox', 'created_by')
    readonly_fields = ('paid_at', 'created_at', 'updated_at', 'created_by')

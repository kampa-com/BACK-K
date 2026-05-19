from django.contrib import admin
from .models import Sale, SaleExpense, SaleItem, SaleReturn, SaleReturnItem


class SaleItemInline(admin.TabularInline):
    model = SaleItem
    extra = 1
    raw_id_fields = ('product',)


class SaleReturnItemInline(admin.TabularInline):
    model = SaleReturnItem
    extra = 1
    raw_id_fields = ('product',)


class SaleExpenseInline(admin.TabularInline):
    model = SaleExpense
    extra = 0
    readonly_fields = ('created_at', 'updated_at')


@admin.register(Sale)
class SaleAdmin(admin.ModelAdmin):
    list_display = ('number', 'date', 'customer', 'delivery_responsible_type', 'assigned_agent', 'assigned_driver', 'warehouse', 'price_type', 'payment_type', 'total_amount', 'status', 'delivery_status', 'created_at')
    list_filter = ('status', 'delivery_status', 'delivery_responsible_type', 'assigned_agent', 'assigned_driver', 'price_type', 'payment_type', 'date', 'created_at')
    search_fields = ('number', 'customer__name', 'assigned_agent__first_name', 'assigned_agent__last_name', 'assigned_driver__first_name', 'assigned_driver__last_name')
    inlines = [SaleItemInline, SaleExpenseInline]
    readonly_fields = ('total_amount', 'created_at', 'updated_at', 'created_by')
    raw_id_fields = ('company', 'customer', 'warehouse', 'assigned_agent', 'assigned_driver', 'delivery_confirmed_by')
    fieldsets = (
        ('Основная информация', {
            'fields': ('number', 'date', 'company', 'customer', 'warehouse', 'delivery_responsible_type', 'assigned_agent', 'assigned_driver', 'status')
        }),
        ('Доставка', {
            'fields': ('delivery_status', 'delivered_at', 'delivery_checked_at', 'delivery_confirmed_by', 'delivery_note')
        }),
        ('Тип платежа', {
            'fields': ('payment_type', 'price_type')
        }),
        ('Суммы', {
            'fields': ('total_amount', 'paid_amount')
        }),
        ('Дополнительно', {
            'fields': ('note', 'created_by', 'created_at', 'updated_at'),
            'classes': ('collapse',)
        }),
    )


@admin.register(SaleReturn)
class SaleReturnAdmin(admin.ModelAdmin):
    list_display = ('number', 'date', 'sale', 'customer', 'resolution', 'status', 'total_amount', 'created_at')
    list_filter = ('status', 'resolution', 'date', 'created_at')
    search_fields = ('number', 'sale__number', 'customer__name', 'supplier__name')
    inlines = [SaleReturnItemInline]
    readonly_fields = ('total_amount', 'confirmed_at', 'created_at', 'updated_at', 'created_by', 'confirmed_by')
    raw_id_fields = ('company', 'sale', 'customer', 'warehouse', 'supplier')


@admin.register(SaleExpense)
class SaleExpenseAdmin(admin.ModelAdmin):
    list_display = ('date', 'sale', 'cashbox', 'category', 'method', 'amount', 'created_at')
    list_filter = ('category', 'method', 'cashbox', 'date')
    search_fields = ('sale__number', 'note')
    raw_id_fields = ('sale', 'company', 'cashbox', 'created_by')
    readonly_fields = ('created_at', 'updated_at', 'created_by')

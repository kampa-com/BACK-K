from django.contrib import admin
from .models import Purchase, PurchaseItem, SupplierReturn, SupplierReturnItem


class PurchaseItemInline(admin.TabularInline):
    model = PurchaseItem
    extra = 1
    raw_id_fields = ('product',)


class SupplierReturnItemInline(admin.TabularInline):
    model = SupplierReturnItem
    extra = 1
    raw_id_fields = ('product',)
    
@admin.register(Purchase)
class PurchaseAdmin(admin.ModelAdmin):
    list_display = ('number', 'date', 'supplier', 'warehouse', 'payment_type', 'total_amount', 'status', 'created_at')
    list_filter = ('status', 'payment_type', 'date', 'created_at')
    search_fields = ('number', 'supplier__name')
    inlines = [PurchaseItemInline]
    readonly_fields = ('total_amount', 'created_at', 'updated_at', 'created_by')
    raw_id_fields = ('company', 'supplier', 'warehouse')
    fieldsets = (
        ('Основная информация', {
            'fields': ('number', 'date', 'company', 'supplier', 'warehouse', 'status')
        }),
        ('Тип платежа', {
            'fields': ('payment_type',)
        }),
        ('Доставка', {
            'fields': ('assigned_driver', 'assigned_at', 'delivery_started_at', 'arrived_at', 'received_at', 'received_by'),
            'classes': ('collapse',)
        }),
        ('Суммы', {
            'fields': ('total_amount', 'paid_amount')
        }),
        ('Комментарии', {
            'fields': ('driver_note', 'warehouse_note', 'note'),
            'classes': ('collapse',)
        }),
        ('Дополнительно', {
            'fields': ('created_by', 'created_at', 'updated_at'),
            'classes': ('collapse',)
        }),
    )


@admin.register(SupplierReturn)
class SupplierReturnAdmin(admin.ModelAdmin):
    list_display = ('number', 'date', 'supplier', 'warehouse', 'total_amount', 'status', 'created_at')
    list_filter = ('status', 'date', 'created_at')
    search_fields = ('number', 'supplier__name', 'note')
    inlines = [SupplierReturnItemInline]
    readonly_fields = ('total_amount', 'confirmed_at', 'confirmed_by', 'created_at', 'updated_at', 'created_by')
    raw_id_fields = ('company', 'supplier', 'warehouse')

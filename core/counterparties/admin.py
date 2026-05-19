from django.contrib import admin
from .models import Customer, Supplier


@admin.register(Customer)
class CustomerAdmin(admin.ModelAdmin):
    list_display = ('name', 'phone', 'email', 'agent', 'price_type', 'balance', 'is_active', 'created_at')
    list_filter = ('agent', 'price_type', 'is_active', 'created_at')
    search_fields = ('name', 'legal_name', 'inn', 'phone', 'email', 'agent__first_name', 'agent__last_name')
    readonly_fields = ('balance', 'created_at', 'updated_at', 'created_by')
    raw_id_fields = ('agent',)


@admin.register(Supplier)
class SupplierAdmin(admin.ModelAdmin):
    list_display = ('name', 'phone', 'email', 'balance', 'is_active', 'created_at')
    list_filter = ('is_active', 'created_at')
    search_fields = ('name', 'legal_name', 'inn', 'phone', 'email')
    readonly_fields = ('balance', 'created_at', 'updated_at', 'created_by')

from django.contrib import admin

from .models import Category, Product


@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin):
    list_display = ('name', 'company', 'parent', 'is_active', 'created_at')
    list_filter = ('is_active', 'company', 'created_at')
    search_fields = ('name', 'description')
    raw_id_fields = ('company', 'parent')


@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):
    list_display = ('name', 'sku', 'barcode', 'warehouse', 'selling_price', 'vip_price', 'regional_price', 'is_active')
    list_filter = ('is_active', 'unit', 'category', 'warehouse')
    search_fields = ('name', 'sku', 'barcode')
    raw_id_fields = ('company', 'category', 'warehouse', 'created_by')

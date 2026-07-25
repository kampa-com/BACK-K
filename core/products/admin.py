from django.contrib import admin

from .models import BarcodeCache, Category, Product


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


@admin.register(BarcodeCache)
class BarcodeCacheAdmin(admin.ModelAdmin):
    """What the external barcode databases returned for a scanned code."""

    list_display = ('barcode', 'name', 'brand', 'category_hint', 'source', 'created_at')
    list_filter = ('source',)
    search_fields = ('barcode', 'name')
    readonly_fields = ('barcode', 'name', 'brand', 'category_hint', 'image_url', 'source')

    def has_add_permission(self, request):
        return False

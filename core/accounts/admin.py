from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from .models import User


@admin.register(User)
class UserAdmin(BaseUserAdmin):
    """Admin for User model"""
    list_display = ('email', 'first_name', 'last_name', 'role', 'company', 'is_active', 'date_joined')
    list_filter = ('role', 'company', 'is_active', 'is_staff', 'date_joined')
    search_fields = ('email', 'first_name', 'last_name')
    ordering = ('-date_joined',)
    list_select_related = ('company',)

    # Компания обязательна в обеих формах: без неё сотрудник не видит ни товаров,
    # ни продаж — изоляция данных отдаёт ему пустоту. Пусто только у super_admin.
    fieldsets = (
        (None, {'fields': ('email', 'password')}),
        ('Личная информация', {'fields': ('first_name', 'last_name', 'phone')}),
        ('Роль и права', {'fields': ('role', 'company', 'is_active', 'is_staff', 'is_superuser')}),
        ('Даты', {'fields': ('date_joined', 'last_login')}),
    )

    add_fieldsets = (
        (None, {
            'classes': ('wide',),
            'fields': ('email', 'first_name', 'last_name', 'password1', 'password2', 'role', 'company'),
        }),
    )

    readonly_fields = ('date_joined', 'last_login')

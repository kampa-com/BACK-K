from django.contrib import admin

from .models import SystemErrorLog


@admin.register(SystemErrorLog)
class SystemErrorLogAdmin(admin.ModelAdmin):
    list_display = ('created_at', 'level', 'method', 'endpoint', 'company', 'user', 'is_resolved')
    list_filter = ('level', 'is_resolved', 'method', 'created_at')
    search_fields = ('message', 'endpoint', 'module', 'user__email')
    list_select_related = ('company', 'user', 'resolved_by')
    readonly_fields = (
        'company', 'user', 'level', 'endpoint', 'method', 'module', 'message',
        'traceback', 'request_payload', 'ip_address', 'user_agent', 'created_at',
    )

from rest_framework import serializers

from .models import SystemErrorLog


class SystemErrorLogSerializer(serializers.ModelSerializer):
    """Полная карточка ошибки для панели владельца."""

    company_name = serializers.CharField(source='company.name', read_only=True, default='')
    user_email = serializers.CharField(source='user.email', read_only=True, default='')
    user_full_name = serializers.SerializerMethodField()
    resolved_by_email = serializers.CharField(source='resolved_by.email', read_only=True, default='')
    level_display = serializers.CharField(source='get_level_display', read_only=True)

    class Meta:
        model = SystemErrorLog
        fields = (
            'id', 'company', 'company_name', 'user', 'user_email', 'user_full_name',
            'level', 'level_display', 'endpoint', 'method', 'module', 'message',
            'traceback', 'request_payload', 'ip_address', 'user_agent',
            'is_resolved', 'resolution_note', 'resolved_at', 'resolved_by',
            'resolved_by_email', 'created_at',
        )
        read_only_fields = fields

    def get_user_full_name(self, obj):
        return obj.user.get_full_name() if obj.user else ''


class ResolveSystemErrorSerializer(serializers.Serializer):
    """Отметка ошибки как решённой."""

    resolution_note = serializers.CharField(required=False, allow_blank=True, default='')

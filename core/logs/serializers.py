from rest_framework import serializers
from .models import SystemErrorLog


class SystemErrorLogSerializer(serializers.ModelSerializer):
    company_name = serializers.CharField(source='company.name', read_only=True, default='Система')
    user_email = serializers.CharField(source='user.email', read_only=True, default='—')
    user_full_name = serializers.SerializerMethodField()
    resolved_by_email = serializers.CharField(source='resolved_by.email', read_only=True, default=None)

    class Meta:
        model = SystemErrorLog
        fields = (
            'id',
            'company',
            'company_name',
            'user',
            'user_email',
            'user_full_name',
            'level',
            'endpoint',
            'method',
            'message',
            'traceback',
            'request_payload',
            'user_agent',
            'ip_address',
            'is_resolved',
            'resolution_note',
            'resolved_at',
            'resolved_by',
            'resolved_by_email',
            'created_at',
        )

    def get_user_full_name(self, obj):
        if obj.user:
            return obj.user.get_full_name()
        return None


class ResolveErrorSerializer(serializers.Serializer):
    resolution_note = serializers.CharField(required=False, allow_blank=True, default='')

from django.utils import timezone
from rest_framework import viewsets, filters, status
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from django_filters.rest_framework import DjangoFilterBackend

from accounts.permissions import IsSuperAdmin
from utils.api import paginate_response
from .models import SystemErrorLog
from .serializers import SystemErrorLogSerializer, ResolveErrorSerializer


class SystemErrorLogViewSet(viewsets.ModelViewSet):
    """Эндпоинты управления и просмотра системных ошибок для SuperAdmin."""

    queryset = SystemErrorLog.objects.select_related('company', 'user', 'resolved_by').all()
    serializer_class = SystemErrorLogSerializer
    permission_classes = [IsAuthenticated, IsSuperAdmin]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_fields = ['company', 'is_resolved', 'level']
    search_fields = ['endpoint', 'message', 'company__name', 'user__email']
    ordering_fields = ['created_at', 'level', 'is_resolved']
    ordering = ['-created_at']

    def list(self, request, *args, **kwargs):
        queryset = self.filter_queryset(self.get_queryset())
        return paginate_response(
            request, queryset, SystemErrorLogSerializer, context={'request': request}
        )

    @action(detail=True, methods=['post'])
    def resolve(self, request, pk=None):
        """Пометить ошибку как решённую с возможной заметкой."""
        error_log = self.get_object()
        serializer = ResolveErrorSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        error_log.is_resolved = True
        error_log.resolution_note = serializer.validated_data.get('resolution_note', '')
        error_log.resolved_at = timezone.now()
        error_log.resolved_by = request.user
        error_log.save()

        return Response(SystemErrorLogSerializer(error_log).data)

    @action(detail=False, methods=['get'])
    def stats(self, request):
        """Сводка ошибок для шапки панели мониторинга."""
        total = SystemErrorLog.objects.count()
        unresolved = SystemErrorLog.objects.filter(is_resolved=False).count()
        critical = SystemErrorLog.objects.filter(is_resolved=False, level='critical').count()

        return Response({
            'total_errors': total,
            'unresolved_errors': unresolved,
            'critical_unresolved': critical,
        })

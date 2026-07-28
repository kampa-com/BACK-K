from django.utils import timezone
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework import filters, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from utils.api import paginate_response
from utils.tenancy import scope_queryset_to_company

from .models import SystemErrorLog
from .serializers import ResolveSystemErrorSerializer, SystemErrorLogSerializer


class SystemErrorLogViewSet(viewsets.ReadOnlyModelViewSet):
    """Панель «Ошибки системы».

    super_admin (владелец сервиса) видит все ошибки, сотрудник компании — только
    ошибки своей компании. Записи создаёт middleware, руками их не заводят,
    поэтому вьюсет только на чтение + действие «отметить решённой».
    """

    queryset = SystemErrorLog.objects.select_related('company', 'user', 'resolved_by')
    serializer_class = SystemErrorLogSerializer
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_fields = ['company', 'level', 'is_resolved', 'method']
    search_fields = ['message', 'endpoint', 'module', 'user__email']
    ordering_fields = ['created_at', 'level']
    ordering = ['-created_at']

    def get_queryset(self):
        return scope_queryset_to_company(super().get_queryset(), self.request.user)

    def list(self, request, *args, **kwargs):
        queryset = self.filter_queryset(self.get_queryset())
        return paginate_response(
            request, queryset, SystemErrorLogSerializer, context={'request': request}
        )

    @action(detail=False, methods=['get'])
    def stats(self, request):
        """Сводка для дашборда владельца."""
        queryset = self.get_queryset()
        unresolved = queryset.filter(is_resolved=False)
        return Response({
            'total_errors': queryset.count(),
            'unresolved_errors': unresolved.count(),
            'critical_unresolved': unresolved.filter(level='critical').count(),
        })

    @action(detail=True, methods=['post'])
    def resolve(self, request, pk=None):
        """Отметить ошибку разобранной."""
        error = self.get_object()
        serializer = ResolveSystemErrorSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        error.is_resolved = True
        error.resolution_note = serializer.validated_data.get('resolution_note', '')
        error.resolved_at = timezone.now()
        error.resolved_by = request.user
        error.save(update_fields=['is_resolved', 'resolution_note', 'resolved_at', 'resolved_by'])

        return Response(SystemErrorLogSerializer(error, context={'request': request}).data)

import json
import traceback
import logging
from django.utils.deprecation import MiddlewareMixin
from .models import SystemErrorLog

logger = logging.getLogger(__name__)


class ErrorLoggingMiddleware(MiddlewareMixin):
    """Middleware для перехвата и сохранения 500 ошибок в базу данных для SuperAdmin."""

    def process_exception(self, request, exception):
        try:
            user = getattr(request, 'user', None)
            if user and not user.is_authenticated:
                user = None

            company = getattr(user, 'company', None) if user else None

            # Извлечение IP
            x_forwarded_for = request.META.get('HTTP_X_FORWARDED_FOR')
            if x_forwarded_for:
                ip = x_forwarded_for.split(',')[0].strip()
            else:
                ip = request.META.get('REMOTE_ADDR', '')

            # Безопасное чтение тела запроса
            body_summary = ''
            if request.method in ('POST', 'PUT', 'PATCH'):
                try:
                    if hasattr(request, 'data'):
                        body_summary = json.dumps(request.data, ensure_ascii=False, default=str)[:2000]
                    elif hasattr(request, 'body') and request.body:
                        body_summary = request.body.decode('utf-8', errors='ignore')[:2000]
                except Exception:
                    body_summary = '<Unparseable request body>'

            tb_text = ''.join(traceback.format_exception(type(exception), exception, exception.__traceback__))

            SystemErrorLog.objects.create(
                company=company,
                user=user,
                level='critical' if isinstance(exception, (SystemError, MemoryError, DatabaseError if 'DatabaseError' in str(type(exception)) else Exception)) else 'error',
                endpoint=request.path[:255],
                method=request.method[:10],
                message=str(exception)[:1000],
                traceback=tb_text,
                request_payload=body_summary,
                user_agent=request.META.get('HTTP_USER_AGENT', '')[:500],
                ip_address=ip[:50],
            )
        except Exception as e:
            logger.error(f"Failed to record SystemErrorLog: {e}")

        return None  # Позволяем стандартному обработчику Django продолжать

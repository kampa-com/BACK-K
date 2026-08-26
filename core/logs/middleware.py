import json
import logging
import re
import traceback as traceback_module

logger = logging.getLogger('logs')

#: Ключи, значение которых нельзя класть в журнал ошибок ни при каких условиях.
SENSITIVE_KEYS = (
    'password', 'new_password', 'old_password', 'current_password',
    'new_password_confirm', 're_password', 'token', 'access', 'refresh',
    'secret', 'authorization', 'api_key',
)
SENSITIVE_MASK = '***'
#: Тот же поиск, но по сырому телу, когда это не JSON (form-data, битый ввод).
_SENSITIVE_RAW_RE = re.compile(
    r'("?(?:%s)"?\s*[:=]\s*)("[^"]*"|[^&,}\s]+)' % '|'.join(SENSITIVE_KEYS),
    re.IGNORECASE,
)


def scrub_secrets(payload):
    """Убрать пароли и токены из тела запроса перед записью в журнал.

    Журнал читает администратор компании, а middleware складывал туда сырое
    тело: смена пароля прилетала в панель ошибок открытым текстом.
    """
    if not payload:
        return payload

    try:
        data = json.loads(payload)
    except (ValueError, TypeError):
        return _SENSITIVE_RAW_RE.sub(lambda m: f'{m.group(1)}"{SENSITIVE_MASK}"', payload)

    return json.dumps(_scrub_node(data), ensure_ascii=False)


def _scrub_node(node):
    if isinstance(node, dict):
        return {
            key: (SENSITIVE_MASK if key.lower() in SENSITIVE_KEYS else _scrub_node(value))
            for key, value in node.items()
        }
    if isinstance(node, list):
        return [_scrub_node(item) for item in node]
    return node


class ErrorLoggingMiddleware:
    """Пишет любое необработанное исключение в SystemErrorLog.

    Панель владельца «Ошибки системы» показывает эти записи. Само логирование
    не должно ронять запрос: если запись в БД не удалась, глотаем — исходная
    ошибка важнее и должна дойти до штатного обработчика 500 без изменений.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_exception(self, request, exception):
        try:
            self._record(request, exception)
        except Exception:  # noqa: BLE001 — логирование не должно маскировать исходную ошибку
            logger.exception('Не удалось записать SystemErrorLog')
        # Возвращаем None: пусть Django обработает исключение штатно (500).
        return None

    def _record(self, request, exception):
        from .models import SystemErrorLog

        user = getattr(request, 'user', None)
        if user is not None and not getattr(user, 'is_authenticated', False):
            user = None

        company_id = getattr(user, 'company_id', None) if user else None

        payload = ''
        try:
            body = request.body.decode('utf-8', errors='replace') if request.body else ''
            payload = scrub_secrets(body)[:5000]
        except Exception:  # noqa: BLE001 — тело может быть недоступно (стрим/файл)
            payload = ''

        SystemErrorLog.objects.create(
            company_id=company_id,
            user=user,
            level='error',
            endpoint=request.path[:500],
            method=request.method,
            module=getattr(exception, '__module__', '') or type(exception).__module__,
            message=f'{type(exception).__name__}: {exception}'[:2000],
            traceback=''.join(
                traceback_module.format_exception(type(exception), exception, exception.__traceback__)
            ),
            request_payload=payload,
            ip_address=self._client_ip(request),
            user_agent=request.META.get('HTTP_USER_AGENT', '')[:1000],
        )

    @staticmethod
    def _client_ip(request):
        forwarded = request.META.get('HTTP_X_FORWARDED_FOR', '')
        if forwarded:
            return forwarded.split(',')[0].strip()
        return request.META.get('REMOTE_ADDR') or None

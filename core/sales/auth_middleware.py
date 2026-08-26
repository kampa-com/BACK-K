import urllib.parse
from django.contrib.auth.models import AnonymousUser
from channels.db import database_sync_to_async
from channels.middleware import BaseMiddleware
from rest_framework_simplejwt.tokens import AccessToken
from rest_framework_simplejwt.exceptions import InvalidToken, TokenError
from django.contrib.auth import get_user_model

from accounts.authentication import is_company_blocked

User = get_user_model()


@database_sync_to_async
def get_user_from_token(raw_token):
    try:
        validated_token = AccessToken(raw_token)
        user_id = validated_token.get('user_id')
        if not user_id:
            return AnonymousUser()
        
        user = User.objects.select_related('company').get(id=user_id, is_active=True)
        
        # Check token version if used in user model
        token_version = validated_token.get('token_version', 0)
        if hasattr(user, 'token_version') and user.token_version != token_version:
            return AnonymousUser()
            
        # Check if user's company is blocked
        if is_company_blocked(user):
            return AnonymousUser()
            
        return user
    except (InvalidToken, TokenError, User.DoesNotExist, Exception):
        return AnonymousUser()


#: Метка подпротокола, по которой узнаём наш токен в Sec-WebSocket-Protocol.
JWT_SUBPROTOCOL = 'kampa-jwt'


class JWTAuthMiddleware(BaseMiddleware):
    """
    Аутентификация WebSocket по JWT access-токену.

    Токен принимается тремя способами, в порядке предпочтения:

    1. Sec-WebSocket-Protocol: ``kampa-jwt, <jwt_access_token>`` — так ходит
       браузер. Заголовок, в отличие от URL, не оседает в логах прокси и в
       истории; своего заголовка Authorization у WebSocket из браузера нет.
    2. Authorization: ``Bearer <jwt_access_token>`` — серверные клиенты.
    3. Query String: ``ws://<host>/ws/print/?token=<jwt_access_token>`` —
       оставлено для Desktop Agent (см. DESKTOP_AGENT_GUIDE.md). Для него это
       локальное соединение по описанному контракту, но новым клиентам
       использовать этот способ не стоит: URL попадает в логи прокси.
    """

    async def __call__(self, scope, receive, send):
        # Default to AnonymousUser
        scope['user'] = AnonymousUser()

        headers = dict(scope.get('headers', []))
        raw_token = None

        # 1. Sec-WebSocket-Protocol: "kampa-jwt, <token>"
        offered = self._subprotocols(scope, headers)
        if len(offered) >= 2 and offered[0] == JWT_SUBPROTOCOL:
            raw_token = offered[1]
            # Браузер разрывает соединение, если сервер не выбрал ни один из
            # предложенных подпротоколов — сообщаем консьюмеру, что вернуть.
            scope['jwt_subprotocol'] = JWT_SUBPROTOCOL

        # 2. Authorization: Bearer <token>
        if not raw_token and b'authorization' in headers:
            try:
                auth_header = headers[b'authorization'].decode('utf-8')
                if auth_header.startswith('Bearer '):
                    raw_token = auth_header.split(' ', 1)[1]
            except Exception:
                pass

        # 3. Query String (Desktop Agent)
        if not raw_token:
            query_string = scope.get('query_string', b'').decode('utf-8')
            query_params = urllib.parse.parse_qs(query_string)
            if query_params.get('token'):
                raw_token = query_params['token'][0]

        # Validate token and attach user
        if raw_token:
            scope['user'] = await get_user_from_token(raw_token)

        return await super().__call__(scope, receive, send)

    @staticmethod
    def _subprotocols(scope, headers):
        """Список подпротоколов, предложенных клиентом.

        ASGI-сервер обычно уже разбирает заголовок в ``scope['subprotocols']``;
        сырой заголовок читаем как запасной вариант — не все серверы его
        заполняют.
        """
        from_scope = scope.get('subprotocols') or []
        if from_scope:
            return [str(item).strip() for item in from_scope if str(item).strip()]

        raw = headers.get(b'sec-websocket-protocol')
        if not raw:
            return []
        try:
            value = raw.decode('utf-8')
        except UnicodeDecodeError:
            return []
        return [part.strip() for part in value.split(',') if part.strip()]

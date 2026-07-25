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


class JWTAuthMiddleware(BaseMiddleware):
    """
    Custom WebSocket middleware that authenticates users via JWT access token.
    Token can be passed via:
    1. Query String: ws://<host>/ws/print/?token=<jwt_access_token>
    2. Authorization Header: Authorization: Bearer <jwt_access_token>
    """
    async def __call__(self, scope, receive, send):
        # Default to AnonymousUser
        scope['user'] = AnonymousUser()

        raw_token = None

        # 1. Check Query String params
        query_string = scope.get('query_string', b'').decode('utf-8')
        query_params = urllib.parse.parse_qs(query_string)
        if 'token' in query_params and query_params['token']:
            raw_token = query_params['token'][0]

        # 2. Check Authorization Header if not found in query string
        if not raw_token:
            headers = dict(scope.get('headers', []))
            if b'authorization' in headers:
                try:
                    auth_header = headers[b'authorization'].decode('utf-8')
                    if auth_header.startswith('Bearer '):
                        raw_token = auth_header.split(' ', 1)[1]
                except Exception:
                    pass

        # Validate token and attach user
        if raw_token:
            scope['user'] = await get_user_from_token(raw_token)

        return await super().__call__(scope, receive, send)

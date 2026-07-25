from django.contrib.auth import get_user_model
from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework_simplejwt.settings import api_settings
from rest_framework_simplejwt.exceptions import AuthenticationFailed, InvalidToken
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer, TokenRefreshSerializer
from rest_framework_simplejwt.tokens import RefreshToken


COMPANY_BLOCKED_MESSAGE = 'Доступ компании приостановлен. Свяжитесь с поддержкой.'
NO_COMPANY_MESSAGE = (
    'Аккаунт не привязан к компании. Обратитесь к администратору, '
    'чтобы он назначил компанию.'
)


def is_company_blocked(user):
    """Компания сотрудника отключена владельцем сервиса.

    super_admin не блокируется никогда: он владелец сервиса и, отключив свою же
    компанию, иначе запер бы сам себя снаружи — вернуть доступ было бы некому.
    """
    if getattr(user, 'is_super_admin', False):
        return False

    company = getattr(user, 'company', None)
    return company is not None and not company.is_active


def has_no_company(user):
    """Сотрудник без компании: аккаунт нерабочий.

    Изоляция данных не покажет ему ни товаров, ни складов, ни продаж — он увидит
    пустую систему и не поймёт, почему. Честнее сказать об этом сразу.
    Так бывает после ``createsuperuser`` с последующей сменой роли: компанию эта
    команда не спрашивает. super_admin — исключение, он не сотрудник арендатора.
    """
    if getattr(user, 'is_super_admin', False):
        return False

    return getattr(user, 'company_id', None) is None


class VersionedTokenObtainPairSerializer(TokenObtainPairSerializer):
    @classmethod
    def get_token(cls, user):
        token = super().get_token(user)
        token['token_version'] = user.token_version
        return token

    def validate(self, attrs):
        data = super().validate(attrs)

        # Заблокированная компания не пускает своих сотрудников внутрь.
        if is_company_blocked(self.user):
            raise AuthenticationFailed(COMPANY_BLOCKED_MESSAGE, code='company_blocked')

        if has_no_company(self.user):
            raise AuthenticationFailed(NO_COMPANY_MESSAGE, code='no_company')

        return data


class VersionedTokenRefreshSerializer(TokenRefreshSerializer):
    def validate(self, attrs):
        refresh = RefreshToken(attrs['refresh'])
        user_id = refresh.get(api_settings.USER_ID_CLAIM)
        token_version = refresh.get('token_version', 0)

        user = (
            get_user_model()
            .objects.filter(pk=user_id)
            # role нужен обеим проверкам ниже: без него Django догружал бы его
            # отдельным запросом на каждое продление сессии.
            .select_related('company')
            .only('id', 'token_version', 'role', 'company')
            .first()
        )
        if user is None or user.token_version != token_version:
            raise InvalidToken('Token is no longer valid')

        # Блокировка компании должна обрывать и продление сессии, иначе сотрудник
        # с живым refresh-токеном продолжал бы работать после отключения.
        if is_company_blocked(user):
            raise AuthenticationFailed(COMPANY_BLOCKED_MESSAGE, code='company_blocked')

        if has_no_company(user):
            raise AuthenticationFailed(NO_COMPANY_MESSAGE, code='no_company')

        return super().validate(attrs)


class VersionedJWTAuthentication(JWTAuthentication):
    def get_user(self, validated_token):
        user = super().get_user(validated_token)
        token_version = validated_token.get('token_version', 0)

        if user.token_version != token_version:
            raise AuthenticationFailed('Token is no longer valid', code='token_not_valid')

        # Проверяем на каждом запросе, а не только при входе: блокировка компании
        # должна действовать сразу, не дожидаясь истечения выданного токена.
        if is_company_blocked(user):
            raise AuthenticationFailed(COMPANY_BLOCKED_MESSAGE, code='company_blocked')

        if has_no_company(user):
            raise AuthenticationFailed(NO_COMPANY_MESSAGE, code='no_company')

        return user

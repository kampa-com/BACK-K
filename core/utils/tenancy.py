"""Изоляция данных между компаниями-арендаторами.

Каждая компания видит только свои товары, продажи, склады, деньги и контрагентов.
Изоляция держится на ``User.company``: сотрудник работает ровно в одной компании,
и запрос всегда сужается до неё — независимо от того, что прислал клиент.

``super_admin`` — владелец сервиса, а не сотрудник арендатора: у него компании нет
и он видит все данные (для поддержки и панели владельца).

Правило: любой ViewSet с данными арендатора наследует :class:`CompanyScopedMixin`.
Если у модели нет прямого ``company``, задайте путь в ``company_field``
(например ``'warehouse__company'``).
"""

from rest_framework import serializers
from rest_framework.exceptions import ValidationError as DRFValidationError


def scope_queryset_to_company(queryset, user, company_field='company'):
    """Сузить выборку до компании пользователя.

    Компания важнее роли: если человек в компании работает — он видит её данные и
    только их, даже будучи super_admin. Владелец сервиса тоже ведёт свой магазин,
    и мешать его товары с товарами клиентов нельзя.

    super_admin без компании — «чистый» владелец сервиса: ему видно всё (нужно для
    поддержки), а клиентов он смотрит через панель.

    Отдельная функция, а не только миксин: её зовут кастомные @action-методы,
    которые собирают queryset сами и мимо ``filter_queryset`` не проходят.
    """
    company_id = getattr(user, 'company_id', None)
    if company_id:
        return queryset.filter(**{f'{company_field}_id': company_id})

    if getattr(user, 'is_super_admin', False):
        return queryset

    # Сотрудник без компании — данных арендатора у него нет.
    return queryset.none()


class CompanyScopedMixin:
    """Сужает выборку до компании пользователя и проставляет её при создании.

    Фильтр стоит в ``filter_queryset``, а не в ``get_queryset``, специально:
    половина вьюсетов переопределяет ``get_queryset`` под свои нужды и молча
    затёрла бы изоляцию. ``filter_queryset`` же зовёт и list, и ``get_object()``,
    поэтому чужой объект не найдётся ни в списке, ни по прямому id (404).
    """

    # Путь до компании от модели вьюсета. Переопределите, если связь непрямая.
    company_field = 'company'

    def filter_queryset(self, queryset):
        queryset = super().filter_queryset(queryset)
        return scope_queryset_to_company(queryset, self.request.user, self.company_field)

    def get_scoped_object(self):
        """Объект по pk из URL — только по изоляции, без фильтров вьюсета.

        ``get_object()`` прогоняет выборку через ``filter_queryset``, где кроме
        изоляции висят SearchFilter и DjangoFilterBackend. Во вложенных экшенах
        (``/customers/{id}/sales/?search=...``) они отсекали сам родительский
        объект, и запрос отвечал 404 вместо отфильтрованного списка.
        """
        from django.shortcuts import get_object_or_404

        queryset = scope_queryset_to_company(
            self.get_queryset(), self.request.user, self.company_field
        )
        obj = get_object_or_404(queryset, pk=self.kwargs[self.lookup_field])
        self.check_object_permissions(self.request, obj)
        return obj

    def perform_create(self, serializer):
        """Новый объект всегда принадлежит компании создателя.

        company передаётся в ``save()``, поэтому подделать её через тело запроса
        нельзя даже там, где поле не помечено read-only.
        """
        company_id = getattr(self.request.user, 'company_id', None)

        if self.company_field != 'company':
            # Связь с компанией непрямая (например через склад) — её задаёт
            # выбранный объект, отдельно проставлять нечего.
            serializer.save()
            return

        if not company_id:
            # Без компании данные арендатора создавать некуда. Явная 400 вместо
            # падения на NOT NULL где-то в недрах модели.
            raise DRFValidationError(
                {'detail': 'Пользователь не привязан к компании — создание данных недоступно.'}
            )

        serializer.save(company_id=company_id)


class CompanyScopedPrimaryKeyRelatedField(serializers.PrimaryKeyRelatedField):
    """PK-поле, суженное до компании автора запроса.

    Обычный ``PrimaryKeyRelatedField`` принимает любой существующий id, поэтому
    изоляция арендаторов обходилась подстановкой чужого pk прямо в тело запроса:
    ``CompanyScopedMixin`` сужает только выборку вьюсета, но не вложенные ссылки.

    ``company_field`` — путь до компании от связанной модели
    (например ``'product__company'`` для упаковки товара).
    """

    default_error_messages = {
        **serializers.PrimaryKeyRelatedField.default_error_messages,
        'does_not_exist': 'Объект с pk={pk_value} не найден или принадлежит другой компании.',
    }

    def __init__(self, **kwargs):
        self.company_field = kwargs.pop('company_field', 'company')
        super().__init__(**kwargs)

    def get_queryset(self):
        queryset = super().get_queryset()
        request = self.context.get('request')
        if request is None:
            # Сериализатор собран во внутреннем коде (команда, сигнал) — там
            # запроса нет и сужать не по кому.
            return queryset
        return scope_queryset_to_company(queryset, request.user, self.company_field)

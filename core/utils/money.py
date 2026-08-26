"""Проверки денежных сумм перед записью в базу.

DecimalField(max_digits=12, decimal_places=2) держит максимум 9 999 999 999.99.
Сумма сверх этого проходила валидацию сериализатора, коммитилась вместе со
списанием склада и падала только при сериализации ответа — клиент получал 500,
а битая строка оставалась в базе и роняла весь список документов.
"""

from decimal import Decimal, InvalidOperation

from rest_framework import serializers

# 12 значащих цифр, две из них после запятой.
MAX_MONEY = Decimal('9999999999.99')


def validate_money_fits(value, field='amount', label='Сумма'):
    """Убедиться, что сумма влезает в денежное поле модели.

    Бросает DRF ValidationError (400) вместо необработанного InvalidOperation (500).
    """
    try:
        amount = Decimal(value)
    except (InvalidOperation, TypeError, ValueError):
        raise serializers.ValidationError({field: f'{label}: некорректное числовое значение.'})

    if abs(amount) > MAX_MONEY:
        raise serializers.ValidationError({
            field: f'{label} слишком велика: максимум {MAX_MONEY}.'
        })

    return amount

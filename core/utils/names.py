"""Сравнение названий без учёта регистра, одинаковое для любой базы данных."""


def name_taken(queryset, name, exclude_pk=None):
    """Есть ли в ``queryset`` запись с таким названием (без учёта регистра и пробелов).

    ``name__iexact`` в SQLite регистронезависим только для латиницы, а в PostgreSQL —
    для любых букв, поэтому тесты и прод расходились бы. Названий в рамках одной
    компании немного, так что сравниваем в Python.
    """
    wanted = ' '.join(str(name).split()).casefold()
    if exclude_pk is not None:
        queryset = queryset.exclude(pk=exclude_pk)
    return any(' '.join(existing.split()).casefold() == wanted for existing in queryset.values_list('name', flat=True))

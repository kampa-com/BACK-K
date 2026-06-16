from django.db.models import Q
from rest_framework.pagination import PageNumberPagination
from rest_framework.response import Response


class StandardResultsSetPagination(PageNumberPagination):
    page_size = 20
    page_size_query_param = 'page_size'
    max_page_size = 200


def paginate_response(request, queryset, serializer_class, context=None, paginator_class=StandardResultsSetPagination):
    paginator = paginator_class()
    page = paginator.paginate_queryset(queryset, request)
    serializer = serializer_class(page if page is not None else queryset, many=True, context=context or {})
    if page is not None:
        return paginator.get_paginated_response(serializer.data)
    return Response(serializer.data)


def apply_search(queryset, request, fields):
    term = (request.query_params.get('search') or '').strip()
    if not term or not fields:
        return queryset

    query = Q()
    for field in fields:
        query |= Q(**{f'{field}__icontains': term})
    return queryset.filter(query)


def apply_param_search(queryset, request, param_fields):
    for param, fields in (param_fields or {}).items():
        term = (request.query_params.get(param) or '').strip()
        if not term:
            continue

        query = Q()
        for field in fields:
            query |= Q(**{f'{field}__icontains': term})
        queryset = queryset.filter(query)

    return queryset


def apply_ordering(queryset, request, allowed_fields, default_ordering):
    ordering = (request.query_params.get('ordering') or '').strip()
    if not ordering:
        return queryset.order_by(*default_ordering)

    requested_fields = [field.strip() for field in ordering.split(',') if field.strip()]
    valid_fields = []
    allowed = set(allowed_fields or [])
    for field in requested_fields:
        normalized = field[1:] if field.startswith('-') else field
        if normalized in allowed:
            valid_fields.append(field)

    if not valid_fields:
        return queryset.order_by(*default_ordering)
    return queryset.order_by(*valid_fields)


def apply_date_range(queryset, request, field_name='date'):
    exact_date = request.query_params.get('date')
    date_from = request.query_params.get('date_from')
    date_to = request.query_params.get('date_to')

    if exact_date:
        queryset = queryset.filter(**{field_name: exact_date})
    if date_from:
        queryset = queryset.filter(**{f'{field_name}__gte': date_from})
    if date_to:
        queryset = queryset.filter(**{f'{field_name}__lte': date_to})
    return queryset

def get_request_company(request):
    """Компания, которой принадлежат создаваемые данные — компания автора запроса.

    Раньше здесь жил get_default_company(), отдававший ПЕРВУЮ компанию в базе:
    пока арендатор был один, это работало, а с несколькими означало бы, что данные
    любой компании падают в чужую. Теперь источник правды один — ``User.company``.

    Возвращает None у super_admin: владелец сервиса не принадлежит арендатору и
    данные компаний через обычный API не заводит (для этого есть панель владельца).
    """
    user = getattr(request, 'user', None)
    if user is None or not getattr(user, 'is_authenticated', False):
        return None
    return getattr(user, 'company', None)

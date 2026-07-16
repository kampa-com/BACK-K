"""Хелперы для тестов."""


def assign_company(company, test_case):
    """Привязать всех пользователей теста к компании.

    После включения изоляции данных сотрудник видит только свою компанию, поэтому
    в тестах пользователей нужно в неё завести. Обновляем и объекты в памяти:
    force_authenticate() берёт именно их, а queryset.update() их не трогает.
    """
    from accounts.models import User

    User.objects.filter(company__isnull=True).exclude(role='super_admin').update(company=company)

    for value in list(vars(test_case).values()):
        if isinstance(value, User) and value.company_id is None and value.role != 'super_admin':
            value.company = company

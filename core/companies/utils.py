from .models import Company


def get_default_company():
    company = Company.objects.order_by('id').first()
    if company:
        return company

    return Company.objects.create(
        name='Основная компания',
        legal_name='Основная компания',
        is_active=True,
    )

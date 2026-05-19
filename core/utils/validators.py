"""
Custom validators for the project
"""
from django.core.exceptions import ValidationError
from django.core.validators import RegexValidator
import re


# Phone validator
phone_regex = RegexValidator(
    regex=r'^\+?1?\d{9,15}$',
    message="Номер телефона должен быть в формате: '+999999999'. До 15 цифр разрешено."
)


def validate_inn(value):
    """Validate INN (Individual Tax Number)"""
    if not value:
        return

    # Remove spaces
    value = value.replace(' ', '')

    # Check length
    if len(value) not in [10, 12]:
        raise ValidationError('ИНН должен содержать 10 или 12 цифр')

    # Check if all characters are digits
    if not value.isdigit():
        raise ValidationError('ИНН должен содержать только цифры')


def validate_positive_number(value):
    """Validate that number is positive"""
    if value < 0:
        raise ValidationError('Значение должно быть положительным')


def validate_barcode(value):
    """Validate barcode format"""
    if not value:
        return

    # Basic validation - only digits and letters
    if not re.match(r'^[A-Za-z0-9]+$', value):
        raise ValidationError('Штрих-код может содержать только буквы и цифры')


def validate_email_list(value):
    """Validate comma-separated list of emails"""
    if not value:
        return

    emails = [email.strip() for email in value.split(',')]
    email_regex = r'^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$'

    for email in emails:
        if not re.match(email_regex, email):
            raise ValidationError(f'Некорректный email: {email}')

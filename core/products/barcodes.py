"""Внутренние штрихкоды магазина: для товаров, у которых своего штрихкода нет (одежда и т. п.)."""
from .models import Product, ProductPackage

#: Префикс внутренних кодов. Выгрузка UMAG нумерует свои штрихкоды так же (2110000001360),
#: поэтому новые коды продолжают ту же последовательность и не пересекаются с загруженными.
#: «22…» занят весовыми этикетками (Product.parse_weight_barcode), его не используем.
INTERNAL_PREFIX = '211'
_SEQUENCE_DIGITS = 9  # 13 знаков = 3 префикс + 9 номер + 1 контрольная цифра


def ean13_check_digit(first_twelve):
    """Контрольная цифра EAN-13 для первых 12 цифр."""
    if len(first_twelve) != 12 or not first_twelve.isdigit():
        raise ValueError('Для EAN-13 нужны ровно 12 цифр.')
    total = sum(int(d) * (3 if i % 2 else 1) for i, d in enumerate(first_twelve))
    return str((10 - total % 10) % 10)


def is_valid_ean13(code):
    code = str(code or '')
    return len(code) == 13 and code.isdigit() and code[-1] == ean13_check_digit(code[:-1])


def next_internal_barcode(company):
    """Следующий свободный внутренний штрихкод компании.

    Берём номер после наибольшего уже выданного и проверяем кандидата на занятость —
    среди товаров и упаковок компании. Пока товар с этим кодом не сохранён, повторный
    вызов вернёт тот же код: лишние номера не сгорают от повторных нажатий «Сгенерировать».
    """
    codes = set(
        Product.objects.filter(company=company, barcode__startswith=INTERNAL_PREFIX)
        .values_list('barcode', flat=True)
    )
    codes |= set(
        ProductPackage.objects.filter(product__company=company, barcode__startswith=INTERNAL_PREFIX)
        .values_list('barcode', flat=True)
    )

    last = 0
    for code in codes:
        if len(code) == 13 and code.isdigit():
            last = max(last, int(code[len(INTERNAL_PREFIX):-1]))

    number = last
    while True:
        number += 1
        if number >= 10 ** _SEQUENCE_DIGITS:
            raise OverflowError('Закончились внутренние штрихкоды компании.')
        body = f'{INTERNAL_PREFIX}{number:0{_SEQUENCE_DIGITS}d}'
        candidate = body + ean13_check_digit(body)
        if candidate not in codes:
            return candidate

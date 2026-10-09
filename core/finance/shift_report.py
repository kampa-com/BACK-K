"""Вспомогательный модуль для X/Z-отчётов кассовой смены."""
from decimal import Decimal
from django.db.models import Sum, Count, Q


def build_shift_report(shift):
    """
    Сформировать данные X-отчёта или Z-отчёта для кассовой смены.

    X-отчёт — промежуточный: смена не закрывается.
    Z-отчёт — итоговый: данные берутся после закрытия смены.
    """
    from finance.models import Payment

    # Все платежи (продажи) в рамках этой смены
    payments = shift.payments.filter(direction='in').select_related('sale')

    # Выручка по способам оплаты
    by_method = {}
    for method_code, method_name in Payment.METHOD_CHOICES:
        agg = payments.filter(method=method_code).aggregate(
            total=Sum('amount'),
            count=Count('id'),
        )
        total = agg['total'] or Decimal('0.00')
        count = agg['count'] or 0
        if total > 0 or count > 0:
            by_method[method_code] = {
                'method': method_code,
                'method_display': method_name,
                'total': str(total),
                'count': count,
            }

    # Итоговая выручка
    total_revenue = payments.aggregate(total=Sum('amount'))['total'] or Decimal('0.00')
    total_receipts = payments.values('sale_id').distinct().count()

    # Скидки по чекам смены (каждый чек считаем один раз, даже если оплачен частями)
    from sales.models import Sale
    sale_ids = payments.exclude(sale_id=None).values_list('sale_id', flat=True).distinct()
    discounted = Sale.objects.filter(id__in=sale_ids, discount_amount__gt=0)
    discount_total = discounted.aggregate(total=Sum('discount_amount'))['total'] or Decimal('0.00')
    discount_receipts = discounted.count()

    # Только наличные (для сверки ящика)
    cash_revenue = payments.filter(method='cash').aggregate(total=Sum('amount'))['total'] or Decimal('0.00')

    # Операции внесения / выемки в этой смене
    operations = shift.cash_operations.all().values(
        'id', 'operation_type', 'amount', 'note', 'created_at'
    )
    deposits_total = (
        shift.cash_operations.filter(operation_type='deposit')
        .aggregate(total=Sum('amount'))['total'] or Decimal('0.00')
    )
    withdrawals_total = (
        shift.cash_operations.filter(operation_type='withdrawal')
        .aggregate(total=Sum('amount'))['total'] or Decimal('0.00')
    )

    # Ожидаемая наличность в ящике
    expected_in_drawer = (
        shift.opening_amount + cash_revenue + deposits_total - withdrawals_total
    )

    return {
        'shift_id': shift.id,
        'cashier': {
            'id': shift.cashier.id,
            'full_name': shift.cashier.get_full_name(),
            'email': shift.cashier.email,
        },
        'cashbox': {
            'id': shift.cashbox.id,
            'name': shift.cashbox.name,
        },
        'status': shift.status,
        'opened_at': shift.opened_at.isoformat() if shift.opened_at else None,
        'closed_at': shift.closed_at.isoformat() if shift.closed_at else None,
        'opening_amount': str(shift.opening_amount),
        # Выручка
        'total_revenue': str(total_revenue),
        'total_receipts': total_receipts,
        'average_receipt': str(
            (total_revenue / total_receipts).quantize(Decimal('0.01'))
            if total_receipts else Decimal('0.00')
        ),
        'revenue_by_method': list(by_method.values()),
        'discount_total': str(discount_total),
        'discount_receipts': discount_receipts,
        # Наличность в ящике
        'cash_revenue': str(cash_revenue),
        'deposits_total': str(deposits_total),
        'withdrawals_total': str(withdrawals_total),
        'expected_in_drawer': str(expected_in_drawer),
        # Закрытие (заполняется только для Z-отчёта)
        'closing_amount_expected': str(shift.closing_amount_expected),
        'closing_amount_actual': str(shift.closing_amount_actual) if shift.closing_amount_actual is not None else None,
        'discrepancy': str(shift.discrepancy) if shift.discrepancy is not None else None,
        'discrepancy_type': (
            'surplus' if (shift.discrepancy or 0) > 0
            else 'shortage' if (shift.discrepancy or 0) < 0
            else 'exact'
        ) if shift.discrepancy is not None else None,
        'closing_note': shift.closing_note,
        # Операции
        'operations': list(operations),
    }

import re
from decimal import Decimal

from django.db.models import Q

from warehouses.models import Stock
from warehouses.models import StockMovement


_ADJUSTMENT_PATTERNS = [
    re.compile(
        r'Было:\s*qty=(?P<old_qty>-?\d+(?:\.\d+)?),\s*reserved=(?P<old_reserved>-?\d+(?:\.\d+)?)\.\s*'
        r'Стало:\s*qty=(?P<new_qty>-?\d+(?:\.\d+)?),\s*reserved=(?P<new_reserved>-?\d+(?:\.\d+)?)\.?',
        re.IGNORECASE,
    ),
    re.compile(
        r'quantity\s+(?P<old_qty>-?\d+(?:\.\d+)?)\s*->\s*(?P<new_qty>-?\d+(?:\.\d+)?),\s*'
        r'reserved\s+(?P<old_reserved>-?\d+(?:\.\d+)?)\s*->\s*(?P<new_reserved>-?\d+(?:\.\d+)?)',
        re.IGNORECASE,
    ),
]


def parse_adjustment_note(note):
    note = note or ''
    for pattern in _ADJUSTMENT_PATTERNS:
        match = pattern.search(note)
        if match:
            values = {
                key: Decimal(match.group(key))
                for key in ('old_qty', 'old_reserved', 'new_qty', 'new_reserved')
            }
            return values
    return None


def get_stock_snapshot(stock, as_of_date):
    quantity = Decimal(stock.quantity)
    reserved = Decimal(stock.reserved)

    future_movements = StockMovement.objects.filter(
        product_id=stock.product_id,
        warehouse_id=stock.warehouse_id,
        created_at__date__gt=as_of_date,
    ).order_by('-created_at', '-id')

    for movement in future_movements:
        movement_quantity = Decimal(movement.quantity)
        if movement.movement_type == 'in':
            quantity -= movement_quantity
            continue
        if movement.movement_type == 'out':
            quantity += movement_quantity
            continue
        if movement.movement_type == 'adjustment':
            parsed = parse_adjustment_note(movement.note)
            if parsed:
                quantity = parsed['old_qty']
                reserved = parsed['old_reserved']

    return {
        'quantity': quantity,
        'reserved': reserved,
        'available': quantity - reserved,
    }


def apply_stock_snapshot(stocks, as_of_date):
    if not as_of_date:
        return stocks

    for stock in stocks:
        snapshot = get_stock_snapshot(stock, as_of_date)
        stock.quantity = snapshot['quantity']
        stock.reserved = snapshot['reserved']
        stock.as_of_date = as_of_date

    return stocks


def _undo_movement_quantity(movement, quantity_after):
    movement_quantity = Decimal(movement.quantity)
    if movement.movement_type == 'in':
        return quantity_after - movement_quantity
    if movement.movement_type == 'out':
        return quantity_after + movement_quantity
    if movement.movement_type == 'adjustment':
        parsed = parse_adjustment_note(movement.note)
        if parsed:
            return parsed['old_qty']
    return quantity_after


def apply_stock_movement_balances(movements):
    movement_list = list(movements)
    if not movement_list:
        return movements

    pairs = {(movement.product_id, movement.warehouse_id) for movement in movement_list}
    pair_query = Q()
    for product_id, warehouse_id in pairs:
        pair_query |= Q(product_id=product_id, warehouse_id=warehouse_id)

    current_by_pair = {
        (stock.product_id, stock.warehouse_id): Decimal(stock.quantity)
        for stock in Stock.objects.filter(pair_query).only('product_id', 'warehouse_id', 'quantity')
    }
    for pair in pairs:
        current_by_pair.setdefault(pair, Decimal('0.00'))

    target_ids = {movement.id for movement in movement_list}
    history = (
        StockMovement.objects
        .filter(pair_query)
        .only('id', 'product_id', 'warehouse_id', 'movement_type', 'quantity', 'note', 'created_at')
        .order_by('-created_at', '-id')
    )

    decorated = {}
    for movement in history:
        pair = (movement.product_id, movement.warehouse_id)
        quantity_after = current_by_pair[pair]
        quantity_before = _undo_movement_quantity(movement, quantity_after)

        if movement.id in target_ids:
            decorated[movement.id] = {
                'quantity_before': quantity_before,
                'quantity_after': quantity_after,
            }
            if len(decorated) == len(target_ids):
                break

        current_by_pair[pair] = quantity_before

    for movement in movement_list:
        values = decorated.get(
            movement.id,
            {
                'quantity_before': current_by_pair.get((movement.product_id, movement.warehouse_id), Decimal('0.00')),
                'quantity_after': current_by_pair.get((movement.product_id, movement.warehouse_id), Decimal('0.00')),
            },
        )
        movement.quantity_before = values['quantity_before']
        movement.quantity_after = values['quantity_after']

    return movements

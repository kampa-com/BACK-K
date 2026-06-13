from decimal import Decimal

from products.models import Product
from warehouses.models import Stock


class InsufficientStockError(Exception):
    def __init__(self, items):
        self.items = items
        super().__init__('Недостаточно товара на складе.')

    def as_response_data(self):
        return {
            'code': 'insufficient_stock',
            'detail': 'Недостаточно товара на складе.',
            'items': self.items,
        }


def validate_stock_availability(warehouse, items):
    if not warehouse or not items:
        return

    requested_by_product = {}
    products = {}
    for item in items:
        product = item['product']
        requested_by_product[product.id] = (
            requested_by_product.get(product.id, Decimal('0.00'))
            + item['quantity']
        )
        products[product.id] = product

    stock_by_product = {
        stock.product_id: stock
        for stock in Stock.objects.filter(
            warehouse=warehouse,
            product_id__in=requested_by_product,
        )
    }

    errors = []
    for product_id, required in requested_by_product.items():
        stock = stock_by_product.get(product_id)
        available = stock.available if stock else Decimal('0.00')
        if required <= available:
            continue

        product = products.get(product_id) or Product.objects.get(pk=product_id)
        errors.append({
            'product_id': product_id,
            'product_name': product.name,
            'unit': product.unit,
            'available': f'{available:.2f}',
            'required': f'{required:.2f}',
            'missing': f'{required - available:.2f}',
        })

    if errors:
        raise InsufficientStockError(errors)

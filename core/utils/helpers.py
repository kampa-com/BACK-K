"""
Helper functions for the project
"""
from decimal import Decimal
from datetime import datetime, timedelta
from django.db.models import Sum, F, Q


def calculate_margin(purchase_price, selling_price):
    """
    Calculate margin percentage

    Args:
        purchase_price: Purchase price
        selling_price: Selling price

    Returns:
        Margin percentage
    """
    if not purchase_price or purchase_price == 0:
        return 0

    margin = ((selling_price - purchase_price) / purchase_price) * 100
    return round(margin, 2)


def calculate_markup(purchase_price, selling_price):
    """
    Calculate markup percentage

    Args:
        purchase_price: Purchase price
        selling_price: Selling price

    Returns:
        Markup percentage
    """
    if not selling_price or selling_price == 0:
        return 0

    markup = ((selling_price - purchase_price) / selling_price) * 100
    return round(markup, 2)


def generate_document_number(model, company, prefix='DOC'):
    """
    Generate unique document number

    Args:
        model: Model class
        company: Company instance
        prefix: Document prefix (e.g., 'S' for Sale, 'P' for Purchase)

    Returns:
        Unique document number
    """
    last_doc = model.objects.filter(
        company=company
    ).order_by('-id').first()

    if last_doc and last_doc.number.startswith(f'{prefix}-'):
        try:
            last_number = int(last_doc.number.split('-')[1])
            new_number = last_number + 1
        except (ValueError, IndexError):
            new_number = 1
    else:
        new_number = 1

    return f'{prefix}-{new_number:06d}'


def get_date_range(period='today'):
    """
    Get date range for reports

    Args:
        period: Period name ('today', 'week', 'month', 'year', 'all')

    Returns:
        Tuple of (start_date, end_date)
    """
    today = datetime.now().date()

    if period == 'today':
        return today, today
    elif period == 'week':
        start_date = today - timedelta(days=today.weekday())
        return start_date, today
    elif period == 'month':
        start_date = today.replace(day=1)
        return start_date, today
    elif period == 'year':
        start_date = today.replace(month=1, day=1)
        return start_date, today
    elif period == 'all':
        return None, None
    else:
        return today, today


def format_currency(amount, currency='₽'):
    """
    Format amount as currency

    Args:
        amount: Amount to format
        currency: Currency symbol

    Returns:
        Formatted string
    """
    if amount is None:
        amount = 0

    return f'{amount:,.2f} {currency}'


def calculate_vat(amount, vat_rate=20):
    """
    Calculate VAT amount

    Args:
        amount: Base amount
        vat_rate: VAT rate in percentage

    Returns:
        VAT amount
    """
    if not amount:
        return Decimal('0.00')

    vat = (amount * Decimal(vat_rate)) / Decimal('100')
    return vat.quantize(Decimal('0.01'))


def get_available_stock(product, warehouse):
    """
    Get available stock for product in warehouse

    Args:
        product: Product instance
        warehouse: Warehouse instance

    Returns:
        Available quantity (total - reserved)
    """
    from warehouses.models import Stock

    try:
        stock = Stock.objects.get(product=product, warehouse=warehouse)
        return stock.available
    except Stock.DoesNotExist:
        return Decimal('0.00')


def update_stock(product, warehouse, quantity, movement_type='in'):
    """
    Update stock quantity

    Args:
        product: Product instance
        warehouse: Warehouse instance
        quantity: Quantity to add/subtract
        movement_type: 'in' or 'out'

    Returns:
        Updated Stock instance
    """
    from warehouses.models import Stock

    stock, created = Stock.objects.get_or_create(
        product=product,
        warehouse=warehouse,
        defaults={'quantity': Decimal('0.00')}
    )

    if movement_type == 'in':
        stock.quantity += quantity
    else:
        stock.quantity -= quantity

    stock.save()
    return stock


def check_low_stock(company):
    """
    Check products with low stock

    Args:
        company: Company instance

    Returns:
        QuerySet of products with low stock
    """
    from products.models import Product
    from warehouses.models import Stock
    from django.db.models import Sum

    # Get all products with their total stock
    products_with_low_stock = []

    for product in Product.objects.filter(company=company, is_active=True):
        total_stock = Stock.objects.filter(
            product=product
        ).aggregate(
            total=Sum('quantity')
        )['total'] or Decimal('0.00')

        if total_stock < product.min_stock:
            products_with_low_stock.append(product)

    return products_with_low_stock


def calculate_product_profit(product, quantity_sold, selling_price=None):
    """
    Calculate profit for product

    Args:
        product: Product instance
        quantity_sold: Quantity sold
        selling_price: Selling price (optional, uses product.selling_price if not provided)

    Returns:
        Profit amount
    """
    if selling_price is None:
        selling_price = product.selling_price

    revenue = selling_price * quantity_sold
    cost = product.purchase_price * quantity_sold
    profit = revenue - cost

    return profit

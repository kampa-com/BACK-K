import logging
from decimal import Decimal
from django.utils import timezone
from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer

logger = logging.getLogger(__name__)


DEFAULT_RECEIPT_WIDTH = 32  # символов в строке: лента 58 мм; для 80 мм обычно 42–48


def parse_receipt_width(value, default=DEFAULT_RECEIPT_WIDTH):
    """Ширина чека в символах из запроса: целое 24–64, иначе ``default``."""
    try:
        width = int(str(value).strip())
    except (TypeError, ValueError):
        return default
    return width if 24 <= width <= 64 else default


def format_receipt_text(sale, line_width=32) -> str:
    """
    Format sale document as monospace plain-text receipt suitable for thermal printers (58mm / 80mm).
    """
    lines = []

    def center(text: str) -> str:
        return text.center(line_width)[:line_width]

    def line_divider(char='-') -> str:
        return char * line_width

    def format_row(left: str, right: str) -> str:
        space = line_width - len(left) - len(right)
        if space < 1:
            # If left text is too long, truncate it
            max_left = line_width - len(right) - 1
            left = left[:max_left]
            space = 1
        return left + (' ' * space) + right

    # 1. Header
    company_name = sale.company.name if sale.company else "КАССОВЫЙ ЧЕК"
    lines.append(center(company_name.upper()))
    
    if hasattr(sale.company, 'inn') and sale.company.inn:
        lines.append(center(f"ИНН: {sale.company.inn}"))
        
    lines.append(line_divider('='))
    
    # 2. Meta Info
    lines.append(format_row("Чек №:", str(sale.number)))
    # Время чека — местное: strftime у «сырого» aware-времени печатал бы UTC, на 6 часов
    # раньше, чем на часах у кассира.
    created = sale.created_at or timezone.now()
    if timezone.is_aware(created):
        created = timezone.localtime(created)
    sale_datetime = created.strftime("%d.%m.%Y %H:%M")
    lines.append(format_row("Дата/Время:", sale_datetime))

    cashier_user = sale.cashier or sale.created_by
    if cashier_user:
        cashier_name = cashier_user.get_full_name() or cashier_user.username or cashier_user.email
        lines.append(format_row("Кассир:", cashier_name))

    lines.append(line_divider('-'))

    # 3. Items
    items = sale.items.select_related('product').all()
    for idx, item in enumerate(items, 1):
        product_name = item.product.name if item.product else "Товар"
        # Item title
        lines.append(f"{idx}. {product_name}")
        
        qty_str = f"{item.quantity:.2f}".rstrip('0').rstrip('.')
        price_str = f"{item.price:,.2f} сом"
        item_total = getattr(item, 'total_amount', item.total)
        total_item_str = f"{item_total:,.2f} сом"
        
        detail_line = f"   {qty_str} х {price_str}"
        lines.append(format_row(detail_line, total_item_str))

    lines.append(line_divider('-'))

    # 4. Totals
    discount = getattr(sale, 'discount_amount', None) or 0
    if discount:
        lines.append(format_row("Сумма:", f"{sale.subtotal:,.2f} сом"))
        lines.append(format_row("Скидка:", f"-{discount:,.2f} сом"))
    total_str = f"{sale.total_amount:,.2f} сом"
    lines.append(format_row("ИТОГО к оплате:", total_str))

    payment_type_map = {'cash': 'Наличные', 'credit': 'В долг / Кредит'}
    pay_type_name = payment_type_map.get(sale.payment_type, sale.payment_type)
    lines.append(format_row("Оплата:", pay_type_name))

    if sale.paid_amount:
        lines.append(format_row("Внесено:", f"{sale.paid_amount:,.2f} сом"))

    lines.append(line_divider('='))
    lines.append(center("СПАСИБО ЗА ПОКУПКУ!"))
    lines.append(center("Сохраняйте чек"))
    lines.append("\n\n")  # Feed spacing for thermal paper cut

    return "\n".join(lines)


def prepare_sale_data_json(sale) -> dict:
    """
    Prepare structured JSON representation of sale for Desktop Agent.
    """
    cashier_user = sale.cashier or sale.created_by
    items_data = []
    for item in sale.items.select_related('product').all():
        item_total = getattr(item, 'total_amount', item.total)
        items_data.append({
            "id": item.id,
            "product_name": item.product.name if item.product else "",
            "sku": item.product.sku if item.product else "",
            "barcode": item.product.barcode if item.product else "",
            "quantity": float(item.quantity),
            "price": float(item.price),
            "total_amount": float(item_total),
        })

    sale_date_str = sale.date if isinstance(sale.date, str) else (sale.date.strftime("%Y-%m-%d") if sale.date else "")
    return {
        "sale_id": sale.id,
        "number": sale.number,
        "date": sale_date_str,
        "created_at": sale.created_at.strftime("%Y-%m-%d %H:%M:%S") if sale.created_at else "",
        "company": {
            "id": sale.company.id if sale.company else None,
            "name": sale.company.name if sale.company else "",
        },
        "cashier": {
            "id": cashier_user.id if cashier_user else None,
            "name": (cashier_user.get_full_name() or cashier_user.email) if cashier_user else "",
        },
        "customer": sale.customer.name if sale.customer else sale.retail_customer_name,
        "subtotal": float(sale.subtotal),
        "discount_amount": float(sale.discount_amount or 0),
        "total_amount": float(sale.total_amount),
        "paid_amount": float(sale.paid_amount),
        "payment_type": sale.payment_type,
        "items": items_data,
    }


def send_sale_receipt_to_printer(sale):
    """
    Send formatted receipt to WebSocket group for the cashier who made the sale.
    """
    try:
        channel_layer = get_channel_layer()
        if not channel_layer:
            logger.warning("No channel layer configured; skipping printer broadcast.")
            return

        receipt_text = format_receipt_text(sale)
        sale_data = prepare_sale_data_json(sale)

        payload = {
            "type": "print_receipt",
            "receipt_text": receipt_text,
            "sale_data": sale_data,
            "created_at": timezone.now().strftime("%Y-%m-%d %H:%M:%S"),
        }

        target_user = sale.cashier or sale.created_by
        if not target_user:
            logger.warning(f"Sale {sale.number} has no cashier/created_by user associated.")
            return

        user_group = f"user_{target_user.id}"
        async_to_sync(channel_layer.group_send)(user_group, payload)
        logger.info(f"Broadcasted receipt for sale {sale.number} to channel group {user_group}.")

    except Exception as exc:
        logger.exception(f"Failed to send print receipt WebSocket event for sale {sale.number}: {exc}")


def _bg_send_sale_receipt(sale_id):
    import time
    from django.db import close_old_connections, OperationalError
    from sales.models import Sale

    close_old_connections()
    sale = None
    for attempt in range(5):
        try:
            sale = Sale.objects.select_related(
                'company', 'customer', 'cashier', 'created_by'
            ).prefetch_related('items__product').get(id=sale_id)
            break
        except OperationalError as exc:
            if "locked" in str(exc) and attempt < 4:
                time.sleep(0.1 * (attempt + 1))
                close_old_connections()
            else:
                logger.exception(f"Failed to fetch sale {sale_id} for printing due to DB lock: {exc}")
                close_old_connections()
                return
        except Exception as exc:
            logger.exception(f"Failed to fetch sale {sale_id} for printing: {exc}")
            close_old_connections()
            return

    if sale:
        try:
            send_sale_receipt_to_printer(sale)
        finally:
            close_old_connections()


def send_sale_receipt_to_printer_async(sale_or_id):
    """
    Asynchronously trigger print receipt sending in a background thread,
    preventing any blocking on the main HTTP API request-response loop.
    """
    import threading
    sale_id = sale_or_id.id if hasattr(sale_or_id, 'id') else sale_or_id
    thread = threading.Thread(target=_bg_send_sale_receipt, args=(sale_id,), daemon=True)
    thread.start()

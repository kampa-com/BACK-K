from decimal import Decimal
from io import BytesIO
from zipfile import ZIP_DEFLATED, ZipFile

from django.http import HttpResponse
from django.db.models import DecimalField, ExpressionWrapper, F, Sum
from django.db.models import Q
from django.utils import timezone
from django.utils.dateparse import parse_date
from rest_framework.exceptions import NotFound, ValidationError as DRFValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.permissions import IsNotCashier
from counterparties.models import Customer, DebtEntry, Supplier
from finance.models import Cashbox, EmployeeSalary, Payment
from products.models import Product
from purchases.models import Purchase, PurchaseItem
from sales.models import Sale, SaleExpense, SaleItem, SaleReturn
from utils.api import StandardResultsSetPagination, apply_search, int_param
from utils.helpers import get_date_range
from utils.tenancy import scope_queryset_to_company
from warehouses.models import Stock, Warehouse
from warehouses.history import apply_stock_snapshot


MONEY_FIELD = DecimalField(max_digits=14, decimal_places=2)


def parse_report_dates(request):
    """Границы периода отчёта.

    Строки из query params раньше уходили в ``date__range`` как есть: мусор
    вместо даты давал необработанный ValidationError и 500 на любом отчёте,
    а перевёрнутый период молча возвращал нули, которые бухгалтер принимал
    за реальные.
    """
    start_date = request.query_params.get('start_date')
    end_date = request.query_params.get('end_date')
    period = request.query_params.get('period')

    if start_date and end_date:
        start = _parse_report_date(start_date, 'start_date')
        end = _parse_report_date(end_date, 'end_date')
        if start > end:
            raise DRFValidationError({
                'end_date': 'Конец периода не может быть раньше начала.'
            })
        return start, end

    if period:
        return get_date_range(period)

    return get_date_range('month')


def _parse_report_date(value, field):
    try:
        # parse_date отдаёт None на «не дату» и бросает ValueError на дату вне
        # диапазона (2026-13-45) — снаружи это одинаково некорректный ввод.
        parsed = parse_date(str(value).strip())
    except ValueError:
        parsed = None
    if parsed is None:
        raise DRFValidationError({
            field: 'Неверный формат даты, ожидается ГГГГ-ММ-ДД.'
        })
    return parsed


def serialize_decimal(value):
    if value is None:
        value = Decimal('0.00')
    return f'{Decimal(value):.2f}'


def aggregate_money(queryset, field_name):
    return queryset.aggregate(total=Sum(field_name))['total'] or Decimal('0.00')


def current_month_range():
    today = timezone.localdate()
    return today.replace(day=1), today


PURCHASE_READY_STATUSES = ('confirmed', 'assigned', 'in_transit', 'arrived')


def is_excel_export(request):
    return (request.query_params.get('export') or '').strip().lower() in {'excel', 'xlsx'}


def paginated_block(request, items, page_param='page', page_size_param='page_size', fallback_to_page=False):
    class PaginationRequest:
        def __init__(self, original_request):
            self._original_request = original_request
            params = original_request.query_params.copy()
            if page_param != 'page':
                custom_page = original_request.query_params.get(page_param)
                if custom_page is not None:
                    params['page'] = custom_page
                elif not fallback_to_page:
                    params.pop('page', None)
            if page_size_param != 'page_size':
                custom_page_size = original_request.query_params.get(page_size_param)
                if custom_page_size is not None:
                    params['page_size'] = custom_page_size
                elif not fallback_to_page:
                    params.pop('page_size', None)
            self.query_params = params

        def __getattr__(self, item):
            return getattr(self._original_request, item)

    pagination_request = PaginationRequest(request)
    paginator = StandardResultsSetPagination()
    try:
        page = paginator.paginate_queryset(items, pagination_request)
    except NotFound:
        if fallback_to_page:
            raise
        paginator.page = None
        return {
            'count': len(items),
            'next': None,
            'previous': None,
            'results': [],
        }
    if page is None:
        return {
            'count': len(items),
            'next': None,
            'previous': None,
            'results': items,
        }
    response = paginator.get_paginated_response(page)
    return response.data


def build_excel_response(filename, sheets):
    def xml_escape(value):
        return (
            str(value)
            .replace('&', '&amp;')
            .replace('<', '&lt;')
            .replace('>', '&gt;')
            .replace('"', '&quot;')
            .replace("'", '&apos;')
        )

    def col_name(index):
        result = ''
        while index > 0:
            index, remainder = divmod(index - 1, 26)
            result = chr(65 + remainder) + result
        return result

    def worksheet_xml(rows):
        if not rows:
            rows = [{'No data': ''}]

        headers = list(rows[0].keys())
        lines = [
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">',
            '<sheetData>',
        ]

        all_rows = [headers] + [[row.get(header, '') for header in headers] for row in rows]
        for row_index, row in enumerate(all_rows, start=1):
            lines.append(f'<row r="{row_index}">')
            for col_index, value in enumerate(row, start=1):
                cell_ref = f'{col_name(col_index)}{row_index}'
                lines.append(
                    f'<c r="{cell_ref}" t="inlineStr"><is><t>{xml_escape(value)}</t></is></c>'
                )
            lines.append('</row>')

        lines.extend(['</sheetData>', '</worksheet>'])
        return ''.join(lines)

    normalized_sheets = []
    for index, (title, rows) in enumerate(sheets, start=1):
        normalized_sheets.append((index, (title[:31] or f'Sheet{index}'), list(rows or [])))

    workbook_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<sheets>'
        + ''.join(
            f'<sheet name="{xml_escape(title)}" sheetId="{index}" r:id="rId{index}"/>'
            for index, title, _ in normalized_sheets
        )
        + '</sheets></workbook>'
    )

    workbook_rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        + ''.join(
            f'<Relationship Id="rId{index}" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
            f'Target="worksheets/sheet{index}.xml"/>'
            for index, _, _ in normalized_sheets
        )
        + '</Relationships>'
    )

    root_rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="xl/workbook.xml"/>'
        '</Relationships>'
    )

    content_types_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        + ''.join(
            f'<Override PartName="/xl/worksheets/sheet{index}.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            for index, _, _ in normalized_sheets
        )
        + '</Types>'
    )

    buffer = BytesIO()
    with ZipFile(buffer, 'w', ZIP_DEFLATED) as archive:
        archive.writestr('[Content_Types].xml', content_types_xml)
        archive.writestr('_rels/.rels', root_rels_xml)
        archive.writestr('xl/workbook.xml', workbook_xml)
        archive.writestr('xl/_rels/workbook.xml.rels', workbook_rels_xml)
        for index, _, rows in normalized_sheets:
            archive.writestr(f'xl/worksheets/sheet{index}.xml', worksheet_xml(rows))

    output = HttpResponse(
        buffer.getvalue(),
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    )
    output['Content-Disposition'] = f'attachment; filename="{filename}"'
    return output


def filter_sales_queryset(request, queryset):
    customer_id = request.query_params.get('customer')
    warehouse_id = int_param(request, 'warehouse')
    sale_type = request.query_params.get('sale_type')
    status_value = request.query_params.get('status')
    delivery_status = request.query_params.get('delivery_status')
    assigned_agent = request.query_params.get('assigned_agent')

    if customer_id:
        queryset = queryset.filter(customer_id=customer_id)
    if warehouse_id:
        queryset = queryset.filter(warehouse_id=warehouse_id)
    if sale_type:
        queryset = queryset.filter(sale_type=sale_type)
    if status_value:
        queryset = queryset.filter(status=status_value)
    if delivery_status:
        queryset = queryset.filter(delivery_status=delivery_status)
    if assigned_agent:
        queryset = queryset.filter(assigned_agent_id=assigned_agent)
    return apply_search(queryset, request, ['number', 'customer__name', 'note'])


def filter_purchases_queryset(request, queryset):
    supplier_id = request.query_params.get('supplier')
    warehouse_id = int_param(request, 'warehouse')
    status_value = request.query_params.get('status')

    if supplier_id:
        queryset = queryset.filter(supplier_id=supplier_id)
    if warehouse_id:
        queryset = queryset.filter(warehouse_id=warehouse_id)
    if status_value:
        queryset = queryset.filter(status=status_value)
    return apply_search(queryset, request, ['number', 'supplier__name', 'note', 'warehouse_note'])


def filter_stocks_queryset(request, queryset):
    warehouse_id = int_param(request, 'warehouse')
    product_id = request.query_params.get('product')

    if warehouse_id:
        queryset = queryset.filter(warehouse_id=warehouse_id)
    if product_id:
        queryset = queryset.filter(product_id=product_id)
    queryset = apply_search(queryset, request, ['product__name', 'product__sku', 'warehouse__name'])
    return queryset


def filter_profit_rows(request, rows):
    product_id = request.query_params.get('product')
    search = (request.query_params.get('search') or '').strip().lower()

    if product_id:
        rows = rows.filter(product_id=product_id)
    if search:
        rows = rows.filter(product__name__icontains=search)
    return rows


def filter_debt_entries_queryset(request, queryset):
    source_type = request.query_params.get('source_type')
    direction = request.query_params.get('direction')
    customer_id = request.query_params.get('customer')
    supplier_id = request.query_params.get('supplier')

    if source_type:
        queryset = queryset.filter(source_type=source_type)
    if direction:
        queryset = queryset.filter(direction=direction)
    if customer_id:
        queryset = queryset.filter(customer_id=customer_id)
    if supplier_id:
        queryset = queryset.filter(supplier_id=supplier_id)
    return apply_search(queryset, request, ['note', 'customer__name', 'supplier__name'])


def for_company(queryset, user, company_field='company'):
    """Отчёт считает только по компании пользователя.

    Отчёты собирают выборки сами и мимо CompanyScopedMixin не проходят, поэтому
    каждый запрос к данным арендатора оборачиваем здесь — иначе в выручку одной
    компании попали бы продажи всех остальных.
    """
    return scope_queryset_to_company(queryset, user, company_field)


def low_stock_count(user):
    count = 0
    for product in for_company(Product.objects.filter(is_active=True), user):
        total_stock = product.stocks.aggregate(total=Sum('quantity'))['total'] or Decimal('0.00')
        if total_stock < product.min_stock:
            count += 1
    return count


class DashboardView(APIView):
    """Role-aware dashboard endpoint for frontend widgets."""
    permission_classes = [IsAuthenticated, IsNotCashier]

    def get(self, request):
        role = request.user.role
        if role in {'super_admin', 'company_admin', 'manager'}:
            return Response(self.get_admin_dashboard(request.user))
        if role == 'warehouse_worker':
            return Response(self.get_warehouse_dashboard(request.user))
        if role == 'agent':
            return Response(self.get_agent_dashboard(request.user))
        if role == 'driver':
            return Response(self.get_driver_dashboard(request.user))
        return Response(self.get_employee_dashboard(request.user))

    def get_admin_dashboard(self, user):
        today = timezone.localdate()
        month_start, month_end = current_month_range()

        sales = for_company(Sale.objects.all(), user)
        purchases = for_company(Purchase.objects.all(), user)

        sales_payment_review = sales.filter(status='payment_pending').count()
        sales_warehouse_queue = sales.filter(status='confirmed').count()
        purchase_assign_driver = purchases.filter(status='confirmed').count()
        purchase_ready_for_receiving = purchases.filter(status__in=PURCHASE_READY_STATUSES).count()

        return {
            'sales': {
                'today_total': serialize_decimal(aggregate_money(sales.filter(date=today), 'total_amount')),
                'month_total': serialize_decimal(aggregate_money(sales.filter(date__range=(month_start, month_end)), 'total_amount')),
                'pending_count': 0,
                'completed_count': sales.filter(status='completed').count(),
                'payment_pending_count': sales_payment_review,
                'payment_rejected_count': sales.filter(status='payment_rejected').count(),
            },
            'purchases': {
                'confirmed_count': purchases.filter(status='confirmed').count(),
                'assigned_count': purchases.filter(status='assigned').count(),
                'in_transit_count': purchases.filter(status='in_transit').count(),
                'arrived_count': purchase_ready_for_receiving,
                'received_count': purchases.filter(status='received').count(),
            },
            'finance': {
                'cashboxes_total_balance': serialize_decimal(aggregate_money(for_company(Cashbox.objects.all(), user), 'balance')),
                'payments_today': serialize_decimal(aggregate_money(for_company(Payment.objects.filter(date=today), user), 'amount')),
                'expenses_today': serialize_decimal(
                    aggregate_money(for_company(SaleExpense.objects.filter(date=today), user), 'amount')
                    + aggregate_money(
                        for_company(
                            Payment.objects.filter(
                                date=today,
                                direction='out',
                                sale__isnull=True,
                                purchase__isnull=True,
                            ),
                            user,
                        ),
                        'amount',
                    )
                ),
                'salaries_pending_total': serialize_decimal(aggregate_money(for_company(EmployeeSalary.objects.filter(status='pending'), user), 'amount')),
            },
            'warehouse': {
                'low_stock_count': low_stock_count(user),
                'products_count': for_company(Product.objects.all(), user).count(),
                'warehouses_count': for_company(Warehouse.objects.all(), user).count(),
            },
            'queues': {
                'sales_payment_review': sales_payment_review,
                'sales_warehouse_queue': sales_warehouse_queue,
                'purchase_assign_driver': purchase_assign_driver,
                'purchase_ready_for_receiving': purchase_ready_for_receiving,
            },
            'quick_links': [
                {
                    'title': 'Продажи на выгрузку',
                    'count': sales_warehouse_queue,
                    'url': '/api/v1/sales/warehouse_queue/',
                },
                {
                    'title': 'Оплаты на проверке',
                    'count': sales_payment_review,
                    'url': '/api/v1/sales/payment_review_queue/',
                },
                {
                    'title': 'Закупки на приемку',
                    'count': purchase_ready_for_receiving,
                    'url': '/api/v1/purchases/ready_for_receiving/',
                },
                {
                    'title': 'Закупки для назначения водителя',
                    'count': purchase_assign_driver,
                    'url': '/api/v1/purchases/?status=confirmed',
                },
            ],
        }

    def get_warehouse_dashboard(self, user):
        today = timezone.localdate()
        month_start, month_end = current_month_range()

        sales = for_company(Sale.objects.all(), user)
        purchases = for_company(Purchase.objects.all(), user)

        ready_for_receiving = purchases.filter(status__in=PURCHASE_READY_STATUSES).count()
        warehouse_queue = sales.filter(status='confirmed').count()
        pickup_payment_waiting = sales.filter(
            delivery_responsible_type='pickup',
            status='delivered',
        ).count()

        return {
            'purchases': {
                'ready_for_receiving': ready_for_receiving,
                'received_today': purchases.filter(status='received', received_at__date=today).count(),
                'received_month': purchases.filter(status='received', received_at__date__range=(month_start, month_end)).count(),
            },
            'sales': {
                'warehouse_queue': warehouse_queue,
                'unloaded_today': sales.filter(unloaded_at__date=today).count(),
                'pickup_payment_waiting': pickup_payment_waiting,
            },
            'quick_links': [
                {
                    'title': 'Закупки на приемку',
                    'count': ready_for_receiving,
                    'url': '/api/v1/purchases/ready_for_receiving/',
                },
                {
                    'title': 'Продажи на выгрузку',
                    'count': warehouse_queue,
                    'url': '/api/v1/sales/warehouse_queue/',
                },
                {
                    'title': 'Самовывоз ожидает оплату',
                    'count': pickup_payment_waiting,
                    'url': '/api/v1/sales/?delivery_responsible_type=pickup&status=delivered',
                },
            ],
        }

    def get_agent_dashboard(self, user):
        sales = for_company(
            Sale.objects.filter(delivery_responsible_type='agent', assigned_agent=user), user
        )
        returns = for_company(
            SaleReturn.objects.filter(
                sale__delivery_responsible_type='agent', sale__assigned_agent=user
            ),
            user,
        )
        customers = for_company(Customer.objects.filter(agents=user), user).distinct()
        debt_customers = customers.filter(balance__gt=0)

        return {
            'customers_count': customers.count(),
            'sales': {
                'shipped_count': sales.filter(status='shipped').count(),
                'delivered_count': sales.filter(status='delivered').count(),
                'payment_pending_count': sales.filter(status='payment_pending').count(),
                'completed_count': sales.filter(status='completed').count(),
                'not_delivered_count': sales.filter(delivery_status='not_delivered').count(),
            },
            'returns': {
                'draft_count': returns.filter(status='draft').count(),
                'confirmed_count': returns.filter(status='confirmed').count(),
                'total_amount': serialize_decimal(aggregate_money(returns, 'total_amount')),
            },
            'debts': {
                'customers_count': debt_customers.count(),
                'total_balance': serialize_decimal(sum((customer.balance for customer in debt_customers), Decimal('0.00'))),
            },
            'quick_links': [
                {
                    'title': 'Мои доставки',
                    'count': sales.filter(status='shipped').count(),
                    'url': '/api/v1/sales/my_deliveries/',
                },
                {
                    'title': 'Доставлено, ожидает оплаты',
                    'count': sales.filter(status='delivered').count(),
                    'url': '/api/v1/sales/my_deliveries/',
                },
                {
                    'title': 'Клиенты с долгом',
                    'count': debt_customers.count(),
                    'url': '/api/v1/users/my_debts/',
                },
                {
                    'title': 'Мои возвраты',
                    'count': returns.count(),
                    'url': '/api/v1/users/my_returns/',
                },
            ],
        }

    def get_driver_dashboard(self, user):
        purchase_deliveries = for_company(Purchase.objects.filter(assigned_driver=user), user)

        return {
            'purchase_deliveries': {
                'assigned_count': purchase_deliveries.filter(status='assigned').count(),
                'in_transit_count': purchase_deliveries.filter(status='in_transit').count(),
            },
            'quick_links': [
                {
                    'title': 'Доставки закупок',
                    'count': purchase_deliveries.filter(status__in=['assigned', 'in_transit']).count(),
                    'url': '/api/v1/purchases/my_deliveries/',
                },
            ],
        }

    def get_employee_dashboard(self, user):
        sales = for_company(Sale.objects.all(), user)
        purchases = for_company(Purchase.objects.all(), user)

        return {
            'sales_warehouse_queue': sales.filter(status='confirmed').count(),
            'sales_payment_review': sales.filter(status='payment_pending').count(),
            'purchase_ready_for_receiving': purchases.filter(status__in=PURCHASE_READY_STATUSES).count(),
            'purchase_assign_driver': purchases.filter(status='confirmed').count(),
            'today_sales_total': serialize_decimal(aggregate_money(sales.filter(date=timezone.localdate()), 'total_amount')),
            'month_sales_total': serialize_decimal(aggregate_money(sales.filter(date__range=current_month_range()), 'total_amount')),
            'cashboxes_total_balance': serialize_decimal(aggregate_money(for_company(Cashbox.objects.all(), user), 'balance')),
            'quick_links': [],
        }


class DashboardReportView(APIView):
    permission_classes = [IsAuthenticated, IsNotCashier]

    def get(self, request):
        start_date, end_date = parse_report_dates(request)

        user = request.user

        sales = filter_sales_queryset(
            request,
            for_company(Sale.objects.filter(date__range=(start_date, end_date)), user)
        )
        purchases = filter_purchases_queryset(
            request,
            for_company(Purchase.objects.filter(date__range=(start_date, end_date)), user)
        )
        payments = for_company(Payment.objects.filter(date__range=(start_date, end_date)), user)

        sale_revenue = aggregate_money(sales, 'total_amount')
        purchase_cost = aggregate_money(purchases, 'total_amount')
        payments_in = aggregate_money(payments.filter(direction='in'), 'amount')
        payments_out = aggregate_money(payments.filter(direction='out'), 'amount')

        gross_profit = (
            for_company(
                SaleItem.objects.filter(sale__date__range=(start_date, end_date)),
                user,
                'sale__company',
            )
            .aggregate(
                total=Sum(
                    ExpressionWrapper(
                        F('quantity') * (F('price') - F('product__purchase_price')),
                        output_field=MONEY_FIELD,
                    )
                )
            )['total']
            or Decimal('0.00')
        )

        # Скидки на чеки уменьшают выручку, а значит и прибыль (по позициям они не видны).
        gross_profit -= aggregate_money(sales, 'discount_amount')

        stock_value = (
            for_company(Stock.objects.all(), user, 'warehouse__company')
            .aggregate(
                total=Sum(
                    ExpressionWrapper(
                        F('quantity') * F('product__purchase_price'),
                        output_field=MONEY_FIELD,
                    )
                )
            )['total']
            or Decimal('0.00')
        )

        low_stock = []
        for product in for_company(Product.objects.filter(is_active=True), user):
            total_stock = product.stocks.aggregate(total=Sum('quantity'))['total'] or Decimal('0.00')
            if total_stock < product.min_stock:
                low_stock.append({
                    'id': product.id,
                    'name': product.name,
                    'sku': product.sku,
                    'stock': serialize_decimal(total_stock),
                    'min_stock': serialize_decimal(product.min_stock),
                })

        recent_sales = [
            {
                'id': sale.id,
                'number': sale.number,
                'date': str(sale.date),
                'customer_name': sale.customer.name if sale.customer_id else 'Розничный клиент',
                'sale_type': sale.sale_type,
                'total_amount': serialize_decimal(sale.total_amount),
                'paid_amount': serialize_decimal(sale.paid_amount),
                'balance': serialize_decimal(sale.balance),
                'status': sale.status,
            }
            for sale in sales.select_related('customer').order_by('-date', '-created_at')[:5]
        ]

        recent_purchases = [
            {
                'id': purchase.id,
                'number': purchase.number,
                'date': str(purchase.date),
                'supplier_name': purchase.supplier.name,
                'total_amount': serialize_decimal(purchase.total_amount),
                'paid_amount': serialize_decimal(purchase.paid_amount),
                'balance': serialize_decimal(purchase.balance),
                'status': purchase.status,
            }
            for purchase in purchases.select_related('supplier').order_by('-date', '-created_at')[:5]
        ]

        low_stock_rows = low_stock[:]
        recent_sales_rows = recent_sales
        recent_purchases_rows = recent_purchases

        if is_excel_export(request):
            return build_excel_response('dashboard_report.xlsx', [
                ('Low Stock', low_stock_rows),
                ('Recent Sales', recent_sales_rows),
                ('Recent Purchases', recent_purchases_rows),
            ])

        return Response({
            'start_date': str(start_date),
            'end_date': str(end_date),
            'summary': {
                'sales_total': serialize_decimal(sale_revenue),
                'purchases_total': serialize_decimal(purchase_cost),
                'payments_in_total': serialize_decimal(payments_in),
                'payments_out_total': serialize_decimal(payments_out),
                'gross_profit': serialize_decimal(gross_profit),
                'net_cashflow': serialize_decimal(payments_in - payments_out),
                'stock_value_cost': serialize_decimal(stock_value),
                'sales_count': sales.count(),
                'purchases_count': purchases.count(),
                'customers_count': for_company(Customer.objects.all(), user).count(),
                'suppliers_count': for_company(Supplier.objects.all(), user).count(),
                'low_stock_count': len(low_stock),
            },
            'low_stock': paginated_block(request, low_stock_rows, page_param='low_stock_page', page_size_param='low_stock_page_size'),
            'recent_sales': paginated_block(request, recent_sales_rows, page_param='recent_sales_page', page_size_param='recent_sales_page_size'),
            'recent_purchases': paginated_block(request, recent_purchases_rows, page_param='recent_purchases_page', page_size_param='recent_purchases_page_size'),
        })


class SalesReportView(APIView):
    permission_classes = [IsAuthenticated, IsNotCashier]

    def get(self, request):
        start_date, end_date = parse_report_dates(request)
        user = request.user
        sales = filter_sales_queryset(
            request,
            for_company(
                Sale.objects.filter(date__range=(start_date, end_date)), user
            ).select_related('customer', 'warehouse')
        )

        top_products = for_company(
            SaleItem.objects.filter(sale__date__range=(start_date, end_date)),
            user,
            'sale__company',
        )
        if int_param(request, 'warehouse'):
            top_products = top_products.filter(sale__warehouse_id=int_param(request, 'warehouse'))
        if request.query_params.get('customer'):
            top_products = top_products.filter(sale__customer_id=request.query_params.get('customer'))
        if request.query_params.get('status'):
            top_products = top_products.filter(sale__status=request.query_params.get('status'))
        if request.query_params.get('search'):
            top_products = top_products.filter(product__name__icontains=request.query_params.get('search'))
        top_products = (
            top_products
            .values('product_id', 'product__name')
            .annotate(
                quantity_sold=Sum('quantity'),
                revenue=Sum(ExpressionWrapper(F('quantity') * F('price'), output_field=MONEY_FIELD)),
            )
            .order_by('-revenue')[:10]
        )

        documents = [
            {
                'id': sale.id,
                'number': sale.number,
                'date': str(sale.date),
                'customer_name': sale.customer.name if sale.customer_id else 'Розничный клиент',
                'sale_type': sale.sale_type,
                'warehouse_name': sale.warehouse.name,
                'status': sale.status,
                'subtotal': serialize_decimal(sale.subtotal),
                'discount_amount': serialize_decimal(sale.discount_amount),
                'total_amount': serialize_decimal(sale.total_amount),
                'paid_amount': serialize_decimal(sale.paid_amount),
                'balance': serialize_decimal(sale.balance),
            }
            for sale in sales.order_by('-date', '-created_at')
        ]

        top_products_rows = [
            {
                'product_id': row['product_id'],
                'product_name': row['product__name'],
                'quantity_sold': serialize_decimal(row['quantity_sold']),
                'revenue': serialize_decimal(row['revenue']),
            }
            for row in top_products
        ]

        if is_excel_export(request):
            return build_excel_response('sales_report.xlsx', [
                ('Documents', documents),
                ('Top Products', top_products_rows),
            ])

        return Response({
            'start_date': str(start_date),
            'end_date': str(end_date),
            'summary': {
                'documents_count': sales.count(),
                'discount_amount': serialize_decimal(aggregate_money(sales, 'discount_amount')),
                'discounted_count': sales.filter(discount_amount__gt=0).count(),
                'total_amount': serialize_decimal(aggregate_money(sales, 'total_amount')),
                'paid_amount': serialize_decimal(aggregate_money(sales, 'paid_amount')),
                'balance': serialize_decimal(sum((sale.balance for sale in sales), Decimal('0.00'))),
            },
            'top_products': paginated_block(request, top_products_rows, page_param='top_products_page', page_size_param='top_products_page_size'),
            'documents': paginated_block(request, documents, fallback_to_page=True),
        })


class PurchasesReportView(APIView):
    permission_classes = [IsAuthenticated, IsNotCashier]

    def get(self, request):
        start_date, end_date = parse_report_dates(request)
        user = request.user
        purchases = filter_purchases_queryset(
            request,
            for_company(
                Purchase.objects.filter(date__range=(start_date, end_date)), user
            ).select_related('supplier', 'warehouse')
        )

        top_products = for_company(
            PurchaseItem.objects.filter(purchase__date__range=(start_date, end_date)),
            user,
            'purchase__company',
        )
        if int_param(request, 'warehouse'):
            top_products = top_products.filter(purchase__warehouse_id=int_param(request, 'warehouse'))
        if request.query_params.get('supplier'):
            top_products = top_products.filter(purchase__supplier_id=request.query_params.get('supplier'))
        if request.query_params.get('status'):
            top_products = top_products.filter(purchase__status=request.query_params.get('status'))
        if request.query_params.get('search'):
            top_products = top_products.filter(product__name__icontains=request.query_params.get('search'))
        top_products = (
            top_products
            .values('product_id', 'product__name')
            .annotate(
                quantity_purchased=Sum('quantity'),
                total_cost=Sum(ExpressionWrapper(F('quantity') * F('price'), output_field=MONEY_FIELD)),
            )
            .order_by('-total_cost')[:10]
        )

        documents = [
            {
                'id': purchase.id,
                'number': purchase.number,
                'date': str(purchase.date),
                'supplier_name': purchase.supplier.name,
                'warehouse_name': purchase.warehouse.name,
                'status': purchase.status,
                'total_amount': serialize_decimal(purchase.total_amount),
                'paid_amount': serialize_decimal(purchase.paid_amount),
                'balance': serialize_decimal(purchase.balance),
            }
            for purchase in purchases.order_by('-date', '-created_at')
        ]

        top_products_rows = [
            {
                'product_id': row['product_id'],
                'product_name': row['product__name'],
                'quantity_purchased': serialize_decimal(row['quantity_purchased']),
                'total_cost': serialize_decimal(row['total_cost']),
            }
            for row in top_products
        ]

        if is_excel_export(request):
            return build_excel_response('purchases_report.xlsx', [
                ('Documents', documents),
                ('Top Products', top_products_rows),
            ])

        return Response({
            'start_date': str(start_date),
            'end_date': str(end_date),
            'summary': {
                'documents_count': purchases.count(),
                'total_amount': serialize_decimal(aggregate_money(purchases, 'total_amount')),
                'paid_amount': serialize_decimal(aggregate_money(purchases, 'paid_amount')),
                'balance': serialize_decimal(sum((purchase.balance for purchase in purchases), Decimal('0.00'))),
            },
            'top_products': paginated_block(request, top_products_rows, page_param='top_products_page', page_size_param='top_products_page_size'),
            'documents': paginated_block(request, documents, fallback_to_page=True),
        })


class StockReportView(APIView):
    permission_classes = [IsAuthenticated, IsNotCashier]

    def get(self, request):
        as_of_date = request.query_params.get('date')
        low_stock_only = (request.query_params.get('low_stock_only') or '').strip().lower() in {'1', 'true', 'yes'}
        stocks = for_company(
            Stock.objects.all(), request.user, 'warehouse__company'
        ).select_related('product', 'warehouse').order_by('product__name', 'warehouse__name')
        stocks = filter_stocks_queryset(request, stocks)
        stocks = apply_stock_snapshot(stocks, as_of_date)

        items = []
        total_quantity = Decimal('0.00')
        total_value = Decimal('0.00')
        low_stock = []
        totals_by_product = {}

        for stock in stocks:
            available = stock.available
            value_cost = stock.quantity * stock.product.purchase_price
            total_quantity += stock.quantity
            total_value += value_cost
            totals_by_product.setdefault(
                stock.product_id,
                {
                    'product_name': stock.product.name,
                    'sku': stock.product.sku,
                    'quantity': Decimal('0.00'),
                    'min_stock': stock.product.min_stock,
                },
            )
            totals_by_product[stock.product_id]['quantity'] += stock.quantity

            item = {
                'id': stock.id,
                'product_id': stock.product_id,
                'product_name': stock.product.name,
                'sku': stock.product.sku,
                'warehouse_id': stock.warehouse_id,
                'warehouse_name': stock.warehouse.name,
                'quantity': serialize_decimal(stock.quantity),
                'reserved': serialize_decimal(stock.reserved),
                'available': serialize_decimal(available),
                'as_of_date': str(as_of_date) if as_of_date else None,
                'min_stock': serialize_decimal(stock.product.min_stock),
                'value_cost': serialize_decimal(value_cost),
            }
            items.append(item)

        if low_stock_only:
            items = [
                item for item in items
                if Decimal(item['quantity']) < Decimal(item['min_stock'])
            ]

        for product_id, total in totals_by_product.items():
            if total['quantity'] < total['min_stock']:
                low_stock.append({
                    'product_id': product_id,
                    'product_name': total['product_name'],
                    'sku': total['sku'],
                    'quantity': serialize_decimal(total['quantity']),
                    'min_stock': serialize_decimal(total['min_stock']),
                })

        if is_excel_export(request):
            return build_excel_response('stock_report.xlsx', [
                ('Stock', items),
                ('Low Stock', low_stock),
            ])

        return Response({
            'summary': {
                'positions_count': len(items),
                'total_quantity': serialize_decimal(total_quantity),
                'total_value_cost': serialize_decimal(total_value),
                'low_stock_count': len(low_stock),
            },
            'low_stock': paginated_block(request, low_stock, page_param='low_stock_page', page_size_param='low_stock_page_size'),
            'items': paginated_block(request, items, fallback_to_page=True),
        })


class ProfitReportView(APIView):
    permission_classes = [IsAuthenticated, IsNotCashier]

    def get(self, request):
        start_date, end_date = parse_report_dates(request)

        rows = (
            for_company(
                SaleItem.objects.filter(sale__date__range=(start_date, end_date)),
                request.user,
                'sale__company',
            )
            .values('product_id', 'product__name')
            .annotate(
                quantity_sold=Sum('quantity'),
                revenue=Sum(ExpressionWrapper(F('quantity') * F('price'), output_field=MONEY_FIELD)),
                cost=Sum(ExpressionWrapper(F('quantity') * F('product__purchase_price'), output_field=MONEY_FIELD)),
            )
            .order_by('-revenue')
        )
        if int_param(request, 'warehouse'):
            rows = rows.filter(sale__warehouse_id=int_param(request, 'warehouse'))
        if request.query_params.get('customer'):
            rows = rows.filter(sale__customer_id=request.query_params.get('customer'))
        rows = filter_profit_rows(request, rows)

        items = []
        total_revenue = Decimal('0.00')
        total_cost = Decimal('0.00')

        for row in rows:
            profit = (row['revenue'] or Decimal('0.00')) - (row['cost'] or Decimal('0.00'))
            total_revenue += row['revenue'] or Decimal('0.00')
            total_cost += row['cost'] or Decimal('0.00')
            items.append({
                'product_id': row['product_id'],
                'product_name': row['product__name'],
                'quantity_sold': serialize_decimal(row['quantity_sold']),
                'revenue': serialize_decimal(row['revenue']),
                'cost': serialize_decimal(row['cost']),
                'profit': serialize_decimal(profit),
            })

        # Скидка даётся на весь чек, по товарам её не разложить — вычитаем её из итога.
        # При отборе по одному товару скидки чеков не учитываются.
        total_discount = Decimal('0.00')
        if not request.query_params.get('product') and not (request.query_params.get('search') or '').strip():
            discounted_sales = for_company(
                Sale.objects.filter(date__range=(start_date, end_date)), request.user,
            )
            if int_param(request, 'warehouse'):
                discounted_sales = discounted_sales.filter(warehouse_id=int_param(request, 'warehouse'))
            if request.query_params.get('customer'):
                discounted_sales = discounted_sales.filter(customer_id=request.query_params.get('customer'))
            total_discount = aggregate_money(discounted_sales, 'discount_amount')

        if is_excel_export(request):
            return build_excel_response('profit_report.xlsx', [
                ('Profit', items),
            ])

        return Response({
            'start_date': str(start_date),
            'end_date': str(end_date),
            'summary': {
                'revenue': serialize_decimal(total_revenue),
                'discount': serialize_decimal(total_discount),
                'cost': serialize_decimal(total_cost),
                'profit': serialize_decimal(total_revenue - total_discount - total_cost),
            },
            'items': paginated_block(request, items, fallback_to_page=True),
        })


class DebtsReportView(APIView):
    permission_classes = [IsAuthenticated, IsNotCashier]

    def get(self, request):
        receivables_qs = for_company(
            Customer.objects.filter(balance__gt=0), request.user
        ).select_related('agent').prefetch_related('agents').order_by('name')
        payables_qs = for_company(
            Supplier.objects.filter(balance__gt=0), request.user
        ).order_by('name')
        customer_search = (request.query_params.get('receivables_search') or request.query_params.get('search') or '').strip()
        supplier_search = (request.query_params.get('payables_search') or request.query_params.get('search') or '').strip()

        if customer_search:
            receivables_qs = receivables_qs.filter(
                Q(name__icontains=customer_search) |
                Q(phone__icontains=customer_search) |
                Q(email__icontains=customer_search)
            )
        if supplier_search:
            payables_qs = payables_qs.filter(
                Q(name__icontains=supplier_search) |
                Q(phone__icontains=supplier_search) |
                Q(email__icontains=supplier_search)
            )

        receivables = [
            {
                'customer_id': customer.id,
                'customer_name': customer.name,
                'phone': customer.phone,
                'agent_id': customer.get_primary_agent().id if customer.get_primary_agent() else None,
                'agent_name': customer.get_primary_agent().get_full_name() if customer.get_primary_agent() else '',
                'agent_ids': list(customer.agents.values_list('id', flat=True)),
                'agent_names': [agent.get_full_name() for agent in customer.agents.order_by('id')],
                'balance': serialize_decimal(customer.balance),
            }
            for customer in receivables_qs
        ]

        payables = [
            {
                'supplier_id': supplier.id,
                'supplier_name': supplier.name,
                'phone': supplier.phone,
                'balance': serialize_decimal(supplier.balance),
            }
            for supplier in payables_qs
        ]

        recent_entries = filter_debt_entries_queryset(
            request,
            for_company(DebtEntry.objects.all(), request.user)
            .select_related('customer', 'supplier')
            .order_by('-date', '-created_at')
        )[:200]
        total_receivables = sum((customer.balance for customer in receivables_qs), Decimal('0.00'))
        total_payables = sum((supplier.balance for supplier in payables_qs), Decimal('0.00'))

        recent_entries_rows = [
            {
                'id': entry.id,
                'date': str(entry.date),
                'counterparty_type': 'customer' if entry.customer_id else 'supplier',
                'counterparty_id': entry.customer_id or entry.supplier_id,
                'counterparty_name': entry.customer.name if entry.customer_id else entry.supplier.name,
                'source_type': entry.source_type,
                'direction': entry.direction,
                'amount': serialize_decimal(entry.amount),
                'note': entry.note,
            }
            for entry in recent_entries
        ]

        if is_excel_export(request):
            return build_excel_response('debts_report.xlsx', [
                ('Receivables', receivables),
                ('Payables', payables),
                ('Recent Entries', recent_entries_rows),
            ])

        return Response({
            'summary': {
                'receivables_total': serialize_decimal(total_receivables),
                'payables_total': serialize_decimal(total_payables),
                'net_position': serialize_decimal(total_receivables - total_payables),
                'receivables_count': len(receivables),
                'payables_count': len(payables),
            },
            'receivables': paginated_block(request, receivables, page_param='receivables_page', page_size_param='receivables_page_size'),
            'payables': paginated_block(request, payables, page_param='payables_page', page_size_param='payables_page_size'),
            'recent_entries': paginated_block(request, recent_entries_rows, page_param='recent_entries_page', page_size_param='recent_entries_page_size'),
        })

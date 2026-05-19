from decimal import Decimal

from django.db.models import DecimalField, ExpressionWrapper, F, Sum
from django.utils import timezone
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from counterparties.models import Customer, Supplier
from finance.models import Cashbox, EmployeeSalary, Payment
from products.models import Product
from purchases.models import Purchase, PurchaseItem
from sales.models import Sale, SaleExpense, SaleItem, SaleReturn
from utils.helpers import get_date_range
from warehouses.models import Stock, Warehouse


MONEY_FIELD = DecimalField(max_digits=14, decimal_places=2)


def parse_report_dates(request):
    start_date = request.query_params.get('start_date')
    end_date = request.query_params.get('end_date')
    period = request.query_params.get('period')

    if start_date and end_date:
        return start_date, end_date

    if period:
        return get_date_range(period)

    return get_date_range('month')


def serialize_decimal(value):
    if value is None:
        value = Decimal('0.00')
    return f'{Decimal(value):.2f}'


def aggregate_money(queryset, field_name):
    return queryset.aggregate(total=Sum(field_name))['total'] or Decimal('0.00')


def current_month_range():
    today = timezone.localdate()
    return today.replace(day=1), today


def low_stock_count():
    count = 0
    for product in Product.objects.filter(is_active=True):
        total_stock = product.stocks.aggregate(total=Sum('quantity'))['total'] or Decimal('0.00')
        if total_stock < product.min_stock:
            count += 1
    return count


class DashboardView(APIView):
    """Role-aware dashboard endpoint for frontend widgets."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        role = request.user.role
        if role in {'super_admin', 'company_admin', 'manager'}:
            return Response(self.get_admin_dashboard())
        if role == 'warehouse_worker':
            return Response(self.get_warehouse_dashboard())
        if role == 'agent':
            return Response(self.get_agent_dashboard(request.user))
        if role == 'driver':
            return Response(self.get_driver_dashboard(request.user))
        return Response(self.get_employee_dashboard())

    def get_admin_dashboard(self):
        today = timezone.localdate()
        month_start, month_end = current_month_range()

        sales = Sale.objects.all()
        purchases = Purchase.objects.all()

        sales_payment_review = sales.filter(status='payment_pending').count()
        sales_warehouse_queue = sales.filter(status='confirmed').count()
        purchase_assign_driver = purchases.filter(status='confirmed').count()
        purchase_ready_for_receiving = purchases.filter(status='arrived').count()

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
                'cashboxes_total_balance': serialize_decimal(aggregate_money(Cashbox.objects.all(), 'balance')),
                'payments_today': serialize_decimal(aggregate_money(Payment.objects.filter(date=today), 'amount')),
                'expenses_today': serialize_decimal(aggregate_money(SaleExpense.objects.filter(date=today), 'amount')),
                'salaries_pending_total': serialize_decimal(aggregate_money(EmployeeSalary.objects.filter(status='pending'), 'amount')),
            },
            'warehouse': {
                'low_stock_count': low_stock_count(),
                'products_count': Product.objects.count(),
                'warehouses_count': Warehouse.objects.count(),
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

    def get_warehouse_dashboard(self):
        today = timezone.localdate()
        month_start, month_end = current_month_range()

        ready_for_receiving = Purchase.objects.filter(status='arrived').count()
        warehouse_queue = Sale.objects.filter(status='confirmed').count()
        pickup_payment_waiting = Sale.objects.filter(
            delivery_responsible_type='pickup',
            status='delivered',
        ).count()

        return {
            'purchases': {
                'ready_for_receiving': ready_for_receiving,
                'received_today': Purchase.objects.filter(status='received', received_at__date=today).count(),
                'received_month': Purchase.objects.filter(status='received', received_at__date__range=(month_start, month_end)).count(),
            },
            'sales': {
                'warehouse_queue': warehouse_queue,
                'unloaded_today': Sale.objects.filter(unloaded_at__date=today).count(),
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
        sales = Sale.objects.filter(delivery_responsible_type='agent', assigned_agent=user)
        returns = SaleReturn.objects.filter(sale__delivery_responsible_type='agent', sale__assigned_agent=user)

        return {
            'customers_count': Customer.objects.filter(agent=user).count(),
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
            'quick_links': [
                {
                    'title': 'Мои доставки',
                    'count': sales.filter(status='shipped').count(),
                    'url': '/api/v1/sales/my_deliveries/',
                },
                {
                    'title': 'Ожидают отметки оплаты',
                    'count': sales.filter(status='delivered').count(),
                    'url': '/api/v1/sales/my_deliveries/',
                },
                {
                    'title': 'Мои возвраты',
                    'count': returns.count(),
                    'url': '/api/v1/users/my_returns/',
                },
            ],
        }

    def get_driver_dashboard(self, user):
        sale_deliveries = Sale.objects.filter(delivery_responsible_type='driver', assigned_driver=user)
        purchase_deliveries = Purchase.objects.filter(assigned_driver=user)

        return {
            'sale_deliveries': {
                'shipped_count': sale_deliveries.filter(status='shipped').count(),
                'delivered_count': sale_deliveries.filter(status='delivered').count(),
                'payment_pending_count': sale_deliveries.filter(status='payment_pending').count(),
                'not_delivered_count': sale_deliveries.filter(delivery_status='not_delivered').count(),
            },
            'purchase_deliveries': {
                'assigned_count': purchase_deliveries.filter(status='assigned').count(),
                'in_transit_count': purchase_deliveries.filter(status='in_transit').count(),
            },
            'quick_links': [
                {
                    'title': 'Доставки продаж',
                    'count': sale_deliveries.filter(status='shipped').count(),
                    'url': '/api/v1/sales/my_deliveries/',
                },
                {
                    'title': 'Доставки закупок',
                    'count': purchase_deliveries.filter(status__in=['assigned', 'in_transit']).count(),
                    'url': '/api/v1/purchases/my_deliveries/',
                },
            ],
        }

    def get_employee_dashboard(self):
        return {
            'sales_warehouse_queue': Sale.objects.filter(status='confirmed').count(),
            'sales_payment_review': Sale.objects.filter(status='payment_pending').count(),
            'purchase_ready_for_receiving': Purchase.objects.filter(status='arrived').count(),
            'purchase_assign_driver': Purchase.objects.filter(status='confirmed').count(),
            'today_sales_total': serialize_decimal(aggregate_money(Sale.objects.filter(date=timezone.localdate()), 'total_amount')),
            'month_sales_total': serialize_decimal(aggregate_money(Sale.objects.filter(date__range=current_month_range()), 'total_amount')),
            'cashboxes_total_balance': serialize_decimal(aggregate_money(Cashbox.objects.all(), 'balance')),
            'quick_links': [],
        }


class DashboardReportView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        start_date, end_date = parse_report_dates(request)

        sales = Sale.objects.filter(date__range=(start_date, end_date))
        purchases = Purchase.objects.filter(date__range=(start_date, end_date))
        payments = Payment.objects.filter(date__range=(start_date, end_date))

        sale_revenue = aggregate_money(sales, 'total_amount')
        purchase_cost = aggregate_money(purchases, 'total_amount')
        payments_in = aggregate_money(payments.filter(direction='in'), 'amount')
        payments_out = aggregate_money(payments.filter(direction='out'), 'amount')

        gross_profit = (
            SaleItem.objects.filter(sale__date__range=(start_date, end_date))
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

        stock_value = (
            Stock.objects.aggregate(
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
        for product in Product.objects.filter(is_active=True):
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
                'customer_name': sale.customer.name,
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
                'customers_count': Customer.objects.count(),
                'suppliers_count': Supplier.objects.count(),
                'low_stock_count': len(low_stock),
            },
            'low_stock': low_stock[:10],
            'recent_sales': recent_sales,
            'recent_purchases': recent_purchases,
        })


class SalesReportView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        start_date, end_date = parse_report_dates(request)
        sales = Sale.objects.filter(date__range=(start_date, end_date)).select_related('customer', 'warehouse')

        top_products = (
            SaleItem.objects.filter(sale__date__range=(start_date, end_date))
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
                'customer_name': sale.customer.name,
                'warehouse_name': sale.warehouse.name,
                'status': sale.status,
                'total_amount': serialize_decimal(sale.total_amount),
                'paid_amount': serialize_decimal(sale.paid_amount),
                'balance': serialize_decimal(sale.balance),
            }
            for sale in sales.order_by('-date', '-created_at')
        ]

        return Response({
            'start_date': str(start_date),
            'end_date': str(end_date),
            'summary': {
                'documents_count': sales.count(),
                'total_amount': serialize_decimal(aggregate_money(sales, 'total_amount')),
                'paid_amount': serialize_decimal(aggregate_money(sales, 'paid_amount')),
                'balance': serialize_decimal(sum((sale.balance for sale in sales), Decimal('0.00'))),
            },
            'top_products': [
                {
                    'product_id': row['product_id'],
                    'product_name': row['product__name'],
                    'quantity_sold': serialize_decimal(row['quantity_sold']),
                    'revenue': serialize_decimal(row['revenue']),
                }
                for row in top_products
            ],
            'documents': documents,
        })


class PurchasesReportView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        start_date, end_date = parse_report_dates(request)
        purchases = Purchase.objects.filter(date__range=(start_date, end_date)).select_related('supplier', 'warehouse')

        top_products = (
            PurchaseItem.objects.filter(purchase__date__range=(start_date, end_date))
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

        return Response({
            'start_date': str(start_date),
            'end_date': str(end_date),
            'summary': {
                'documents_count': purchases.count(),
                'total_amount': serialize_decimal(aggregate_money(purchases, 'total_amount')),
                'paid_amount': serialize_decimal(aggregate_money(purchases, 'paid_amount')),
                'balance': serialize_decimal(sum((purchase.balance for purchase in purchases), Decimal('0.00'))),
            },
            'top_products': [
                {
                    'product_id': row['product_id'],
                    'product_name': row['product__name'],
                    'quantity_purchased': serialize_decimal(row['quantity_purchased']),
                    'total_cost': serialize_decimal(row['total_cost']),
                }
                for row in top_products
            ],
            'documents': documents,
        })


class StockReportView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        stocks = Stock.objects.select_related('product', 'warehouse').order_by('product__name', 'warehouse__name')

        items = []
        total_quantity = Decimal('0.00')
        total_value = Decimal('0.00')
        low_stock = []

        for stock in stocks:
            available = stock.available
            value_cost = stock.quantity * stock.product.purchase_price
            total_quantity += stock.quantity
            total_value += value_cost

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
                'min_stock': serialize_decimal(stock.product.min_stock),
                'value_cost': serialize_decimal(value_cost),
            }
            items.append(item)

        for product in Product.objects.filter(is_active=True):
            total_stock = product.stocks.aggregate(total=Sum('quantity'))['total'] or Decimal('0.00')
            if total_stock < product.min_stock:
                low_stock.append({
                    'product_id': product.id,
                    'product_name': product.name,
                    'sku': product.sku,
                    'quantity': serialize_decimal(total_stock),
                    'min_stock': serialize_decimal(product.min_stock),
                })

        return Response({
            'summary': {
                'positions_count': len(items),
                'total_quantity': serialize_decimal(total_quantity),
                'total_value_cost': serialize_decimal(total_value),
                'low_stock_count': len(low_stock),
            },
            'low_stock': low_stock,
            'items': items,
        })


class ProfitReportView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        start_date, end_date = parse_report_dates(request)

        rows = (
            SaleItem.objects.filter(sale__date__range=(start_date, end_date))
            .values('product_id', 'product__name')
            .annotate(
                quantity_sold=Sum('quantity'),
                revenue=Sum(ExpressionWrapper(F('quantity') * F('price'), output_field=MONEY_FIELD)),
                cost=Sum(ExpressionWrapper(F('quantity') * F('product__purchase_price'), output_field=MONEY_FIELD)),
            )
            .order_by('-revenue')
        )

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

        return Response({
            'start_date': str(start_date),
            'end_date': str(end_date),
            'summary': {
                'revenue': serialize_decimal(total_revenue),
                'cost': serialize_decimal(total_cost),
                'profit': serialize_decimal(total_revenue - total_cost),
            },
            'items': items,
        })


class DebtsReportView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        receivables_qs = Sale.objects.filter(total_amount__gt=F('paid_amount')).select_related('customer')
        payables_qs = Purchase.objects.filter(total_amount__gt=F('paid_amount')).select_related('supplier')

        receivables = [
            {
                'sale_id': sale.id,
                'number': sale.number,
                'date': str(sale.date),
                'customer_id': sale.customer_id,
                'customer_name': sale.customer.name,
                'total_amount': serialize_decimal(sale.total_amount),
                'paid_amount': serialize_decimal(sale.paid_amount),
                'balance': serialize_decimal(sale.balance),
            }
            for sale in receivables_qs.order_by('-date', '-created_at')
        ]

        payables = [
            {
                'purchase_id': purchase.id,
                'number': purchase.number,
                'date': str(purchase.date),
                'supplier_id': purchase.supplier_id,
                'supplier_name': purchase.supplier.name,
                'total_amount': serialize_decimal(purchase.total_amount),
                'paid_amount': serialize_decimal(purchase.paid_amount),
                'balance': serialize_decimal(purchase.balance),
            }
            for purchase in payables_qs.order_by('-date', '-created_at')
        ]

        total_receivables = sum((sale.balance for sale in receivables_qs), Decimal('0.00'))
        total_payables = sum((purchase.balance for purchase in payables_qs), Decimal('0.00'))

        return Response({
            'summary': {
                'receivables_total': serialize_decimal(total_receivables),
                'payables_total': serialize_decimal(total_payables),
                'net_position': serialize_decimal(total_receivables - total_payables),
                'receivables_count': len(receivables),
                'payables_count': len(payables),
            },
            'receivables': receivables,
            'payables': payables,
        })

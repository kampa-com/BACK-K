"""
API v1 URL Configuration
"""
from django.urls import path, include
from rest_framework.routers import DefaultRouter

# Import all viewsets
from accounts.views import UserViewSet
from companies.views import CompanyViewSet
from companies.owner_views import TenantViewSet
from logs.views import SystemErrorLogViewSet
from products.views import ProductViewSet, CategoryViewSet
from warehouses.views import (
    WarehouseViewSet,
    StockViewSet,
    StockMovementViewSet,
    WarehouseWorkerDashboardView,
    WarehouseWorkerReceiptsView,
)
from counterparties.views import CustomerViewSet, SupplierViewSet
from finance.views import CashboxViewSet, CashShiftViewSet, CashOperationViewSet, EmployeeSalaryViewSet, ManualExpenseViewSet, PaymentViewSet, TransactionViewSet
from reports import views as reports_views
from sales.views import SaleExpenseViewSet, SaleReturnViewSet, SaleViewSet
from purchases.views import PurchaseViewSet, SupplierReturnViewSet

# Create router for automatic URL routing
router = DefaultRouter()

# Register viewsets
router.register(r'users', UserViewSet, basename='user')
router.register(r'companies', CompanyViewSet, basename='company')
# Панель владельца сервиса: компании-клиенты (только super_admin).
router.register(r'tenants', TenantViewSet, basename='tenant')
router.register(r'system-errors', SystemErrorLogViewSet, basename='system-error')

# Products
router.register(r'products', ProductViewSet, basename='product')
router.register(r'categories', CategoryViewSet, basename='category')

# Warehouses
router.register(r'warehouses', WarehouseViewSet, basename='warehouse')
router.register(r'stocks', StockViewSet, basename='stock')
router.register(r'stock-movements', StockMovementViewSet, basename='stockmovement')

# Customers and suppliers
router.register(r'customers', CustomerViewSet, basename='customer')
router.register(r'suppliers', SupplierViewSet, basename='supplier')

# Sales
router.register(r'sales', SaleViewSet, basename='sale')
router.register(r'sale-expenses', SaleExpenseViewSet, basename='sale-expense')
router.register(r'sale-returns', SaleReturnViewSet, basename='sale-return')

# Purchases
router.register(r'purchases', PurchaseViewSet, basename='purchase')
router.register(r'supplier-returns', SupplierReturnViewSet, basename='supplier-return')

# Finance
router.register(r'cash-shifts', CashShiftViewSet, basename='cash-shift')
router.register(r'cash-operations', CashOperationViewSet, basename='cash-operation')
router.register(r'payments', PaymentViewSet, basename='payment')
router.register(r'expenses', ManualExpenseViewSet, basename='expense')
router.register(r'cashboxes', CashboxViewSet, basename='cashbox')
router.register(r'employee-salaries', EmployeeSalaryViewSet, basename='employee-salary')
router.register(r'transactions', TransactionViewSet, basename='transaction')

urlpatterns = [
    path('', include(router.urls)),
    path('dashboard/', reports_views.DashboardView.as_view(), name='dashboard'),
    path('warehouse-worker/dashboard/', WarehouseWorkerDashboardView.as_view(), name='warehouse-worker-dashboard'),
    path('warehouse-worker/receipts/', WarehouseWorkerReceiptsView.as_view(), name='warehouse-worker-receipts'),

    path('reports/dashboard/', reports_views.DashboardReportView.as_view(), name='report-dashboard'),
    path('reports/sales/', reports_views.SalesReportView.as_view(), name='report-sales'),
    path('reports/purchases/', reports_views.PurchasesReportView.as_view(), name='report-purchases'),
    path('reports/stock/', reports_views.StockReportView.as_view(), name='report-stock'),
    path('reports/profit/', reports_views.ProfitReportView.as_view(), name='report-profit'),
    path('reports/debts/', reports_views.DebtsReportView.as_view(), name='report-debts'),
]

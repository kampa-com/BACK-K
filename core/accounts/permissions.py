from rest_framework import permissions


class IsSuperAdmin(permissions.BasePermission):
    """Permission for super admin only"""

    def has_permission(self, request, view):
        return request.user and request.user.is_authenticated and request.user.is_super_admin


class IsCompanyAdmin(permissions.BasePermission):
    """Permission for company admin"""

    def has_permission(self, request, view):
        return (
            request.user and
            request.user.is_authenticated and
            (request.user.is_super_admin or request.user.is_company_admin)
        )


class IsManager(permissions.BasePermission):
    """Permission for manager and above"""

    def has_permission(self, request, view):
        return (
            request.user and
            request.user.is_authenticated and
            request.user.role in ['super_admin', 'company_admin', 'manager']
        )


class IsWarehouseWorker(permissions.BasePermission):
    """Permission for warehouse worker and above"""

    def has_permission(self, request, view):
        return (
            request.user and
            request.user.is_authenticated and
            request.user.role in ['super_admin', 'company_admin', 'manager', 'warehouse_worker']
        )


class IsDriver(permissions.BasePermission):
    """Permission for driver only"""

    def has_permission(self, request, view):
        return (
            request.user and
            request.user.is_authenticated and
            request.user.role == 'driver'
        )


class IsAgent(permissions.BasePermission):
    """Permission for agent only"""

    def has_permission(self, request, view):
        return (
            request.user and
            request.user.is_authenticated and
            request.user.role == 'agent'
        )


class IsManagerOrAgent(permissions.BasePermission):
    """Permission for managers and agents."""

    def has_permission(self, request, view):
        return (
            request.user and
            request.user.is_authenticated and
            request.user.role in ['super_admin', 'company_admin', 'manager', 'agent']
        )


class IsManagerAgentOrDriver(permissions.BasePermission):
    """Permission for managers, agents, and drivers."""

    def has_permission(self, request, view):
        return (
            request.user and
            request.user.is_authenticated and
            request.user.role in ['super_admin', 'company_admin', 'manager', 'agent', 'driver']
        )


class IsLogisticsStaff(permissions.BasePermission):
    """Permission for logistics workflow participants"""

    def has_permission(self, request, view):
        return (
            request.user and
            request.user.is_authenticated and
            request.user.role in [
                'super_admin',
                'company_admin',
                'manager',
                'warehouse_worker',
                'driver',
                'agent',
            ]
        )


class IsManagerOrLogisticsReadOnly(permissions.BasePermission):
    """Managers can modify, logistics staff can read.

    Cashier reads too: to sell goods he must look up products and warehouses,
    but he must never change the catalog.
    """

    logistics_roles = {
        'super_admin',
        'company_admin',
        'manager',
        'warehouse_worker',
        'driver',
        'agent',
        'cashier',
    }
    manager_roles = {'super_admin', 'company_admin', 'manager'}

    def has_permission(self, request, view):
        if not request.user or not request.user.is_authenticated:
            return False
        if request.method in permissions.SAFE_METHODS:
            return request.user.role in self.logistics_roles
        return request.user.role in self.manager_roles


class IsManagerWarehouseAgentReadOnly(permissions.BasePermission):
    """Managers can modify, warehouse staff, agents and cashiers can read."""

    readable_roles = {
        'super_admin',
        'company_admin',
        'manager',
        'warehouse_worker',
        'agent',
        'cashier',
    }
    writable_roles = {
        'super_admin',
        'company_admin',
        'manager',
    }

    def has_permission(self, request, view):
        if not request.user or not request.user.is_authenticated:
            return False
        if request.method in permissions.SAFE_METHODS:
            return request.user.role in self.readable_roles
        return request.user.role in self.writable_roles


class IsAccountantOrAgentReadOnly(permissions.BasePermission):
    """Accountants can modify cash data, agents can only read it."""

    readable_roles = {
        'super_admin',
        'company_admin',
        'manager',
        'accountant',
        'agent',
        'cashier',
    }
    writable_roles = {
        'super_admin',
        'company_admin',
        'accountant',
    }

    def has_permission(self, request, view):
        if not request.user or not request.user.is_authenticated:
            return False
        if request.method in permissions.SAFE_METHODS:
            return request.user.role in self.readable_roles
        return request.user.role in self.writable_roles


class IsAccountant(permissions.BasePermission):
    """Permission for accountant and above"""

    def has_permission(self, request, view):
        return (
            request.user and
            request.user.is_authenticated and
            request.user.role in ['super_admin', 'company_admin', 'accountant']
        )


class IsCashier(permissions.BasePermission):
    """Permission for cashier only"""

    def has_permission(self, request, view):
        return (
            request.user and
            request.user.is_authenticated and
            request.user.role == 'cashier'
        )


class IsNotCashier(permissions.BasePermission):
    """Everything a cashier must not see: money, reports, other people's data.

    Several endpoints (reports, payments, expenses) were open to any authenticated
    user. Denying the cashier explicitly closes them for the new role without
    changing what the existing roles are allowed to do.
    """

    def has_permission(self, request, view):
        if not request.user or not request.user.is_authenticated:
            return False
        return request.user.role != 'cashier'


class IsSalesStaff(permissions.BasePermission):
    """Who may work with sale documents — logistics staff plus the cashier.

    Deliberately separate from IsLogisticsStaff: that one also guards purchases,
    and a cashier has no business seeing what the shop pays its suppliers.
    """

    def has_permission(self, request, view):
        return (
            request.user and
            request.user.is_authenticated and
            request.user.role in [
                'super_admin',
                'company_admin',
                'manager',
                'warehouse_worker',
                'driver',
                'agent',
                'cashier',
            ]
        )


class IsManagerAgentOrCashier(permissions.BasePermission):
    """Customers: a cashier serves them, so he needs to find and add them."""

    def has_permission(self, request, view):
        return (
            request.user and
            request.user.is_authenticated and
            request.user.role in [
                'super_admin',
                'company_admin',
                'manager',
                'agent',
                'cashier',
            ]
        )


class IsManagerOrCashierReadOnly(permissions.BasePermission):
    """Managers manage the catalog; a cashier only reads it."""

    manager_roles = {'super_admin', 'company_admin', 'manager'}

    def has_permission(self, request, view):
        if not request.user or not request.user.is_authenticated:
            return False
        if request.method in permissions.SAFE_METHODS:
            return request.user.role in self.manager_roles | {'cashier'}
        return request.user.role in self.manager_roles


class IsCompanyMember(permissions.BasePermission):
    """Permission for company members"""

    def has_permission(self, request, view):
        return request.user and request.user.is_authenticated

    def has_object_permission(self, request, view, obj):
        if request.user.is_super_admin:
            return True

        # Check if user is a member of the company
        if hasattr(obj, 'company'):
            return obj.company.users.filter(id=request.user.id).exists()

        return False


class IsOwnerOrReadOnly(permissions.BasePermission):
    """Permission to only allow owners to edit"""

    def has_object_permission(self, request, view, obj):
        if request.method in permissions.SAFE_METHODS:
            return True

        # Check if user is owner or super admin
        if request.user.is_super_admin:
            return True

        if hasattr(obj, 'created_by'):
            return obj.created_by == request.user

        if hasattr(obj, 'user'):
            return obj.user == request.user

        return False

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
    """Managers can modify, logistics staff can read."""

    logistics_roles = {
        'super_admin',
        'company_admin',
        'manager',
        'warehouse_worker',
        'driver',
        'agent',
    }
    manager_roles = {'super_admin', 'company_admin', 'manager'}

    def has_permission(self, request, view):
        if not request.user or not request.user.is_authenticated:
            return False
        if request.method in permissions.SAFE_METHODS:
            return request.user.role in self.logistics_roles
        return request.user.role in self.manager_roles


class IsManagerWarehouseAgentReadOnly(permissions.BasePermission):
    """Managers can modify, warehouse staff and agents can read."""

    readable_roles = {
        'super_admin',
        'company_admin',
        'manager',
        'warehouse_worker',
        'agent',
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

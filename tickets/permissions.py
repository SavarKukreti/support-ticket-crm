from rest_framework.permissions import SAFE_METHODS, BasePermission


class IsAdminRole(BasePermission):
    message = "Admin role required."

    def has_permission(self, request, view):
        return bool(request.user and request.user.is_authenticated and request.user.is_admin_role)


class IsStaffRole(BasePermission):
    """Agents and admins."""

    message = "Agent or admin role required."

    def has_permission(self, request, view):
        return bool(request.user and request.user.is_authenticated and request.user.is_staff_role)


class ReadAnyWriteAdmin(BasePermission):
    """Any signed-in user can read; only admins can write (categories, tags)."""

    def has_permission(self, request, view):
        if not (request.user and request.user.is_authenticated):
            return False
        return request.method in SAFE_METHODS or request.user.is_admin_role


class ReadStaffWriteAdmin(BasePermission):
    """Agents and admins can read; only admins can write (SLA policies)."""

    def has_permission(self, request, view):
        user = request.user
        if not (user and user.is_authenticated and user.is_staff_role):
            return False
        return request.method in SAFE_METHODS or user.is_admin_role


class TicketPermission(BasePermission):
    """Object-level rules for tickets.

    - Admin: everything.
    - Agent: read and update any ticket; cannot delete.
    - Customer: only their own tickets; may edit while the ticket is still open; cannot delete.

    Queryset scoping in the view already hides other customers' tickets (404); this class
    is the second line of defence and covers actions that are not plain reads.
    """

    def has_permission(self, request, view):
        if not (request.user and request.user.is_authenticated):
            return False
        if view.action == "destroy":
            return request.user.is_admin_role
        return True

    def has_object_permission(self, request, view, obj):
        user = request.user
        if user.is_admin_role:
            return True
        if user.is_agent_role:
            return view.action != "destroy"
        if obj.customer_id != user.pk:
            return False
        if request.method in SAFE_METHODS or view.action in {"comments", "transition"}:
            return True
        if view.action in {"update", "partial_update"}:
            return obj.is_open
        return False

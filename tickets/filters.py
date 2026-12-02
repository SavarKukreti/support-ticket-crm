import django_filters

from . import querysets
from .models import Priority, Status, Ticket


class TicketFilter(django_filters.FilterSet):
    q = django_filters.CharFilter(method="filter_q", label="Full-text search (or #id)")
    status = django_filters.MultipleChoiceFilter(choices=Status.choices)
    priority = django_filters.MultipleChoiceFilter(choices=Priority.choices)
    assignee = django_filters.CharFilter(method="filter_assignee", label="User id, 'me' or 'none'")
    customer = django_filters.NumberFilter(field_name="customer_id")
    category = django_filters.NumberFilter(field_name="category_id")
    tag = django_filters.CharFilter(field_name="tags__name")
    sla = django_filters.ChoiceFilter(
        method="filter_sla",
        choices=[("breached", "Breached"), ("at_risk", "At risk"), ("on_track", "On track")],
    )
    created_after = django_filters.IsoDateTimeFilter(field_name="created_at", lookup_expr="gte")
    created_before = django_filters.IsoDateTimeFilter(field_name="created_at", lookup_expr="lt")

    class Meta:
        model = Ticket
        fields = []

    def filter_q(self, qs, name, value):
        return querysets.search(qs, value)

    def filter_assignee(self, qs, name, value):
        if value == "me":
            return qs.filter(assignee=self.request.user)
        if value == "none":
            return qs.filter(assignee__isnull=True)
        if value.isdigit():
            return qs.filter(assignee_id=int(value))
        return qs.none()

    def filter_sla(self, qs, name, value):
        return querysets.sla_filter(qs, value)

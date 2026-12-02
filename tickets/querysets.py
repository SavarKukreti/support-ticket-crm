"""Shared ticket querysets: role scoping, list optimisation, search and SLA filters.

Both the REST API and the HTMX views go through these, so they get the same
permissions and the same query plan.
"""

from django.contrib.postgres.search import SearchQuery
from django.db.models import DateTimeField, Q, QuerySet
from django.db.models.expressions import RawSQL
from django.utils import timezone

from .models import Ticket, TicketEvent

LIST_RELATED = ("customer", "assignee", "category")


def visible_tickets(user) -> QuerySet[Ticket]:
    qs = Ticket.objects.all()
    if user.is_customer_role:
        qs = qs.filter(customer=user)
    return qs


def optimise_for_list(qs: QuerySet[Ticket]) -> QuerySet[Ticket]:
    """One query for tickets + their FKs, one for all their tags. No N+1."""
    return qs.select_related(*LIST_RELATED).prefetch_related("tags").defer("description", "search_vector")


def search(qs: QuerySet[Ticket], term: str) -> QuerySet[Ticket]:
    term = (term or "").strip()
    if not term:
        return qs
    if term.lstrip("#").isdigit():
        return qs.filter(pk=int(term.lstrip("#")))
    # websearch syntax: "quoted phrase", -exclude, or. Uses the GIN index on search_vector.
    return qs.filter(search_vector=SearchQuery(term, search_type="websearch", config="english"))


def breached_q(now=None) -> Q:
    now = now or timezone.now()
    active = Q(status__in=Ticket.OPEN_STATUSES)
    late_resolution = Q(resolution_due__lt=now)
    late_first_response = Q(first_responded_at__isnull=True, first_response_due__lt=now)
    return active & (late_resolution | late_first_response)


def with_risk_point(qs: QuerySet[Ticket]) -> QuerySet[Ticket]:
    """Alias the moment a ticket enters the last 20% of its resolution window."""
    return qs.alias(
        risk_point=RawSQL(
            '"tickets_ticket"."resolution_due"'
            ' - ("tickets_ticket"."resolution_due" - "tickets_ticket"."created_at") * 0.2',
            [],
            output_field=DateTimeField(),
        )
    )


def sla_filter(qs: QuerySet[Ticket], value: str) -> QuerySet[Ticket]:
    now = timezone.now()
    if value == "breached":
        return qs.filter(breached_q(now))
    active_not_breached = qs.filter(status__in=Ticket.OPEN_STATUSES).exclude(breached_q(now))
    if value == "at_risk":
        return with_risk_point(active_not_breached).filter(risk_point__lte=now)
    if value == "on_track":
        return with_risk_point(active_not_breached).filter(risk_point__gt=now)
    return qs


def visible_events(ticket: Ticket, user) -> QuerySet[TicketEvent]:
    """Audit log for a ticket. Customers never learn that an internal note exists."""
    events = TicketEvent.objects.filter(ticket=ticket).select_related("actor")
    if user.is_customer_role:
        events = events.exclude(action=TicketEvent.Action.COMMENTED, to_value="internal")
    return events

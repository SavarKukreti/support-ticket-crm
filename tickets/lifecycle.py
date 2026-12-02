"""Ticket lifecycle: the state machine plus every write that must leave an audit event.

Views and serializers call these functions instead of mutating tickets directly, so the
rules (who may do what, which timestamps move, what gets logged) live in one place.
"""

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from accounts.models import User

from . import sla
from .models import Comment, Status, Ticket, TicketEvent

TRANSITIONS: dict[str, set[str]] = {
    Status.OPEN: {Status.IN_PROGRESS, Status.PENDING, Status.RESOLVED, Status.CLOSED},
    Status.IN_PROGRESS: {Status.OPEN, Status.PENDING, Status.RESOLVED, Status.CLOSED},
    Status.PENDING: {Status.IN_PROGRESS, Status.RESOLVED, Status.CLOSED},
    Status.RESOLVED: {Status.CLOSED, Status.OPEN},
    Status.CLOSED: {Status.OPEN},
}

# Customers may only confirm a fix or reopen.
CUSTOMER_TRANSITIONS: dict[str, set[str]] = {
    Status.RESOLVED: {Status.CLOSED, Status.OPEN},
    Status.CLOSED: {Status.OPEN},
    Status.PENDING: {Status.OPEN},
}


def allowed_transitions(ticket: Ticket, user: User) -> list[str]:
    table = TRANSITIONS if user.is_staff_role else CUSTOMER_TRANSITIONS
    targets = table.get(ticket.status, set())
    return [s for s in Status.values if s in targets]


def _log(ticket: Ticket, actor: User | None, action: str, from_value="", to_value="") -> TicketEvent:
    return TicketEvent.objects.create(
        ticket=ticket, actor=actor, action=action, from_value=str(from_value or ""), to_value=str(to_value or "")
    )


@transaction.atomic
def create_ticket(*, actor: User, tags=(), **fields) -> Ticket:
    if actor.is_customer_role:
        fields["customer"] = actor
        fields.pop("assignee", None)
    ticket = Ticket(**fields)
    ticket.created_at = timezone.now()
    sla.stamp_due_dates(ticket, start=ticket.created_at)
    ticket.save()
    if tags:
        ticket.tags.set(tags)
    _log(ticket, actor, TicketEvent.Action.CREATED, to_value=ticket.status)
    return ticket


@transaction.atomic
def transition(ticket: Ticket, to_status: str, actor: User) -> Ticket:
    if to_status not in Status.values:
        raise ValidationError(f"Unknown status '{to_status}'.")
    if to_status == ticket.status:
        return ticket
    if actor.is_customer_role and ticket.customer_id != actor.pk:
        raise PermissionDenied("You can only change your own tickets.")
    if to_status not in allowed_transitions(ticket, actor):
        raise ValidationError(f"Cannot move ticket from '{ticket.status}' to '{to_status}'.")

    now = timezone.now()
    previous = ticket.status
    ticket.status = to_status
    if to_status == Status.RESOLVED:
        ticket.resolved_at = now
    elif to_status == Status.CLOSED:
        ticket.closed_at = now
        ticket.resolved_at = ticket.resolved_at or now
    elif to_status == Status.OPEN and previous in (Status.RESOLVED, Status.CLOSED):
        # Reopen: the resolution clock restarts from now.
        ticket.resolved_at = None
        ticket.closed_at = None
        first_response_due = ticket.first_response_due
        sla.stamp_due_dates(ticket, start=now)
        ticket.first_response_due = first_response_due  # first-response target is not reset
    if to_status == Status.IN_PROGRESS and actor.is_staff_role and ticket.assignee_id is None:
        ticket.assignee = actor
    ticket.save()
    _log(ticket, actor, TicketEvent.Action.STATUS, previous, to_status)
    return ticket


@transaction.atomic
def assign(ticket: Ticket, assignee: User | None, actor: User) -> Ticket:
    if not actor.is_staff_role:
        raise PermissionDenied("Only agents and admins can assign tickets.")
    if assignee is not None and not assignee.is_staff_role:
        raise ValidationError("Tickets can only be assigned to agents or admins.")
    previous = ticket.assignee
    if previous == assignee:
        return ticket
    ticket.assignee = assignee
    ticket.save(update_fields=["assignee", "updated_at"])
    _log(ticket, actor, TicketEvent.Action.ASSIGNED, previous or "", assignee or "")
    return ticket


@transaction.atomic
def change_priority(ticket: Ticket, priority: str, actor: User) -> Ticket:
    if not actor.is_staff_role:
        raise PermissionDenied("Only agents and admins can change priority.")
    if priority == ticket.priority:
        return ticket
    previous = ticket.priority
    ticket.priority = priority
    # Re-derive targets from the original creation time under the new policy.
    first_responded = ticket.first_responded_at
    sla.stamp_due_dates(ticket, start=ticket.created_at)
    ticket.first_responded_at = first_responded
    ticket.save()
    _log(ticket, actor, TicketEvent.Action.PRIORITY, previous, priority)
    return ticket


@transaction.atomic
def add_comment(ticket: Ticket, author: User, body: str, is_internal: bool = False) -> Comment:
    if author.is_customer_role:
        if ticket.customer_id != author.pk:
            raise PermissionDenied("You can only comment on your own tickets.")
        is_internal = False
    comment = Comment.objects.create(ticket=ticket, author=author, body=body, is_internal=is_internal)

    update_fields = ["updated_at"]
    # First public reply from support stops the first-response clock.
    if author.is_staff_role and not is_internal and ticket.first_responded_at is None:
        ticket.first_responded_at = comment.created_at
        update_fields.append("first_responded_at")
    # A customer reply on a ticket waiting for them puts it back in the queue.
    if author.is_customer_role and ticket.status == Status.PENDING:
        _log(ticket, author, TicketEvent.Action.STATUS, Status.PENDING, Status.OPEN)
        ticket.status = Status.OPEN
        update_fields.append("status")
    ticket.save(update_fields=update_fields)
    _log(ticket, author, TicketEvent.Action.COMMENTED, to_value="internal" if is_internal else "public")
    return comment

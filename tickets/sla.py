"""SLA due-date stamping and status evaluation."""

from datetime import datetime, timedelta
from enum import StrEnum

from django.utils import timezone

from .models import SLAPolicy, Ticket

AT_RISK_FRACTION = 0.2  # last 20% of the window counts as "at risk"


class SLAState(StrEnum):
    ON_TRACK = "on_track"
    AT_RISK = "at_risk"
    BREACHED = "breached"
    MET = "met"
    NONE = "none"


def stamp_due_dates(ticket: Ticket, start: datetime | None = None) -> None:
    """Set first-response and resolution deadlines from the ticket's priority policy."""
    policy = SLAPolicy.objects.filter(priority=ticket.priority).first()
    if policy is None:
        ticket.first_response_due = None
        ticket.resolution_due = None
        return
    start = start or ticket.created_at or timezone.now()
    ticket.first_response_due = start + timedelta(minutes=policy.first_response_minutes)
    ticket.resolution_due = start + timedelta(minutes=policy.resolution_minutes)


def _window_state(start: datetime, due: datetime | None, done_at: datetime | None, now: datetime) -> SLAState:
    if due is None:
        return SLAState.NONE
    if done_at is not None:
        return SLAState.MET if done_at <= due else SLAState.BREACHED
    if now > due:
        return SLAState.BREACHED
    window = (due - start).total_seconds()
    if window > 0 and (due - now).total_seconds() <= window * AT_RISK_FRACTION:
        return SLAState.AT_RISK
    return SLAState.ON_TRACK


def first_response_state(ticket: Ticket, now: datetime | None = None) -> SLAState:
    return _window_state(ticket.created_at, ticket.first_response_due, ticket.first_responded_at, now or timezone.now())


def resolution_state(ticket: Ticket, now: datetime | None = None) -> SLAState:
    return _window_state(ticket.created_at, ticket.resolution_due, ticket.resolved_at, now or timezone.now())


def overall_state(ticket: Ticket, now: datetime | None = None) -> SLAState:
    """Worst of the two windows; a met resolution wins once the ticket is resolved."""
    now = now or timezone.now()
    states = {first_response_state(ticket, now), resolution_state(ticket, now)}
    for state in (SLAState.BREACHED, SLAState.AT_RISK, SLAState.ON_TRACK, SLAState.MET):
        if state in states:
            return state
    return SLAState.NONE

from django import template

from tickets import sla

register = template.Library()

STATUS_CLASS = {
    "open": "text-bg-primary",
    "in_progress": "text-bg-info",
    "pending": "text-bg-warning",
    "resolved": "text-bg-success",
    "closed": "text-bg-secondary",
}
PRIORITY_CLASS = {
    "low": "text-bg-light border",
    "medium": "text-bg-secondary",
    "high": "text-bg-warning",
    "urgent": "text-bg-danger",
}
SLA_CLASS = {
    "breached": "text-bg-danger",
    "at_risk": "text-bg-warning",
    "on_track": "text-bg-success",
    "met": "text-bg-light border",
    "none": "text-bg-light border",
}
SLA_LABEL = {
    "breached": "Breached",
    "at_risk": "At risk",
    "on_track": "On track",
    "met": "Met",
    "none": "No SLA",
}


@register.filter
def status_class(value):
    return STATUS_CLASS.get(value, "text-bg-light")


@register.filter
def priority_class(value):
    return PRIORITY_CLASS.get(value, "text-bg-light")


@register.filter
def sla_state(ticket):
    return sla.overall_state(ticket)


@register.filter
def first_response_state(ticket):
    return sla.first_response_state(ticket)


@register.filter
def resolution_state(ticket):
    return sla.resolution_state(ticket)


@register.filter
def sla_class(state):
    return SLA_CLASS.get(str(state), "text-bg-light")


@register.filter
def sla_label(state):
    return SLA_LABEL.get(str(state), str(state))

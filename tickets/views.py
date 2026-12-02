"""Server-rendered UI. HTMX requests get partials; normal requests get full pages."""

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.http import HttpResponse, QueryDict
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from . import lifecycle, querysets
from .filters import TicketFilter
from .forms import CommentForm, TicketForm
from .models import Category, Comment, Priority, Status, Ticket

User = get_user_model()
PAGE_SIZE = 25


def is_htmx(request) -> bool:
    return request.headers.get("HX-Request") == "true"


def _non_empty(params: QueryDict) -> QueryDict:
    """Drop blank values: the filter form sends every select, including "Any" ("")."""
    cleaned = QueryDict(mutable=True)
    for key, values in params.lists():
        values = [v for v in values if v.strip()]
        if values:
            cleaned.setlist(key, values)
    return cleaned


def _visible_ticket(request, pk) -> Ticket:
    qs = querysets.visible_tickets(request.user).select_related(*querysets.LIST_RELATED).prefetch_related("tags")
    return get_object_or_404(qs, pk=pk)


@login_required
def ticket_list(request):
    base = querysets.optimise_for_list(querysets.visible_tickets(request.user))
    params = _non_empty(request.GET)
    ticket_filter = TicketFilter(params, queryset=base, request=request)
    qs = ticket_filter.qs.order_by("-created_at", "-id")
    page = Paginator(qs, PAGE_SIZE).get_page(params.get("page"))

    params.pop("page", None)
    context = {
        "page": page,
        "querystring": params.urlencode(),
        "filters": params,
        "filter_errors": ticket_filter.errors,
    }
    if is_htmx(request) and request.headers.get("HX-Target") == "ticket-table":
        return render(request, "tickets/_table.html", context)

    context.update(
        statuses=Status.choices,
        priorities=Priority.choices,
        agents=User.objects.filter(role__in=[User.Role.AGENT, User.Role.ADMIN], is_active=True).order_by("username")
        if request.user.is_staff_role
        else [],
        categories=Category.objects.all(),
    )
    return render(request, "tickets/list.html", context)


@login_required
def ticket_create(request):
    form = TicketForm(request.POST or None, user=request.user)
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        fields = {k: data[k] for k in ("subject", "description", "priority", "category")}
        if request.user.is_staff_role:
            fields["customer"] = data["customer"]
        ticket = lifecycle.create_ticket(actor=request.user, tags=data.get("tags") or (), **fields)
        messages.success(request, f"Ticket #{ticket.pk} created.")
        return redirect("ticket-detail", pk=ticket.pk)
    return render(request, "tickets/form.html", {"form": form})


def _detail_context(request, ticket):
    comments = Comment.objects.filter(ticket=ticket).select_related("author")
    if request.user.is_customer_role:
        comments = comments.filter(is_internal=False)
    return {
        "ticket": ticket,
        "comments": comments,
        "events": querysets.visible_events(ticket, request.user).order_by("-created_at", "-id")[:20],
        "transitions": [(s, Status(s).label) for s in lifecycle.allowed_transitions(ticket, request.user)],
        "agents": User.objects.filter(role__in=[User.Role.AGENT, User.Role.ADMIN], is_active=True).order_by("username")
        if request.user.is_staff_role
        else [],
        "priorities": Priority.choices,
        "comment_form": CommentForm(),
    }


@login_required
def ticket_detail(request, pk):
    ticket = _visible_ticket(request, pk)
    return render(request, "tickets/detail.html", _detail_context(request, ticket))


def _panel_response(request, ticket, error: str | None = None):
    ticket = _visible_ticket(request, ticket.pk)
    context = _detail_context(request, ticket)
    context["panel_error"] = error
    return render(request, "tickets/_panel.html", context)


@login_required
@require_POST
def ticket_transition(request, pk):
    ticket = _visible_ticket(request, pk)
    try:
        lifecycle.transition(ticket, request.POST.get("status", ""), request.user)
        error = None
    except (ValidationError, PermissionDenied) as exc:
        error = "; ".join(getattr(exc, "messages", [str(exc)]))
    return _panel_response(request, ticket, error)


@login_required
@require_POST
def ticket_assign(request, pk):
    if not request.user.is_staff_role:
        raise PermissionDenied
    ticket = _visible_ticket(request, pk)
    assignee_id = request.POST.get("assignee") or None
    assignee = get_object_or_404(User, pk=assignee_id) if assignee_id else None
    try:
        lifecycle.assign(ticket, assignee, request.user)
        error = None
    except ValidationError as exc:
        error = "; ".join(exc.messages)
    return _panel_response(request, ticket, error)


@login_required
@require_POST
def ticket_priority(request, pk):
    if not request.user.is_staff_role:
        raise PermissionDenied
    ticket = _visible_ticket(request, pk)
    priority = request.POST.get("priority", "")
    if priority not in Priority.values:
        return _panel_response(request, ticket, "Unknown priority.")
    lifecycle.change_priority(ticket, priority, request.user)
    return _panel_response(request, ticket)


@login_required
@require_POST
def ticket_comment(request, pk):
    ticket = _visible_ticket(request, pk)
    form = CommentForm(request.POST)
    if not form.is_valid():
        return HttpResponse(status=422)
    comment = lifecycle.add_comment(
        ticket, request.user, form.cleaned_data["body"], form.cleaned_data["is_internal"] and request.user.is_staff_role
    )
    response = render(request, "tickets/_comment.html", {"comment": comment})
    # Status / SLA may have moved (first response, customer reply on pending): refresh the panel.
    response["HX-Trigger"] = "ticket-changed"
    return response


@login_required
def ticket_panel(request, pk):
    ticket = _visible_ticket(request, pk)
    return _panel_response(request, ticket)

from datetime import timedelta

from django.db.models import Avg, Count, DurationField, ExpressionWrapper, F, Q
from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.pagination import PageNumberPagination
from rest_framework.response import Response

from . import lifecycle, querysets
from .filters import TicketFilter
from .models import Category, Comment, SLAPolicy, Tag, Ticket
from .permissions import IsStaffRole, ReadAnyWriteAdmin, ReadStaffWriteAdmin, TicketPermission
from .serializers import (
    AssignSerializer,
    CategorySerializer,
    CommentSerializer,
    SLAPolicySerializer,
    TagSerializer,
    TicketDetailSerializer,
    TicketEventSerializer,
    TicketListSerializer,
    TicketWriteSerializer,
    TransitionSerializer,
)


class StandardPagination(PageNumberPagination):
    page_size = 25
    page_size_query_param = "page_size"
    max_page_size = 100


class TicketViewSet(viewsets.ModelViewSet):
    """Tickets, scoped by role. Customers only ever see their own."""

    permission_classes = [TicketPermission]
    filterset_class = TicketFilter
    pagination_class = StandardPagination
    ordering_fields = ["created_at", "updated_at", "priority", "status", "resolution_due", "id"]
    ordering = ["-created_at", "-id"]

    queryset = Ticket.objects.none()  # lets schema generation introspect the model

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return Ticket.objects.none()
        qs = querysets.visible_tickets(self.request.user)
        if self.action in {"list", "sla_breaches"}:
            return querysets.optimise_for_list(qs)
        if self.action in {"retrieve", "update", "partial_update"}:
            return qs.select_related(*querysets.LIST_RELATED).prefetch_related("tags")
        return qs

    def get_serializer_class(self):
        if self.action in {"list", "sla_breaches"}:
            return TicketListSerializer
        if self.action in {"create", "update", "partial_update"}:
            return TicketWriteSerializer
        return TicketDetailSerializer

    def _detail(self, ticket: Ticket, status_code=status.HTTP_200_OK) -> Response:
        ticket = Ticket.objects.select_related(*querysets.LIST_RELATED).prefetch_related("tags").get(pk=ticket.pk)
        return Response(TicketDetailSerializer(ticket, context=self.get_serializer_context()).data, status=status_code)

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        ticket = serializer.save()
        return self._detail(ticket, status.HTTP_201_CREATED)

    def update(self, request, *args, **kwargs):
        partial = kwargs.pop("partial", False)
        ticket = self.get_object()
        serializer = self.get_serializer(ticket, data=request.data, partial=partial)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return self._detail(ticket)

    @extend_schema(request=AssignSerializer, responses=TicketDetailSerializer)
    @action(detail=True, methods=["post"], permission_classes=[IsStaffRole, TicketPermission])
    def assign(self, request, pk=None):
        ticket = self.get_object()
        serializer = AssignSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        lifecycle.assign(ticket, serializer.validated_data["assignee"], request.user)
        return self._detail(ticket)

    @extend_schema(request=TransitionSerializer, responses=TicketDetailSerializer)
    @action(detail=True, methods=["post"])
    def transition(self, request, pk=None):
        ticket = self.get_object()
        serializer = TransitionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        lifecycle.transition(ticket, serializer.validated_data["status"], request.user)
        return self._detail(ticket)

    @extend_schema(methods=["GET"], responses=CommentSerializer(many=True))
    @extend_schema(methods=["POST"], request=CommentSerializer, responses=CommentSerializer)
    @action(detail=True, methods=["get", "post"])
    def comments(self, request, pk=None):
        ticket = self.get_object()
        if request.method == "POST":
            serializer = CommentSerializer(data=request.data)
            serializer.is_valid(raise_exception=True)
            comment = lifecycle.add_comment(
                ticket,
                request.user,
                serializer.validated_data["body"],
                serializer.validated_data.get("is_internal", False),
            )
            return Response(CommentSerializer(comment).data, status=status.HTTP_201_CREATED)
        comments = Comment.objects.filter(ticket=ticket).select_related("author")
        if request.user.is_customer_role:
            comments = comments.filter(is_internal=False)
        return Response(CommentSerializer(comments, many=True).data)

    @extend_schema(responses=TicketEventSerializer(many=True))
    @action(detail=True, methods=["get"])
    def history(self, request, pk=None):
        ticket = self.get_object()
        events = querysets.visible_events(ticket, request.user)
        return Response(TicketEventSerializer(events, many=True).data)

    @action(detail=False, methods=["get"])
    def stats(self, request):
        """Counts by status and priority, SLA breaches, and mean resolution time."""
        qs = self.filter_queryset(querysets.visible_tickets(request.user))
        now = timezone.now()
        by_status = dict(qs.order_by().values_list("status").annotate(n=Count("id")))
        by_priority = dict(qs.order_by().values_list("priority").annotate(n=Count("id")))
        totals = qs.aggregate(
            total=Count("id"),
            open=Count("id", filter=Q(status__in=Ticket.OPEN_STATUSES)),
            unassigned=Count("id", filter=Q(status__in=Ticket.OPEN_STATUSES, assignee__isnull=True)),
            breached=Count("id", filter=querysets.breached_q(now)),
            avg_resolution=Avg(
                ExpressionWrapper(F("resolved_at") - F("created_at"), output_field=DurationField()),
                filter=Q(resolved_at__isnull=False),
            ),
        )
        avg: timedelta | None = totals.pop("avg_resolution")
        totals["avg_resolution_hours"] = round(avg.total_seconds() / 3600, 2) if avg else None
        return Response({**totals, "by_status": by_status, "by_priority": by_priority})

    @action(detail=False, methods=["get"], url_path="sla-breaches", permission_classes=[IsStaffRole])
    def sla_breaches(self, request):
        """Active tickets past a first-response or resolution deadline, most overdue first."""
        qs = self.filter_queryset(self.get_queryset()).filter(querysets.breached_q()).order_by("resolution_due", "id")
        page = self.paginate_queryset(qs)
        return self.get_paginated_response(TicketListSerializer(page, many=True).data)


class CategoryViewSet(viewsets.ModelViewSet):
    queryset = Category.objects.all()
    serializer_class = CategorySerializer
    permission_classes = [ReadAnyWriteAdmin]
    pagination_class = None


class TagViewSet(viewsets.ModelViewSet):
    queryset = Tag.objects.all()
    serializer_class = TagSerializer
    permission_classes = [ReadAnyWriteAdmin]
    pagination_class = None


class SLAPolicyViewSet(viewsets.ModelViewSet):
    queryset = SLAPolicy.objects.all()
    serializer_class = SLAPolicySerializer
    permission_classes = [ReadStaffWriteAdmin]
    pagination_class = None


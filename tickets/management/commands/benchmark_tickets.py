"""Measure the ticket-list endpoint before and after the query/index work.

"Before" reproduces the unoptimised version faithfully:
  * the list queryset has no select_related / prefetch_related (N+1 per row for customer,
    assignee, category and tags),
  * search is ILIKE '%term%' on subject and description,
  * the composite and GIN indexes are dropped inside a transaction that is rolled back
    afterwards (Postgres DDL is transactional, so nothing is lost).
"After" is the production code path.

Both go through the real DRF view, serializer and paginator, timed end to end.

    python manage.py benchmark_tickets --runs 20
    python manage.py benchmark_tickets --rtt-ms 1   # model app -> RDS network latency

A local Unix-socket database answers in microseconds, which hides most of the N+1 cost.
On EC2 -> RDS every query also pays a network round trip (typically 0.5-2 ms in the same
AZ). --rtt-ms adds that delay to every query so the effect of query count is visible
locally. Results printed with --rtt-ms are a model, and the output says so.

Dropping indexes takes an exclusive lock on tickets_ticket for the duration of the
"before" run: run this against a dev database, not production.
"""

import statistics
import time
from contextlib import ExitStack

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction
from django.db.models import Q
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIRequestFactory, force_authenticate

from tickets import querysets
from tickets.api import TicketViewSet
from tickets.models import Ticket

User = get_user_model()

INDEXES_UNDER_TEST = [
    "ticket_status_prio_created",
    "ticket_assignee_status",
    "ticket_customer_created",
    "ticket_status_res_due",
    "ticket_created_id",
    "ticket_search_gin",
]


class NaiveTicketViewSet(TicketViewSet):
    """The list endpoint as it looked before optimisation."""

    def get_queryset(self):
        return querysets.visible_tickets(self.request.user)

    def filter_queryset(self, queryset):
        term = self.request.query_params.get("q")
        if term:
            queryset = queryset.filter(Q(subject__icontains=term) | Q(description__icontains=term))
            params = self.request.query_params.copy()
            params.pop("q")
            self.request._request.GET = params  # let the remaining filters run as usual
        return super().filter_queryset(queryset)


class Command(BaseCommand):
    help = "Benchmark /api/tickets/ list: naive (N+1, ILIKE, no indexes) vs optimised."

    def add_arguments(self, parser):
        parser.add_argument("--runs", type=int, default=15)
        parser.add_argument("--warmup", type=int, default=3)
        parser.add_argument("--search", default="invoice", help="Search term for the search scenario.")
        parser.add_argument("--rtt-ms", type=float, default=0.0,
                            help="Simulated DB network round trip added to every query (0 = off).")
        parser.add_argument("--explain", action="store_true", help="Print EXPLAIN ANALYZE for the search query.")

    def handle(self, *args, **opts):
        count = Ticket.objects.count()
        if count == 0:
            raise CommandError("No tickets. Run: python manage.py seed_tickets")
        agent = User.objects.filter(role=User.Role.AGENT).first() or User.objects.filter(role=User.Role.ADMIN).first()
        if agent is None:
            raise CommandError("Need at least one agent or admin user.")

        scenarios = {
            "queue (page 1)": {},
            "queue (page 40)": {"page": "40"},
            "filter status+priority": {"status": "open", "priority": "high"},
            f"search '{opts['search']}'": {"q": opts["search"]},
            "search + filter": {"q": opts["search"], "status": "open"},
        }

        rtt = opts["rtt_ms"]
        self.stdout.write(f"Dataset: {count:,} tickets · user: {agent.username} ({agent.role}) · "
                          f"{opts['runs']} runs after {opts['warmup']} warm-up"
                          + (f" · simulated DB round trip {rtt} ms/query" if rtt else " · local DB, no added latency")
                          + "\n")

        def add_latency(execute, sql, params, many, context):
            time.sleep(rtt / 1000)
            return execute(sql, params, many, context)

        stack = ExitStack()
        if rtt:
            stack.enter_context(connection.execute_wrapper(add_latency))

        with stack, transaction.atomic():
            with connection.cursor() as cursor:
                for name in INDEXES_UNDER_TEST:
                    cursor.execute(f'DROP INDEX IF EXISTS "{name}"')
            before = {label: self._measure(NaiveTicketViewSet, agent, params, opts) for label, params in scenarios.items()}
            if opts["explain"]:
                self._explain("BEFORE", opts["search"], naive=True)
            transaction.set_rollback(True)  # restores the indexes

        with ExitStack() as stack:
            if rtt:
                stack.enter_context(connection.execute_wrapper(add_latency))
            after = {label: self._measure(TicketViewSet, agent, params, opts) for label, params in scenarios.items()}
        if opts["explain"]:
            self._explain("AFTER", opts["search"], naive=False)

        header = f"{'scenario':<26}{'before ms':>11}{'queries':>9}{'after ms':>11}{'queries':>9}{'speed-up':>10}"
        self.stdout.write(header)
        self.stdout.write("-" * len(header))
        for label in scenarios:
            b_ms, b_q = before[label]
            a_ms, a_q = after[label]
            self.stdout.write(f"{label:<26}{b_ms:>11.1f}{b_q:>9}{a_ms:>11.1f}{a_q:>9}{b_ms / a_ms:>9.1f}x")
        self.stdout.write("\nms = median wall time for the full DRF request (queryset, serializer, pagination).")

    def _measure(self, viewset_cls, user, params, opts):
        view = viewset_cls.as_view({"get": "list"})
        factory = APIRequestFactory(SERVER_NAME="localhost")

        def call():
            request = factory.get("/api/tickets/", params)
            force_authenticate(request, user=user)
            response = view(request)
            response.render()
            if response.status_code != 200:
                raise CommandError(f"{viewset_cls.__name__} {params} -> {response.status_code}: {response.content[:300]}")
            return response

        for _ in range(opts["warmup"]):
            call()
        timings = []
        for _ in range(opts["runs"]):
            start = time.perf_counter()
            call()
            timings.append((time.perf_counter() - start) * 1000)
        with CaptureQueriesContext(connection) as ctx:
            call()
        return statistics.median(timings), len(ctx.captured_queries)

    def _explain(self, label, term, naive):
        if naive:
            sql = (
                "SELECT id FROM tickets_ticket WHERE subject ILIKE %s OR description ILIKE %s "
                "ORDER BY created_at DESC, id DESC LIMIT 25"
            )
            args = [f"%{term}%", f"%{term}%"]
        else:
            sql = (
                "SELECT id FROM tickets_ticket WHERE search_vector @@ websearch_to_tsquery('english', %s) "
                "ORDER BY created_at DESC, id DESC LIMIT 25"
            )
            args = [term]
        with connection.cursor() as cursor:
            cursor.execute("EXPLAIN (ANALYZE, BUFFERS) " + sql, args)
            plan = "\n".join(row[0] for row in cursor.fetchall())
        self.stdout.write(f"\n== {label}: search plan ==\n{plan}\n")

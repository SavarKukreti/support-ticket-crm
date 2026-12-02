"""Seed a realistic dataset: users of every role, categories, tags and N tickets with
comments, audit events and SLA timestamps. Uses bulk inserts, so 50K tickets take seconds.

    python manage.py seed_tickets --tickets 50000
"""

import os
import random
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand
from django.db import connection, transaction
from django.utils import timezone

from tickets.models import Category, Comment, Priority, SLAPolicy, Status, Tag, Ticket, TicketEvent

User = get_user_model()

CATEGORIES = ["Billing", "Login & access", "Mobile app", "Integrations", "Performance", "Data export", "Notifications", "Account settings"]
TAGS = ["refund", "invoice", "sso", "2fa", "ios", "android", "api", "webhook", "slow", "timeout", "csv", "email",
        "sms", "password", "upgrade", "downgrade", "bug", "feature-request", "outage", "onboarding"]
PRODUCTS = ["dashboard", "mobile app", "billing page", "API", "webhook", "CSV export", "invoice PDF", "SSO login",
            "notification emails", "admin console", "reports module", "search", "calendar sync", "Slack integration"]
PROBLEMS = ["keeps timing out", "shows a blank screen", "returns a 500 error", "is very slow", "charged me twice",
            "will not load", "logs me out randomly", "sends duplicate messages", "is missing data", "crashes on startup",
            "rejects my password", "shows the wrong currency", "never arrives", "fails with a permissions error"]
OPENERS = ["Hi team,", "Hello,", "Good morning,", "Urgent:", "Hi there,", "Quick question:"]
DETAILS = [
    "This started after the latest update.", "It happens on both Chrome and Safari.",
    "Our whole team is affected.", "I already tried clearing the cache.", "We are on the enterprise plan.",
    "The error code is E{code}.", "It worked fine last week.", "This is blocking our month-end close.",
    "Screenshots are attached to the previous ticket.", "Please escalate if possible.",
    "We see it roughly {n} times a day.", "Only users in the EU region seem affected.",
]
REPLIES = ["Thanks for reporting this, we are looking into it.", "Could you share the request ID?",
           "We have deployed a fix, can you confirm?", "Still happening on our side.",
           "Escalated to engineering.", "That solved it, thank you!", "Can you try again now?"]

PRIORITY_WEIGHTS = {Priority.LOW: 30, Priority.MEDIUM: 45, Priority.HIGH: 18, Priority.URGENT: 7}
STATUS_WEIGHTS = {Status.OPEN: 15, Status.IN_PROGRESS: 12, Status.PENDING: 8, Status.RESOLVED: 25, Status.CLOSED: 40}
DEFAULT_PASSWORD = os.getenv("SEED_PASSWORD", "demo-pass-123")  # dev data only


class Command(BaseCommand):
    help = "Seed users, categories, tags and tickets (default 50,000)."

    def add_arguments(self, parser):
        parser.add_argument("--tickets", type=int, default=50_000)
        parser.add_argument("--customers", type=int, default=2_000)
        parser.add_argument("--agents", type=int, default=12)
        parser.add_argument("--batch", type=int, default=5_000)
        parser.add_argument("--seed", type=int, default=42)
        parser.add_argument("--flush", action="store_true", help="Delete existing tickets and seeded users first.")

    def handle(self, *args, **opts):
        rng = random.Random(opts["seed"])
        if opts["flush"]:
            self._flush()

        password_hash = self._hash(DEFAULT_PASSWORD)
        admin, agents, customers = self._users(opts["agents"], opts["customers"], password_hash)
        categories = [Category.objects.get_or_create(name=n)[0] for n in CATEGORIES]
        tags = [Tag.objects.get_or_create(name=n)[0] for n in TAGS]
        policies = {p.priority: p for p in SLAPolicy.objects.all()}

        total, batch = opts["tickets"], opts["batch"]
        for start in range(0, total, batch):
            size = min(batch, total - start)
            with transaction.atomic():
                self._batch(rng, size, agents + [admin], customers, categories, tags, policies)
            self.stdout.write(f"  {start + size:,}/{total:,} tickets")

        with connection.cursor() as cursor:
            cursor.execute("ANALYZE tickets_ticket; ANALYZE tickets_ticket_tags; ANALYZE tickets_comment;")
        self.stdout.write(self.style.SUCCESS(
            f"Done: {Ticket.objects.count():,} tickets, {Comment.objects.count():,} comments, "
            f"{User.objects.count():,} users. Seed users share the password from SEED_PASSWORD (see README)."
        ))

    # -- helpers -----------------------------------------------------------------

    def _flush(self):
        self.stdout.write("Flushing tickets and seeded users ...")
        with connection.cursor() as cursor:
            cursor.execute(
                "TRUNCATE tickets_ticketevent, tickets_comment, tickets_ticket_tags, tickets_ticket RESTART IDENTITY CASCADE"
            )
        User.objects.filter(username__startswith="seed_").delete()

    @staticmethod
    def _hash(raw):
        user = User()
        user.set_password(raw)
        return user.password

    def _users(self, n_agents, n_customers, password_hash):
        admin, created = User.objects.get_or_create(
            username="admin",
            defaults={"role": User.Role.ADMIN, "is_staff": True, "is_superuser": True,
                      "first_name": "Ada", "last_name": "Admin", "email": "admin@example.com", "password": password_hash},
        )
        first_names = ["Sam", "Alex", "Priya", "Chen", "Maria", "Omar", "Lena", "Kofi", "Yuki", "Ravi", "Noah", "Ines"]
        last_names = ["Shah", "Lee", "Garcia", "Okafor", "Novak", "Kim", "Silva", "Brown", "Iyer", "Haddad"]

        def build(prefix, role, count):
            existing = set(User.objects.filter(username__startswith=prefix).values_list("username", flat=True))
            new = [
                User(
                    username=f"{prefix}{i}",
                    role=role,
                    first_name=first_names[i % len(first_names)],
                    last_name=last_names[(i * 7) % len(last_names)],
                    email=f"{prefix}{i}@example.com",
                    password=password_hash,
                )
                for i in range(1, count + 1)
                if f"{prefix}{i}" not in existing
            ]
            User.objects.bulk_create(new, batch_size=1000)
            return list(User.objects.filter(username__startswith=prefix, role=role))

        agents = build("seed_agent", User.Role.AGENT, n_agents)
        customers = build("seed_customer", User.Role.CUSTOMER, n_customers)
        return admin, agents, customers

    def _batch(self, rng, size, staff, customers, categories, tags, policies):
        now = timezone.now()
        priorities, p_weights = zip(*PRIORITY_WEIGHTS.items())
        statuses, s_weights = zip(*STATUS_WEIGHTS.items())
        tickets = []
        for _ in range(size):
            priority = rng.choices(priorities, p_weights)[0]
            status = rng.choices(statuses, s_weights)[0]
            created = now - timedelta(minutes=rng.randint(10, 365 * 24 * 60))
            policy = policies.get(priority)
            fr_due = created + timedelta(minutes=policy.first_response_minutes) if policy else None
            res_due = created + timedelta(minutes=policy.resolution_minutes) if policy else None
            fr_window = policy.first_response_minutes if policy else 60
            res_window = policy.resolution_minutes if policy else 1440

            first_responded = None
            if status != Status.OPEN or rng.random() < 0.4:
                # ~85% answered inside the window, the rest late.
                first_responded = created + timedelta(minutes=fr_window * rng.uniform(0.05, 0.95 if rng.random() < 0.85 else 2.0))
                first_responded = min(first_responded, now)
            resolved = closed = None
            if status in (Status.RESOLVED, Status.CLOSED):
                resolved = created + timedelta(minutes=res_window * rng.uniform(0.1, 0.95 if rng.random() < 0.8 else 2.5))
                resolved = min(resolved, now)
                if status == Status.CLOSED:
                    closed = min(resolved + timedelta(hours=rng.randint(1, 72)), now)
            assignee = None if (status == Status.OPEN and rng.random() < 0.6) else rng.choice(staff)

            product, problem = rng.choice(PRODUCTS), rng.choice(PROBLEMS)
            subject = f"{product[0].upper()}{product[1:]} {problem}"
            description = " ".join(
                [rng.choice(OPENERS), f"The {product} {problem}."]
                + [d.format(code=rng.randint(100, 999), n=rng.randint(2, 40)) for d in rng.sample(DETAILS, 3)]
            )
            tickets.append(Ticket(
                subject=subject, description=description, status=status, priority=priority,
                customer=rng.choice(customers), assignee=assignee, category=rng.choice(categories + [None]),
                created_at=created, first_responded_at=first_responded, resolved_at=resolved, closed_at=closed,
                first_response_due=fr_due, resolution_due=res_due,
            ))
        Ticket.objects.bulk_create(tickets, batch_size=1000)

        TagLink = Ticket.tags.through
        links, comments, events = [], [], []
        for ticket in tickets:
            for tag in rng.sample(tags, rng.randint(0, 3)):
                links.append(TagLink(ticket_id=ticket.pk, tag_id=tag.pk))
            events.append(TicketEvent(ticket=ticket, actor=ticket.customer, action=TicketEvent.Action.CREATED,
                                      to_value=Status.OPEN, created_at=ticket.created_at))
            if ticket.first_responded_at:
                author = ticket.assignee or rng.choice(staff)
                comments.append(Comment(ticket=ticket, author=author, body=rng.choice(REPLIES),
                                        created_at=ticket.first_responded_at))
                if rng.random() < 0.5:
                    comments.append(Comment(ticket=ticket, author=ticket.customer, body=rng.choice(REPLIES),
                                            created_at=ticket.first_responded_at + timedelta(hours=1)))
            if ticket.status != Status.OPEN:
                events.append(TicketEvent(ticket=ticket, actor=ticket.assignee, action=TicketEvent.Action.STATUS,
                                          from_value=Status.OPEN, to_value=ticket.status,
                                          created_at=ticket.resolved_at or ticket.first_responded_at or ticket.created_at))
        TagLink.objects.bulk_create(links, batch_size=5000)
        Comment.objects.bulk_create(comments, batch_size=5000)
        TicketEvent.objects.bulk_create(events, batch_size=5000)

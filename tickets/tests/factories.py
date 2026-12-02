import itertools

from django.contrib.auth import get_user_model

from tickets import lifecycle
from tickets.models import Category, Priority, Tag

User = get_user_model()
_seq = itertools.count(1)


def make_user(role="customer", **extra):
    n = next(_seq)
    return User.objects.create_user(username=f"{role}{n}", password="pw-test-123", role=role, **extra)


def make_ticket(customer, actor=None, subject="Printer is on fire", description="Smoke everywhere", **fields):
    fields.setdefault("priority", Priority.MEDIUM)
    return lifecycle.create_ticket(
        actor=actor or customer,
        customer=customer,
        subject=subject,
        description=description,
        **fields,
    )


def make_category(name="Billing"):
    return Category.objects.get_or_create(name=name)[0]


def make_tag(name="bug"):
    return Tag.objects.get_or_create(name=name)[0]

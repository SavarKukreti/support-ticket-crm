from datetime import timedelta

from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase
from django.utils import timezone

from tickets import lifecycle, sla
from tickets.models import Priority, Status, TicketEvent

from .factories import make_ticket, make_user


class LifecycleTests(TestCase):
    def setUp(self):
        self.customer = make_user("customer")
        self.agent = make_user("agent")
        self.ticket = make_ticket(self.customer)

    def test_create_logs_event_and_stamps_sla(self):
        self.assertEqual(self.ticket.status, Status.OPEN)
        self.assertEqual(self.ticket.events.get().action, TicketEvent.Action.CREATED)
        # medium: 8h first response, 72h resolution (data migration defaults)
        self.assertEqual(self.ticket.first_response_due - self.ticket.created_at, timedelta(hours=8))
        self.assertEqual(self.ticket.resolution_due - self.ticket.created_at, timedelta(hours=72))

    def test_agent_full_lifecycle(self):
        lifecycle.transition(self.ticket, Status.IN_PROGRESS, self.agent)
        self.assertEqual(self.ticket.assignee, self.agent, "picking up an unassigned ticket assigns it")
        lifecycle.transition(self.ticket, Status.RESOLVED, self.agent)
        self.assertIsNotNone(self.ticket.resolved_at)
        lifecycle.transition(self.ticket, Status.CLOSED, self.agent)
        self.assertIsNotNone(self.ticket.closed_at)
        self.assertEqual(self.ticket.events.filter(action=TicketEvent.Action.STATUS).count(), 3)

    def test_invalid_transition_rejected(self):
        lifecycle.transition(self.ticket, Status.CLOSED, self.agent)
        with self.assertRaises(ValidationError):
            lifecycle.transition(self.ticket, Status.RESOLVED, self.agent)

    def test_customer_can_only_confirm_or_reopen(self):
        with self.assertRaises(ValidationError):
            lifecycle.transition(self.ticket, Status.RESOLVED, self.customer)
        lifecycle.transition(self.ticket, Status.RESOLVED, self.agent)
        lifecycle.transition(self.ticket, Status.CLOSED, self.customer)
        self.assertEqual(self.ticket.status, Status.CLOSED)

    def test_reopen_resets_resolution_clock(self):
        lifecycle.transition(self.ticket, Status.RESOLVED, self.agent)
        old_due = self.ticket.resolution_due
        lifecycle.transition(self.ticket, Status.OPEN, self.customer)
        self.assertIsNone(self.ticket.resolved_at)
        self.assertGreater(self.ticket.resolution_due, old_due)

    def test_customer_cannot_touch_others_ticket(self):
        stranger = make_user("customer")
        with self.assertRaises(PermissionDenied):
            lifecycle.add_comment(self.ticket, stranger, "hi")

    def test_assign_only_to_staff(self):
        with self.assertRaises(ValidationError):
            lifecycle.assign(self.ticket, self.customer, self.agent)
        with self.assertRaises(PermissionDenied):
            lifecycle.assign(self.ticket, self.agent, self.customer)

    def test_first_public_staff_reply_stops_first_response_clock(self):
        lifecycle.add_comment(self.ticket, self.agent, "internal note", is_internal=True)
        self.assertIsNone(self.ticket.first_responded_at)
        lifecycle.add_comment(self.ticket, self.customer, "any news?")
        self.assertIsNone(self.ticket.first_responded_at)
        lifecycle.add_comment(self.ticket, self.agent, "On it")
        self.assertIsNotNone(self.ticket.first_responded_at)

    def test_customer_reply_reopens_pending(self):
        lifecycle.transition(self.ticket, Status.PENDING, self.agent)
        lifecycle.add_comment(self.ticket, self.customer, "here are the logs")
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.status, Status.OPEN)

    def test_priority_change_restamps_due_dates(self):
        lifecycle.change_priority(self.ticket, Priority.URGENT, self.agent)
        self.assertEqual(self.ticket.resolution_due - self.ticket.created_at, timedelta(hours=4))


class SLAStateTests(TestCase):
    def setUp(self):
        self.customer = make_user("customer")
        self.ticket = make_ticket(self.customer, priority=Priority.URGENT)  # 30 min / 4 h

    def test_on_track_then_at_risk_then_breached(self):
        t0 = self.ticket.created_at
        self.ticket.first_responded_at = t0 + timedelta(minutes=5)
        self.assertEqual(sla.overall_state(self.ticket, now=t0 + timedelta(hours=1)), sla.SLAState.ON_TRACK)
        self.assertEqual(sla.overall_state(self.ticket, now=t0 + timedelta(hours=3, minutes=30)), sla.SLAState.AT_RISK)
        self.assertEqual(sla.overall_state(self.ticket, now=t0 + timedelta(hours=5)), sla.SLAState.BREACHED)

    def test_late_first_response_is_breach(self):
        now = self.ticket.created_at + timedelta(minutes=45)
        self.assertEqual(sla.first_response_state(self.ticket, now=now), sla.SLAState.BREACHED)

    def test_met_when_resolved_in_time(self):
        self.ticket.first_responded_at = self.ticket.created_at + timedelta(minutes=10)
        self.ticket.resolved_at = self.ticket.created_at + timedelta(hours=1)
        self.assertEqual(sla.overall_state(self.ticket, now=timezone.now() + timedelta(days=9)), sla.SLAState.MET)

from django.test import TestCase
from django.urls import reverse

from tickets import lifecycle
from tickets.models import Status

from .factories import make_ticket, make_user


class HtmxViewTests(TestCase):
    def setUp(self):
        self.customer = make_user("customer")
        self.other = make_user("customer")
        self.agent = make_user("agent")
        self.ticket = make_ticket(self.customer, subject="Export button broken")
        make_ticket(self.other, subject="Mobile crash")

    def test_login_required(self):
        resp = self.client.get(reverse("ticket-list"))
        self.assertEqual(resp.status_code, 302)
        self.assertIn(reverse("login"), resp["Location"])

    def test_full_page_vs_partial(self):
        self.client.force_login(self.agent)
        full = self.client.get(reverse("ticket-list"))
        self.assertContains(full, "<html", html=False)
        partial = self.client.get(
            reverse("ticket-list"), {"q": "export"}, HTTP_HX_REQUEST="true", HTTP_HX_TARGET="ticket-table"
        )
        self.assertNotContains(partial, "<html", html=False)
        self.assertContains(partial, "Export button broken")
        self.assertNotContains(partial, "Mobile crash")

    def test_customer_list_is_scoped_and_detail_404s(self):
        self.client.force_login(self.customer)
        resp = self.client.get(reverse("ticket-list"))
        self.assertContains(resp, "Export button broken")
        self.assertNotContains(resp, "Mobile crash")
        other_ticket = self.other.tickets_raised.get()
        self.assertEqual(self.client.get(reverse("ticket-detail", args=[other_ticket.pk])).status_code, 404)

    def test_comment_returns_fragment_and_triggers_refresh(self):
        self.client.force_login(self.agent)
        resp = self.client.post(reverse("ticket-comment", args=[self.ticket.pk]), {"body": "Looking now"},
                                HTTP_HX_REQUEST="true")
        self.assertContains(resp, "Looking now")
        self.assertEqual(resp["HX-Trigger"], "ticket-changed")
        self.ticket.refresh_from_db()
        self.assertIsNotNone(self.ticket.first_responded_at)

    def test_transition_panel(self):
        self.client.force_login(self.agent)
        resp = self.client.post(reverse("ticket-transition", args=[self.ticket.pk]), {"status": "in_progress"})
        self.assertContains(resp, 'id="ticket-panel"')
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.status, Status.IN_PROGRESS)

    def test_customer_history_hides_internal_notes(self):
        lifecycle.add_comment(self.ticket, self.agent, "secret triage", is_internal=True)
        self.client.force_login(self.customer)
        resp = self.client.get(reverse("ticket-detail", args=[self.ticket.pk]))
        self.assertNotContains(resp, "secret triage")
        self.assertNotIn("internal", [e.to_value for e in resp.context["events"]])

    def test_customer_cannot_assign_via_ui(self):
        self.client.force_login(self.customer)
        resp = self.client.post(reverse("ticket-assign", args=[self.ticket.pk]), {"assignee": self.agent.pk})
        self.assertEqual(resp.status_code, 403)

    def test_create_ticket_as_customer(self):
        self.client.force_login(self.customer)
        resp = self.client.post(reverse("ticket-create"), {"subject": "New one", "description": "d", "priority": "low"})
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(self.customer.tickets_raised.filter(subject="New one").count(), 1)

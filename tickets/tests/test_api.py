from datetime import timedelta
from io import StringIO

from django.core.management import call_command
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework.authtoken.models import Token
from rest_framework.test import APITestCase

from tickets import lifecycle
from tickets.models import Status, Ticket

from .factories import make_category, make_tag, make_ticket, make_user


class RoleScopingTests(APITestCase):
    def setUp(self):
        self.alice = make_user("customer")
        self.bob = make_user("customer")
        self.agent = make_user("agent")
        self.admin = make_user("admin")
        self.alice_ticket = make_ticket(self.alice, subject="Alice cannot log in")
        self.bob_ticket = make_ticket(self.bob, subject="Bob invoice wrong")

    def test_customer_sees_only_own_tickets(self):
        self.client.force_authenticate(self.alice)
        ids = [t["id"] for t in self.client.get("/api/tickets/").json()["results"]]
        self.assertEqual(ids, [self.alice_ticket.pk])

    def test_customer_gets_404_for_other_customers_ticket(self):
        self.client.force_authenticate(self.alice)
        self.assertEqual(self.client.get(f"/api/tickets/{self.bob_ticket.pk}/").status_code, 404)
        self.assertEqual(self.client.post(f"/api/tickets/{self.bob_ticket.pk}/comments/", {"body": "x"}).status_code, 404)

    def test_agent_sees_all(self):
        self.client.force_authenticate(self.agent)
        self.assertEqual(self.client.get("/api/tickets/").json()["count"], 2)

    def test_customer_create_forces_self_as_customer(self):
        self.client.force_authenticate(self.alice)
        resp = self.client.post("/api/tickets/", {"subject": "New", "description": "d", "priority": "high"})
        self.assertEqual(resp.status_code, 201, resp.content)
        self.assertEqual(resp.json()["customer"]["id"], self.alice.pk)
        self.assertEqual(resp.json()["priority"], "high")

    def test_customer_cannot_assign_or_reprioritise(self):
        self.client.force_authenticate(self.alice)
        url = f"/api/tickets/{self.alice_ticket.pk}/"
        self.assertEqual(self.client.patch(url, {"assignee": self.agent.pk}).status_code, 403)
        self.assertEqual(self.client.patch(url, {"priority": "urgent"}).status_code, 403)
        self.assertEqual(self.client.post(f"{url}assign/", {"assignee": self.agent.pk}).status_code, 403)

    def test_customer_can_edit_own_open_ticket_only_while_open(self):
        self.client.force_authenticate(self.alice)
        url = f"/api/tickets/{self.alice_ticket.pk}/"
        self.assertEqual(self.client.patch(url, {"subject": "Updated"}).status_code, 200)
        lifecycle.transition(self.alice_ticket, Status.RESOLVED, self.agent)
        self.assertEqual(self.client.patch(url, {"subject": "Again"}).status_code, 403)

    def test_agent_must_name_a_customer(self):
        self.client.force_authenticate(self.agent)
        self.assertEqual(self.client.post("/api/tickets/", {"subject": "s", "description": "d"}).status_code, 400)
        resp = self.client.post("/api/tickets/", {"subject": "s", "description": "d", "customer": self.bob.pk})
        self.assertEqual(resp.status_code, 201)

    def test_only_admin_deletes(self):
        url = f"/api/tickets/{self.alice_ticket.pk}/"
        for user in (self.alice, self.agent):
            self.client.force_authenticate(user)
            self.assertEqual(self.client.delete(url).status_code, 403)
        self.client.force_authenticate(self.admin)
        self.assertEqual(self.client.delete(url).status_code, 204)

    def test_internal_comments_hidden_from_customer(self):
        lifecycle.add_comment(self.alice_ticket, self.agent, "secret", is_internal=True)
        lifecycle.add_comment(self.alice_ticket, self.agent, "public")
        self.client.force_authenticate(self.alice)
        bodies = [c["body"] for c in self.client.get(f"/api/tickets/{self.alice_ticket.pk}/comments/").json()]
        self.assertEqual(bodies, ["public"])
        # and a customer cannot create one
        self.client.post(f"/api/tickets/{self.alice_ticket.pk}/comments/", {"body": "mine", "is_internal": True})
        self.assertFalse(self.alice_ticket.comments.get(body="mine").is_internal)
        # history must not reveal that an internal note exists
        history = self.client.get(f"/api/tickets/{self.alice_ticket.pk}/history/").json()
        self.assertNotIn("internal", [e["to_value"] for e in history])

    def test_user_management_is_admin_only(self):
        self.client.force_authenticate(self.agent)
        self.assertEqual(self.client.get("/api/users/").status_code, 403)
        self.assertEqual(self.client.get("/api/users/agents/").status_code, 200)
        self.client.force_authenticate(self.admin)
        self.assertEqual(self.client.get("/api/users/").status_code, 200)

    def test_sla_policies_hidden_from_customers_and_readonly_for_agents(self):
        self.client.force_authenticate(self.alice)
        self.assertEqual(self.client.get("/api/sla-policies/").status_code, 403)
        self.client.force_authenticate(self.agent)
        self.assertEqual(self.client.get("/api/sla-policies/").status_code, 200)
        self.assertEqual(self.client.post("/api/sla-policies/", {}).status_code, 403)

    def test_token_auth(self):
        resp = self.client.post("/api/auth/token/", {"username": self.agent.username, "password": "pw-test-123"})
        self.assertEqual(resp.status_code, 200)
        token = resp.json()["token"]
        self.assertTrue(Token.objects.filter(key=token).exists())
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {token}")
        self.assertEqual(self.client.get("/api/auth/me/").json()["role"], "agent")


class TicketActionTests(APITestCase):
    def setUp(self):
        self.customer = make_user("customer")
        self.agent = make_user("agent")
        self.ticket = make_ticket(self.customer)
        self.client.force_authenticate(self.agent)

    def test_transition_endpoint(self):
        url = f"/api/tickets/{self.ticket.pk}/transition/"
        resp = self.client.post(url, {"status": "in_progress"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["status"], "in_progress")
        self.assertIn("resolved", resp.json()["allowed_transitions"])

    def test_bad_transition_is_400_not_500(self):
        lifecycle.transition(self.ticket, Status.CLOSED, self.agent)
        resp = self.client.post(f"/api/tickets/{self.ticket.pk}/transition/", {"status": "pending"})
        self.assertEqual(resp.status_code, 400)

    def test_assign_and_history(self):
        resp = self.client.post(f"/api/tickets/{self.ticket.pk}/assign/", {"assignee": self.agent.pk})
        self.assertEqual(resp.json()["assignee"]["id"], self.agent.pk)
        actions = [e["action"] for e in self.client.get(f"/api/tickets/{self.ticket.pk}/history/").json()]
        self.assertEqual(actions, ["created", "assigned"])

    def test_sla_breaches_endpoint_and_filter(self):
        late = make_ticket(self.customer, subject="late")
        Ticket.objects.filter(pk=late.pk).update(resolution_due=timezone.now() - timedelta(hours=1))
        ids = [t["id"] for t in self.client.get("/api/tickets/sla-breaches/").json()["results"]]
        self.assertEqual(ids, [late.pk])
        ids = [t["id"] for t in self.client.get("/api/tickets/?sla=breached").json()["results"]]
        self.assertEqual(ids, [late.pk])
        on_track = [t["id"] for t in self.client.get("/api/tickets/?sla=on_track").json()["results"]]
        self.assertEqual(on_track, [self.ticket.pk])

    def test_stats(self):
        lifecycle.transition(self.ticket, Status.RESOLVED, self.agent)
        make_ticket(self.customer)
        data = self.client.get("/api/tickets/stats/").json()
        self.assertEqual(data["total"], 2)
        self.assertEqual(data["open"], 1)
        self.assertEqual(data["by_status"], {"open": 1, "resolved": 1})
        self.assertIsNotNone(data["avg_resolution_hours"])


class SearchAndFilterTests(APITestCase):
    def setUp(self):
        self.customer = make_user("customer")
        self.agent = make_user("agent")
        self.client.force_authenticate(self.agent)
        self.refund = make_ticket(self.customer, subject="Refund for duplicate charge", description="charged twice")
        self.login = make_ticket(self.customer, subject="Cannot login", description="SSO redirects forever")

    def test_full_text_search_uses_stemming(self):
        ids = [t["id"] for t in self.client.get("/api/tickets/?q=charges").json()["results"]]
        self.assertEqual(ids, [self.refund.pk])

    def test_websearch_syntax_and_id_lookup(self):
        ids = [t["id"] for t in self.client.get('/api/tickets/?q=login -refund').json()["results"]]
        self.assertEqual(ids, [self.login.pk])
        ids = [t["id"] for t in self.client.get(f"/api/tickets/?q=%23{self.refund.pk}").json()["results"]]
        self.assertEqual(ids, [self.refund.pk])

    def test_filters(self):
        lifecycle.assign(self.login, self.agent, self.agent)
        self.assertEqual(self.client.get("/api/tickets/?assignee=me").json()["count"], 1)
        self.assertEqual(self.client.get("/api/tickets/?assignee=none").json()["count"], 1)
        self.assertEqual(self.client.get("/api/tickets/?status=open&status=closed").json()["count"], 2)


class QueryCountTests(APITestCase):
    """The list endpoint must issue a constant number of queries, whatever the page holds."""

    def _list_queries(self, user):
        self.client.force_authenticate(user)
        with CaptureQueriesContext(connection) as ctx:
            resp = self.client.get("/api/tickets/?page_size=100")
        self.assertEqual(resp.status_code, 200)
        return len(ctx.captured_queries), resp.json()["count"]

    def test_no_n_plus_one(self):
        agent = make_user("agent")
        category, tags = make_category(), [make_tag("a"), make_tag("b")]
        customers = [make_user("customer") for _ in range(3)]
        make_ticket(customers[0], category=category, tags=tags)
        few_queries, _ = self._list_queries(agent)

        for i in range(30):
            t = make_ticket(customers[i % 3], category=category, tags=tags)
            lifecycle.assign(t, agent, agent)
        many_queries, count = self._list_queries(agent)

        self.assertEqual(count, 31)
        self.assertEqual(few_queries, many_queries)
        self.assertLessEqual(many_queries, 4)  # session/auth excluded by force_authenticate


class EndpointCountTests(APITestCase):
    def test_at_least_twenty_endpoints(self):
        out = StringIO()
        call_command("show_endpoints", stdout=out)
        count = int(out.getvalue().strip().splitlines()[-1].split()[0])
        self.assertGreaterEqual(count, 20)

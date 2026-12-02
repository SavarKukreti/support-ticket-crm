# Support Ticketing CRM

Role-based support ticketing system (Admin, Agent, Customer) with the full ticket lifecycle,
SLA tracking, a REST API, and an HTMX + Bootstrap web UI.

**Stack:** Python 3.13 · Django 5.2 · Django REST Framework · PostgreSQL · HTMX · Bootstrap 5 ·
Docker (Gunicorn + Nginx) · AWS EC2 + RDS

## Screenshots

**Agent queue**: status, priority and SLA at a glance, with tags and categories.

![Ticket queue](docs/images/01-ticket-queue.png)

**Live search and filters (HTMX)**: full-text search with `-exclusions`, combined with priority and SLA filters. Only the table re-renders, and the URL stays shareable.

![Live search and filters](docs/images/02-live-search-filters.png)

**Ticket as an agent**: conversation with an internal note, status transitions, assignment, priority, the SLA clocks and the audit history.

![Ticket detail, agent view](docs/images/03-ticket-detail-agent.png)

**The same ticket as the customer**: the internal note and its history entry are hidden, and there are no assignment or priority controls.

![Ticket detail, customer view](docs/images/04-ticket-detail-customer.png)

**API docs**: OpenAPI / Swagger at `/api/docs/`.

![API docs](docs/images/05-api-docs.png)

## Features

- **Roles.** Customers see and act on their own tickets only. Agents work every ticket.
  Admins also delete tickets and manage users, categories, tags and SLA policies.
  Enforced by queryset scoping (other customers' tickets return 404) plus DRF object-level
  permissions ([`tickets/permissions.py`](tickets/permissions.py)).
- **Lifecycle.** `open → in_progress → pending → resolved → closed`, with reopen. Customers can
  only confirm a fix or reopen. A customer reply on a `pending` ticket moves it back to `open`.
  Every change is written to an audit log ([`tickets/lifecycle.py`](tickets/lifecycle.py)).
- **SLA.** One policy per priority (first response + resolution targets). Due dates are set on
  create and on priority change. The first public agent reply stops the first-response clock.
  Each ticket is reported as `on_track`, `at_risk` (last 20% of the window), `breached` or `met`
  ([`tickets/sla.py`](tickets/sla.py)).
- **Search.** PostgreSQL full-text search on a generated, weighted `tsvector` column with a GIN
  index. It supports stemming ("charges" matches "charged"), `"phrases"`, `-exclusions` and `#id`.
- **Internal notes.** Agents can add comments that customers never see.
- **42 REST endpoints.** OpenAPI docs are at `/api/docs/`. Run `python manage.py show_endpoints` for the list.
- **HTMX UI.** Debounced live search, filters and pagination swap only the table and keep the URL
  in sync. On the ticket page, replies, status changes, assignment and priority update in place.

## Quick start (Docker)

```bash
docker compose up -d --build
docker compose exec web python manage.py seed_tickets --tickets 50000
```

Open http://localhost:8080. The stack has three services: Nginx on :8080, Gunicorn, and Postgres 16.

## Quick start (local)

Needs PostgreSQL 15+.

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
createdb ticketcrm                      # or set DATABASE_URL=postgres://user:pass@host:port/db
DATABASE_URL=postgres://localhost/ticketcrm .venv/bin/python manage.py migrate
DATABASE_URL=postgres://localhost/ticketcrm .venv/bin/python manage.py seed_tickets
DATABASE_URL=postgres://localhost/ticketcrm .venv/bin/python manage.py runserver
```

If you leave `DATABASE_URL` unset, the app uses `postgres://postgres@localhost:5433/ticketcrm`.
This repository's development cluster lives in `.pgdata/` on port 5433:

```bash
/opt/homebrew/opt/postgresql@15/bin/pg_ctl -D .pgdata -o "-p 5433 -k /tmp" -l .pgdata/server.log start
```

### Demo accounts (seed data, development only)

`seed_tickets` creates these accounts:

- `admin` (admin)
- `seed_agent1` … `seed_agent12` (agents)
- `seed_customer1` … `seed_customer2000` (customers)

All of them use the password in `SEED_PASSWORD`. See `.env.example` for the default.
Never run the seed command against a production database.

## API

Authentication: session (browser) or token.

```bash
curl -X POST localhost:8080/api/auth/token/ -d username=seed_agent1 -d password=$SEED_PASSWORD
curl -H "Authorization: Token <token>" "localhost:8080/api/tickets/?q=invoice&sla=breached&priority=urgent"
```

| Area | Endpoints |
|---|---|
| Auth | `POST /api/auth/token/`, `GET /api/auth/me/` |
| Tickets | CRUD on `/api/tickets/`, plus `{id}/assign/`, `{id}/transition/`, `GET\|POST {id}/comments/`, `{id}/history/`, `stats/`, `sla-breaches/` |
| Users | Admin-only CRUD on `/api/users/`, and `GET /api/users/agents/` |
| Reference data | CRUD on `/api/categories/`, `/api/tags/` and `/api/sla-policies/` |
| Docs | `/api/schema/`, `/api/docs/` |

Ticket list filters: `q`, `status` (repeatable), `priority` (repeatable),
`assignee` (an id, `me` or `none`), `customer`, `category`, `tag`, `sla`
(`breached`, `at_risk` or `on_track`), `created_after`, `created_before`, `ordering`,
`page` and `page_size`.

## Performance

`python manage.py benchmark_tickets` times the real `/api/tickets/` view (DRF view, serializer and
pagination) on 50,000 seeded tickets. It compares two versions:

- **Before** is the unoptimised code. Serializing each row triggers extra queries (N+1),
  search uses `ILIKE '%term%'`, and the composite and GIN indexes are dropped. The indexes
  are dropped inside a transaction that is rolled back afterwards.
- **After** is the shipped code. It uses `select_related` and `prefetch_related`, full-text
  search, and the indexes.

Each figure below is the median of 15 runs. The machine was an Apple Silicon laptop running
PostgreSQL 15 locally.

**Local database (no network between the app and the database):**

| Scenario | Before | Queries | After | Queries |
|---|---:|---:|---:|---:|
| Queue, page 1 | 25.9 ms | 93 | 4.4 ms | 3 |
| Queue, page 40 | 26.7 ms | 97 | 5.2 ms | 3 |
| Filter status + priority | 26.8 ms | 82 | 6.0 ms | 3 |
| Search "invoice" | 102.7 ms | 96 | 4.1 ms | 3 |
| Search + filter | 38.4 ms | 84 | 5.5 ms | 3 |

**With 1 ms of round-trip time added to every query** (`--rtt-ms 1`). This models an
app talking to RDS over the network:

| Scenario | Before | After |
|---|---:|---:|
| Queue, page 1 | 203.3 ms | 10.6 ms |
| Filter status + priority | 173.2 ms | 11.7 ms |
| Search "invoice" | 246.6 ms | 8.9 ms |

The biggest win is the drop from about 90 queries to 3. A local database hides that cost.
Over a real network, each query also pays a round trip. Run the benchmark on your own EC2 + RDS
deployment to get production figures. `--explain` prints the search query plans: a sequential
scan before, and a bitmap index scan on `ticket_search_gin` after.

The test `QueryCountTests` fails if the list endpoint ever goes N+1 again.

## Tests

```bash
.venv/bin/python manage.py test tickets
```

The 43 tests cover role scoping, object permissions, lifecycle rules, SLA states, search,
filters, query counts, the HTMX views and the endpoint count.

## Deploying to AWS

See [`deploy/aws/README.md`](deploy/aws/README.md) for EC2 + RDS setup, security groups, TLS
and operations. Production uses `docker-compose.prod.yml`, which runs no database container
and points `DATABASE_URL` at RDS.

## Layout

```
config/       settings (env-driven), urls, health check
accounts/     custom User with role, auth + user API
tickets/      models, lifecycle, sla, permissions, querysets, serializers, api, filters, views
  management/commands/  seed_tickets, benchmark_tickets, show_endpoints
templates/    Bootstrap + HTMX pages and partials
nginx/        reverse proxy + static files
deploy/aws/   EC2 + RDS guide, EC2 user-data script
```

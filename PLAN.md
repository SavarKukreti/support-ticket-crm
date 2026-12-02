# Support Ticketing CRM — Implementation Plan

Stack: Python 3.13, Django 5.2 LTS, Django REST Framework, PostgreSQL 15+, HTMX, Bootstrap 5,
Docker (Gunicorn + Nginx), AWS EC2 + RDS.

## 1. Goals (maps to the project description)

| Claim | How it is built | How it is proven |
|---|---|---|
| Role-based CRM (Admin, Agent, Customer) | `User.role` + DRF permission classes + queryset scoping | API tests per role |
| Full ticket lifecycle | State machine `open → in_progress → pending → resolved → closed` (+ reopen), audit log | Transition tests |
| SLA tracking | `SLAPolicy` per priority; due dates stamped on create; first response + resolution tracking; breach / at-risk status | SLA unit tests, `/api/tickets/sla-breaches/` |
| 20+ REST endpoints, object-level permissions | ViewSets + custom actions; `has_object_permission` | `manage.py show_endpoints` count + tests |
| N+1 elimination | `select_related` / `prefetch_related` on list querysets | Query-count assertions in tests |
| Composite + GIN full-text indexes | Composite B-tree indexes on common filters; generated `tsvector` column with GIN index | `EXPLAIN ANALYZE` in benchmark command |
| ~420 ms → ~35 ms on 50K tickets | Seed command (50K tickets) + benchmark command comparing naive vs optimised path | Real measured numbers in README |
| HTMX live search + filters | Partial templates swapped via `hx-get`, debounced keyup | Manual + view tests |
| Docker, Gunicorn, Nginx | `Dockerfile`, `docker-compose.yml` (local, with Postgres), `docker-compose.prod.yml` (RDS) | `docker compose up` |
| AWS EC2 + RDS | Deployment guide + EC2 bootstrap script | Docs only — no live deploy from here |

## 2. Project layout

```
config/            settings, urls, wsgi
accounts/          custom User (role), auth API (token, me), user management API
tickets/
  models.py        Category, Tag, SLAPolicy, Ticket, Comment, TicketEvent
  lifecycle.py     allowed transitions + role rules
  sla.py           due-date stamping + SLA status
  permissions.py   object-level DRF permissions
  serializers.py   list vs detail serializers
  api.py           ViewSets + actions
  filters.py       django-filter FilterSet (status, priority, assignee, category, tag, q, sla)
  views.py         HTMX/Bootstrap web views
  management/commands/seed_tickets.py, benchmark_tickets.py, show_endpoints.py
templates/         base, login, tickets list/partials/detail/form
nginx/             nginx.conf
deploy/aws/        EC2 + RDS guide, ec2 user-data script
```

## 3. Data model

- **User** (`AbstractUser`) — `role ∈ {admin, agent, customer}`.
- **Category**, **Tag** (M2M on Ticket).
- **SLAPolicy** — one per priority: `first_response_minutes`, `resolution_minutes`.
- **Ticket** — subject, description, status, priority, customer FK, assignee FK (nullable),
  category FK, tags M2M, timestamps (`created_at`, `updated_at`, `first_responded_at`,
  `resolved_at`, `closed_at`), SLA due dates (`first_response_due`, `resolution_due`),
  `search_vector` (Postgres generated `tsvector`, weighted subject A / description B).
- **Comment** — ticket, author, body, `is_internal` (agent-only notes).
- **TicketEvent** — audit log: actor, action (created/status/assigned/priority/comment), from → to.

Indexes:
- `(status, priority, created_at DESC)` — queue views.
- `(assignee, status, created_at DESC)` — "my tickets".
- `(customer, created_at DESC)` — customer portal.
- `(status, resolution_due)` — SLA breach scan.
- GIN on `search_vector` — full-text search.

## 4. Roles & permissions

| Action | Customer | Agent | Admin |
|---|---|---|---|
| See tickets | own only | all | all |
| Create ticket | yes (self as customer) | yes (any customer) | yes |
| Edit subject/description | own, while open | yes | yes |
| Change priority / assign | no | yes | yes |
| Transition status | close resolved / reopen own | any allowed | any allowed |
| Internal comments | hidden | read/write | read/write |
| Delete ticket | no | no | yes |
| Manage users, categories, tags, SLA | no | read categories/tags | full |

Enforced twice: queryset scoping (404 instead of 403 for other people's tickets) and
`has_object_permission` for writes.

## 5. API surface (target ≥ 20)

- Auth: `POST /api/auth/token/`, `GET /api/auth/me/`
- Tickets: list, create, retrieve, update, partial update, delete,
  `POST {id}/assign/`, `POST {id}/transition/`, `GET|POST {id}/comments/`, `GET {id}/history/`,
  `GET stats/`, `GET sla-breaches/`
- Users (admin): CRUD + `GET agents/`
- Categories, Tags, SLA policies: CRUD each
- Docs: `/api/schema/`, `/api/docs/` (drf-spectacular)

## 6. Performance work

- List serializer touches customer, assignee, category, tags → `select_related` + `prefetch_related('tags')`.
- Search uses `search_vector @@ websearch_to_tsquery` (GIN) instead of `ILIKE '%q%'` (seq scan).
- `benchmark_tickets` command: runs the same paginated list request
  (a) naive — no joins, `ILIKE` search → N+1, and (b) optimised, reporting median ms and query count.
- Numbers in README are the ones measured on this machine; no copied figures.

## 7. Web UI (HTMX + Bootstrap)

- Login/logout (Django auth views).
- Ticket list: search box (`hx-trigger="input changed delay:300ms"`), status/priority/assignee/SLA
  filters, pagination — all swap `#ticket-table` partial; URL kept in sync via `hx-push-url`.
- Ticket detail: comments thread (HTMX post appends), status transition + assign controls by role,
  SLA badges, history.
- New-ticket form.

## 8. Build order

1. Scaffold project, venv, local Postgres cluster in `.pgdata` on port 5433 (does not touch brew's default cluster).
2. Models, lifecycle, SLA, migrations.
3. DRF API + permissions + filters + docs.
4. HTMX/Bootstrap UI.
5. Seed 50K tickets; benchmark; tests.
6. Docker + Nginx + AWS deploy docs; verify image build if Docker daemon is available.

## 9. Out of scope

- Live AWS deployment (needs your AWS account; guide + scripts provided).
- Email notifications, attachments, SLA pause during `pending` (noted as extensions).

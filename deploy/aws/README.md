# Deploying to AWS (EC2 + RDS)

Topology: one EC2 instance runs Nginx and Gunicorn/Django in Docker; PostgreSQL is Amazon RDS
in the same VPC. Only Nginx is exposed.

```
Internet ──80/443──▶ EC2 [ nginx ──▶ web (gunicorn) ] ──5432──▶ RDS PostgreSQL
```

## 1. Network

1. Use the default VPC or one with at least two subnets in different AZs (RDS needs a subnet group).
2. Security group `crm-ec2-sg`: inbound 80 and 443 from `0.0.0.0/0`, 22 from your IP only.
3. Security group `crm-rds-sg`: inbound 5432 **from `crm-ec2-sg` only** (source = the security group, not a CIDR).

## 2. RDS

1. Create database → PostgreSQL 16, template *Free tier* or *Dev/Test*, `db.t4g.micro`.
2. DB identifier `ticketcrm`, master user `crm`, a generated password (store it in Secrets Manager or SSM).
3. Public access: **No**. VPC security group: `crm-rds-sg`.
4. Initial database name: `ticketcrm`.
5. When it is available, copy the endpoint, e.g. `ticketcrm.abc123.us-east-1.rds.amazonaws.com`.

## 3. EC2

1. Launch Amazon Linux 2023, `t3.small` (2 GB RAM is comfortable for 3 Gunicorn workers), security group `crm-ec2-sg`.
2. Paste [`ec2-user-data.sh`](ec2-user-data.sh) into *User data* (edit `REPO_URL` first).
3. SSH in once it is running:

```bash
cd /opt/ticketcrm
cp .env.example .env
```

Edit `.env`:

```
DJANGO_DEBUG=0
DJANGO_SECRET_KEY=<python -c "import secrets; print(secrets.token_urlsafe(50))">
DJANGO_ALLOWED_HOSTS=<your domain>,<EC2 public DNS>,localhost
DJANGO_CSRF_TRUSTED_ORIGINS=https://<your domain>
DATABASE_URL=postgres://crm:<password>@<rds-endpoint>:5432/ticketcrm
DB_SSL_REQUIRE=1
DJANGO_SECURE_COOKIES=0   # until TLS is in place, then 1
```

4. Check the instance can reach RDS, then start:

```bash
psql "postgres://crm:<password>@<rds-endpoint>:5432/ticketcrm?sslmode=require" -c "select version();"
docker compose -f docker-compose.prod.yml up -d --build
docker compose -f docker-compose.prod.yml exec web python manage.py createsuperuser
```

Migrations run automatically on container start (`RUN_MIGRATIONS=1`).

5. Optional demo data and benchmark:

```bash
docker compose -f docker-compose.prod.yml exec web python manage.py seed_tickets --tickets 50000
docker compose -f docker-compose.prod.yml exec web python manage.py benchmark_tickets
```

Do not run `benchmark_tickets` against a database with real users: it drops indexes inside a
transaction, which locks the tickets table while it runs.

## 4. TLS

Either:
- **ALB + ACM** (recommended): put an Application Load Balancer in front, ACM certificate on the
  HTTPS listener, target group → EC2:80, health check path `/nginx-health`. Restrict `crm-ec2-sg`
  port 80 to the ALB's security group.
- **Certbot on the instance**: add a 443 server block to `nginx/nginx.conf` and mount the certificates.

Then set `DJANGO_SECURE_COOKIES=1` and restart `web`.

## 5. Operations

| Task | Command |
|---|---|
| Logs | `docker compose -f docker-compose.prod.yml logs -f web` |
| Deploy new version | `git pull && docker compose -f docker-compose.prod.yml up -d --build` |
| Health | `curl -s localhost/healthz/` (Django + DB), `curl -s localhost/nginx-health` |
| DB backups | RDS automated backups (set retention ≥ 7 days) |

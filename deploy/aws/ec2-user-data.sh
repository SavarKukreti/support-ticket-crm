#!/bin/bash
# EC2 user data for Amazon Linux 2023: installs Docker + the Compose plugin and clones the app.
# Paste into "Advanced details -> User data" when launching the instance.
# Set REPO_URL to your fork before launching.
set -euxo pipefail

REPO_URL="https://github.com/<your-user>/Support_Ticket_CRM.git"
APP_DIR=/opt/ticketcrm

dnf update -y
dnf install -y docker git postgresql15
systemctl enable --now docker
usermod -aG docker ec2-user

# Docker Compose v2 plugin
COMPOSE_VERSION=v2.29.7
mkdir -p /usr/local/lib/docker/cli-plugins
curl -fsSL "https://github.com/docker/compose/releases/download/${COMPOSE_VERSION}/docker-compose-linux-$(uname -m)" \
  -o /usr/local/lib/docker/cli-plugins/docker-compose
chmod +x /usr/local/lib/docker/cli-plugins/docker-compose

git clone "$REPO_URL" "$APP_DIR"
chown -R ec2-user:ec2-user "$APP_DIR"

# Next (manually, over SSH): create $APP_DIR/.env from .env.example with the RDS DATABASE_URL,
# then: docker compose -f docker-compose.prod.yml up -d --build

#!/bin/sh
set -e

# Static files go to a volume shared with Nginx.
python manage.py collectstatic --noinput >/dev/null

if [ "${RUN_MIGRATIONS:-1}" = "1" ]; then
  python manage.py migrate --noinput
fi

exec "$@"

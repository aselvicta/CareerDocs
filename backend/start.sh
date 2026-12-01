#!/usr/bin/env bash
# Render runtime: DATABASE_URL is available here — apply migrations to Postgres, then serve.
set -o errexit

python manage.py migrate --noinput
# Grant admin to accounts in ADMIN_EMAILS (free Render plan has no shell). Never block startup.
python manage.py ensure_admins || true
# Privacy policy promises activity logs are kept for 12 months at most.
python manage.py prune_activity --days 365 || true
# AI calls (CV import, tailoring) can take up to ~2.5 minutes: allow 180s, and use threads so one
# slow request does not block everyone else on the single free-tier worker.
exec gunicorn docs_generator.wsgi:application --bind "0.0.0.0:${PORT:-8000}" --timeout 180 --threads 4

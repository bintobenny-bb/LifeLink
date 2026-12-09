# LifeLink Staging Deployment Guide

1. Copy `.env.example` to a separate staging `.env` with `LIFELINK_ENV=staging`, `DEBUG=False`, a dedicated staging `DB_NAME`, `TRUSTED_PROXY_IPS`, `REDIS_URL`, `CELERY_BROKER_URL`, and `LIFELINK_BACKUP_ENCRYPTION_KEY`.
2. Run `python manage.py migrate --noinput` and `python manage.py collectstatic --noinput`.
3. Verify `python manage.py check --deploy`.
4. Start WSGI:
   - Windows: `waitress-serve --host=127.0.0.1 --port=8000 --trusted-proxy=127.0.0.1 --trusted-proxy-headers="x-forwarded-for x-forwarded-proto" config.wsgi:application`
   - Linux: `gunicorn -c deploy/gunicorn.conf.py config.wsgi:application`
5. Start Redis + Celery:
   - `celery -A config worker -l INFO`
   - `celery -A config beat -l INFO`
6. Place `deploy/nginx_staging.conf` in front of WSGI so TLS is terminated, `X-Forwarded-For` is trusted from `127.0.0.1`, and `/media/` returns `403`.

"""/healthz: проверка для деплоя (scripts/deploy.sh) и docker healthcheck."""
from unittest import mock

import pytest
from django.test import override_settings

pytestmark = pytest.mark.django_db


def test_healthz_ok(client):
    resp = client.get('/healthz')
    assert resp.status_code == 200
    data = resp.json()
    assert data['status'] == 'ok'
    assert data['migrations'] == 'ok'


def test_healthz_anonymous_and_no_session(client):
    """Проверка не требует входа и не создаёт сессию (её дёргают каждые 30 секунд)."""
    resp = client.get('/healthz')
    assert resp.status_code == 200
    assert 'sessionid' not in resp.cookies


@override_settings(ALLOWED_HOSTS=['satva-health.site'], SECURE_SSL_REDIRECT=True)
def test_healthz_ignores_host_and_ssl_redirect(client):
    """Деплой вызывает /healthz по HTTP с Host: localhost. Это не должно давать 400 или 301."""
    resp = client.get('/healthz', HTTP_HOST='localhost')
    assert resp.status_code == 200
    # Остальные страницы по-прежнему защищены проверкой хоста.
    assert client.get('/accounts/login/', HTTP_HOST='localhost').status_code == 400


def test_healthz_reports_pending_migrations(client):
    with mock.patch('django.db.migrations.executor.MigrationExecutor.migration_plan', return_value=[object()]):
        resp = client.get('/healthz')
    assert resp.status_code == 503
    assert resp.json()['status'] == 'degraded'


def test_healthz_reports_db_error(client):
    with mock.patch('booking.health.MigrationExecutor', side_effect=RuntimeError('db down')):
        resp = client.get('/healthz')
    assert resp.status_code == 503
    assert resp.json() == {'status': 'error', 'error': 'RuntimeError', 'version': mock.ANY}


def test_prod_settings_middleware_order_and_hsts():
    """Prod-настройки: healthz первым, HSTS отдаёт nginx, статика с хешами в именах.

    Настройки загружаются в отдельном процессе: base.py уже импортирован тестовой конфигурацией.
    """
    import json
    import os
    import subprocess
    import sys

    from django.conf import settings

    code = (
        'import json; import config.settings.prod as p; '
        'print(json.dumps({"mw": p.MIDDLEWARE, "hsts": p.SECURE_HSTS_SECONDS, "ssl": p.SECURE_SSL_REDIRECT, '
        '"cookie": p.SESSION_COOKIE_SECURE, "static": p.STORAGES["staticfiles"]["BACKEND"]}))'
    )
    env = {k: v for k, v in os.environ.items() if not k.startswith(('SECURE_', 'SESSION_', 'CSRF_'))}
    env.update(DJANGO_SECRET_KEY='x' * 50, DJANGO_ALLOWED_HOSTS='satva-health.site')
    out = subprocess.run([sys.executable, '-c', code], cwd=settings.BASE_DIR, env=env,
                         capture_output=True, text=True, check=True).stdout
    prod = json.loads(out.strip().splitlines()[-1])
    assert prod['mw'][:2] == ['booking.health.HealthCheckMiddleware', 'django.middleware.security.SecurityMiddleware']
    assert prod['mw'].count('django.middleware.security.SecurityMiddleware') == 1
    assert prod['hsts'] == 0
    assert prod['ssl'] is True
    assert prod['cookie'] is True
    assert 'Manifest' in prod['static']

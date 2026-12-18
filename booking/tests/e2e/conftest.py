"""
E2E-тесты в настоящем браузере (Playwright + live_server pytest-django).

Запуск: make test-e2e   (нужен `python -m playwright install chromium`)
По умолчанию `make test` их не запускает (маркер e2e).
"""
import os

import pytest
from django.conf import settings
from django.test import Client

# Playwright держит свой event loop; Django ORM в тестах вызывается синхронно.
os.environ.setdefault('DJANGO_ALLOW_ASYNC_UNSAFE', 'true')


@pytest.fixture
def login_as(live_server, context):
    """Логинит пользователя в браузерном контексте через сессионную cookie (без ввода пароля)."""
    def _login(user):
        client = Client()
        client.force_login(user)
        session_cookie = client.cookies[settings.SESSION_COOKIE_NAME]
        context.add_cookies([{
            'name': settings.SESSION_COOKIE_NAME,
            'value': session_cookie.value,
            'url': live_server.url,
        }])
    return _login

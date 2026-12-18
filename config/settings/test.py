"""
Настройки автотестов (pytest / CI).

Тестовый раннер создаёт отдельную БД test_<NAME> и удаляет её после прогона.
По умолчанию используется Postgres из docker-compose.dev.yml (127.0.0.1:5460);
в CI адрес задаётся переменными DATABASE_*.
"""
from .base import *  # noqa: F401,F403
from .base import database_from_env

ENVIRONMENT = 'test'

DEBUG = False

SECRET_KEY = 'test-only-insecure-secret-key-not-for-production-use'

ALLOWED_HOSTS = ['testserver', 'localhost', '127.0.0.1']

DATABASES = {
    'default': database_from_env(
        default_name='satva_test',
        default_host='127.0.0.1',
        default_port='5460',
        default_password='postgres',
    )
}

# Быстрое хеширование паролей в тестах.
PASSWORD_HASHERS = ['django.contrib.auth.hashers.MD5PasswordHasher']

EMAIL_BACKEND = 'django.core.mail.backends.locmem.EmailBackend'

# Тестовые ключи Cloudflare Turnstile: всегда проходят, без сетевых запросов нельзя,
# поэтому в тестах валидация капчи подменяется (см. booking/tests/conftest.py).
CF_TURNSTILE_SITE_KEY = '1x00000000000000000000AA'
CF_TURNSTILE_SECRET_KEY = '1x0000000000000000000000000000000AA'

# В тестах логи не печатаются в консоль: их перехватывает pytest (caplog / отчёт об ошибке).
LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'root': {'handlers': [], 'level': 'WARNING'},
}

STORAGES = {
    'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
    'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
}


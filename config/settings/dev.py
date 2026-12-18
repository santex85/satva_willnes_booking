"""
Настройки локальной разработки.

По умолчанию подключаются к отдельной dev-БД из docker-compose.dev.yml
(127.0.0.1:5460, база satva_dev) — НЕ к локальной БД на 5432 и не к проду.
Любое значение можно переопределить переменными DATABASE_*.
"""
from .base import *  # noqa: F401,F403
from .base import env_bool, env_str, database_from_env

ENVIRONMENT = 'dev'

DEBUG = env_bool('DJANGO_DEBUG', True)

SECRET_KEY = env_str('DJANGO_SECRET_KEY', 'dev-only-insecure-secret-key-do-not-use-in-production')

DATABASES = {
    'default': database_from_env(
        default_name='satva_dev',
        default_host='127.0.0.1',
        default_port='5460',
        default_password='postgres',
    )
}

# Письма в разработке печатаются в консоль, если явно не задан другой backend.
EMAIL_BACKEND = env_str('EMAIL_BACKEND', 'django.core.mail.backends.console.EmailBackend')

"""
Production settings для Satva Wellness Booking System

Использование:
export DJANGO_SETTINGS_MODULE=config.settings_production
export DJANGO_SECRET_KEY=your-secret-key
export DJANGO_ALLOWED_HOSTS=your-domain.com,www.your-domain.com
"""

from .base import *  # noqa: F401,F403
from .base import env_bool, env_str
import os
import logging

from django.core.exceptions import ImproperlyConfigured

ENVIRONMENT = 'prod'

# На проде секретный ключ обязателен и берётся только из окружения.
if not SECRET_KEY:
    raise ImproperlyConfigured('DJANGO_SECRET_KEY must be set in production')

# SECURITY WARNING: don't run with debug turned on in production!
DEBUG = False

# WhiteNoise: serve static files via Django/Gunicorn (e.g. when nginx is unavailable)
MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'whitenoise.middleware.WhiteNoiseMiddleware',
] + [m for m in MIDDLEWARE if m != 'django.middleware.security.SecurityMiddleware']

# Allowed hosts
ALLOWED_HOSTS = os.environ.get('DJANGO_ALLOWED_HOSTS', '').split(',')
ALLOWED_HOSTS = [host.strip() for host in ALLOWED_HOSTS if host.strip()]

# Security settings
# Для работы через Nginx reverse proxy
SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
# Сайт работает только по HTTPS (nginx терминирует TLS и передаёт X-Forwarded-Proto),
# поэтому безопасные значения включены по умолчанию; env может их явно выключить.
SECURE_SSL_REDIRECT = env_bool('SECURE_SSL_REDIRECT', True)
SESSION_COOKIE_SECURE = env_bool('SESSION_COOKIE_SECURE', True)
CSRF_COOKIE_SECURE = env_bool('CSRF_COOKIE_SECURE', True)
SECURE_BROWSER_XSS_FILTER = True
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = 'DENY'
# HSTS: 30 дней без поддоменов и preload — осторожное включение, можно увеличить через env.
SECURE_HSTS_SECONDS = int(env_str('SECURE_HSTS_SECONDS', str(30 * 24 * 3600))) if SECURE_SSL_REDIRECT else 0
SECURE_HSTS_INCLUDE_SUBDOMAINS = False
SECURE_HSTS_PRELOAD = False
# Осознанно без includeSubDomains и preload (их трудно отменить) — не считаем это предупреждением.
SILENCED_SYSTEM_CHECKS = ['security.W005', 'security.W021']

if CF_TURNSTILE_SECRET_KEY.startswith('1x0000000000'):  # noqa: F405
    logging.getLogger('django').warning(
        'CF_TURNSTILE_* не заданы: капча на регистрации работает с тестовыми ключами и пропускает всех. '
        'Передайте реальные ключи в контейнер (docker-compose env_file).')

# Database
# Поддержка работы в Docker (DATABASE_HOST может быть именем сервиса)
DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.postgresql',
        'NAME': os.environ.get('DATABASE_NAME'),
        'USER': os.environ.get('DATABASE_USER'),
        'PASSWORD': os.environ.get('DATABASE_PASSWORD'),
        'HOST': os.environ.get('DATABASE_HOST', 'db'),  # 'db' - имя сервиса в docker-compose
        'PORT': os.environ.get('DATABASE_PORT', '5432'),
    }
}

# Static files для Docker
STATIC_URL = '/static/'
STATIC_ROOT = BASE_DIR / 'staticfiles'
STATICFILES_STORAGE = 'whitenoise.storage.CompressedManifestStaticFilesStorage'

# Media files
MEDIA_URL = '/media/'
MEDIA_ROOT = BASE_DIR / 'media'

# Logging
# В Docker логи также идут в stdout/stderr для docker logs.
# Каталог создаём заранее, чтобы настройки загружались и вне Docker (CI, check --deploy).
(BASE_DIR / 'logs').mkdir(exist_ok=True)
LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'formatters': {
        'verbose': {
            'format': '{levelname} {asctime} {module} {message}',
            'style': '{',
        },
        'json': {
            'format': '{levelname} {asctime} {module} {message}',
            'style': '{',
        },
    },
    'handlers': {
        'file': {
            'level': 'ERROR',
            'class': 'logging.handlers.RotatingFileHandler',
            'filename': BASE_DIR / 'logs' / 'django.log',
            'maxBytes': 1024 * 1024 * 15,  # 15MB
            'backupCount': 10,
            'formatter': 'verbose',
        },
        'console': {
            'level': 'INFO',
            'class': 'logging.StreamHandler',
            'formatter': 'verbose',
        },
        'booking_file': {
            'level': 'INFO',
            'class': 'logging.handlers.RotatingFileHandler',
            'filename': BASE_DIR / 'logs' / 'booking.log',
            'maxBytes': 1024 * 1024 * 10,  # 10MB
            'backupCount': 5,
            'formatter': 'verbose',
        },
    },
    'root': {
        'handlers': ['console', 'file'],
        'level': 'INFO',
    },
    'loggers': {
        'django': {
            'handlers': ['console', 'file'],
            'level': 'INFO',
            'propagate': False,
        },
        'django.request': {
            'handlers': ['file', 'console'],
            'level': 'ERROR',
            'propagate': False,
        },
        'booking': {
            'handlers': ['console', 'file', 'booking_file'],
            'level': 'INFO',
            'propagate': False,
        },
    },
}

# Sentry integration
SENTRY_DSN = os.environ.get('SENTRY_DSN')
if SENTRY_DSN:
    import sentry_sdk
    from sentry_sdk.integrations.django import DjangoIntegration
    from sentry_sdk.integrations.logging import LoggingIntegration

    sentry_logging = LoggingIntegration(
        level=logging.INFO,        # Capture info and above as breadcrumbs
        event_level=logging.ERROR  # Send errors as events
    )

    sentry_sdk.init(
        dsn=SENTRY_DSN,
        integrations=[
            DjangoIntegration(),
            sentry_logging,
        ],
        traces_sample_rate=0.1,
        send_default_pii=False,
        environment='production',
        release=os.environ.get('GIT_COMMIT_SHA', 'unknown'),
    )
    
TIME_ZONE = 'Asia/Bangkok'

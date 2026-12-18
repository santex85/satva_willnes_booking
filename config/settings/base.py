"""
Базовые настройки Satva Wellness Booking (общие для всех сред).

Среды:
  config.settings            -> dev (локальная разработка, по умолчанию в manage.py)
  config.settings.test       -> автотесты (pytest / CI)
  config.settings_production -> прод (шим на config.settings.prod, используется в Docker)

Все значения, зависящие от окружения, читаются из переменных окружения.
"""

from pathlib import Path
import os

# Build paths inside the project like this: BASE_DIR / 'subdir'.
BASE_DIR = Path(__file__).resolve().parent.parent.parent


def env_str(name, default=None):
    """Строковая переменная окружения; пустая строка считается «не задано»."""
    value = os.environ.get(name)
    if value is None or value == '':
        return default
    return value


def env_bool(name, default=False):
    value = env_str(name)
    if value is None:
        return default
    return value.strip().lower() in ('1', 'true', 'yes', 'on')


def env_list(name, default=None):
    value = env_str(name)
    if value is None:
        return list(default or [])
    return [item.strip() for item in value.split(',') if item.strip()]


# Имя среды: dev / test / prod. Используется, например, чтобы seed-команды
# отказывались работать на проде.
ENVIRONMENT = 'base'

# SECURITY WARNING: keep the secret key used in production secret!
# Значение задаётся в среде (dev.py/test.py дают локальные дефолты, prod требует env).
SECRET_KEY = env_str('DJANGO_SECRET_KEY', '')

# SECURITY WARNING: don't run with debug turned on in production!
DEBUG = env_bool('DJANGO_DEBUG', False)

ALLOWED_HOSTS = env_list('DJANGO_ALLOWED_HOSTS', ['localhost', '127.0.0.1'])


# Application definition

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'rest_framework',
    'rest_framework.authtoken',
    'drf_spectacular',
    'django_filters',
    'booking',
    'solo',
    'django_cf_turnstile',
    'rest_framework_simplejwt.token_blacklist',
    'axes',
]

MIDDLEWARE = [
    # Первым: /healthz не зависит от ALLOWED_HOSTS и редиректа на HTTPS.
    'booking.health.HealthCheckMiddleware',
    'django.middleware.security.SecurityMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
    'booking.middleware.ErrorLoggingMiddleware',
    # Последним: блокировка подбора пароля на форме входа и в админке.
    'axes.middleware.AxesMiddleware',
]

AUTHENTICATION_BACKENDS = [
    # Сначала axes: отклоняет вход для заблокированных после серии неудачных попыток.
    'axes.backends.AxesStandaloneBackend',
    'booking.auth_backends.CaseInsensitiveModelBackend',
]

# Защита от подбора пароля (django-axes): 10 неудачных попыток для пары логин+IP -> пауза 15 минут.
from datetime import timedelta as _timedelta  # noqa: E402
AXES_FAILURE_LIMIT = 10
AXES_COOLOFF_TIME = _timedelta(minutes=15)
AXES_LOCKOUT_PARAMETERS = [['username', 'ip_address']]
AXES_RESET_ON_SUCCESS = True
AXES_LOCKOUT_TEMPLATE = 'registration/lockout.html'
AXES_IPWARE_META_PRECEDENCE_ORDER = ['HTTP_X_REAL_IP', 'REMOTE_ADDR']
AXES_USERNAME_CALLABLE = 'booking.auth_backends.axes_username'

ROOT_URLCONF = 'config.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [BASE_DIR / 'templates'],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
                'booking.context_processors.roles',
            ],
        },
    },
]

WSGI_APPLICATION = 'config.wsgi.application'


# Database
# https://docs.djangoproject.com/en/5.2/ref/settings/#databases

def database_from_env(default_name, default_host, default_port, default_user='postgres', default_password=''):
    """Настройки БД из DATABASE_* переменных с дефолтами конкретной среды."""
    return {
        'ENGINE': 'django.db.backends.postgresql',
        'NAME': env_str('DATABASE_NAME', default_name),
        'USER': env_str('DATABASE_USER', default_user),
        'PASSWORD': env_str('DATABASE_PASSWORD', default_password),
        'HOST': env_str('DATABASE_HOST', default_host),
        'PORT': env_str('DATABASE_PORT', default_port),
    }


# Среды переопределяют DATABASES своими дефолтами (см. dev.py / test.py / prod.py).
DATABASES = {}


# Password validation
# https://docs.djangoproject.com/en/5.2/ref/settings/#auth-password-validators

AUTH_PASSWORD_VALIDATORS = [
    {
        'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator',
    },
]


# Internationalization
# https://docs.djangoproject.com/en/5.2/topics/i18n/

LANGUAGE_CODE = 'ru-ru'


USE_I18N = True

USE_TZ = True


# Static files (CSS, JavaScript, Images)
# https://docs.djangoproject.com/en/5.2/howto/static-files/

STATIC_URL = '/static/'
STATIC_ROOT = BASE_DIR / 'staticfiles'

# Для разработки: указываем, где находятся статические файлы
STATICFILES_DIRS = [
    BASE_DIR / 'static',
]

MEDIA_URL = '/media/'
MEDIA_ROOT = BASE_DIR / 'media'

# Default primary key field type
# https://docs.djangoproject.com/en/5.2/ref/settings/#default-auto-field

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

# Bootstrap-классы для django.contrib.messages (error -> alert-danger)
from django.contrib.messages import constants as _message_constants  # noqa: E402
MESSAGE_TAGS = {_message_constants.ERROR: 'danger'}

# Login/Logout redirects
LOGIN_REDIRECT_URL = 'index'
LOGOUT_REDIRECT_URL = 'login'
LOGIN_URL = 'login'

# Email settings
EMAIL_BACKEND = 'django.core.mail.backends.smtp.EmailBackend'
EMAIL_HOST = os.environ.get('EMAIL_HOST', 'smtp.gmail.com')
EMAIL_PORT = int(os.environ.get('EMAIL_PORT', '587'))
EMAIL_USE_TLS = os.environ.get('EMAIL_USE_TLS', 'True').lower() == 'true'
EMAIL_USE_SSL = os.environ.get('EMAIL_USE_SSL', 'False').lower() == 'true'
EMAIL_HOST_USER = os.environ.get('EMAIL_HOST_USER', '')
EMAIL_HOST_PASSWORD = os.environ.get('EMAIL_HOST_PASSWORD', '')
DEFAULT_FROM_EMAIL = os.environ.get('DEFAULT_FROM_EMAIL', EMAIL_HOST_USER)
SERVER_EMAIL = DEFAULT_FROM_EMAIL
# Зависший SMTP не должен держать запрос: не дольше 10 секунд на письмо.
EMAIL_TIMEOUT = 10

# Для разработки - можно использовать консольный backend для тестирования
# EMAIL_BACKEND = 'django.core.mail.backends.console.EmailBackend'

# Logging for development
LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'formatters': {
        'verbose': {
            'format': '{levelname} {asctime} {module} {message}',
            'style': '{',
        },
    },
    'handlers': {
        'console': {
            'level': 'DEBUG',
            'class': 'logging.StreamHandler',
            'formatter': 'verbose',
        },
    },
    'root': {
        'handlers': ['console'],
        'level': 'INFO',
    },
    'loggers': {
        'django': {
            'handlers': ['console'],
            'level': 'INFO',
            'propagate': False,
        },
        'booking': {
            'handlers': ['console'],
            'level': 'DEBUG',
            'propagate': False,
        },
    },
}

# REST Framework settings
REST_FRAMEWORK = {
    'DEFAULT_AUTHENTICATION_CLASSES': [
        # API-ключ первым: иначе «Authorization: Bearer satva_…» перехватывает JWT.
        'booking.authentication.ApiKeyAuthentication',
        'rest_framework_simplejwt.authentication.JWTAuthentication',
        'rest_framework.authentication.SessionAuthentication',
    ],
    'DEFAULT_PERMISSION_CLASSES': [
        'rest_framework.permissions.IsAuthenticated',
    ],
    'DEFAULT_RENDERER_CLASSES': [
        'rest_framework.renderers.JSONRenderer',
        'rest_framework.renderers.BrowsableAPIRenderer',
    ],
    'DEFAULT_SCHEMA_CLASS': 'drf_spectacular.openapi.AutoSchema',
    'DEFAULT_FILTER_BACKENDS': [
        'django_filters.rest_framework.DjangoFilterBackend',
        'rest_framework.filters.SearchFilter',
        'rest_framework.filters.OrderingFilter',
    ],
    'DEFAULT_PAGINATION_CLASS': 'rest_framework.pagination.PageNumberPagination',
    'PAGE_SIZE': 50,
    'EXCEPTION_HANDLER': 'booking.api_exceptions.exception_handler',
    # Ограничение частоты: получение/обновление токенов и поиск гостей.
    'DEFAULT_THROTTLE_RATES': {
        'auth': '20/min',
        'guest_search': '120/min',
    },
}

SPECTACULAR_SETTINGS = {
    'TITLE': 'Satva Wellness Booking API',
    'DESCRIPTION': 'REST API v1 для системы бронирования Satva Wellness',
    'VERSION': '1.0.0',
    'SERVE_INCLUDE_SCHEMA': False,
    # Схема и Swagger — только для вошедших пользователей.
    'SERVE_PERMISSIONS': ['rest_framework.permissions.IsAuthenticated'],
}

# JWT settings
from datetime import timedelta
SIMPLE_JWT = {
    'ACCESS_TOKEN_LIFETIME': timedelta(hours=1),
    'REFRESH_TOKEN_LIFETIME': timedelta(days=7),
    'ROTATE_REFRESH_TOKENS': True,
    'BLACKLIST_AFTER_ROTATION': True,
}

TIME_ZONE = 'Asia/Bangkok'

# Cloudflare Turnstile settings
# Используем тестовые ключи, если реальные не установлены
# Тестовые ключи: https://developers.cloudflare.com/turnstile/troubleshooting/testing/
CF_TURNSTILE_SITE_KEY = os.environ.get('CF_TURNSTILE_SITE_KEY') or '1x00000000000000000000AA'
CF_TURNSTILE_SECRET_KEY = os.environ.get('CF_TURNSTILE_SECRET_KEY') or '1x0000000000000000000000000000000AA'
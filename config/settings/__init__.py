"""
`config.settings` по умолчанию — настройки локальной разработки.

Прод использует `config.settings_production` (задано в Dockerfile и docker-compose.yml),
автотесты — `config.settings.test`.
"""
from .dev import *  # noqa: F401,F403

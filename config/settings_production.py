"""
Совместимость: прод запускается с DJANGO_SETTINGS_MODULE=config.settings_production
(Dockerfile, docker-compose.yml). Сами настройки — в config/settings/prod.py.
"""
from config.settings.prod import *  # noqa: F401,F403

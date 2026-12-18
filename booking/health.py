"""/healthz — проверка для деплоя и мониторинга: БД доступна, все миграции применены."""
import os

from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.http import JsonResponse


def healthz(request):
    result = {'status': 'ok', 'version': os.environ.get('GIT_COMMIT_SHA') or 'unknown'}
    try:
        with connection.cursor() as cursor:
            cursor.execute('SELECT 1')
        executor = MigrationExecutor(connection)
        pending = executor.migration_plan(executor.loader.graph.leaf_nodes())
        result['migrations'] = 'ok' if not pending else f'{len(pending)} не применены'
        if pending:
            result['status'] = 'degraded'
    except Exception as exc:  # noqa: BLE001
        result.update(status='error', error=type(exc).__name__)
    return JsonResponse(result, status=200 if result['status'] == 'ok' else 503)


class HealthCheckMiddleware:
    """Отвечает на /healthz до остальных middleware.

    Проверку вызывают изнутри контейнера (docker healthcheck, scripts/deploy.sh) с Host: localhost
    по HTTP. Если бы запрос дошёл до SecurityMiddleware и CommonMiddleware, он получил бы
    редирект на HTTPS или 400 DisallowedHost, когда localhost нет в DJANGO_ALLOWED_HOSTS,
    и деплой откатывался бы при здоровом приложении. Поэтому middleware стоит первым и
    не обращается к request.get_host().
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.path_info == '/healthz':
            return healthz(request)
        return self.get_response(request)

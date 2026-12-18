"""
Middleware для централизованного логирования и обработки ошибок
"""
import logging
from django.http import JsonResponse
from django.core.exceptions import PermissionDenied

logger = logging.getLogger(__name__)


class ErrorLoggingMiddleware:
    """
    Middleware для логирования ошибок и HTTP ответов с кодами >= 400
    """
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        
        # Логируем ответы-ошибки: 5xx — warning, 4xx (ожидаемые отказы) — info.
        if response.status_code >= 400:
            (logger.warning if response.status_code >= 500 else logger.info)(
                f"HTTP {response.status_code}: {request.method} {request.path}",
                extra={
                    'status_code': response.status_code,
                    'user': getattr(request.user, 'username', 'anonymous'),
                    'path': request.path,
                    'method': request.method,
                }
            )
        
        return response

    def process_exception(self, request, exception):
        """
        Ожидаемые отказы (нет доступа, не найдено) — не ошибки сервера: без трейсбэка в журнале
        и с правильным кодом для API. Остальное — ERROR с трейсбэком и 500.
        """
        from django.http import Http404

        if isinstance(exception, (PermissionDenied, Http404)):
            logger.info(f"{type(exception).__name__} in {request.method} {request.path}")
            if request.path.startswith('/api/'):
                if isinstance(exception, Http404):
                    return JsonResponse({'error': 'Не найдено'}, status=404)
                return JsonResponse({'error': 'Доступ запрещён'}, status=403)
            return None

        logger.error(
            f"Exception in {request.method} {request.path}: {exception}",
            exc_info=True,
            extra={
                'user': getattr(request.user, 'username', 'anonymous'),
                'path': request.path,
                'method': request.method,
            }
        )
        if request.path.startswith('/api/'):
            return JsonResponse({'error': 'Внутренняя ошибка сервера'}, status=500)
        # Для остальных - пропускаем дальше (Django покажет 500.html)
        return None

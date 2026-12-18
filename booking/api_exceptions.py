"""Обработчик исключений REST API."""
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import exception_handler as drf_exception_handler

from booking.availability import SpecialistUnavailableError


def exception_handler(exc, context):
    """
    Стандартный обработчик DRF + перевод доменных ошибок в понятные 400-ответы.
    Запись к специалисту в нерабочее время -> 400 {"detail": "...", "code": "specialist_unavailable"}.
    """
    if isinstance(exc, SpecialistUnavailableError):
        return Response(
            {'detail': exc.message, 'code': 'specialist_unavailable'},
            status=status.HTTP_400_BAD_REQUEST,
        )
    return drf_exception_handler(exc, context)

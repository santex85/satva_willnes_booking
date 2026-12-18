"""Обработчик исключений REST API."""
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import exception_handler as drf_exception_handler

from rest_framework.exceptions import APIException

from booking.availability import SpecialistUnavailableError


class BookingConflict(APIException):
    """409: есть конфликты (мастер/кабинет заняты, кабинет закрыт...). Повторите с "force": true."""
    status_code = status.HTTP_409_CONFLICT
    default_code = 'booking_conflict'

    def __init__(self, conflicts):
        from booking.booking_service import conflicts_text

        self.conflicts = conflicts
        super().__init__(detail={
            'detail': 'Есть конфликты. Чтобы сохранить всё равно, повторите запрос с "force": true.\n'
                      + conflicts_text(conflicts),
            'code': 'booking_conflict',
            'conflicts': [c if isinstance(c, str) else f'{c[0].isoformat()} — ' + ' '.join(c[1]) for c in conflicts],
        })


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

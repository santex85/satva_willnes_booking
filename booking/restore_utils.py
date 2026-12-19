"""
Утилиты для восстановления удаленных бронирований.
"""
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.utils import timezone
from django.core.exceptions import ValidationError
import logging

from .models import DeletedBooking, Booking, BookingSeries, ServiceVariant, SpecialistProfile, Cabinet
from .utils import check_booking_conflicts
from .availability import SpecialistUnavailableError, unavailability_reason

logger = logging.getLogger(__name__)


def check_restore_conflicts(booking_data, series_data=None):
    """
    Проверяет конфликты при восстановлении бронирования.
    
    Args:
        booking_data: Словарь с данными бронирования
        series_data: Словарь с данными серии (опционально)
    
    Returns:
        dict: Словарь с информацией о конфликтах или None, если конфликтов нет
    """
    try:
        # Проверяем существование связанных объектов
        service_variant_id = booking_data.get('service_variant_id')
        specialist_id = booking_data.get('specialist_id')
        cabinet_id = booking_data.get('cabinet_id')
        
        if not service_variant_id or not ServiceVariant.objects.filter(id=service_variant_id).exists():
            return {'error': 'Услуга больше не существует'}
        
        if not specialist_id or not SpecialistProfile.objects.filter(id=specialist_id).exists():
            return {'error': 'Специалист больше не существует'}
        
        if not cabinet_id or not Cabinet.objects.filter(id=cabinet_id).exists():
            return {'error': 'Кабинет больше не существует'}
        
        service_variant = ServiceVariant.objects.get(id=service_variant_id)
        specialist = SpecialistProfile.objects.get(id=specialist_id)
        cabinet = Cabinet.objects.get(id=cabinet_id)
        
        # Парсим время начала
        start_time_str = booking_data.get('start_time')
        if not start_time_str:
            return {'error': 'Не указано время начала'}
        
        from datetime import datetime
        if isinstance(start_time_str, str):
            start_time = datetime.fromisoformat(start_time_str.replace('Z', '+00:00'))
            if timezone.is_naive(start_time):
                start_time = timezone.make_aware(start_time)
        else:
            start_time = start_time_str
        
        # Нерабочее время специалиста — жёсткий запрет и для восстановления.
        if booking_data.get('status') != 'canceled':
            reason = unavailability_reason(specialist, start_time, service_variant.duration_minutes)
            if reason:
                return {'error': reason}

        # Проверяем конфликты
        conflicts = check_booking_conflicts(
            start_time=start_time,
            service_variant=service_variant,
            specialist=specialist,
            cabinet=cabinet
        )
        
        if conflicts:
            return conflicts
        
        # Брони серии восстанавливаются по одной: каждая проверяется сама по себе,
        # без генерации всех дат серии (иначе «конфликтуют» уже восстановленные соседи).
        return None
        
    except Exception as e:
        logger.error(f"Error checking restore conflicts: {e}", exc_info=True)
        return {'error': f'Ошибка при проверке конфликтов: {str(e)}'}


def _parse_dt(value):
    from datetime import datetime
    if not value:
        return None
    parsed = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    return timezone.make_aware(parsed) if timezone.is_naive(parsed) else parsed


def _parse_date(value):
    from datetime import date
    if not value:
        return None
    return date.fromisoformat(str(value).split('T')[0])


def _restore_series_object(deleted_booking, restored_by):
    """Вернуть существующую серию как есть или воссоздать удалённую по её собственным данным."""
    if not deleted_booking.series_id:
        return None
    existing = BookingSeries.objects.filter(pk=deleted_booking.series_id).first()
    if existing is not None:
        return existing  # серия жива — её правило не трогаем
    data = deleted_booking.series_data or {}
    if not data.get('frequency'):
        return None
    return BookingSeries.objects.create(
        id=deleted_booking.series_id,
        start_time=_parse_dt(data.get('start_time')) or _parse_dt(deleted_booking.booking_data.get('start_time')),
        frequency=data.get('frequency'),
        interval=data.get('interval') or 1,
        occurrence_count=data.get('occurrence_count'),
        end_date=_parse_date(data.get('end_date')),
        weekdays=list(data.get('weekdays') or []),
        excluded_dates=[str(d).split('T')[0] for d in (data.get('excluded_dates') or [])],
        created_by_id=data.get('created_by_id'),
    )


@transaction.atomic
def restore_booking(deleted_booking_id, restored_by=None, force=False):
    """
    Восстанавливает удалённое бронирование (с исходным id, комментарием и гостем).
    force=True — восстановить, несмотря на занятость специалиста/кабинета
    (нерабочее время специалиста — запрет всегда).

    Returns:
        tuple: (success: bool, booking: Booking or None, message: str)
    """
    from django.contrib.auth.models import User
    from .log_utils import log_booking_action
    from .models import BookingLog, Guest

    try:
        deleted_booking = DeletedBooking.objects.select_for_update().get(id=deleted_booking_id)
        if deleted_booking.restored:
            return False, None, 'Бронирование уже было восстановлено ранее'
        booking_data = deleted_booking.booking_data
        if not booking_data:
            return False, None, 'Данные бронирования отсутствуют'

        conflicts = check_restore_conflicts(booking_data)
        if conflicts:
            if 'error' in conflicts:
                return False, None, conflicts['error']
            if not force:
                parts = []
                if conflicts.get('specialist_busy'):
                    parts.append('специалист занят')
                if conflicts.get('cabinet_busy'):
                    parts.append('кабинет занят')
                if conflicts.get('cabinet_not_available'):
                    parts.append('кабинет недоступен')
                if conflicts.get('specialist_not_available'):
                    parts.append('специалист не работает')
                return False, None, f'Конфликты: {", ".join(parts)}. Можно восстановить, подтвердив конфликт.'

        series = _restore_series_object(deleted_booking, restored_by)
        original_id = booking_data.get('id') or deleted_booking.original_id
        id_free = original_id and not Booking.objects.filter(pk=original_id).exists()
        guest = None
        if booking_data.get('guest_id'):
            guest = Guest.objects.filter(pk=booking_data['guest_id']).first()
        created_by = User.objects.filter(pk=booking_data.get('created_by_id')).first() \
            if booking_data.get('created_by_id') else None

        # Цена на момент записи из архива; в старых архивах ключа нет — тогда её зафиксирует save().
        archived_price = None
        if booking_data.get('price_at_booking') not in (None, ''):
            try:
                archived_price = Decimal(str(booking_data['price_at_booking']))
            except InvalidOperation:
                archived_price = None

        booking = Booking(
            id=original_id if id_free else None,
            guest=guest,
            guest_name=booking_data.get('guest_name') or '',
            guest_room_number=booking_data.get('guest_room_number') or '',
            comment=booking_data.get('comment') or '',
            service_variant_id=booking_data['service_variant_id'],
            specialist_id=booking_data['specialist_id'],
            cabinet_id=booking_data['cabinet_id'],
            start_time=_parse_dt(booking_data['start_time']),
            status=booking_data.get('status') or 'confirmed',
            created_by=created_by or restored_by,
            series=series,
            sequence=booking_data.get('sequence') or 1,
            price_at_booking=archived_price,
        )
        booking.save(force_insert=True)

        if id_free:  # история снова привязана к брони
            BookingLog.objects.filter(booking_ref_id=original_id, booking__isnull=True).update(booking=booking)
        log_booking_action(booking=booking, action='restored', user=restored_by,
                           message=f'Восстановлено из корзины (удалено {timezone.localtime(deleted_booking.deleted_at):%d.%m.%Y %H:%M})')

        deleted_booking.restored = True
        deleted_booking.restored_at = timezone.now()
        deleted_booking.restored_by = restored_by
        deleted_booking.save()
        logger.info(f"Booking {booking.id} restored from DeletedBooking {deleted_booking_id}")
        return True, booking, 'Бронирование успешно восстановлено'

    except DeletedBooking.DoesNotExist:
        return False, None, 'Запись об удаленном бронировании не найдена'
    except SpecialistUnavailableError as e:
        transaction.set_rollback(True)
        return False, None, e.message
    except Exception as e:
        transaction.set_rollback(True)
        logger.error(f"Error restoring booking {deleted_booking_id}: {e}", exc_info=True)
        return False, None, 'Ошибка при восстановлении. Подробности — в журнале сервера.'


@transaction.atomic
def restore_series(deleted_booking_id, restored_by=None, force=False):
    """
    Восстанавливает всю серию бронирований.
    
    Args:
        deleted_booking_id: ID записи DeletedBooking (любого из серии)
        restored_by: Пользователь, который восстанавливает
    
    Returns:
        tuple: (success: bool, bookings: list, message: str)
    """
    try:
        deleted_booking = DeletedBooking.objects.get(id=deleted_booking_id)
        
        if not deleted_booking.series_id:
            return False, [], 'Это не серия бронирований'
        
        # Находим все удаленные бронирования этой серии
        deleted_bookings = DeletedBooking.objects.filter(
            series_id=deleted_booking.series_id,
            restored=False
        ).order_by('booking_data__sequence')
        
        if not deleted_bookings.exists():
            return False, [], 'Нет невосстановленных бронирований в этой серии'
        
        restored_bookings = []
        errors = []
        
        for deleted in deleted_bookings:
            success, booking, message = restore_booking(deleted.id, restored_by, force=force)
            if success:
                restored_bookings.append(booking)
            else:
                errors.append(f"Бронирование {deleted.original_id}: {message}")
        
        if errors:
            # Серия восстанавливается целиком или никак — частичное восстановление откатываем.
            transaction.set_rollback(True)
            return False, [], f'Серия не восстановлена: ошибок {len(errors)}. {"; ".join(errors[:3])}'
        
        return True, restored_bookings, f'Восстановлено {len(restored_bookings)} бронирований серии'
        
    except DeletedBooking.DoesNotExist:
        return False, [], 'Запись об удаленном бронировании не найдена'
    except Exception as e:
        logger.error(f"Error restoring series {deleted_booking_id}: {e}", exc_info=True)
        return False, [], f'Ошибка при восстановлении серии: {str(e)}'

